//! Floating transparent always-on-top bilingual subtitle overlay window.
//! Supports drag-to-move, Ctrl+wheel font resizing, sleek vector-icon hover toolbar,
//! and native OS click-through cursor transparency on Windows and macOS.
use gpui::{
    div, prelude::*, px, rgb, rgba, ClipboardItem, Context, Entity, MouseButton, Render,
    ScrollEvent, Subscription, Window,
};
use serde_json::json;

use crate::components::icons::icon;
use crate::components::widgets::subtitle_entry;
use crate::platform::apply_subtitle_overlay_style;
use crate::state::{read_bool, read_f64};
use crate::store::AppStore;
use crate::theme::{resolve_palette, ui_font_family};

pub struct SubtitleOverlay {
    store: Entity<AppStore>,
    _sub: Subscription,
    hovered: bool,
    last_click_through: Option<bool>,
    last_opaque: Option<bool>,
}

impl SubtitleOverlay {
    pub fn new(store: Entity<AppStore>, cx: &mut Context<Self>) -> Self {
        let _sub = cx.observe(&store, |_this, _store, cx| cx.notify());
        Self {
            store,
            _sub,
            hovered: false,
            last_click_through: None,
            last_opaque: None,
        }
    }

    fn handle_wheel(
        &mut self,
        event: &ScrollEvent,
        _window: &mut Window,
        cx: &mut Context<Self>,
    ) {
        if event.modifiers.control || event.modifiers.platform {
            let delta_y = match event.delta {
                gpui::ScrollDelta::Lines(pt) => pt.y,
                gpui::ScrollDelta::Pixels(pt) => f32::from(pt.y),
            };
            let step = if delta_y < 0.0 { -1 } else { 1 };
            self.store
                .read(cx)
                .call("app.adjustFont", Some(json!({ "delta": step })));
        }
    }
}

impl Render for SubtitleOverlay {
    fn render(&mut self, window: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        let (
            app_state,
            status_title,
            font_size,
            opacity,
            show_original,
            max_lines,
            click_through,
            rows,
        ) = {
            let s = self.store.read(cx);
            let app = &s.state.app;
            let c = &app.committed;
            (
                app.state.clone(),
                app.status_title.clone(),
                read_f64(c, "subtitle.font_size", 22.0) as f32,
                read_f64(c, "subtitle.opacity", 0.75),
                read_bool(c, "subtitle.show_original", true),
                (read_f64(c, "subtitle.max_lines", 3.0).round() as usize).max(1),
                app.subtitle_click_through,
                s.subtitles.clone(),
            )
        };

        let is_transparent = opacity <= 0.05;
        let opaque_backdrop = !is_transparent;
        if self.last_click_through != Some(click_through)
            || self.last_opaque != Some(opaque_backdrop)
        {
            self.last_click_through = Some(click_through);
            self.last_opaque = Some(opaque_backdrop);
            apply_subtitle_overlay_style(window, click_through, opaque_backdrop);
        }

        let palette = resolve_palette("dark", "system", window.appearance());
        let is_running = app_state == "running";

        let finalized: Vec<_> = rows.iter().filter(|r| !r.draft).cloned().collect();
        let draft_row = rows.iter().find(|r| r.draft).cloned();
        let tail_start = finalized.len().saturating_sub(max_lines);
        let visible_finalized = &finalized[tail_start..];
        let latest_text = finalized
            .last()
            .or(draft_row.as_ref())
            .map(|r| {
                if !r.translation.is_empty() {
                    r.translation.clone()
                } else {
                    r.original.clone()
                }
            })
            .unwrap_or_default();

        let alpha_byte = if is_transparent {
            0u32
        } else {
            ((opacity.clamp(0.0, 1.0) * 0.88 * 255.0).round() as u32) & 0xff
        };
        let box_bg = rgba(0x070a1000 | alpha_byte);

        let show_status = (visible_finalized.is_empty() && draft_row.is_none())
            || matches!(
                app_state.as_str(),
                "paused" | "starting" | "stopping" | "error"
            );
        let status_text = if visible_finalized.is_empty() && draft_row.is_none() {
            if is_running {
                "正在监听声音…".to_string()
            } else if status_title.is_empty() {
                "待机就绪".to_string()
            } else {
                status_title
            }
        } else {
            status_title
        };

        // Floating hover icon capsule anchored cleanly over top edge (zero reserved empty strip!)
        let hover_bar = if !click_through && self.hovered {
            let pill_icon = |id: &'static str,
                             ic: &'static str,
                             label: Option<&'static str>,
                             on_click: Box<
                                 dyn Fn(&mut SubtitleOverlay, &mut Window, &mut Context<SubtitleOverlay>),
                             >| {
                let mut btn = div()
                    .id(id)
                    .h(px(22.0))
                    .px(px(if label.is_some() { 7.0 } else { 5.0 }))
                    .rounded(px(6.0))
                    .flex()
                    .items_center()
                    .justify_center()
                    .gap_1()
                    .text_size(px(11.5))
                    .text_color(rgb(0xdbe4f0))
                    .hover(|s| s.bg(rgba(0xffffff22)).text_color(rgb(0xffffff)))
                    .on_mouse_down(MouseButton::Left, |_, _, cx| cx.stop_propagation())
                    .on_click(cx.listener(move |this, _ev, window, cx| {
                        on_click(this, window, cx);
                    }))
                    .child(icon(ic, 12.5, rgb(0xe2e8f0)));
                if let Some(lbl) = label {
                    btn = btn.child(lbl);
                }
                btn
            };

            let sep = || div().w(px(1.0)).h(px(12.0)).bg(rgba(0xffffff20));
            let copy_val = latest_text.clone();
            Some(
                div()
                    .absolute()
                    .top(px(6.0))
                    .left_0()
                    .right_0()
                    .flex()
                    .justify_center()
                    .child(
                        div()
                            .flex()
                            .items_center()
                            .gap_1()
                            .px_1p5()
                            .py_0p5()
                            .rounded(px(8.0))
                            .bg(rgba(0x0c1018ec))
                            .border_1()
                            .border_color(rgba(0xffffff2c))
                            .child(pill_icon(
                                "ov-pill-pause",
                                if is_running { "pause" } else { "play" },
                                Some(if is_running { "暂停" } else { "继续" }),
                                Box::new(|this, _w, cx| {
                                    this.store.read(cx).call("app.togglePause", None);
                                }),
                            ))
                            .child(sep())
                            .child(pill_icon(
                                "ov-pill-dec",
                                "minus",
                                None,
                                Box::new(|this, _w, cx| {
                                    this.store
                                        .read(cx)
                                        .call("app.adjustFont", Some(json!({ "delta": -2 })));
                                }),
                            ))
                            .child(pill_icon(
                                "ov-pill-inc",
                                "plus",
                                None,
                                Box::new(|this, _w, cx| {
                                    this.store
                                        .read(cx)
                                        .call("app.adjustFont", Some(json!({ "delta": 2 })));
                                }),
                            ))
                            .child(sep())
                            .child(pill_icon(
                                "ov-pill-copy",
                                "copy",
                                None,
                                Box::new(move |_this, _w, cx| {
                                    if !copy_val.is_empty() {
                                        cx.write_to_clipboard(ClipboardItem::new_string(
                                            copy_val.clone(),
                                        ));
                                    }
                                }),
                            ))
                            .child(pill_icon(
                                "ov-pill-clear",
                                "trash",
                                None,
                                Box::new(|this, _w, cx| {
                                    this.store.read(cx).call("app.clearSubtitles", None);
                                }),
                            ))
                            .child(pill_icon(
                                "ov-pill-lock",
                                "lock",
                                Some("穿透"),
                                Box::new(|this, _w, cx| {
                                    this.store.read(cx).call("app.toggleClickThrough", None);
                                }),
                            ))
                            .child(sep())
                            .child(pill_icon(
                                "ov-pill-main",
                                "settings",
                                None,
                                Box::new(|this, _w, cx| {
                                    this.store.read(cx).call("app.showControlCenter", None);
                                }),
                            ))
                            .child(pill_icon(
                                "ov-pill-hide",
                                "eye_off",
                                None,
                                Box::new(|this, _w, cx| {
                                    this.store.read(cx).call("app.toggleSubtitles", None);
                                }),
                            )),
                    ),
            )
        } else {
            None
        };

        let mut lines_col = div()
            .flex_1()
            .flex()
            .flex_col()
            .justify_center()
            .items_center()
            .gap_2p5()
            .px_6()
            .py_4();

        for row in visible_finalized {
            lines_col = lines_col.child(subtitle_entry(
                &row.original,
                &row.translation,
                &row.unstable,
                show_original,
                font_size,
                false,
                row.streaming,
                true,
                true,
                palette,
            ));
        }
        if let Some(d) = draft_row {
            lines_col = lines_col.child(subtitle_entry(
                &d.original,
                &d.translation,
                &d.unstable,
                show_original,
                font_size,
                true,
                d.streaming,
                true,
                true,
                palette,
            ));
        }
        if show_status {
            lines_col = lines_col.child(
                div()
                    .text_size(px((font_size * 0.68).max(12.5)))
                    .text_color(rgba(0xcbd5e1cc))
                    .child(status_text),
            );
        }

        div()
            .id("subtitle-overlay-root")
            .relative()
            .size_full()
            .flex()
            .flex_col()
            .font_family(ui_font_family())
            .rounded(px(12.0))
            .bg(box_bg)
            .border_1()
            .border_color(if is_transparent {
                rgba(0x00000000)
            } else {
                rgba(0xffffff22)
            })
            .overflow_hidden()
            .on_hover(cx.listener(|this, hovered: &bool, _w, cx| {
                this.hovered = *hovered;
                cx.notify();
            }))
            .on_mouse_down(
                MouseButton::Left,
                cx.listener(move |_this, _ev, window, _cx| {
                    if !click_through {
                        window.start_window_move();
                    }
                }),
            )
            .on_scroll(cx.listener(Self::handle_wheel))
            .child(lines_col)
            .when_some(hover_bar, |el, bar| el.child(bar))
    }
}
