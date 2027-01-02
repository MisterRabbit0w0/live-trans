//! Page 0 — Overview: full-height broadcast studio console with 18-segment acoustic/VAD meter,
//! inline clickable 3-stage pipeline routing strip, and scrollable hairline bilingual feed.
use gpui::{div, prelude::*, px, rgba, ClipboardItem, Context, FontWeight, Window};

use crate::app_view::ControlCenter;
use crate::components::icons::{brand_mark, icon};
use crate::components::widgets::{
    acoustic_meter, button_with_icon, hairline, icon_button, status_dot, subtitle_entry,
    ButtonVariant,
};
use crate::state::read_bool;
use crate::theme::{mono_font_family, Palette};

pub fn render(
    view: &mut ControlCenter,
    palette: Palette,
    _window: &mut Window,
    cx: &mut Context<ControlCenter>,
) -> impl IntoElement {
    let store = view.store.read(cx);
    let app = &store.state.app;
    let is_running = app.state == "running";
    let is_paused = app.state == "paused";
    let is_error = app.state == "error";
    let can_stop = matches!(
        app.state.as_str(),
        "starting" | "running" | "paused" | "stopping"
    );
    let translate_on = app.translate_enabled;
    let record_on = app.record_enabled;

    let action_stem = match (translate_on, record_on) {
        (true, true) => "翻译与记录",
        (true, false) => "实时翻译",
        (false, true) => "识别与记录",
        (false, false) => "语音识别",
    };
    let primary_label = if is_running {
        "暂停".to_string()
    } else if is_paused {
        "继续".to_string()
    } else if is_error {
        "重试".to_string()
    } else {
        format!("开始{action_stem}")
    };

    let status_tone = match app.state.as_str() {
        "running" => "success",
        "paused" | "starting" | "stopping" => "warning",
        "error" => "danger",
        _ => "neutral",
    };
    let state_text = match app.state.as_str() {
        "running" => "运行中",
        "paused" => "已暂停",
        "starting" => "准备中",
        "stopping" => "停止中",
        "error" => "异常",
        _ => "待机",
    };

    let show_original = read_bool(&app.committed, "subtitle.show_original", true);
    let audio_level = store.audio_level;
    let recent_rows = store.subtitles.clone();
    let finalized_count = recent_rows.iter().filter(|r| !r.draft).count();
    let status_title = if app.status_title.is_empty() {
        "待机就绪".to_string()
    } else {
        app.status_title.clone()
    };
    let status_detail = app.status_detail.clone();
    let busy = app.busy;
    let subtitle_visible = app.subtitle_visible;
    let source_label = if app.source_label.is_empty() {
        "系统声音".to_string()
    } else {
        app.source_label.clone()
    };
    let model_label = if app.model_label.is_empty() {
        "自动选择".to_string()
    } else {
        app.model_label.clone()
    };
    let source_lang_label = app.source_language_label.clone();
    let trans_model_label = if !translate_on {
        "已关闭".to_string()
    } else if app.translation_model_label.is_empty() {
        "自动选择".to_string()
    } else {
        app.translation_model_label.clone()
    };
    let target_lang_label = app.target_language_label.clone();

    // 1. Compact Broadcast Transport Header
    let mut transport_right = div()
        .flex()
        .items_center()
        .gap_2()
        .child(acoustic_meter(
            audio_level.rms_db,
            audio_level.in_speech,
            is_running,
            palette,
        ))
        .child(button_with_icon(
            "ov-primary",
            if is_running { "pause" } else { "play" },
            primary_label.clone(),
            if is_running {
                ButtonVariant::Secondary
            } else {
                ButtonVariant::Primary
            },
            busy,
            palette,
            cx.listener(|this, _ev, _w, cx| {
                this.store.read(cx).call("app.togglePause", None);
            }),
        ));

    if can_stop {
        transport_right = transport_right.child(icon_button(
            "ov-stop",
            "stop",
            ButtonVariant::Secondary,
            busy,
            palette,
            cx.listener(|this, _ev, _w, cx| {
                this.store.read(cx).call("app.stop", None);
            }),
        ));
    }

    transport_right = transport_right.child(button_with_icon(
        "ov-toggle-sub",
        if subtitle_visible { "eye" } else { "eye_off" },
        if subtitle_visible { "悬浮字幕" } else { "显示字幕" },
        if subtitle_visible {
            ButtonVariant::Primary
        } else {
            ButtonVariant::Secondary
        },
        false,
        palette,
        cx.listener(|this, _ev, _w, cx| {
            this.store.read(cx).call("app.toggleSubtitles", None);
        }),
    ));

    let header_band = div()
        .flex_none()
        .flex()
        .flex_wrap()
        .items_center()
        .justify_between()
        .gap_3()
        .px_6()
        .py_3p5()
        .bg(palette.canvas)
        .border_b_1()
        .border_color(palette.border)
        .child(
            div()
                .flex()
                .flex_col()
                .gap_0p5()
                .min_w(px(0.0))
                .child(
                    div()
                        .flex()
                        .items_center()
                        .gap_2p5()
                        .child(
                            div()
                                .text_size(px(17.0))
                                .font_weight(FontWeight::SEMIBOLD)
                                .text_color(palette.text)
                                .child(status_title),
                        )
                        .child(status_dot(state_text, status_tone, palette)),
                )
                .when(is_error && !status_detail.is_empty(), |el| {
                    el.child(
                        div()
                            .text_size(px(12.0))
                            .text_color(palette.danger)
                            .child(status_detail),
                    )
                }),
        )
        .child(transport_right);

    // 2. Single Horizontal 3-Stage Clickable Pipeline Strip (zero 3-card noise)
    let stage_node = |id: &'static str,
                      ic: &'static str,
                      kicker: String,
                      value: String,
                      active: bool,
                      target_page: usize| {
        div()
            .id(id)
            .flex()
            .items_center()
            .gap_2()
            .px_2p5()
            .py_1p5()
            .rounded(px(7.0))
            .hover(move |s| s.bg(palette.surface_hover))
            .on_click(cx.listener(move |this, _ev, _w, cx| {
                this.navigate(target_page, cx);
            }))
            .child(icon(
                ic,
                14.0,
                if active {
                    palette.accent
                } else {
                    palette.text_subtle
                },
            ))
            .child(
                div()
                    .flex()
                    .flex_col()
                    .child(
                        div()
                            .text_size(px(11.0))
                            .text_color(palette.text_subtle)
                            .child(kicker),
                    )
                    .child(
                        div()
                            .max_w(px(150.0))
                            .overflow_hidden()
                            .whitespace_nowrap()
                            .text_size(px(12.5))
                            .font_weight(FontWeight::MEDIUM)
                            .text_color(if active {
                                palette.text
                            } else {
                                palette.text_muted
                            })
                            .child(value),
                    ),
            )
    };

    let mode_chip = |id: &'static str,
                     label: &'static str,
                     on: bool,
                     method: &'static str| {
        div()
            .id(id)
            .flex()
            .items_center()
            .gap_1p5()
            .px_2p5()
            .h(px(26.0))
            .rounded(px(6.0))
            .border_1()
            .bg(if on {
                palette.accent_soft
            } else {
                rgba(0x00000000)
            })
            .border_color(if on {
                palette.accent_border
            } else {
                palette.border
            })
            .text_size(px(12.0))
            .font_weight(if on {
                FontWeight::MEDIUM
            } else {
                FontWeight::NORMAL
            })
            .text_color(if on {
                palette.accent
            } else {
                palette.text_muted
            })
            .hover(move |s| {
                if busy {
                    s
                } else {
                    s.bg(palette.surface_hover)
                }
            })
            .when(!busy, |el| {
                el.on_click(cx.listener(move |this, _ev, _w, cx| {
                    this.store.read(cx).call(method, None);
                }))
            })
            .child(
                div()
                    .size(px(6.0))
                    .rounded(px(3.0))
                    .bg(if on {
                        palette.accent
                    } else {
                        palette.text_subtle
                    }),
            )
            .child(label)
    };

    let pipeline_strip = div()
        .flex_none()
        .flex()
        .flex_wrap()
        .items_center()
        .justify_between()
        .gap_2()
        .px_6()
        .py_2()
        .bg(palette.surface)
        .border_b_1()
        .border_color(palette.border)
        .child(
            div()
                .flex()
                .items_center()
                .gap_1p5()
                .child(stage_node("ov-stage-audio", "audio", "声源".into(), source_label, true, 1))
                .child(icon("chevron_right", 13.0, palette.text_subtle))
                .child(stage_node(
                    "ov-stage-asr",
                    "mic",
                    format!("识别 · {source_lang_label}"),
                    model_label,
                    true,
                    2,
                ))
                .child(icon("chevron_right", 13.0, palette.text_subtle))
                .child(stage_node(
                    "ov-stage-mt",
                    "translate",
                    format!("翻译 → {target_lang_label}"),
                    trans_model_label,
                    translate_on,
                    3,
                )),
        )
        .child(
            div()
                .flex()
                .items_center()
                .gap_1p5()
                .child(mode_chip("ov-toggle-trans", "翻译", translate_on, "app.toggleTranslation"))
                .child(mode_chip("ov-toggle-rec", "记录", record_on, "app.toggleRecord")),
        );

    // 3. Full-Height Scrollable Live Bilingual Feed (zero clipping, zero nested boxes)
    let copy_rows = recent_rows.clone();
    let feed_toolbar = div()
        .flex_none()
        .flex()
        .items_center()
        .justify_between()
        .px_6()
        .py_2()
        .border_b_1()
        .border_color(palette.hairline)
        .child(
            div()
                .flex()
                .items_center()
                .gap_2()
                .child(
                    div()
                        .text_size(px(12.5))
                        .font_weight(FontWeight::SEMIBOLD)
                        .text_color(palette.text_muted)
                        .child("实时字幕流"),
                )
                .child(
                    div()
                        .font_family(mono_font_family())
                        .text_size(px(11.5))
                        .text_color(palette.text_subtle)
                        .child(format!("{finalized_count}")),
                ),
        )
        .child(
            div()
                .flex()
                .items_center()
                .gap_1()
                .child(button_with_icon(
                    "ov-copy-all",
                    "copy",
                    "复制全部",
                    ButtonVariant::Quiet,
                    finalized_count == 0,
                    palette,
                    move |_ev, _w, cx| {
                        let text = copy_rows
                            .iter()
                            .filter(|r| !r.draft)
                            .map(|r| {
                                if show_original
                                    && !r.translation.is_empty()
                                    && r.translation != r.original
                                {
                                    format!("{}\n{}", r.original, r.translation)
                                } else if !r.translation.is_empty() {
                                    r.translation.clone()
                                } else {
                                    r.original.clone()
                                }
                            })
                            .collect::<Vec<_>>()
                            .join("\n\n");
                        if !text.is_empty() {
                            cx.write_to_clipboard(ClipboardItem::new_string(text));
                        }
                    },
                ))
                .child(button_with_icon(
                    "ov-clear-subs",
                    "trash",
                    "清空",
                    ButtonVariant::Quiet,
                    recent_rows.is_empty(),
                    palette,
                    cx.listener(|this, _ev, _w, cx| {
                        this.store.read(cx).call("app.clearSubtitles", None);
                    }),
                )),
        );

    let feed_body = if recent_rows.is_empty() {
        div()
            .flex_1()
            .flex()
            .flex_col()
            .items_center()
            .justify_center()
            .gap_3()
            .px_6()
            .child(brand_mark(36.0, palette))
            .child(
                div()
                    .text_size(px(14.0))
                    .font_weight(FontWeight::MEDIUM)
                    .text_color(palette.text)
                    .child(if is_running {
                        "正在监听声音输入"
                    } else {
                        "就绪，等待开始实时字幕"
                    }),
            )
            .child(
                div()
                    .text_size(px(12.5))
                    .text_color(palette.text_subtle)
                    .child(if is_running {
                        "识别原文与译文将逐句流入此处"
                    } else {
                        "点击上方「开始」捕获音频并实时翻译"
                    }),
            )
            .when(!is_running && !busy, |el| {
                el.child(div().pt_1().child(button_with_icon(
                    "ov-empty-start",
                    "play",
                    primary_label,
                    ButtonVariant::Primary,
                    busy,
                    palette,
                    cx.listener(|this, _ev, _w, cx| {
                        this.store.read(cx).call("app.togglePause", None);
                    }),
                )))
            })
            .into_any_element()
    } else {
        let mut rows_col = div()
            .id("ov-feed-scroll")
            .flex_1()
            .min_h(px(0.0))
            .overflow_y_scroll()
            .flex()
            .flex_col()
            .pb_6();

        for (idx, row) in recent_rows.iter().enumerate() {
            let is_draft = row.draft;
            let row_copy = if !row.translation.is_empty() {
                format!("{}\n{}", row.original, row.translation)
            } else {
                row.original.clone()
            };
            rows_col = rows_col.child(
                div()
                    .id(("ov-row", idx))
                    .flex()
                    .items_start()
                    .justify_between()
                    .gap_4()
                    .px_6()
                    .py_3()
                    .bg(if is_draft {
                        palette.surface
                    } else {
                        rgba(0x00000000)
                    })
                    .hover(move |s| s.bg(palette.surface_alt))
                    .child(
                        div()
                            .flex()
                            .items_start()
                            .gap_3()
                            .flex_1()
                            .min_w(px(0.0))
                            .child(
                                div()
                                    .w(px(32.0))
                                    .pt(px(2.0))
                                    .flex_none()
                                    .font_family(mono_font_family())
                                    .text_size(px(11.0))
                                    .text_color(if is_draft {
                                        palette.accent
                                    } else {
                                        palette.text_subtle
                                    })
                                    .child(if is_draft {
                                        "LIVE".to_string()
                                    } else {
                                        format!("{:02}", idx + 1)
                                    }),
                            )
                            .child(div().flex_1().min_w(px(0.0)).child(subtitle_entry(
                                &row.original,
                                &row.translation,
                                &row.unstable,
                                show_original,
                                14.5,
                                row.draft,
                                row.streaming,
                                palette.dark,
                                false,
                                palette,
                            ))),
                    )
                    .when(!is_draft, |el| {
                        el.child(icon_button(
                            ("ov-row-copy", idx),
                            "copy",
                            ButtonVariant::Quiet,
                            false,
                            palette,
                            move |_ev, _w, cx| {
                                cx.write_to_clipboard(ClipboardItem::new_string(row_copy.clone()));
                            },
                        ))
                    }),
            );
            rows_col = rows_col.child(hairline(palette));
        }
        rows_col.into_any_element()
    };

    div()
        .size_full()
        .flex()
        .flex_col()
        .child(header_band)
        .child(pipeline_strip)
        .child(feed_toolbar)
        .child(feed_body)
}
