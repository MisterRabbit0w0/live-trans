//! Page 6 — General: startup & recording toggles, theme segmented control, crisp circular
//! accent swatches with checkmark indicator, accessibility options, and About/Logs.
use gpui::{div, prelude::*, px, rgb, Context, FontWeight, Window};
use serde_json::json;

use crate::app_view::ControlCenter;
use crate::components::icons::{brand_mark, icon};
use crate::components::widgets::{
    button_with_icon, hairline, page_header, section_heading, segmented_control, setting_row,
    surface_group, toggle_row, ButtonVariant,
};
use crate::state::{read_bool, read_string};
use crate::theme::{mono_font_family, parse_hex_rgb, Palette, ACCENT_SWATCHES};

pub fn render(
    view: &mut ControlCenter,
    palette: Palette,
    _window: &mut Window,
    cx: &mut Context<ControlCenter>,
) -> impl IntoElement {
    let store = view.store.read(cx);
    let draft = &store.state.settings.draft;

    let silent_start = read_bool(draft, "ui.silent_start", false);
    let auto_translate = read_bool(draft, "ui.auto_translate", false);
    let record_enabled = read_bool(draft, "record.enabled", false);
    let theme = {
        let t = read_string(draft, "ui.theme");
        if t.is_empty() {
            "system".to_string()
        } else {
            t
        }
    };
    let accent = {
        let a = read_string(draft, "ui.accent");
        if a.is_empty() {
            "system".to_string()
        } else {
            a
        }
    };
    let reduce_motion = read_bool(draft, "ui.reduce_motion", false);
    let reduce_transparency = read_bool(draft, "ui.reduce_transparency", false);

    let s1 = view.store.clone();
    let s2 = view.store.clone();
    let s3 = view.store.clone();
    let s4 = view.store.clone();
    let s5 = view.store.clone();
    let s6 = view.store.clone();

    let startup_group = surface_group(palette)
        .child(toggle_row(
            "gen-silent",
            "启动时最小化到系统托盘",
            None,
            silent_start,
            palette,
            move |val, _w, cx| {
                s1.update(cx, |s, cx| s.set_setting("ui.silent_start", json!(val), cx));
            },
        ))
        .child(hairline(palette))
        .child(toggle_row(
            "gen-auto-tr",
            "启动后自动开始翻译",
            None,
            auto_translate,
            palette,
            move |val, _w, cx| {
                s2.update(cx, |s, cx| {
                    s.set_setting("ui.auto_translate", json!(val), cx)
                });
            },
        ))
        .child(hairline(palette))
        .child(toggle_row(
            "gen-record",
            "自动保存逐句翻译记录",
            Some("仅保存在本机，不录制音频"),
            record_enabled,
            palette,
            move |val, _w, cx| {
                s3.update(cx, |s, cx| s.set_setting("record.enabled", json!(val), cx));
            },
        ))
        .child(hairline(palette))
        .child(setting_row(
            "记录文件目录",
            None,
            palette,
            button_with_icon(
                "gen-open-rec",
                "folder",
                "打开目录",
                ButtonVariant::Secondary,
                false,
                palette,
                cx.listener(|this, _ev, _w, cx| {
                    this.store.read(cx).call("app.openRecordDirectory", None);
                }),
            ),
        ));

    // Accent color swatches: crisp circular discs with white check on active swatch
    let mut swatches = div().flex().items_center().gap_2();
    let is_default_accent =
        accent == "system" || accent.eq_ignore_ascii_case(crate::theme::DEFAULT_ACCENT_HEX);
    if !is_default_accent {
        let store_sys = view.store.clone();
        swatches = swatches.child(
            div()
                .id("accent-system")
                .px_2p5()
                .h(px(24.0))
                .rounded(px(12.0))
                .flex()
                .items_center()
                .justify_center()
                .bg(palette.surface_alt)
                .border_1()
                .border_color(palette.border_strong)
                .hover(move |s| s.bg(palette.surface_hover))
                .text_size(px(11.5))
                .text_color(palette.text_muted)
                .on_click(move |_ev, _w, cx| {
                    store_sys.update(cx, |s, cx| s.set_setting("ui.accent", json!("system"), cx));
                })
                .child("重置默认"),
        );
    }

    for (idx, (_label, hex)) in ACCENT_SWATCHES.iter().enumerate() {
        let active = accent.eq_ignore_ascii_case(hex)
            || (accent == "system" && hex.eq_ignore_ascii_case(crate::theme::DEFAULT_ACCENT_HEX));
        let color = rgb(parse_hex_rgb(hex).unwrap_or(0x1767db));
        let hex_val = (*hex).to_string();
        let store_sw = view.store.clone();
        swatches = swatches.child(
            div()
                .id(("accent-swatch", idx))
                .p(px(2.0))
                .rounded(px(14.0))
                .border_1()
                .border_color(if active {
                    color
                } else {
                    gpui::rgba(0x00000000)
                })
                .on_click(move |_ev, _w, cx| {
                    store_sw.update(cx, |s, cx| s.set_setting("ui.accent", json!(hex_val), cx));
                })
                .child(
                    div()
                        .size(px(20.0))
                        .rounded(px(10.0))
                        .flex()
                        .items_center()
                        .justify_center()
                        .bg(color)
                        .when(active, |el| el.child(icon("check", 11.5, rgb(0xffffff)))),
                ),
        );
    }

    let appearance_group = surface_group(palette)
        .child(setting_row(
            "外观主题",
            None,
            palette,
            segmented_control(
                "gen-theme",
                &[("跟随系统", "system"), ("浅色", "light"), ("深色", "dark")],
                &theme,
                palette,
                move |val, _w, cx| {
                    s4.update(cx, |s, cx| s.set_setting("ui.theme", json!(val), cx));
                },
            ),
        ))
        .child(hairline(palette))
        .child(setting_row("强调色", None, palette, swatches))
        .child(hairline(palette))
        .child(toggle_row(
            "gen-reduce-motion",
            "减少动态效果",
            None,
            reduce_motion,
            palette,
            move |val, _w, cx| {
                s5.update(cx, |s, cx| {
                    s.set_setting("ui.reduce_motion", json!(val), cx)
                });
            },
        ))
        .child(hairline(palette))
        .child(toggle_row(
            "gen-reduce-trans",
            "减少透明效果",
            None,
            reduce_transparency,
            palette,
            move |val, _w, cx| {
                s6.update(cx, |s, cx| {
                    s.set_setting("ui.reduce_transparency", json!(val), cx)
                });
            },
        ));

    let about_group = surface_group(palette).child(
        div()
            .flex()
            .items_center()
            .justify_between()
            .gap_3()
            .px_4()
            .py_3p5()
            .child(
                div()
                    .flex()
                    .items_center()
                    .gap_3()
                    .child(brand_mark(30.0, palette))
                    .child(
                        div()
                            .flex()
                            .flex_col()
                            .gap_0p5()
                            .child(
                                div()
                                    .flex()
                                    .items_baseline()
                                    .gap_2()
                                    .child(
                                        div()
                                            .text_size(px(14.0))
                                            .font_weight(FontWeight::SEMIBOLD)
                                            .text_color(palette.text)
                                            .child("LiveTrans"),
                                    )
                                    .child(
                                        div()
                                            .font_family(mono_font_family())
                                            .text_size(px(11.5))
                                            .text_color(palette.text_subtle)
                                            .child(concat!("v", env!("CARGO_PKG_VERSION"))),
                                    ),
                            )
                            .child(
                                div()
                                    .text_size(px(12.0))
                                    .text_color(palette.text_muted)
                                    .child("GPUI 原生桌面端 · 独立 livetrans-stt / livetrans-mt 引擎"),
                            ),
                    ),
            )
            .child(button_with_icon(
                "gen-open-logs",
                "folder",
                "日志目录",
                ButtonVariant::Secondary,
                false,
                palette,
                cx.listener(|this, _ev, _w, cx| {
                    this.store.read(cx).call("app.openLogDirectory", None);
                }),
            )),
    );

    div()
        .flex()
        .flex_col()
        .gap_3()
        .child(page_header("通用", palette))
        .child(section_heading("启动与记录", palette))
        .child(startup_group)
        .child(section_heading("外观与辅助", palette))
        .child(appearance_group)
        .child(section_heading("关于", palette))
        .child(about_group)
}
