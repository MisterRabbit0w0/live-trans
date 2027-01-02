//! Focusable pure-GPUI text input supporting typing, cursor movement, clipboard
//! paste/copy, secret masking, and single-line or multiline editing.
use std::sync::Arc;

use gpui::{
    div, prelude::*, px, ClipboardItem, Context, FocusHandle, Focusable, KeyDownEvent, MouseButton,
    Render, SharedString, Window,
};

use crate::theme::Palette;

pub struct TextInput {
    focus_handle: FocusHandle,
    value: String,
    cursor_byte: usize,
    placeholder: SharedString,
    secret: bool,
    multiline: bool,
    show_secret: bool,
    on_change: Option<Arc<dyn Fn(&str, &mut Window, &mut App) + Send + Sync>>,
}

use gpui::App;

impl TextInput {
    pub fn new(
        cx: &mut Context<Self>,
        placeholder: impl Into<SharedString>,
        initial: impl Into<String>,
    ) -> Self {
        let value = initial.into();
        let cursor_byte = value.len();
        Self {
            focus_handle: cx.focus_handle(),
            value,
            cursor_byte,
            placeholder: placeholder.into(),
            secret: false,
            multiline: false,
            show_secret: false,
            on_change: None,
        }
    }

    pub fn secret(mut self, secret: bool) -> Self {
        self.secret = secret;
        self
    }

    pub fn multiline(mut self, multiline: bool) -> Self {
        self.multiline = multiline;
        self
    }

    pub fn on_change(
        mut self,
        cb: impl Fn(&str, &mut Window, &mut App) + Send + Sync + 'static,
    ) -> Self {
        self.on_change = Some(Arc::new(cb));
        self
    }

    pub fn value(&self) -> &str {
        &self.value
    }

    /// Synchronize external value without fighting active user editing.
    pub fn sync_external(&mut self, next: &str, window: &Window, cx: &mut Context<Self>) {
        if self.focus_handle.is_focused(window) {
            return;
        }
        if self.value != next {
            self.value = next.to_string();
            self.cursor_byte = self.value.len();
            cx.notify();
        }
    }

    fn emit_change(&self, window: &mut Window, cx: &mut Context<Self>) {
        if let Some(cb) = &self.on_change {
            let val = self.value.clone();
            let cb = Arc::clone(cb);
            cb(&val, window, cx);
        }
    }

    fn prev_char_boundary(&self, idx: usize) -> usize {
        if idx == 0 {
            return 0;
        }
        self.value[..idx]
            .char_indices()
            .last()
            .map(|(i, _)| i)
            .unwrap_or(0)
    }

    fn next_char_boundary(&self, idx: usize) -> usize {
        if idx >= self.value.len() {
            return self.value.len();
        }
        self.value[idx..]
            .chars()
            .next()
            .map(|ch| idx + ch.len_utf8())
            .unwrap_or(self.value.len())
    }

    fn handle_key_down(
        &mut self,
        event: &KeyDownEvent,
        window: &mut Window,
        cx: &mut Context<Self>,
    ) {
        let ks = &event.keystroke;
        let cmd = ks.modifiers.control || ks.modifiers.platform;
        if cmd {
            match ks.key.as_str() {
                "c" => {
                    if !self.secret && !self.value.is_empty() {
                        cx.write_to_clipboard(ClipboardItem::new_string(self.value.clone()));
                    }
                    return;
                }
                "x" => {
                    if !self.secret && !self.value.is_empty() {
                        cx.write_to_clipboard(ClipboardItem::new_string(self.value.clone()));
                    }
                    self.value.clear();
                    self.cursor_byte = 0;
                    self.emit_change(window, cx);
                    cx.notify();
                    return;
                }
                "v" => {
                    if let Some(item) = cx.read_from_clipboard() {
                        if let Some(text) = item.text() {
                            let clean = if self.multiline {
                                text
                            } else {
                                text.replace(['\r', '\n'], " ")
                            };
                            self.value.insert_str(self.cursor_byte, &clean);
                            self.cursor_byte += clean.len();
                            self.emit_change(window, cx);
                            cx.notify();
                        }
                    }
                    return;
                }
                "a" => {
                    self.cursor_byte = self.value.len();
                    cx.notify();
                    return;
                }
                _ => return,
            }
        }

        match ks.key.as_str() {
            "backspace" => {
                if self.cursor_byte > 0 {
                    let prev = self.prev_char_boundary(self.cursor_byte);
                    self.value.drain(prev..self.cursor_byte);
                    self.cursor_byte = prev;
                    self.emit_change(window, cx);
                    cx.notify();
                }
            }
            "delete" => {
                if self.cursor_byte < self.value.len() {
                    let next = self.next_char_boundary(self.cursor_byte);
                    self.value.drain(self.cursor_byte..next);
                    self.emit_change(window, cx);
                    cx.notify();
                }
            }
            "left" => {
                self.cursor_byte = self.prev_char_boundary(self.cursor_byte);
                cx.notify();
            }
            "right" => {
                self.cursor_byte = self.next_char_boundary(self.cursor_byte);
                cx.notify();
            }
            "home" => {
                self.cursor_byte = 0;
                cx.notify();
            }
            "end" => {
                self.cursor_byte = self.value.len();
                cx.notify();
            }
            "enter" => {
                if self.multiline {
                    self.value.insert(self.cursor_byte, '\n');
                    self.cursor_byte += 1;
                    self.emit_change(window, cx);
                    cx.notify();
                }
            }
            _ => {
                if let Some(ch) = &ks.key_char {
                    if !ch.is_empty() && !ch.chars().all(char::is_control) {
                        self.value.insert_str(self.cursor_byte, ch);
                        self.cursor_byte += ch.len();
                        self.emit_change(window, cx);
                        cx.notify();
                    }
                }
            }
        }
    }

    pub fn render_styled(&self, palette: Palette, window: &Window, cx: &mut Context<Self>) -> impl IntoElement {
        let focused = self.focus_handle.is_focused(window);
        let masked = self.secret && !self.show_secret;
        let display_value = if masked {
            "•".repeat(self.value.chars().count())
        } else {
            self.value.clone()
        };
        let is_empty = self.value.is_empty();
        let border_color = if focused {
            palette.accent
        } else {
            palette.border_strong
        };

        let mut box_el = div()
            .flex()
            .items_center()
            .w_full()
            .px_3()
            .py_2()
            .rounded(px(8.0))
            .bg(palette.input_bg)
            .border_1()
            .border_color(border_color)
            .track_focus(&self.focus_handle)
            .on_mouse_down(
                MouseButton::Left,
                cx.listener(|this, _ev, window, cx| {
                    this.focus_handle.focus(window, cx);
                    cx.notify();
                }),
            )
            .on_key_down(cx.listener(Self::handle_key_down));

        if self.multiline {
            box_el = box_el.min_h(px(84.0)).items_start();
        } else {
            box_el = box_el.min_h(px(34.0));
        }

        let content_el = if is_empty {
            div()
                .flex_1()
                .text_sm()
                .text_color(palette.text_subtle)
                .child(if focused {
                    SharedString::from(format!("| {}", self.placeholder))
                } else {
                    self.placeholder.clone()
                })
        } else if focused && !masked {
            let split = self.cursor_byte.min(self.value.len());
            let left = &self.value[..split];
            let right = &self.value[split..];
            div()
                .flex_1()
                .text_sm()
                .text_color(palette.text)
                .child(format!("{left}|{right}"))
        } else if focused {
            div()
                .flex_1()
                .text_sm()
                .text_color(palette.text)
                .child(format!("{display_value}|"))
        } else {
            div()
                .flex_1()
                .text_sm()
                .text_color(palette.text)
                .child(display_value)
        };

        box_el = box_el.child(content_el);

        if self.secret {
            let label = if self.show_secret { "隐藏" } else { "显示" };
            box_el = box_el.child(
                div()
                    .ml_2()
                    .px_2()
                    .py_0p5()
                    .rounded(px(5.0))
                    .text_xs()
                    .text_color(palette.text_muted)
                    .hover(move |s| s.bg(palette.surface_hover).text_color(palette.text))
                    .on_mouse_down(
                        MouseButton::Left,
                        cx.listener(|this, _ev, _window, cx| {
                            this.show_secret = !this.show_secret;
                            cx.notify();
                        }),
                    )
                    .child(label),
            );
        }

        box_el
    }
}

impl Focusable for TextInput {
    fn focus_handle(&self, _cx: &App) -> FocusHandle {
        self.focus_handle.clone()
    }
}

impl Render for TextInput {
    fn render(&mut self, window: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        let palette = crate::theme::resolve_palette("system", "system", window.appearance());
        self.render_styled(palette, window, cx)
    }
}
