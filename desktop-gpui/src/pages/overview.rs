//! Page 0 — Overview: live session transport, audio/VAD meter, quick mode toggles,
//! live bilingual subtitle feed, and quick configuration summary.
use gpui::{div, prelude::*, px, ClipboardItem, Context, FontWeight, Window};

use crate::app_view::ControlCenter;
use crate::components::widgets::{
    button, card, page_heading, section_title, status_badge, subtitle_entry, vad_meter,
    ButtonVariant,
};
use crate::state::read_bool;
use crate::theme::Palette;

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
        format!("暂停{action_stem}")
    } else if is_paused {
        format!("继续{action_stem}")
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
        "尚未开始".to_string()
    } else {
        app.status_title.clone()
    };
    let status_detail = app.status_detail.clone();
    let busy = app.busy;
    let subtitle_visible = app.subtitle_visible;
    let source_label = app.source_label.clone();
    let model_label = app.model_label.clone();
    let source_lang_label = app.source_language_label.clone();
    let trans_model_label = app.translation_model_label.clone();
    let target_lang_label = app.target_language_label.clone();

    let mut hero = card(palette)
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
                                .text_lg()
                                .font_weight(FontWeight::SEMIBOLD)
                                .text_color(palette.text)
                                .child(status_title),
                        )
                        .child(status_badge(state_text, status_tone, palette)),
                )
                .when(is_running, |this| {
                    this.child(vad_meter(
                        audio_level.rms_db,
                        audio_level.in_speech,
                        palette,
                    ))
                }),
        )
        .when(!status_detail.is_empty(), |this| {
            this.child(
                div()
                    .text_xs()
                    .text_color(palette.text_muted)
                    .child(status_detail),
            )
        });

    let mut actions = div()
        .flex()
        .flex_wrap()
        .items_center()
        .gap_2()
        .pt_1()
        .child(button(
            "ov-primary",
            primary_label,
            ButtonVariant::Primary,
            busy,
            palette,
            cx.listener(|this, _ev, _w, cx| {
                this.store.read(cx).call("app.togglePause", None);
            }),
        ));

    if can_stop {
        actions = actions.child(button(
            "ov-stop",
            "停止",
            ButtonVariant::Secondary,
            busy,
            palette,
            cx.listener(|this, _ev, _w, cx| {
                this.store.read(cx).call("app.stop", None);
            }),
        ));
    }

    actions = actions
        .child(button(
            "ov-toggle-sub",
            if subtitle_visible {
                "隐藏悬浮字幕"
            } else {
                "显示悬浮字幕"
            },
            ButtonVariant::Secondary,
            false,
            palette,
            cx.listener(|this, _ev, _w, cx| {
                this.store.read(cx).call("app.toggleSubtitles", None);
            }),
        ))
        .child(button(
            "ov-toggle-trans",
            if translate_on {
                "翻译：开"
            } else {
                "翻译：关"
            },
            ButtonVariant::Quiet,
            busy,
            palette,
            cx.listener(|this, _ev, _w, cx| {
                this.store.read(cx).call("app.toggleTranslation", None);
            }),
        ))
        .child(button(
            "ov-toggle-rec",
            if record_on {
                "记录：开"
            } else {
                "记录：关"
            },
            ButtonVariant::Quiet,
            busy,
            palette,
            cx.listener(|this, _ev, _w, cx| {
                this.store.read(cx).call("app.toggleRecord", None);
            }),
        ));

    hero = hero.child(actions);

    // Quick summary cards linking to Audio / ASR / Translation pages.
    let summary_row = div()
        .flex()
        .gap_3()
        .child(
            div()
                .id("ov-card-audio")
                .flex_1()
                .p_3()
                .rounded(px(10.0))
                .bg(palette.surface)
                .border_1()
                .border_color(palette.border)
                .hover(move |s| s.border_color(palette.border_strong))
                .on_click(cx.listener(|this, _ev, _w, cx| {
                    this.navigate(1, cx);
                }))
                .child(
                    div()
                        .text_xs()
                        .text_color(palette.text_muted)
                        .child("声音来源"),
                )
                .child(
                    div()
                        .pt_1()
                        .text_sm()
                        .font_weight(FontWeight::MEDIUM)
                        .text_color(palette.text)
                        .child(if source_label.is_empty() {
                            "系统声音".to_string()
                        } else {
                            source_label
                        }),
                ),
        )
        .child(
            div()
                .id("ov-card-asr")
                .flex_1()
                .p_3()
                .rounded(px(10.0))
                .bg(palette.surface)
                .border_1()
                .border_color(palette.border)
                .hover(move |s| s.border_color(palette.border_strong))
                .on_click(cx.listener(|this, _ev, _w, cx| {
                    this.navigate(2, cx);
                }))
                .child(
                    div()
                        .text_xs()
                        .text_color(palette.text_muted)
                        .child(format!("语音识别 · {source_lang_label}")),
                )
                .child(
                    div()
                        .pt_1()
                        .text_sm()
                        .font_weight(FontWeight::MEDIUM)
                        .text_color(palette.text)
                        .child(if model_label.is_empty() {
                            "自动选择".to_string()
                        } else {
                            model_label
                        }),
                ),
        )
        .child(
            div()
                .id("ov-card-mt")
                .flex_1()
                .p_3()
                .rounded(px(10.0))
                .bg(palette.surface)
                .border_1()
                .border_color(palette.border)
                .hover(move |s| s.border_color(palette.border_strong))
                .on_click(cx.listener(|this, _ev, _w, cx| {
                    this.navigate(3, cx);
                }))
                .child(
                    div()
                        .text_xs()
                        .text_color(palette.text_muted)
                        .child(format!("翻译 → {target_lang_label}")),
                )
                .child(
                    div()
                        .pt_1()
                        .text_sm()
                        .font_weight(FontWeight::MEDIUM)
                        .text_color(palette.text)
                        .child(if !translate_on {
                            "已关闭".to_string()
                        } else if trans_model_label.is_empty() {
                            "自动选择".to_string()
                        } else {
                            trans_model_label
                        }),
                ),
        );

    // Live bilingual feed card.
    let copy_rows = recent_rows.clone();
    let mut feed_card = card(palette).child(
        div()
            .flex()
            .items_center()
            .justify_between()
            .child(section_title(
                format!("实时字幕记录（{finalized_count} 条）"),
                palette,
            ))
            .child(
                div()
                    .flex()
                    .gap_2()
                    .child(button(
                        "ov-copy-all",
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
                    .child(button(
                        "ov-clear-subs",
                        "清空",
                        ButtonVariant::Quiet,
                        recent_rows.is_empty(),
                        palette,
                        cx.listener(|this, _ev, _w, cx| {
                            this.store.read(cx).call("app.clearSubtitles", None);
                        }),
                    )),
            ),
    );

    if recent_rows.is_empty() {
        feed_card = feed_card.child(
            div()
                .py_6()
                .flex()
                .justify_center()
                .text_xs()
                .text_color(palette.text_subtle)
                .child(if is_running {
                    "正在监听音频，等待语音输入…"
                } else {
                    "点击「开始」后，识别原文与译文会实时显示在这里。"
                }),
        );
    } else {
        let mut list = div().flex().flex_col().gap_2p5().max_h(px(340.0)).overflow_hidden();
        let start = recent_rows.len().saturating_sub(20);
        for row in &recent_rows[start..] {
            list = list.child(
                div()
                    .p_2p5()
                    .rounded(px(8.0))
                    .bg(palette.surface_alt)
                    .child(subtitle_entry(
                        &row.original,
                        &row.translation,
                        &row.unstable,
                        show_original,
                        14.0,
                        row.draft,
                        row.streaming,
                        palette.dark,
                        false,
                        palette,
                    )),
            );
        }
        feed_card = feed_card.child(list);
    }

    div()
        .flex()
        .flex_col()
        .gap_4()
        .child(page_heading("概览", None, palette))
        .child(hero)
        .child(summary_row)
        .child(feed_card)
}
