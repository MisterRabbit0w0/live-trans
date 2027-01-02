//! Page 5 — Records & AI Summary workbench: true full-height 2-pane desktop master-detail
//! split view with independently scrollable recording rail, rich Markdown summary, and
//! searchable aligned bilingual transcript table.
use gpui::{div, prelude::*, px, rgba, ClipboardItem, Context, FontWeight, Window};

use crate::app_view::ControlCenter;
use crate::components::icons::icon;
use crate::components::widgets::{
    button, button_with_icon, hairline, icon_button, markdown_view, segmented_control, status_dot,
    toggle_switch, ButtonVariant,
};
use crate::state::format_rel_time;
use crate::theme::{mono_font_family, Palette};

/// Format auto-generated timestamp filenames (`2027-01-02_14-30-00`) using the authoritative
/// local timestamp (`date_str`) so title and metadata always share one clock without underscores.
fn display_record_title(stem: &str, date_str: &str) -> String {
    let bytes = stem.as_bytes();
    let looks_like_timestamp = bytes.len() >= 16
        && bytes[0..4].iter().all(u8::is_ascii_digit)
        && bytes[4] == b'-'
        && bytes[7] == b'-'
        && (bytes[10] == b'_' || bytes[10] == b' ');
    if looks_like_timestamp && date_str.len() >= 16 {
        return date_str[..16].to_string();
    }
    stem.to_string()
}

pub fn render(
    view: &mut ControlCenter,
    palette: Palette,
    window: &mut Window,
    cx: &mut Context<ControlCenter>,
) -> impl IntoElement {
    let narrow = window.viewport_size().width < px(920.0);
    let (record_enabled, is_running) = {
        let app = &view.store.read(cx).state.app;
        (app.record_enabled, app.state == "running")
    };
    let s_rec = view.store.clone();

    // 1. Compact workbench header bar
    let top_bar = div()
        .flex_none()
        .flex()
        .items_center()
        .justify_between()
        .gap_3()
        .px_6()
        .py_3()
        .bg(palette.canvas)
        .border_b_1()
        .border_color(palette.border)
        .child(
            div()
                .flex()
                .items_center()
                .gap_3()
                .child(
                    div()
                        .text_size(px(17.0))
                        .font_weight(FontWeight::SEMIBOLD)
                        .text_color(palette.text)
                        .child("记录与纪要"),
                )
                .child(
                    div()
                        .text_size(px(12.0))
                        .text_color(palette.text_subtle)
                        .child(format!("{} 份", view.records.len())),
                ),
        )
        .child(
            div()
                .flex()
                .items_center()
                .gap_3()
                .child(
                    div()
                        .flex()
                        .items_center()
                        .gap_2()
                        .child(
                            div()
                                .text_size(px(12.5))
                                .text_color(palette.text_muted)
                                .child("自动记录"),
                        )
                        .child(toggle_switch(
                            "rec-toggle-save",
                            record_enabled,
                            palette,
                            move |_val, _w, cx| {
                                s_rec.read(cx).call("app.toggleRecord", None);
                            },
                        )),
                )
                .child(div().w(px(1.0)).h(px(16.0)).bg(palette.border))
                .child(icon_button(
                    "rec-open-dir",
                    "folder",
                    ButtonVariant::Quiet,
                    false,
                    palette,
                    cx.listener(|this, _ev, _w, cx| {
                        this.store.read(cx).call("app.openRecordDirectory", None);
                    }),
                ))
                .child(icon_button(
                    "rec-refresh",
                    "refresh",
                    ButtonVariant::Quiet,
                    view.records_loading,
                    palette,
                    cx.listener(|this, _ev, _w, cx| {
                        this.refresh_records(cx);
                    }),
                )),
        );

    // When no records exist, show ONE unified state-accurate empty workspace (no contradictory 2-pane empty states).
    if view.records.is_empty() {
        let (empty_title, empty_detail) = if view.records_loading {
            ("正在读取翻译记录…", "请稍候")
        } else if record_enabled && is_running {
            (
                "正在记录当前会话",
                "首条字幕定稿后将自动归档到这里。",
            )
        } else if record_enabled {
            (
                "暂无历史记录",
                "已开启自动记录，开始翻译后将逐句归档到这里。",
            )
        } else {
            (
                "尚未开启自动记录",
                "开启自动记录后，每次翻译会按会话保存原文与译文，便于生成 AI 纪要。",
            )
        };
        let s_enable = view.store.clone();
        return div()
            .size_full()
            .flex()
            .flex_col()
            .child(top_bar)
            .child(
                div()
                    .flex_1()
                    .flex()
                    .flex_col()
                    .items_center()
                    .justify_center()
                    .gap_2p5()
                    .px_6()
                    .child(icon("history", 28.0, palette.text_subtle))
                    .child(
                        div()
                            .text_size(px(14.0))
                            .font_weight(FontWeight::MEDIUM)
                            .text_color(palette.text)
                            .child(empty_title),
                    )
                    .child(
                        div()
                            .text_size(px(12.5))
                            .text_color(palette.text_muted)
                            .child(empty_detail),
                    )
                    .when(!record_enabled && !view.records_loading, |el| {
                        el.child(div().pt_1p5().child(button(
                            "rec-empty-enable",
                            "开启自动记录",
                            ButtonVariant::Primary,
                            false,
                            palette,
                            move |_ev, _w, cx| {
                                s_enable.read(cx).call("app.toggleRecord", None);
                            },
                        )))
                    })
                    .when(record_enabled && is_running && !view.records_loading, |el| {
                        el.child(div().pt_1p5().child(button_with_icon(
                            "rec-empty-refresh",
                            "refresh",
                            "刷新列表",
                            ButtonVariant::Secondary,
                            view.records_loading,
                            palette,
                            cx.listener(|this, _ev, _w, cx| {
                                this.refresh_records(cx);
                            }),
                        )))
                    }),
            );
    }

    // 2. Left Master Rail (responsive width, independently scrollable, flat hairline rows)
    let rail_width = if narrow { 176.0 } else { 228.0 };
    let mut left_rail = div()
        .id("rec-master-scroll")
        .w(px(rail_width))
        .flex_none()
        .h_full()
        .overflow_y_scroll()
        .flex()
        .flex_col()
        .bg(palette.surface)
        .border_r_1()
        .border_color(palette.border);

    {
        for (idx, item) in view.records.iter().enumerate() {
            let selected = view.selected_record.as_deref() == Some(item.name.as_str());
            let name = item.name.clone();
            left_rail = left_rail
                .child(
                    div()
                        .id(("rec-item", idx))
                        .relative()
                        .min_h(px(62.0))
                        .flex()
                        .flex_col()
                        .justify_center()
                        .gap_1()
                        .px_4()
                        .py_2p5()
                        .bg(if selected {
                            palette.accent_soft
                        } else {
                            rgba(0x00000000)
                        })
                        .hover(move |s| {
                            if selected {
                                s
                            } else {
                                s.bg(palette.surface_alt)
                            }
                        })
                        .on_click(cx.listener(move |this, _ev, _w, cx| {
                            this.select_record(name.clone(), cx);
                        }))
                        .when(selected, |el| {
                            el.child(
                                div()
                                    .absolute()
                                    .left_0()
                                    .top(px(8.0))
                                    .bottom(px(8.0))
                                    .w(px(3.0))
                                    .rounded_r(px(2.0))
                                    .bg(palette.accent),
                            )
                        })
                        .child(
                            div()
                                .flex()
                                .items_center()
                                .justify_between()
                                .gap_2()
                                .child(
                                    div()
                                        .flex_1()
                                        .min_w(px(0.0))
                                        .overflow_hidden()
                                        .whitespace_nowrap()
                                        .text_size(px(13.0))
                                        .font_weight(if selected {
                                            FontWeight::SEMIBOLD
                                        } else {
                                            FontWeight::MEDIUM
                                        })
                                        .text_color(palette.text)
                                        .child(display_record_title(&item.stem, &item.date_str)),
                                )
                                .when(item.is_current, |this| {
                                    this.child(status_dot("记录中", "success", palette))
                                })
                                .when(!item.is_current && item.has_summary, |this| {
                                    this.child(icon("sparkles", 12.5, palette.accent))
                                }),
                        )
                        .child(
                            div()
                                .flex()
                                .items_center()
                                .justify_between()
                                .gap_2()
                                .text_size(px(11.5))
                                .text_color(palette.text_subtle)
                                .child(format!("{} 句 · {}", item.utterances, item.size_label)),
                        ),
                )
                .child(hairline(palette));
        }
    }

    // 3. Right Detail Pane (independently scrollable document & transcript view)
    let mut right_pane = div()
        .flex_1()
        .min_w(px(0.0))
        .h_full()
        .flex()
        .flex_col()
        .bg(palette.canvas);

    if let Some(detail) = view.selected_detail.clone() {
        let del_name = detail.name.clone();
        let quick_exp_name = detail.name.clone();
        let is_current = view
            .records
            .iter()
            .any(|r| r.name == detail.name && r.is_current);
        let view_tab = cx.entity().clone();
        let transcript_tab_label = format!("逐句 ({})", detail.entries.len());
        let title_str = display_record_title(&detail.stem, &detail.date_str);
        let detail_meta_line = if title_str != detail.stem {
            format!("{} 句 · {}", detail.entries.len(), detail.size_label)
        } else {
            format!(
                "{} · {} 句 · {}",
                detail.date_str,
                detail.entries.len(),
                detail.size_label
            )
        };

        // Detail header (matched 62px height so its hairline aligns flush with left rail row 1)
        right_pane = right_pane.child(
            div()
                .flex_none()
                .min_h(px(62.0))
                .flex()
                .flex_wrap()
                .items_center()
                .justify_between()
                .gap_3()
                .px_6()
                .py_2p5()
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
                                .text_size(px(15.0))
                                .font_weight(FontWeight::SEMIBOLD)
                                .text_color(palette.text)
                                .child(title_str),
                        )
                        .child(
                            div()
                                .text_size(px(12.0))
                                .text_color(palette.text_subtle)
                                .child(detail_meta_line),
                        ),
                )
                .child(
                    div()
                        .flex()
                        .items_center()
                        .gap_2()
                        .child(segmented_control(
                            "rec-tab",
                            &[
                                ("AI 纪要", "summary"),
                                (transcript_tab_label.as_str(), "transcript"),
                            ],
                            &view.record_tab,
                            palette,
                            move |val, _w, cx| {
                                view_tab.update(cx, |this, cx| {
                                    this.record_tab = val;
                                    cx.notify();
                                });
                            },
                        ))
                        .child(button_with_icon(
                            "rec-header-export",
                            "external",
                            "导出",
                            ButtonVariant::Secondary,
                            false,
                            palette,
                            cx.listener(move |this, _ev, _w, cx| {
                                this.export_record_to_clipboard(quick_exp_name.clone(), cx);
                            }),
                        ))
                        .child(icon_button(
                            "rec-delete",
                            "trash",
                            ButtonVariant::Quiet,
                            is_current,
                            palette,
                            cx.listener(move |this, _ev, _w, cx| {
                                this.delete_record(del_name.clone(), cx);
                            }),
                        )),
                ),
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

            let mut scroll_body = div()
                .id("rec-summary-scroll")
                .flex_1()
                .w_full()
                .min_w(px(0.0))
                .min_h(px(0.0))
                .overflow_y_scroll()
                .overflow_x_hidden()
                .px_6()
                .pt_3p5()
                .pb_8()
                .flex()
                .flex_col()
                .gap_3()
                .child(
                    div()
                        .flex()
                        .flex_wrap()
                        .items_center()
                        .justify_between()
                        .gap_2()
                        .child(segmented_control(
                            "rec-sum-mode",
                            &[("完整会议纪要", "minutes"), ("极简要点", "concise")],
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
                                .items_center()
                                .gap_2()
                                .when_some(copy_content, |this, txt| {
                                    this.child(button_with_icon(
                                        "rec-sum-copy",
                                        "copy",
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
                                    button_with_icon(
                                        "rec-sum-gen",
                                        "sparkles",
                                        if active_summary.is_some() {
                                            "重新生成"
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
            if let Some((msg, is_err)) = view.record_feedback.clone() {
                scroll_body = scroll_body.child(status_dot(
                    msg,
                    if is_err { "danger" } else { "success" },
                    palette,
                ));
            }

            if let Some(sum) = active_summary {
                scroll_body = scroll_body
                    .child(
                        div()
                            .flex()
                            .items_center()
                            .gap_1p5()
                            .text_size(px(12.0))
                            .text_color(palette.text_subtle)
                            .child(
                                div()
                                    .font_family(mono_font_family())
                                    .text_size(px(11.5))
                                    .child(sum.model.clone()),
                            )
                            .child(format!("· 基于 {} 条字幕", sum.utterance_count)),
                    )
                    .child(
                        div()
                            .w_full()
                            .min_w(px(0.0))
                            .max_w(px(720.0))
                            .pb_6()
                            .child(markdown_view(&sum.content, palette)),
                    );
            } else {
                scroll_body = scroll_body.child(
                    div()
                        .py_10()
                        .flex()
                        .flex_col()
                        .items_center()
                        .gap_2()
                        .child(icon("sparkles", 24.0, palette.text_subtle))
                        .child(
                            div()
                                .text_size(px(13.0))
                                .text_color(palette.text_muted)
                                .child(if view.summarizing {
                                    "正在整理会议纪要与要点…"
                                } else {
                                    "点击右上角「生成 AI 纪要」提炼结构化结论与待办"
                                }),
                        ),
                );
            }
            right_pane = right_pane.child(scroll_body);
        } else {
            // Transcript tab: export toolbar + search bar + independently scrollable hairline rows
            let exp_name = detail.name.clone();
            let view_fmt = cx.entity().clone();
            let view_trk = cx.entity().clone();
            right_pane = right_pane.child(
                div()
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
                            .flex_wrap()
                            .items_center()
                            .gap_2()
                            .child(segmented_control(
                                "rec-exp-fmt",
                                &[
                                    ("MD", "md"),
                                    ("SRT", "srt"),
                                    ("VTT", "vtt"),
                                    ("TXT", "txt"),
                                ],
                                &view.export_format,
                                palette,
                                move |val, _w, cx| {
                                    view_fmt.update(cx, |this, cx| {
                                        this.export_format = val;
                                        cx.notify();
                                    });
                                },
                            ))
                            .child(segmented_control(
                                "rec-exp-track",
                                &[
                                    ("双语", "bilingual"),
                                    ("译文", "translation"),
                                    ("原文", "original"),
                                ],
                                &view.export_track,
                                palette,
                                move |val, _w, cx| {
                                    view_trk.update(cx, |this, cx| {
                                        this.export_track = val;
                                        cx.notify();
                                    });
                                },
                            ))
                            .child(button_with_icon(
                                "rec-export-copy",
                                "copy",
                                "复制导出",
                                ButtonVariant::Secondary,
                                false,
                                palette,
                                cx.listener(move |this, _ev, _w, cx| {
                                    this.export_record_to_clipboard(exp_name.clone(), cx);
                                }),
                            )),
                    )
                    .when_some(view.record_feedback.clone(), |el, (msg, is_err)| {
                        el.child(status_dot(
                            msg,
                            if is_err { "danger" } else { "success" },
                            palette,
                        ))
                    }),
            );

            let search_el = view
                .record_search_input
                .update(cx, |i, cx| i.render_styled(palette, window, cx).into_any_element());
            let q = view.record_search_input.read(cx).value().trim().to_lowercase();
            let origin = detail.entries.first().map(|e| e.start).unwrap_or(0.0);

            right_pane = right_pane.child(
                div()
                    .flex_none()
                    .px_6()
                    .py_2p5()
                    .border_b_1()
                    .border_color(palette.hairline)
                    .child(search_el),
            );

            let mut rows_scroll = div()
                .id("rec-transcript-scroll")
                .flex_1()
                .w_full()
                .min_w(px(0.0))
                .min_h(px(0.0))
                .overflow_y_scroll()
                .overflow_x_hidden()
                .flex()
                .flex_col()
                .pb_6();

            let mut shown = 0usize;
            for (idx, entry) in detail.entries.iter().enumerate() {
                if !q.is_empty()
                    && !entry.text.to_lowercase().contains(&q)
                    && !entry.translation.to_lowercase().contains(&q)
                {
                    continue;
                }
                shown += 1;
                if shown > 150 {
                    break;
                }
                let copy_str = if !entry.translation.is_empty() {
                    format!("{}\n{}", entry.text, entry.translation)
                } else {
                    entry.text.clone()
                };
                rows_scroll = rows_scroll
                    .child(
                        div()
                            .id(("rec-tr-row", idx))
                            .flex()
                            .items_start()
                            .gap_4()
                            .px_6()
                            .py_2p5()
                            .hover(move |s| s.bg(palette.surface_alt))
                            .child(
                                div()
                                    .w(px(64.0))
                                    .flex_none()
                                    .pt(px(2.0))
                                    .flex()
                                    .flex_col()
                                    .gap_0p5()
                                    .child(
                                        div()
                                            .font_family(mono_font_family())
                                            .text_size(px(11.5))
                                            .text_color(palette.text_subtle)
                                            .child(format_rel_time(entry.start - origin)),
                                    )
                                    .when(!entry.language.is_empty(), |el| {
                                        el.child(
                                            div()
                                                .font_family(mono_font_family())
                                                .text_size(px(10.5))
                                                .text_color(palette.text_subtle)
                                                .child(entry.language.to_uppercase()),
                                        )
                                    }),
                            )
                            .child(
                                div()
                                    .flex_1()
                                    .min_w(px(0.0))
                                    .flex()
                                    .flex_col()
                                    .gap_0p5()
                                    .child(
                                        div()
                                            .text_size(px(12.5))
                                            .text_color(palette.text_muted)
                                            .child(entry.text.clone()),
                                    )
                                    .when(!entry.translation.is_empty(), |this| {
                                        this.child(
                                            div()
                                                .text_size(px(13.5))
                                                .font_weight(FontWeight::MEDIUM)
                                                .text_color(palette.text)
                                                .child(entry.translation.clone()),
                                        )
                                    }),
                            )
                            .child(icon_button(
                                ("rec-row-copy", idx),
                                "copy",
                                ButtonVariant::Quiet,
                                false,
                                palette,
                                move |_ev, _w, cx| {
                                    cx.write_to_clipboard(ClipboardItem::new_string(
                                        copy_str.clone(),
                                    ));
                                },
                            )),
                    )
                    .child(hairline(palette));
            }
            if shown == 0 {
                let search_ent = view.record_search_input.clone();
                rows_scroll = rows_scroll.child(
                    div()
                        .py_10()
                        .flex()
                        .flex_col()
                        .items_center()
                        .gap_2()
                        .child(
                            div()
                                .text_size(px(13.0))
                                .text_color(palette.text_muted)
                                .child("没有匹配的字幕句子"),
                        )
                        .when(!q.is_empty(), |el| {
                            el.child(button(
                                "rec-clear-search",
                                "清空搜索",
                                ButtonVariant::Secondary,
                                false,
                                palette,
                                move |_ev, window, cx| {
                                    search_ent.update(cx, |inp, cx| inp.clear(window, cx));
                                },
                            ))
                        }),
                );
            }
            right_pane = right_pane.child(rows_scroll);
        }
    } else {
        right_pane = right_pane.child(
            div()
                .flex_1()
                .flex()
                .flex_col()
                .items_center()
                .justify_center()
                .gap_2()
                .child(icon("history", 28.0, palette.text_subtle))
                .child(
                    div()
                        .text_size(px(13.0))
                        .text_color(palette.text_muted)
                        .child("在左侧选择一条记录查看逐句字幕与 AI 纪要"),
                ),
        );
    }

    div()
        .size_full()
        .flex()
        .flex_col()
        .child(top_bar)
        .child(
            div()
                .flex_1()
                .min_h(px(0.0))
                .w_full()
                .flex()
                .child(left_rail)
                .child(right_pane),
        )
}
