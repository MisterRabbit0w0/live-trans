//! Page 5 — Records & AI Summary workbench: 2-pane recording browser, transcript search,
//! AI meeting minutes / concise summary generation with Markdown rendering, and export.
use gpui::{div, prelude::*, px, ClipboardItem, Context, FontWeight, Window};

use crate::app_view::ControlCenter;
use crate::components::widgets::{
    button, card, markdown_view, option_chips, page_heading, status_badge, ButtonVariant,
};
use crate::state::format_rel_time;
use crate::theme::Palette;

pub fn render(
    view: &mut ControlCenter,
    palette: Palette,
    window: &mut Window,
    cx: &mut Context<ControlCenter>,
) -> impl IntoElement {
    let record_enabled = view.store.read(cx).state.app.record_enabled;

    let top_bar = div()
        .flex()
        .items_center()
        .justify_between()
        .gap_3()
        .child(page_heading("记录与纪要", None, palette))
        .child(
            div()
                .flex()
                .items_center()
                .gap_2()
                .child(button(
                    "rec-toggle-save",
                    if record_enabled {
                        "保存记录：开"
                    } else {
                        "保存记录：关"
                    },
                    if record_enabled {
                        ButtonVariant::Primary
                    } else {
                        ButtonVariant::Secondary
                    },
                    false,
                    palette,
                    cx.listener(|this, _ev, _w, cx| {
                        this.store.read(cx).call("app.toggleRecord", None);
                    }),
                ))
                .child(button(
                    "rec-open-dir",
                    "打开文件夹",
                    ButtonVariant::Quiet,
                    false,
                    palette,
                    cx.listener(|this, _ev, _w, cx| {
                        this.store.read(cx).call("app.openRecordDirectory", None);
                    }),
                ))
                .child(button(
                    "rec-refresh",
                    if view.records_loading { "刷新中…" } else { "刷新" },
                    ButtonVariant::Secondary,
                    view.records_loading,
                    palette,
                    cx.listener(|this, _ev, _w, cx| {
                        this.refresh_records(cx);
                    }),
                )),
        );

    // Left pane: recording list
    let mut left_list = div()
        .flex()
        .flex_col()
        .gap_1p5()
        .w(px(260.0))
        .flex_none()
        .p_3()
        .rounded(px(12.0))
        .bg(palette.surface)
        .border_1()
        .border_color(palette.border);

    if view.records.is_empty() {
        left_list = left_list.child(
            div()
                .py_6()
                .text_xs()
                .text_color(palette.text_muted)
                .child(if view.records_loading {
                    "正在加载记录…"
                } else {
                    "暂无翻译记录。开启保存记录并开始翻译后将自动归档。"
                }),
        );
    } else {
        for (idx, item) in view.records.iter().enumerate() {
            let selected = view.selected_record.as_deref() == Some(item.name.as_str());
            let name = item.name.clone();
            left_list = left_list.child(
                div()
                    .id(("rec-item", idx))
                    .flex()
                    .flex_col()
                    .gap_1()
                    .p_2p5()
                    .rounded(px(8.0))
                    .border_1()
                    .bg(if selected {
                        palette.accent_soft
                    } else {
                        palette.surface_alt
                    })
                    .border_color(if selected {
                        palette.accent
                    } else {
                        palette.border
                    })
                    .on_click(cx.listener(move |this, _ev, _w, cx| {
                        this.select_record(name.clone(), cx);
                    }))
                    .child(
                        div()
                            .flex()
                            .items_center()
                            .justify_between()
                            .gap_1()
                            .child(
                                div()
                                    .text_xs()
                                    .font_weight(FontWeight::SEMIBOLD)
                                    .text_color(if selected {
                                        palette.accent
                                    } else {
                                        palette.text
                                    })
                                    .child(item.stem.clone()),
                            )
                            .when(item.is_current, |this| {
                                this.child(status_badge("录制中", "success", palette))
                            })
                            .when(!item.is_current && item.has_summary, |this| {
                                this.child(status_badge("已总结", "accent", palette))
                            }),
                    )
                    .child(
                        div()
                            .text_xs()
                            .text_color(palette.text_muted)
                            .child(format!(
                                "{} · {} 句 · {}",
                                item.date_str, item.utterances, item.size_label
                            )),
                    ),
            );
        }
    }

    // Right pane: selected detail + AI summary / transcript tabs + export
    let mut right_pane = card(palette).flex_1().min_w(px(0.0));

    if let Some((msg, is_err)) = &view.record_feedback {
        right_pane = right_pane.child(
            div()
                .text_xs()
                .text_color(if *is_err {
                    palette.danger
                } else {
                    palette.success
                })
                .child(msg.clone()),
        );
    }

    if let Some(detail) = view.selected_detail.clone() {
        let tab_opts = vec![
            ("AI 纪要".to_string(), "summary".to_string()),
            (
                format!("逐句记录（{}）", detail.entries.len()),
                "transcript".to_string(),
            ),
        ];
        let mode_opts = vec![
            ("完整会议纪要".to_string(), "minutes".to_string()),
            ("极简要点".to_string(), "concise".to_string()),
        ];
        let fmt_opts = vec![
            ("MD".to_string(), "md".to_string()),
            ("SRT".to_string(), "srt".to_string()),
            ("VTT".to_string(), "vtt".to_string()),
            ("TXT".to_string(), "txt".to_string()),
        ];
        let track_opts = vec![
            ("双语".to_string(), "bilingual".to_string()),
            ("仅译文".to_string(), "translation".to_string()),
            ("仅原文".to_string(), "original".to_string()),
        ];

        let del_name = detail.name.clone();
        let is_current = view
            .records
            .iter()
            .any(|r| r.name == detail.name && r.is_current);
        let view_tab = cx.entity().clone();

        right_pane = right_pane.child(
            div()
                .flex()
                .items_center()
                .justify_between()
                .gap_2()
                .child(
                    div()
                        .flex()
                        .flex_col()
                        .gap_0p5()
                        .child(
                            div()
                                .text_base()
                                .font_weight(FontWeight::SEMIBOLD)
                                .text_color(palette.text)
                                .child(detail.stem.clone()),
                        )
                        .child(
                            div()
                                .text_xs()
                                .text_color(palette.text_muted)
                                .child(format!(
                                    "{} · {} 句 · {}",
                                    detail.date_str,
                                    detail.entries.len(),
                                    detail.size_label
                                )),
                        ),
                )
                .child(
                    div()
                        .flex()
                        .items_center()
                        .gap_2()
                        .child(option_chips(
                            "rec-tab",
                            &tab_opts,
                            &view.record_tab,
                            palette,
                            move |val, _w, cx| {
                                view_tab.update(cx, |this, cx| {
                                    this.record_tab = val;
                                    cx.notify();
                                });
                            },
                        ))
                        .child(button(
                            "rec-delete",
                            "删除记录",
                            ButtonVariant::Quiet,
                            is_current,
                            palette,
                            cx.listener(move |this, _ev, _w, cx| {
                                this.delete_record(del_name.clone(), cx);
                            }),
                        )),
                ),
        );

        // Export toolbar
        let exp_name = detail.name.clone();
        let view_fmt = cx.entity().clone();
        let view_trk = cx.entity().clone();
        right_pane = right_pane.child(
            div()
                .flex()
                .flex_wrap()
                .items_center()
                .gap_2()
                .p_2()
                .rounded(px(8.0))
                .bg(palette.surface_alt)
                .child(div().text_xs().text_color(palette.text_muted).child("导出："))
                .child(option_chips(
                    "rec-exp-fmt",
                    &fmt_opts,
                    &view.export_format,
                    palette,
                    move |val, _w, cx| {
                        view_fmt.update(cx, |this, cx| {
                            this.export_format = val;
                            cx.notify();
                        });
                    },
                ))
                .child(option_chips(
                    "rec-exp-track",
                    &track_opts,
                    &view.export_track,
                    palette,
                    move |val, _w, cx| {
                        view_trk.update(cx, |this, cx| {
                            this.export_track = val;
                            cx.notify();
                        });
                    },
                ))
                .child(button(
                    "rec-export-copy",
                    "复制到剪贴板",
                    ButtonVariant::Secondary,
                    false,
                    palette,
                    cx.listener(move |this, _ev, _w, cx| {
                        this.export_record_to_clipboard(exp_name.clone(), cx);
                    }),
                )),
        );

        if view.record_tab == "summary" {
            let active_summary = detail
                .summaries
                .get(&view.summary_mode)
                .cloned()
                .or_else(|| {
                    detail
                        .summary
                        .clone()
                        .filter(|s| s.mode == view.summary_mode)
                });
            let sum_name = detail.name.clone();
            let cancel_name = detail.name.clone();
            let copy_content = active_summary.as_ref().map(|s| s.content.clone());

            let view_mode = cx.entity().clone();
            right_pane = right_pane.child(
                div()
                    .flex()
                    .flex_wrap()
                    .items_center()
                    .justify_between()
                    .gap_2()
                    .child(option_chips(
                        "rec-sum-mode",
                        &mode_opts,
                        &view.summary_mode,
                        palette,
                        move |val, _w, cx| {
                            view_mode.update(cx, |this, cx| {
                                this.summary_mode = val;
                                cx.notify();
                            });
                        },
                    ))
                    .child(
                        div()
                            .flex()
                            .gap_2()
                            .when_some(copy_content, |this, txt| {
                                this.child(button(
                                    "rec-sum-copy",
                                    "复制纪要",
                                    ButtonVariant::Secondary,
                                    false,
                                    palette,
                                    move |_ev, _w, cx| {
                                        cx.write_to_clipboard(ClipboardItem::new_string(
                                            txt.clone(),
                                        ));
                                    },
                                ))
                            })
                            .child(if view.summarizing {
                                button(
                                    "rec-sum-cancel",
                                    "取消生成",
                                    ButtonVariant::Secondary,
                                    false,
                                    palette,
                                    cx.listener(move |this, _ev, _w, cx| {
                                        this.cancel_summary(cancel_name.clone(), cx);
                                    }),
                                )
                            } else {
                                button(
                                    "rec-sum-gen",
                                    if active_summary.is_some() {
                                        "重新生成纪要"
                                    } else {
                                        "生成 AI 纪要"
                                    },
                                    ButtonVariant::Primary,
                                    detail.entries.is_empty(),
                                    palette,
                                    cx.listener(move |this, _ev, _w, cx| {
                                        this.summarize_record(sum_name.clone(), cx);
                                    }),
                                )
                            }),
                    ),
            );

            if let Some(sum) = active_summary {
                right_pane = right_pane
                    .child(
                        div()
                            .text_xs()
                            .text_color(palette.text_muted)
                            .child(format!(
                                "模型：{} · 基于 {} 条记录",
                                sum.model, sum.utterance_count
                            )),
                    )
                    .child(
                        div()
                            .p_3()
                            .rounded(px(8.0))
                            .bg(palette.surface_alt)
                            .child(markdown_view(&sum.content, palette)),
                    );
            } else {
                right_pane = right_pane.child(
                    div()
                        .py_6()
                        .text_xs()
                        .text_color(palette.text_muted)
                        .child(if view.summarizing {
                            "正在调用大模型生成结构化纪要…"
                        } else {
                            "点击「生成 AI 纪要」即可自动提炼要点与待办事项。"
                        }),
                );
            }
        } else {
            // Transcript tab with search filter
            let search_el = view
                .record_search_input
                .update(cx, |i, cx| i.render_styled(palette, window, cx).into_any_element());
            let q = view.record_search_input.read(cx).value().trim().to_lowercase();
            let origin = detail
                .entries
                .first()
                .map(|e| e.start)
                .unwrap_or(0.0);

            right_pane = right_pane.child(search_el);
            let mut rows_col = div().flex().flex_col().gap_2();
            let mut shown = 0usize;
            for (idx, entry) in detail.entries.iter().enumerate() {
                if !q.is_empty()
                    && !entry.text.to_lowercase().contains(&q)
                    && !entry.translation.to_lowercase().contains(&q)
                {
                    continue;
                }
                shown += 1;
                if shown > 80 {
                    break;
                }
                let copy_str = if !entry.translation.is_empty() {
                    format!("{}\n{}", entry.text, entry.translation)
                } else {
                    entry.text.clone()
                };
                rows_col = rows_col.child(
                    div()
                        .flex()
                        .items_start()
                        .justify_between()
                        .gap_3()
                        .p_2p5()
                        .rounded(px(8.0))
                        .bg(palette.surface_alt)
                        .child(
                            div()
                                .flex_1()
                                .flex()
                                .flex_col()
                                .gap_0p5()
                                .child(
                                    div()
                                        .text_xs()
                                        .text_color(palette.text_subtle)
                                        .child(format!(
                                            "{}  {}",
                                            format_rel_time(entry.start - origin),
                                            entry.language
                                        )),
                                )
                                .child(
                                    div()
                                        .text_xs()
                                        .text_color(palette.text_muted)
                                        .child(entry.text.clone()),
                                )
                                .when(!entry.translation.is_empty(), |this| {
                                    this.child(
                                        div()
                                            .text_sm()
                                            .text_color(palette.text)
                                            .child(entry.translation.clone()),
                                    )
                                }),
                        )
                        .child(button(
                            ("rec-row-copy", idx),
                            "复制",
                            ButtonVariant::Quiet,
                            false,
                            palette,
                            move |_ev, _w, cx| {
                                cx.write_to_clipboard(ClipboardItem::new_string(copy_str.clone()));
                            },
                        )),
                );
            }
            if shown == 0 {
                rows_col = rows_col.child(
                    div()
                        .py_4()
                        .text_xs()
                        .text_color(palette.text_muted)
                        .child("没有匹配的字幕句子。"),
                );
            }
            right_pane = right_pane.child(rows_col);
        }
    } else {
        right_pane = right_pane.child(
            div()
                .py_8()
                .flex()
                .justify_center()
                .text_xs()
                .text_color(palette.text_muted)
                .child("在左侧选择一条翻译记录以查看逐句原文与 AI 纪要。"),
        );
    }

    div()
        .flex()
        .flex_col()
        .gap_4()
        .child(top_bar)
        .child(div().flex().items_start().gap_3().child(left_list).child(right_pane))
}
