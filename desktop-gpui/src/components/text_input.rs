//! Focusable pure-GPUI text input with a non-shifting 1.5px hairline accent caret,
//! Ctrl/Cmd+A full-selection highlight, clipboard operations, secret masking with SVG eye
//! icon, optional leading search icon + clear action, and optional monospace rendering.
use std::sync::Arc;

use gpui::{
    div, prelude::*, px, App, ClipboardItem, Context, FocusHandle, Focusable, KeyDownEvent,
    MouseButton, Render, SharedString, Window,
};

use crate::components::icons::icon;
use crate::theme::{mono_font_family, Palette};

pub struct TextInput {
    focus_handle: FocusHandle,
    value: String,
    cursor_byte: usize,
    selected_all: bool,
    placeholder: SharedString,
    secret: bool,
    multiline: bool,
    monospace: bool,
    search: bool,
    show_secret: bool,
    on_change: Option<Arc<dyn Fn(&str, &mut Window, &mut App) + Send + Sync>>,
}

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
            selected_all: false,
            placeholder: placeholder.into(),
            secret: false,
            multiline: false,
            monospace: false,
            search: false,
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

    pub fn monospace(mut self, mono: bool) -> Self {
        self.monospace = mono;
        self
    }

    pub fn search(mut self, search: bool) -> Self {
        self.search = search;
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

    pub fn clear(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        if !self.value.is_empty() {
            self.value.clear();
            self.cursor_byte = 0;
            self.selected_all = false;
            self.emit_change(window, cx);
            cx.notify();
        }
    }

    /// Synchronize external value without fighting active user editing.
    pub fn sync_external(&mut self, next: &str, window: &Window, cx: &mut Context<Self>) {
        if self.focus_handle.is_focused(window) {
            return;
        }
        if self.value != next {
            self.value = next.to_string();
            self.cursor_byte = self.value.len();
            self.selected_all = false;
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

    fn replace_or_insert(&mut self, text: &str) {
        if self.selected_all {
            self.value.clear();
            self.cursor_byte = 0;
            self.selected_all = false;
        }
        self.value.insert_str(self.cursor_byte, text);
        self.cursor_byte += text.len();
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
                    cx.stop_propagation();
                    return;
                }
                "x" => {
                    if !self.secret && !self.value.is_empty() {
                        cx.write_to_clipboard(ClipboardItem::new_string(self.value.clone()));
                    }
                    self.value.clear();
                    self.cursor_byte = 0;
                    self.selected_all = false;
                    self.emit_change(window, cx);
                    cx.notify();
                    cx.stop_propagation();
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
                            self.replace_or_insert(&clean);
                            self.emit_change(window, cx);
                            cx.notify();
                        }
                    }
                    cx.stop_propagation();
                    return;
                }
                "a" => {
                    self.selected_all = !self.value.is_empty();
                    self.cursor_byte = self.value.len();
                    cx.notify();
                    cx.stop_propagation();
                    return;
                }
                _ => return,
            }
        }

        match ks.key.as_str() {
            "backspace" => {
                if self.selected_all {
                    self.value.clear();
                    self.cursor_byte = 0;
                    self.selected_all = false;
                    self.emit_change(window, cx);
                    cx.notify();
                } else if self.cursor_byte > 0 {
                    let prev = self.prev_char_boundary(self.cursor_byte);
                    self.value.drain(prev..self.cursor_byte);
                    self.cursor_byte = prev;
                    self.emit_change(window, cx);
                    cx.notify();
                }
                cx.stop_propagation();
            }
            "delete" => {
                if self.selected_all {
                    self.value.clear();
                    self.cursor_byte = 0;
                    self.selected_all = false;
                    self.emit_change(window, cx);
                    cx.notify();
                } else if self.cursor_byte < self.value.len() {
                    let next = self.next_char_boundary(self.cursor_byte);
                    self.value.drain(self.cursor_byte..next);
                    self.emit_change(window, cx);
                    cx.notify();
                }
                cx.stop_propagation();
            }
            "left" => {
                if self.selected_all {
                    self.cursor_byte = 0;
                    self.selected_all = false;
                } else {
                    self.cursor_byte = self.prev_char_boundary(self.cursor_byte);
                }
                cx.notify();
                cx.stop_propagation();
            }
            "right" => {
                if self.selected_all {
                    self.cursor_byte = self.value.len();
                    self.selected_all = false;
                } else {
                    self.cursor_byte = self.next_char_boundary(self.cursor_byte);
                }
                cx.notify();
                cx.stop_propagation();
            }
            "home" => {
                self.cursor_byte = 0;
                self.selected_all = false;
                cx.notify();
                cx.stop_propagation();
            }
            "end" => {
                self.cursor_byte = self.value.len();
                self.selected_all = false;
                cx.notify();
                cx.stop_propagation();
            }
            "escape" => {
                if self.selected_all {
                    self.selected_all = false;
                    cx.notify();
                    cx.stop_propagation();
                } else if self.search && !self.value.is_empty() {
                    self.clear(window, cx);
                    cx.stop_propagation();
                }
            }
            "enter" => {
                if self.multiline {
                    self.replace_or_insert("\n");
                    self.emit_change(window, cx);
                    cx.notify();
                    cx.stop_propagation();
                }
            }
            _ => {
                if let Some(ch) = &ks.key_char {
                    if !ch.is_empty() && !ch.chars().all(char::is_control) {
                        self.replace_or_insert(ch);
                        self.emit_change(window, cx);
                        cx.notify();
                        cx.stop_propagation();
                    }
                }
            }
        }
    }

    pub fn render_styled(
        &self,
        palette: Palette,
        window: &Window,
        cx: &mut Context<Self>,
    ) -> impl IntoElement {
        let focused = self.focus_handle.is_focused(window);
        let masked = self.secret && !self.show_secret;
        let is_empty = self.value.is_empty();

        let caret = div()
            .w(px(1.5))
            .h(px(15.0))
            .flex_none()
            .rounded(px(1.0))
            .bg(palette.accent);

        let mut box_el = div()
            .flex()
            .items_center()
            .gap_2()
            .w_full()
            .px_2p5()
            .py_1p5()
            .rounded(px(8.0))
            .bg(palette.input_bg)
            .border_1()
            .border_color(if focused {
                palette.accent
            } else {
                palette.border_strong
            })
            .hover(move |s| {
                if focused {
                    s
                } else {
                    s.border_color(palette.text_subtle)
                }
            })
            .track_focus(&self.focus_handle)
            .on_mouse_down(
                MouseButton::Left,
                cx.listener(|this, _ev, window, cx| {
                    this.selected_all = false;
                    this.focus_handle.focus(window, cx);
                    cx.notify();
                }),
            )
            .on_key_down(cx.listener(Self::handle_key_down));

        if self.multiline {
            box_el = box_el.min_h(px(88.0)).items_start().py_2();
        } else {
            box_el = box_el.min_h(px(32.0));
        }

        if self.search {
            box_el = box_el.child(icon(
                "search",
                14.0,
                if focused {
                    palette.accent
                } else {
                    palette.text_subtle
                },
            ));
        }

        let mut content_wrap = div()
            .flex_1()
            .min_w(px(0.0))
            .overflow_hidden()
            .flex()
            .items_center()
            .text_size(px(13.0));
        if self.monospace {
            content_wrap = content_wrap.font_family(mono_font_family()).text_size(px(12.5));
        }

        let content_el = if is_empty {
            let mut empty_row = content_wrap.text_color(palette.text_subtle);
            if focused {
                empty_row = empty_row.child(caret);
            }
            empty_row.child(self.placeholder.clone())
        } else if focused && self.selected_all {
            let shown = if masked {
                "•".repeat(self.value.chars().count())
            } else {
                self.value.clone()
            };
            content_wrap.child(
                div()
                    .px_0p5()
                    .rounded(px(3.0))
                    .bg(palette.accent_soft)
                    .text_color(palette.text)
                    .child(shown),
            )
        } else if focused && !masked && !self.multiline {
            let split = self.cursor_byte.min(self.value.len());
            let left = self.value[..split].to_string();
            let right = self.value[split..].to_string();
            content_wrap
                .text_color(palette.text)
                .when(!left.is_empty(), |el| el.child(left))
                .child(caret)
                .when(!right.is_empty(), |el| el.child(right))
        } else if focused {
            let shown = if masked {
                "•".repeat(self.value.chars().count())
            } else {
                self.value.clone()
            };
            content_wrap
                .text_color(palette.text)
                .child(shown)
                .child(caret)
        } else {
            let shown = if masked {
                "•".repeat(self.value.chars().count())
            } else {
                self.value.clone()
            };
            content_wrap.text_color(palette.text).child(shown)
        };

        box_el = box_el.child(content_el);

        if self.search && !is_empty {
            box_el = box_el.child(
                div()
                    .size(px(20.0))
                    .rounded(px(5.0))
                    .flex()
                    .items_center()
                    .justify_center()
                    .hover(move |s| s.bg(palette.surface_hover))
                    .on_mouse_down(
                        MouseButton::Left,
                        cx.listener(|this, _ev, window, cx| {
                            this.clear(window, cx);
                            cx.stop_propagation();
                        }),
                    )
                    .child(icon("close", 12.0, palette.text_muted)),
            );
        }

        if self.secret {
            let icon_name = if self.show_secret { "eye_off" } else { "eye" };
            box_el = box_el.child(
                div()
                    .size(px(22.0))
                    .rounded(px(5.0))
                    .flex()
                    .items_center()
                    .justify_center()
                    .hover(move |s| s.bg(palette.surface_hover))
                    .on_mouse_down(
                        MouseButton::Left,
                        cx.listener(|this, _ev, _window, cx| {
                            this.show_secret = !this.show_secret;
                            cx.notify();
                            cx.stop_propagation();
                        }),
                    )
                    .child(icon(icon_name, 14.0, palette.text_muted)),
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
