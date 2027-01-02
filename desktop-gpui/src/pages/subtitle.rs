//! Page 4 — Subtitle appearance: cinematic 3-backdrop live stage preview, instant
//! click-through lock, and interactive draggable sliders for size, lines, opacity, and width.
use gpui::{div, prelude::*, px, rgb, rgba, Context, FontWeight, Window};
use serde_json::json;

use crate::app_view::ControlCenter;
use crate::components::slider::slider_row;
use crate::components::widgets::{
    button_with_icon, hairline, page_header, section_heading, segmented_control, subtitle_entry,
    surface_group, toggle_row, ButtonVariant,
};
use crate::state::{read_bool, read_f64};
use crate::theme::{mono_font_family, Palette};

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

    let stage_bg = match view.subtitle_preview_backdrop.as_str() {
        "video" => rgb(0x1b3048),
        "light" => rgb(0xe8eef5),
        _ => rgb(0x0b0e14),
    };
    let stage_meta_fg = if view.subtitle_preview_backdrop == "light" {
        rgb(0x475569)
    } else {
        rgba(0xcbd5e199)
    };
    let box_alpha = if is_transparent {
        0u32
    } else {
        ((opacity.clamp(0.0, 1.0) * 0.90 * 255.0).round() as u32) & 0xff
    };
    let sample_box_bg = rgba(0x070a1000 | box_alpha);
    let sample_on_dark = !(is_transparent && view.subtitle_preview_backdrop == "light");

    let view_backdrop = cx.entity().clone();
    let preview_stage = div()
        .relative()
        .w_full()
        .min_h(px(210.0))
        .rounded(px(12.0))
        .bg(stage_bg)
        .border_1()
        .border_color(palette.border)
        .overflow_hidden()
        .flex()
        .flex_col()
        .justify_between()
        .p_4()
        .child(
            div()
                .flex()
                .items_center()
                .justify_between()
                .gap_3()
                .child(
                    div()
                        .flex()
                        .items_center()
                        .gap_2()
                        .child(
                            div()
                                .text_size(px(12.0))
                                .font_weight(FontWeight::MEDIUM)
                                .text_color(stage_meta_fg)
                                .child("实时画面预览"),
                        )
                        .child(
                            div()
                                .font_family(mono_font_family())
                                .text_size(px(11.0))
                                .text_color(stage_meta_fg)
                                .child(format!("{:.0}px · {:.0}%", width, (opacity * 100.0).round())),
                        ),
                )
                .child(segmented_control(
                    "sub-backdrop",
                    &[("暗场", "dark"), ("视频画面", "video"), ("浅色页面", "light")],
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
                .pt_6()
                .flex()
                .justify_center()
                .child(
                    div()
                        .w_full()
                        .max_w(px(620.0))
                        .flex()
                        .flex_col()
                        .gap_2()
                        .px_5()
                        .py_3p5()
                        .rounded(px(10.0))
                        .bg(sample_box_bg)
                        .border_1()
                        .border_color(if is_transparent {
                            rgba(0x00000000)
                        } else {
                            rgba(0xffffff22)
                        })
                        .child(subtitle_entry(
                            "The next keynote begins in five minutes.",
                            "下一场主题演讲将在五分钟后开始。",
                            "",
                            show_original,
                            font_size as f32,
                            false,
                            false,
                            sample_on_dark,
                            true,
                            palette,
                        ))
                        .child(subtitle_entry(
                            "And now let's switch to the live demo…",
                            "现在切到现场演示",
                            "live demo…",
                            show_original,
                            font_size as f32,
                            true,
                            true,
                            sample_on_dark,
                            true,
                            palette,
                        )),
                ),
        );

    let s_orig = view.store.clone();
    let s_ct = view.store.clone();
    let s_fs = view.store.clone();
    let s_ml = view.store.clone();
    let s_op = view.store.clone();
    let s_wd = view.store.clone();

    let display_group = surface_group(palette)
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
        .child(hairline(palette))
        .child(toggle_row(
            "sub-click-through",
            "鼠标点击穿透悬浮窗",
            Some("立即生效，可在托盘或此处解锁"),
            click_through,
            palette,
            move |_val, _w, cx| {
                s_ct.read(cx).call("app.toggleClickThrough", None);
            },
        ));

    let geometry_group = surface_group(palette)
        .child(slider_row(
            "sub-font",
            "字幕字号",
            format!("{:.0} px", font_size),
            font_size,
            10.0,
            48.0,
            2.0,
            Some("悬浮窗上 Ctrl + 滚轮也可缩放"),
            palette,
            move |next, _w, cx| {
                s_fs.update(cx, |s, cx| {
                    s.set_setting("subtitle.font_size", json!(next.round() as i64), cx)
                });
            },
        ))
        .child(hairline(palette))
        .child(slider_row(
            "sub-lines",
            "同屏条数",
            format!("{:.0} 条", max_lines),
            max_lines,
            1.0,
            10.0,
            1.0,
            None,
            palette,
            move |next, _w, cx| {
                s_ml.update(cx, |s, cx| {
                    s.set_setting("subtitle.max_lines", json!(next.round() as i64), cx)
                });
            },
        ))
        .child(hairline(palette))
        .child(slider_row(
            "sub-opacity",
            "背景不透明度",
            if is_transparent {
                "透明".to_string()
            } else {
                format!("{:.0} %", (opacity * 100.0).round())
            },
            opacity,
            0.0,
            1.0,
            0.05,
            None,
            palette,
            move |next, _w, cx| {
                s_op.update(cx, |s, cx| {
                    s.set_setting("subtitle.opacity", json!(next), cx)
                });
            },
        ))
        .child(hairline(palette))
        .child(slider_row(
            "sub-width",
            "悬浮窗宽度",
            format!("{:.0} px", width),
            width,
            300.0,
            2400.0,
            40.0,
            None,
            palette,
            move |next, _w, cx| {
                s_wd.update(cx, |s, cx| {
                    s.set_setting("subtitle.width", json!(next.round() as i64), cx)
                });
            },
        ));

    div()
        .flex()
        .flex_col()
        .gap_3()
        .child(
            page_header("字幕外观", palette).child(button_with_icon(
                "sub-toggle-overlay",
                if subtitle_visible { "eye_off" } else { "eye" },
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
        .child(preview_stage)
        .child(section_heading("行为", palette))
        .child(display_group)
        .child(section_heading("排版与尺寸", palette))
        .child(geometry_group)
}
