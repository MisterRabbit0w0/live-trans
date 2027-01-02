//! Page 4 — Subtitle appearance: cinematic 3-backdrop live stage preview, instant
//! click-through lock, and interactive draggable sliders for size, lines, opacity, and width.
use gpui::{
    canvas, div, fill, linear_color_stop, linear_gradient, point, prelude::*, px, rgb, rgba, size,
    Bounds, Context, FontWeight, Window,
};
use serde_json::json;

use crate::app_view::ControlCenter;
use crate::components::slider::slider_row;
use crate::components::widgets::{
    button_with_icon, hairline, page_header, section_heading, segmented_control, subtitle_entry,
    surface_group, toggle_row, ButtonVariant,
};
use crate::state::{read_bool, read_f64};
use crate::theme::{resolve_palette, Palette};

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

    let stage_is_light = view.subtitle_preview_backdrop == "light";
    let stage_palette = resolve_palette(
        if stage_is_light { "light" } else { "dark" },
        "system",
        gpui::WindowAppearance::Dark,
    );
    let stage_bg = match view.subtitle_preview_backdrop.as_str() {
        "video" => rgb(0x1b3048),
        "light" => rgb(0xe8eef5),
        _ => rgb(0x0b0e14),
    };
    let stage_meta_fg = if stage_is_light {
        rgb(0x475569)
    } else {
        rgba(0xe2e8f0d9)
    };
    let box_alpha = if is_transparent {
        0u32
    } else {
        ((opacity.clamp(0.0, 1.0) * 0.90 * 255.0).round() as u32) & 0xff
    };
    let sample_box_bg = rgba(0x070a1000 | box_alpha);
    let sample_on_dark = !(is_transparent && view.subtitle_preview_backdrop == "light");

    let preview_samples: &[(&str, &str, &str, bool, bool)] = &[
        (
            "Welcome everyone to the Q1 latency review.",
            "欢迎大家参加第一季度延迟评审会。",
            "",
            false,
            false,
        ),
        (
            "The next keynote begins in five minutes.",
            "下一场主题演讲将在五分钟后开始。",
            "",
            false,
            false,
        ),
        (
            "次の議題に移りましょう。",
            "我们进入下一个议题。",
            "",
            false,
            false,
        ),
        (
            "And now let's switch to the live demo…",
            "现在切到现场演示",
            "live demo…",
            true,
            true,
        ),
    ];
    let visible_preview_count = (max_lines.round() as usize).clamp(1, preview_samples.len());
    let start_sample = preview_samples.len().saturating_sub(visible_preview_count);
    let preview_fs = (font_size as f32 * 0.74).clamp(12.5, 22.0);
    let mut sample_box = div()
        .w_full()
        .max_w(px(620.0))
        .flex()
        .flex_col()
        .gap_1()
        .px_4()
        .py_2()
        .rounded(px(10.0))
        .bg(sample_box_bg)
        .border_1()
        .border_color(if is_transparent {
            rgba(0x00000000)
        } else {
            rgba(0xffffff28)
        });
    for &(orig, trans, unstable, draft, streaming) in &preview_samples[start_sample..] {
        sample_box = sample_box.child(subtitle_entry(
            orig,
            trans,
            unstable,
            show_original,
            preview_fs,
            draft,
            streaming,
            sample_on_dark,
            true,
            palette,
        ));
    }

    let is_video_backdrop = view.subtitle_preview_backdrop == "video";
    let video_scene = canvas(
        |_bounds, _window, _cx| {},
        move |bounds, _, window, _cx| {
            // Multi-tone simulated video frame with dark shadow left & bright sunlit highlight right
            // below the top switcher bar so 75% translucency is clearly testable.
            let sky_grad = linear_gradient(
                115.0,
                linear_color_stop(rgb(0x132238), 0.0),
                linear_color_stop(rgb(0x4b7cb0), 0.62),
            );
            window.paint_quad(fill(bounds, sky_grad));
            let warm_panel = Bounds::new(
                point(
                    bounds.origin.x + bounds.size.width * 0.56,
                    bounds.origin.y + bounds.size.height * 0.25,
                ),
                size(bounds.size.width * 0.40, bounds.size.height * 0.68),
            );
            let warm_grad = linear_gradient(
                145.0,
                linear_color_stop(rgba(0xf3d7b3cc), 0.0),
                linear_color_stop(rgba(0x94b8dc44), 1.0),
            );
            window.paint_quad(fill(warm_panel, warm_grad).corner_radii(px(14.0)));
            let floor_strip = Bounds::new(
                point(
                    bounds.origin.x,
                    bounds.origin.y + bounds.size.height * 0.68,
                ),
                size(bounds.size.width, bounds.size.height * 0.32),
            );
            window.paint_quad(fill(floor_strip, rgba(0x0b15267a)));
        },
    )
    .absolute()
    .inset_0();

    let view_backdrop = cx.entity().clone();
    let preview_stage = div()
        .relative()
        .w_full()
        .min_h(px(140.0))
        .rounded(px(12.0))
        .bg(stage_bg)
        .border_1()
        .border_color(palette.border)
        .overflow_hidden()
        .flex()
        .flex_col()
        .justify_between()
        .p_3()
        .when(is_video_backdrop, |el| el.child(video_scene))
        .child(
            div()
                .relative()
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
                                .text_size(px(11.5))
                                .text_color(stage_meta_fg)
                                .child(format!(
                                    "{:.0}px · {:.0} 条 · {:.0}%",
                                    width,
                                    max_lines,
                                    (opacity * 100.0).round()
                                )),
                        ),
                )
                .child(segmented_control(
                    "sub-backdrop",
                    &[("暗场", "dark"), ("视频画面", "video"), ("浅色页面", "light")],
                    &view.subtitle_preview_backdrop,
                    stage_palette,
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
                .relative()
                .w_full()
                .pt_3()
                .flex()
                .justify_center()
                .child(sample_box),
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
            format!("{:.0}px", font_size),
            font_size,
            10.0,
            48.0,
            2.0,
            None,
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
                format!("{:.0}%", (opacity * 100.0).round())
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
            format!("{:.0}px", width),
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
        .gap_2p5()
        .child(
            page_header("字幕外观", palette).child(button_with_icon(
                "sub-toggle-overlay",
                "subtitles",
                if subtitle_visible {
                    "隐藏悬浮字幕"
                } else {
                    "显示悬浮字幕"
                },
                if subtitle_visible {
                    ButtonVariant::Active
                } else {
                    ButtonVariant::Secondary
                },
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
