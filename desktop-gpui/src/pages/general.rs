//! Page 6 — General: startup/tray behavior, recording toggle, theme/accent swatches, and logs.
use gpui::{div, prelude::*, px, rgb, Context, FontWeight, Window};
use serde_json::json;

use crate::app_view::ControlCenter;
use crate::components::widgets::{
    button, card, field_block, option_chips, page_heading, section_title, toggle_row,
    ButtonVariant,
};
use crate::state::{read_bool, read_string};
use crate::theme::{parse_hex_rgb, Palette, ACCENT_SWATCHES};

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

    let startup_card = card(palette)
        .child(section_title("启动与后台", palette))
        .child(toggle_row(
            "gen-silent",
            "静默启动",
            Some("启动时隐藏控制中心，保留系统托盘。翻译时仍显示字幕。"),
            silent_start,
            palette,
            move |val, _w, cx| {
                s1.update(cx, |s, cx| s.set_setting("ui.silent_start", json!(val), cx));
            },
        ))
        .child(toggle_row(
            "gen-auto-tr",
            "启动后自动开始翻译",
            Some("使用已保存的声音来源和模型配置。"),
            auto_translate,
            palette,
            move |val, _w, cx| {
                s2.update(cx, |s, cx| {
                    s.set_setting("ui.auto_translate", json!(val), cx)
                });
            },
        ));

    let record_card = card(palette)
        .child(section_title("翻译记录", palette))
        .child(toggle_row(
            "gen-record",
            "保存翻译记录",
            Some("逐句保存原文、译文和时间，便于回看和整理纪要。只保存在本机，不保存音频。"),
            record_enabled,
            palette,
            move |val, _w, cx| {
                s3.update(cx, |s, cx| s.set_setting("record.enabled", json!(val), cx));
            },
        ))
        .child(
            div()
                .flex()
                .items_center()
                .justify_between()
                .gap_3()
                .child(
                    div()
                        .flex_1()
                        .text_xs()
                        .text_color(palette.text_muted)
                        .child("每次开始翻译生成一个记录文件，修改识别设置后继续写入同一文件。"),
                )
                .child(button(
                    "gen-open-rec",
                    "打开记录文件夹",
                    ButtonVariant::Quiet,
                    false,
                    palette,
                    cx.listener(|this, _ev, _w, cx| {
                        this.store.read(cx).call("app.openRecordDirectory", None);
                    }),
                )),
        );

    let theme_options = vec![
        ("跟随系统".to_string(), "system".to_string()),
        ("浅色".to_string(), "light".to_string()),
        ("深色".to_string(), "dark".to_string()),
    ];

    let mut swatches = div().flex().flex_wrap().gap_2();
    let sys_active = accent == "system";
    let store_sys = view.store.clone();
    swatches = swatches.child(
        div()
            .id("accent-system")
            .px_2p5()
            .h(px(28.0))
            .rounded(px(14.0))
            .flex()
            .items_center()
            .justify_center()
            .bg(if sys_active {
                palette.accent
            } else {
                palette.surface_alt
            })
            .border_1()
            .border_color(if sys_active {
                palette.accent
            } else {
                palette.border_strong
            })
            .text_xs()
            .text_color(if sys_active {
                palette.on_accent
            } else {
                palette.text
            })
            .on_click(move |_ev, _w, cx| {
                store_sys.update(cx, |s, cx| s.set_setting("ui.accent", json!("system"), cx));
            })
            .child("自动"),
    );

    for (idx, (label, hex)) in ACCENT_SWATCHES.iter().enumerate() {
        let active = accent.eq_ignore_ascii_case(hex);
        let color = rgb(parse_hex_rgb(hex).unwrap_or(0x1767db));
        let hex_val = (*hex).to_string();
        let store_sw = view.store.clone();
        swatches = swatches.child(
            div()
                .id(("accent-swatch", idx))
                .px_2p5()
                .h(px(28.0))
                .rounded(px(14.0))
                .flex()
                .items_center()
                .gap_1p5()
                .bg(if active {
                    palette.accent_soft
                } else {
                    palette.surface_alt
                })
                .border_1()
                .border_color(if active {
                    palette.accent
                } else {
                    palette.border
                })
                .on_click(move |_ev, _w, cx| {
                    store_sw.update(cx, |s, cx| s.set_setting("ui.accent", json!(hex_val), cx));
                })
                .child(div().w(px(12.0)).h(px(12.0)).rounded(px(6.0)).bg(color))
                .child(div().text_xs().text_color(palette.text).child(*label)),
        );
    }

    let appearance_card = card(palette)
        .child(section_title("外观与辅助显示", palette))
        .child(field_block(
            "主题",
            None,
            None,
            palette,
            option_chips("gen-theme", &theme_options, &theme, palette, move |val, _w, cx| {
                s4.update(cx, |s, cx| s.set_setting("ui.theme", json!(val), cx));
            }),
        ))
        .child(field_block("强调色", None, None, palette, swatches))
        .child(toggle_row(
            "gen-reduce-motion",
            "减少动态效果",
            Some("关闭页面切换和控件过渡动画。"),
            reduce_motion,
            palette,
            move |val, _w, cx| {
                s5.update(cx, |s, cx| {
                    s.set_setting("ui.reduce_motion", json!(val), cx)
                });
            },
        ))
        .child(toggle_row(
            "gen-reduce-trans",
            "减少透明效果",
            Some("使用实色面板，提高内容对比度。"),
            reduce_transparency,
            palette,
            move |val, _w, cx| {
                s6.update(cx, |s, cx| {
                    s.set_setting("ui.reduce_transparency", json!(val), cx)
                });
            },
        ));

    let about_card = card(palette).child(
        div()
            .flex()
            .items_center()
            .justify_between()
            .gap_3()
            .child(
                div()
                    .flex()
                    .flex_col()
                    .gap_0p5()
                    .child(
                        div()
                            .text_sm()
                            .font_weight(FontWeight::SEMIBOLD)
                            .text_color(palette.text)
                            .child(concat!(
                                "LiveTrans · GPUI 原生桌面端 v",
                                env!("CARGO_PKG_VERSION")
                            )),
                    )
                    .child(
                        div()
                            .text_xs()
                            .text_color(palette.text_muted)
                            .child("实时语音识别与翻译 · 独立 livetrans-stt / livetrans-mt 引擎"),
                    ),
            )
            .child(button(
                "gen-open-logs",
                "打开日志目录",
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
        .gap_4()
        .child(page_heading(
            "通用",
            Some("设置启动方式、主题和辅助显示选项。"),
            palette,
        ))
        .child(startup_card)
        .child(record_card)
        .child(appearance_card)
        .child(about_card)
}
