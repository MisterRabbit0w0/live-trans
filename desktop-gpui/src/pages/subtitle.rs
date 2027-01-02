//! Page 4 — Subtitle appearance: live 3-backdrop preview, click-through lock,
//! font size, max lines, background opacity, and overlay width.
use gpui::{div, prelude::*, px, rgb, rgba, Context, Window};
use serde_json::json;

use crate::app_view::ControlCenter;
use crate::components::widgets::{
    button, card, number_stepper, option_chips, page_heading, section_title, subtitle_entry,
    toggle_row, ButtonVariant,
};
use crate::state::{read_bool, read_f64};
use crate::theme::Palette;

pub fn render(
    view: &mut ControlCenter,
    palette: Palette,
    _window: &mut Window,
    cx: &mut Context<ControlCenter>,
) -> impl IntoElement {
    let store = view.store.read(cx);
    let draft = &store.state.settings.draft;
    let app = &store.state.app;

    let show_original = read_bool(draft, "subtitle.show_original", true);
    let font_size = read_f64(draft, "subtitle.font_size", 22.0);
    let max_lines = read_f64(draft, "subtitle.max_lines", 3.0);
    let opacity = read_f64(draft, "subtitle.opacity", 0.75);
    let width = read_f64(draft, "subtitle.width", 900.0);
    let click_through = app.subtitle_click_through;
    let subtitle_visible = app.subtitle_visible;
    let is_transparent = opacity <= 0.05;

    let backdrop_opts = vec![
        ("深色".to_string(), "dark".to_string()),
        ("视频画面".to_string(), "video".to_string()),
        ("浅色页面".to_string(), "light".to_string()),
    ];
    let preview_bg = match view.subtitle_preview_backdrop.as_str() {
        "video" => rgb(0x2d4a66),
        "light" => rgb(0xf1f5f9),
        _ => rgb(0x161b24),
    };
    let box_alpha = if is_transparent {
        0u32
    } else {
        ((opacity.clamp(0.0, 1.0) * 255.0).round() as u32) & 0xff
    };
    let sample_box_bg = rgba(0x06080c00 | box_alpha);

    let view_backdrop = cx.entity().clone();
    let preview_card = card(palette)
        .child(
            div()
                .flex()
                .items_center()
                .justify_between()
                .child(section_title("即时预览", palette))
                .child(option_chips(
                    "sub-backdrop",
                    &backdrop_opts,
                    &view.subtitle_preview_backdrop,
                    palette,
                    move |val, _w, cx| {
                        view_backdrop.update(cx, |this, cx| {
                            this.subtitle_preview_backdrop = val;
                            cx.notify();
                        });
                    },
                )),
        )
        .child(
            div()
                .w_full()
                .p_5()
                .rounded(px(10.0))
                .bg(preview_bg)
                .border_1()
                .border_color(palette.border)
                .child(
                    div()
                        .flex()
                        .flex_col()
                        .gap_2p5()
                        .p_4()
                        .rounded(px(10.0))
                        .bg(sample_box_bg)
                        .border_1()
                        .border_color(if is_transparent {
                            rgba(0x00000000)
                        } else {
                            rgba(0xffffff24)
                        })
                        .child(subtitle_entry(
                            "The next session starts in five minutes.",
                            "下一场将在五分钟后开始。",
                            "",
                            show_original,
                            font_size as f32,
                            false,
                            false,
                            true,
                            true,
                            palette,
                        ))
                        .child(subtitle_entry(
                            "And now let's jump straight into the live match…",
                            "",
                            "live match…",
                            show_original,
                            font_size as f32,
                            true,
                            false,
                            true,
                            true,
                            palette,
                        )),
                ),
        );

    let s_orig = view.store.clone();
    let s_ct = view.store.clone();
    let s_fs_d = view.store.clone();
    let s_fs_i = view.store.clone();
    let s_ml_d = view.store.clone();
    let s_ml_i = view.store.clone();
    let s_op_d = view.store.clone();
    let s_op_i = view.store.clone();
    let s_wd_d = view.store.clone();
    let s_wd_i = view.store.clone();

    let controls_card = card(palette)
        .child(toggle_row(
            "sub-show-orig",
            "同时显示原文与译文",
            None,
            show_original,
            palette,
            move |val, _w, cx| {
                s_orig.update(cx, |s, cx| {
                    s.set_setting("subtitle.show_original", json!(val), cx)
                });
            },
        ))
        .child(toggle_row(
            "sub-click-through",
            "鼠标点击穿透",
            Some("立即生效；开启后鼠标穿过悬浮窗操作底层画面，可在此处或托盘解锁。"),
            click_through,
            palette,
            move |_val, _w, cx| {
                s_ct.read(cx).call("app.toggleClickThrough", None);
            },
        ))
        .child(number_stepper(
            "sub-font",
            "字幕字号",
            format!("{:.0} px", font_size),
            font_size > 10.0,
            font_size < 48.0,
            None,
            palette,
            move |_ev, _w, cx| {
                let next = (font_size - 2.0).max(10.0) as i64;
                s_fs_d.update(cx, |s, cx| s.set_setting("subtitle.font_size", json!(next), cx));
            },
            move |_ev, _w, cx| {
                let next = (font_size + 2.0).min(48.0) as i64;
                s_fs_i.update(cx, |s, cx| s.set_setting("subtitle.font_size", json!(next), cx));
            },
        ))
        .child(number_stepper(
            "sub-lines",
            "同屏条数",
            format!("{:.0} 条", max_lines),
            max_lines > 1.0,
            max_lines < 10.0,
            None,
            palette,
            move |_ev, _w, cx| {
                let next = (max_lines - 1.0).max(1.0) as i64;
                s_ml_d.update(cx, |s, cx| s.set_setting("subtitle.max_lines", json!(next), cx));
            },
            move |_ev, _w, cx| {
                let next = (max_lines + 1.0).min(10.0) as i64;
                s_ml_i.update(cx, |s, cx| s.set_setting("subtitle.max_lines", json!(next), cx));
            },
        ))
        .child(number_stepper(
            "sub-opacity",
            "背景不透明度",
            format!("{:.0} %", (opacity * 100.0).round()),
            opacity > 0.01,
            opacity < 0.99,
            if is_transparent {
                Some("全透明模式隐藏背景卡片，保持底层视频画面无遮挡。")
            } else {
                None
            },
            palette,
            move |_ev, _w, cx| {
                let next = (((opacity * 100.0).round() - 5.0).max(0.0)) / 100.0;
                s_op_d.update(cx, |s, cx| s.set_setting("subtitle.opacity", json!(next), cx));
            },
            move |_ev, _w, cx| {
                let next = (((opacity * 100.0).round() + 5.0).min(100.0)) / 100.0;
                s_op_i.update(cx, |s, cx| s.set_setting("subtitle.opacity", json!(next), cx));
            },
        ))
        .child(number_stepper(
            "sub-width",
            "悬浮窗宽度",
            format!("{:.0} px", width),
            width > 300.0,
            width < 2400.0,
            None,
            palette,
            move |_ev, _w, cx| {
                let next = (width - 40.0).max(300.0) as i64;
                s_wd_d.update(cx, |s, cx| s.set_setting("subtitle.width", json!(next), cx));
            },
            move |_ev, _w, cx| {
                let next = (width + 40.0).min(2400.0) as i64;
                s_wd_i.update(cx, |s, cx| s.set_setting("subtitle.width", json!(next), cx));
            },
        ));

    div()
        .flex()
        .flex_col()
        .gap_4()
        .child(
            div()
                .flex()
                .items_center()
                .justify_between()
                .child(page_heading("字幕外观", None, palette))
                .child(button(
                    "sub-toggle-overlay",
                    if subtitle_visible {
                        "隐藏悬浮窗"
                    } else {
                        "显示悬浮窗"
                    },
                    ButtonVariant::Secondary,
                    false,
                    palette,
                    cx.listener(|this, _ev, _w, cx| {
                        this.store.read(cx).call("app.toggleSubtitles", None);
                    }),
                )),
        )
        .child(preview_card)
        .child(controls_card)
        .child(
            div()
                .text_xs()
                .text_color(palette.text_subtle)
                .child("拖动悬浮窗可调整位置，Ctrl + 滚轮直接调整字号。"),
        )
}
