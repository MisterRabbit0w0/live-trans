//! Page 3 — Translation: header master switch, segmented Local/Hybrid/OpenAI mode,
//! unified local CTranslate2 catalog table, external endpoint presets + live probe, and glossary.
use gpui::{div, prelude::*, px, rgba, Context, FontWeight, Window};
use serde_json::json;

use crate::app_view::ControlCenter;
use crate::components::widgets::{
    button, button_with_icon, field_row, hairline, icon_button, option_chips, page_header,
    progress_bar, radio_dot, section_heading, segmented_control, setting_row, status_dot,
    surface_group, toggle_row, toggle_switch, ButtonVariant,
};
use crate::state::{read_bool, read_string};
use crate::theme::{mono_font_family, Palette};

const PROVIDER_PRESETS: &[(&str, &str, &str, Option<&str>)] = &[
    ("Ollama", "http://localhost:11434/v1", "qwen2.5:7b-instruct", Some("ollama")),
    ("LM Studio", "http://localhost:1234/v1", "qwen2.5-7b-instruct", Some("lm-studio")),
    ("DeepSeek", "https://api.deepseek.com/v1", "deepseek-chat", None),
    ("SiliconFlow", "https://api.siliconflow.cn/v1", "Qwen/Qwen2.5-7B-Instruct", None),
    ("OpenAI", "https://api.openai.com/v1", "gpt-4o-mini", None),
];

pub fn render(
    view: &mut ControlCenter,
    palette: Palette,
    window: &mut Window,
    cx: &mut Context<ControlCenter>,
) -> impl IntoElement {
    let (draft, errors, target_langs, tm) = {
        let store = view.store.read(cx);
        let target_langs: Vec<(String, String)> = store
            .state
            .settings
            .target_languages
            .iter()
            .map(|c| {
                let label = match c.label.as_str() {
                    "中文（简体）" => "简体中文".to_string(),
                    "中文（繁体）" => "繁体中文".to_string(),
                    _ => c.label.clone(),
                };
                (label, c.value.clone())
            })
            .collect();
        (
            store.state.settings.draft.clone(),
            store.state.settings.errors.clone(),
            target_langs,
            store.state.translate_models.clone(),
        )
    };
    let draft = &draft;
    let errors = &errors;

    let enabled = read_bool(draft, "translate.enabled", true);
    let backend = {
        let b = read_string(draft, "translate.backend");
        if b.is_empty() {
            "openai".to_string()
        } else {
            b
        }
    };
    let target_language = {
        let t = read_string(draft, "translate.target_language");
        if t.is_empty() {
            "中文".to_string()
        } else {
            t
        }
    };
    let local_device = {
        let d = read_string(draft, "translate.local_device");
        if d.is_empty() {
            "auto".to_string()
        } else {
            d
        }
    };
    let local_model = {
        let m = read_string(draft, "translate.local_model");
        if m.is_empty() {
            "auto".to_string()
        } else {
            m
        }
    };
    let draft_translate = read_bool(draft, "translate.draft_translate", true);
    let style = {
        let s = read_string(draft, "translate.style");
        if s.is_empty() {
            "live".to_string()
        } else {
            s
        }
    };
    let base_url = read_string(draft, "translate.base_url");
    let api_key = read_string(draft, "translate.api_key");
    let ext_model = read_string(draft, "translate.model");
    let glossary = read_string(draft, "translate.glossary");

    view.mt_base_url_input
        .update(cx, |i, cx| i.sync_external(&base_url, window, cx));
    view.mt_api_key_input
        .update(cx, |i, cx| i.sync_external(&api_key, window, cx));
    view.mt_model_input
        .update(cx, |i, cx| i.sync_external(&ext_model, window, cx));
    view.mt_glossary_input
        .update(cx, |i, cx| i.sync_external(&glossary, window, cx));

    let s_en = view.store.clone();
    let s_be = view.store.clone();
    let s_tl = view.store.clone();
    let s_ld = view.store.clone();
    let s_dt = view.store.clone();
    let s_st = view.store.clone();

    let header = page_header("翻译", palette).child(
        div()
            .flex()
            .items_center()
            .gap_2p5()
            .child(
                div()
                    .text_size(px(12.5))
                    .text_color(if enabled {
                        palette.text
                    } else {
                        palette.text_muted
                    })
                    .child(if enabled { "已开启" } else { "仅显示原文" }),
            )
            .child(toggle_switch(
                "mt-enabled",
                enabled,
                palette,
                move |val, _w, cx| {
                    s_en.update(cx, |s, cx| s.set_setting("translate.enabled", json!(val), cx));
                },
            )),
    );

    let mut col = div().flex().flex_col().gap_3().child(header);
    if !enabled {
        return col.child(
            surface_group(palette).child(
                div()
                    .px_4()
                    .py_4()
                    .text_size(px(13.0))
                    .text_color(palette.text_muted)
                    .child("实时翻译已关闭，悬浮窗和记录将只输出识别原文。"),
            ),
        );
    }

    let mode_group = surface_group(palette)
        .child(setting_row(
            "翻译模式",
            errors.get("translate.backend").map(String::as_str),
            palette,
            segmented_control(
                "mt-backend",
                &[
                    ("内置本地", "local"),
                    ("本地 + LLM 精修", "hybrid"),
                    ("外部接口", "openai"),
                ],
                &backend,
                palette,
                move |val, _w, cx| {
                    s_be.update(cx, |s, cx| s.set_setting("translate.backend", json!(val), cx));
                },
            ),
        ))
        .child(hairline(palette))
        .child(field_row(
            "目标语言",
            None,
            None,
            palette,
            option_chips(
                "mt-target-lang",
                &target_langs,
                &target_language,
                palette,
                move |val, _w, cx| {
                    s_tl.update(cx, |s, cx| {
                        s.set_setting("translate.target_language", json!(val), cx)
                    });
                },
            ),
        ));

    col = col.child(mode_group);

    // Local CTranslate2 unified catalog section (`local` & `hybrid`)
    if backend == "local" || backend == "hybrid" {
        let dev_for_refresh = local_device.clone();
        let engine_opts_group = surface_group(palette)
            .child(setting_row(
                "本地计算设备",
                None,
                palette,
                segmented_control(
                    "mt-local-dev",
                    &[("自动", "auto"), ("CPU", "cpu"), ("CUDA", "cuda")],
                    &local_device,
                    palette,
                    move |val, _w, cx| {
                        s_ld.update(cx, |s, cx| {
                            s.set_setting("translate.local_device", json!(val.clone()), cx);
                            s.call("translate.models.refresh", Some(json!({ "device": val })));
                        });
                    },
                ),
            ))
            .child(hairline(palette))
            .child(toggle_row(
                "mt-draft-tr",
                "句中草稿同步翻译（含日/韩 SOV 防翻转）",
                None,
                draft_translate,
                palette,
                move |val, _w, cx| {
                    s_dt.update(cx, |s, cx| {
                        s.set_setting("translate.draft_translate", json!(val), cx)
                    });
                },
            ));

        let local_header = div()
            .flex()
            .items_center()
            .justify_between()
            .pt_2()
            .child(
                div()
                    .text_size(px(12.5))
                    .font_weight(FontWeight::SEMIBOLD)
                    .text_color(palette.text_muted)
                    .child("本地翻译模型"),
            )
            .child(
                div()
                    .flex()
                    .items_center()
                    .gap_1()
                    .child(icon_button(
                        "mt-m-open",
                        "folder",
                        ButtonVariant::Quiet,
                        tm.directory.is_empty(),
                        palette,
                        cx.listener(|this, _ev, _w, cx| {
                            this.store
                                .read(cx)
                                .call("translate.models.openDirectory", None);
                        }),
                    ))
                    .child(icon_button(
                        "mt-m-refresh",
                        "refresh",
                        ButtonVariant::Quiet,
                        tm.busy,
                        palette,
                        cx.listener(move |this, _ev, _w, cx| {
                            this.store.read(cx).call(
                                "translate.models.refresh",
                                Some(json!({ "device": dev_for_refresh })),
                            );
                        }),
                    )),
            );

        let mut local_group = surface_group(palette);

        // Row 0: Auto local model
        let auto_sel = local_model == "auto";
        let s_auto = view.store.clone();
        let any_installed = !tm.installed_names.is_empty();
        let rec_spec = tm.catalog.iter().find(|c| c.name == tm.recommended);
        let rec_can_download = rec_spec
            .map(|c| c.downloadable && !c.installed)
            .unwrap_or(false);
        let rec_dl_name = tm.recommended.clone();
        local_group = local_group.child(
            div()
                .id("mt-local-auto")
                .flex()
                .items_center()
                .justify_between()
                .gap_3()
                .min_h(px(48.0))
                .px_4()
                .py_2()
                .rounded_t(px(9.0))
                .bg(if auto_sel {
                    palette.accent_soft
                } else {
                    rgba(0x00000000)
                })
                .hover(move |s| {
                    if auto_sel {
                        s
                    } else {
                        s.bg(palette.surface_alt)
                    }
                })
                .on_click(move |_ev, _w, cx| {
                    s_auto.update(cx, |s, cx| s.set_setting("translate.local_model", json!("auto"), cx));
                })
                .child(
                    div()
                        .flex()
                        .items_center()
                        .gap_3()
                        .child(radio_dot(auto_sel, palette))
                        .child(
                            div()
                                .flex()
                                .flex_col()
                                .gap_0p5()
                                .child(
                                    div()
                                        .text_size(px(13.0))
                                        .font_weight(FontWeight::SEMIBOLD)
                                        .text_color(palette.text)
                                        .child("自动选择"),
                                )
                                .child(
                                    div()
                                        .text_size(px(11.5))
                                        .text_color(palette.text_subtle)
                                        .child(if tm.recommended.is_empty() {
                                            "优先选用已安装的高质量模型".to_string()
                                        } else if any_installed {
                                            format!("默认档位：{}", tm.recommended)
                                        } else {
                                            format!("将选用：{}（未下载）", tm.recommended)
                                        }),
                                ),
                        ),
                )
                .child(if any_installed {
                    status_dot("就绪", "success", palette).into_any_element()
                } else if rec_can_download && tm.state != "downloading" {
                    button_with_icon(
                        "mt-dl-rec",
                        "download",
                        format!("下载 {}", rec_dl_name),
                        ButtonVariant::Primary,
                        tm.busy || !tm.writable,
                        palette,
                        cx.listener(move |this, _ev, _w, cx| {
                            this.store.read(cx).call(
                                "translate.models.download",
                                Some(json!({ "name": rec_dl_name })),
                            );
                        }),
                    )
                } else {
                    div().into_any_element()
                }),
        );

        // Catalog rows (click row to select + inline download/delete/progress)
        let has_custom = tm
            .installed_names
            .iter()
            .any(|n| !tm.catalog.iter().any(|c| &c.name == n));
        let has_tail_err = errors.get("translate.local_model").is_some() || !tm.error.is_empty();
        for (idx, item) in tm.catalog.iter().enumerate() {
            local_group = local_group.child(hairline(palette));
            let is_sel = local_model == item.name;
            let is_last = idx + 1 == tm.catalog.len() && !has_custom && !has_tail_err;
            let name_pick = item.name.clone();
            let name_dl = item.name.clone();
            let name_del = item.name.clone();
            let s_pick = view.store.clone();
            let is_downloading_this = tm.state == "downloading" && tm.target == item.name;

            let action = if is_downloading_this {
                button(
                    ("mt-cat-cancel", idx),
                    "取消",
                    ButtonVariant::Secondary,
                    false,
                    palette,
                    cx.listener(|this, _ev, _w, cx| {
                        this.store.read(cx).call("translate.models.cancel", None);
                    }),
                )
            } else if item.installed {
                div()
                    .flex()
                    .items_center()
                    .gap_2p5()
                    .child(
                        div()
                            .font_family(mono_font_family())
                            .text_size(px(11.5))
                            .text_color(palette.text_subtle)
                            .child(item.installed_size.clone()),
                    )
                    .child(status_dot("已安装", "success", palette))
                    .child(icon_button(
                        ("mt-cat-del", idx),
                        "trash",
                        ButtonVariant::Quiet,
                        tm.busy,
                        palette,
                        cx.listener(move |this, _ev, _w, cx| {
                            this.store.read(cx).call(
                                "translate.models.remove",
                                Some(json!({ "name": name_del })),
                            );
                        }),
                    ))
                    .into_any_element()
            } else if item.downloadable {
                button_with_icon(
                    ("mt-cat-dl", idx),
                    "download",
                    "下载",
                    if is_sel {
                        ButtonVariant::Primary
                    } else {
                        ButtonVariant::Secondary
                    },
                    tm.busy || !tm.writable,
                    palette,
                    cx.listener(move |this, _ev, _w, cx| {
                        this.store.read(cx).call(
                            "translate.models.download",
                            Some(json!({ "name": name_dl })),
                        );
                    }),
                )
            } else {
                button_with_icon(
                    ("mt-cat-dir", idx),
                    "folder",
                    "导入",
                    ButtonVariant::Secondary,
                    false,
                    palette,
                    cx.listener(|this, _ev, _w, cx| {
                        this.store
                            .read(cx)
                            .call("translate.models.openDirectory", None);
                    }),
                )
            };

            let mut row = div()
                .id(("mt-cat-row", idx))
                .flex()
                .flex_col()
                .gap_2()
                .px_4()
                .py_2()
                .when(is_last, |el| el.rounded_b(px(9.0)))
                .bg(if is_sel {
                    palette.accent_soft
                } else {
                    rgba(0x00000000)
                })
                .hover(move |s| {
                    if is_sel {
                        s
                    } else {
                        s.bg(palette.surface_alt)
                    }
                })
                .on_click(move |_ev, _w, cx| {
                    s_pick.update(cx, |s, cx| {
                        s.set_setting("translate.local_model", json!(name_pick.clone()), cx)
                    });
                })
                .child(
                    div()
                        .flex()
                        .items_center()
                        .justify_between()
                        .gap_3()
                        .min_h(px(34.0))
                        .child(
                            div()
                                .flex()
                                .items_center()
                                .gap_3()
                                .min_w(px(0.0))
                                .child(radio_dot(is_sel, palette))
                                .child(
                                    div()
                                        .flex()
                                        .flex_col()
                                        .gap_0p5()
                                        .child(
                                            div()
                                                .text_size(px(13.0))
                                                .font_weight(if is_sel {
                                                    FontWeight::SEMIBOLD
                                                } else {
                                                    FontWeight::MEDIUM
                                                })
                                                .text_color(palette.text)
                                                .child(clean_model_label(&item.label, item.downloadable)),
                                        )
                                        .child(
                                            div()
                                                .text_size(px(11.5))
                                                .text_color(palette.text_subtle)
                                                .child(clean_model_subtitle(
                                                    &item.languages,
                                                    &item.size_hint,
                                                )),
                                        ),
                                ),
                        )
                        .child(action),
                );

            if is_downloading_this {
                row = row.child(
                    div()
                        .pl_6()
                        .flex()
                        .flex_col()
                        .gap_1()
                        .child(
                            div()
                                .font_family(mono_font_family())
                                .text_size(px(11.0))
                                .text_color(palette.text_muted)
                                .child(format!("正在下载 {}", tm.progress_text)),
                        )
                        .child(progress_bar(tm.progress, palette)),
                );
            }
            local_group = local_group.child(row);
        }

        // Imported custom local models not in built-in catalog
        for (idx, custom_name) in tm
            .installed_names
            .iter()
            .filter(|n| !tm.catalog.iter().any(|c| &c.name == *n))
            .enumerate()
        {
            local_group = local_group.child(hairline(palette));
            let is_sel = local_model == *custom_name;
            let pick_name = custom_name.clone();
            let s_pick = view.store.clone();
            local_group = local_group.child(
                div()
                    .id(("mt-custom-row", idx))
                    .flex()
                    .items_center()
                    .justify_between()
                    .gap_3()
                    .min_h(px(42.0))
                    .px_4()
                    .py_2()
                    .bg(if is_sel {
                        palette.accent_soft
                    } else {
                        rgba(0x00000000)
                    })
                    .hover(move |s| {
                        if is_sel {
                            s
                        } else {
                            s.bg(palette.surface_alt)
                        }
                    })
                    .on_click(move |_ev, _w, cx| {
                        s_pick.update(cx, |s, cx| {
                            s.set_setting("translate.local_model", json!(pick_name.clone()), cx)
                        });
                    })
                    .child(
                        div()
                            .flex()
                            .items_center()
                            .gap_3()
                            .child(radio_dot(is_sel, palette))
                            .child(
                                div()
                                    .text_size(px(13.0))
                                    .font_weight(FontWeight::MEDIUM)
                                    .text_color(palette.text)
                                    .child(custom_name.clone()),
                            ),
                    )
                    .child(status_dot("已导入", "accent", palette)),
            );
        }

        if let Some(err) = errors.get("translate.local_model") {
            local_group = local_group
                .child(hairline(palette))
                .child(div().px_4().py_2().text_size(px(12.0)).text_color(palette.danger).child(err.clone()));
        }
        if !tm.error.is_empty() {
            local_group = local_group
                .child(hairline(palette))
                .child(div().px_4().py_2().text_size(px(12.0)).text_color(palette.danger).child(tm.error.clone()));
        }

        col = col
            .child(engine_opts_group)
            .child(local_header)
            .child(local_group);
    }

    // OpenAI-compatible external endpoint (`openai` & `hybrid`)
    if backend == "openai" || backend == "hybrid" {
        let mut preset_row = div().flex().flex_wrap().gap_1p5();
        for (idx, (label, url, mdl, key_opt)) in PROVIDER_PRESETS.iter().enumerate() {
            let url_s = (*url).to_string();
            let mdl_s = (*mdl).to_string();
            let key_s = key_opt.map(str::to_string);
            let s_p = view.store.clone();
            preset_row = preset_row.child(button(
                ("mt-preset", idx),
                *label,
                ButtonVariant::Secondary,
                false,
                palette,
                move |_ev, _w, cx| {
                    s_p.update(cx, |s, cx| {
                        s.set_setting("translate.base_url", json!(url_s.clone()), cx);
                        s.set_setting("translate.model", json!(mdl_s.clone()), cx);
                        if let Some(k) = &key_s {
                            s.set_setting("translate.api_key", json!(k), cx);
                        }
                    });
                },
            ));
        }

        let url_el = view
            .mt_base_url_input
            .update(cx, |i, cx| i.render_styled(palette, window, cx).into_any_element());
        let key_el = view
            .mt_api_key_input
            .update(cx, |i, cx| i.render_styled(palette, window, cx).into_any_element());
        let mdl_el = view
            .mt_model_input
            .update(cx, |i, cx| i.render_styled(palette, window, cx).into_any_element());

        let mut ext_group = surface_group(palette)
            .child(field_row("快速填入预设", None, None, palette, preset_row))
            .child(hairline(palette))
            .child(field_row(
                "接口地址",
                Some("OpenAI 兼容 /v1"),
                errors.get("translate.base_url").map(String::as_str),
                palette,
                url_el,
            ))
            .child(hairline(palette))
            .child(field_row("API 密钥", None, None, palette, key_el))
            .child(hairline(palette))
            .child(field_row(
                "模型名称",
                None,
                errors.get("translate.model").map(String::as_str),
                palette,
                mdl_el,
            ));

        if !view.mt_remote_models.is_empty() {
            let remote_opts: Vec<(String, String)> = view
                .mt_remote_models
                .iter()
                .take(16)
                .map(|m| (m.clone(), m.clone()))
                .collect();
            let s_rm = view.store.clone();
            ext_group = ext_group.child(hairline(palette)).child(field_row(
                "已拉取模型",
                None,
                None,
                palette,
                option_chips("mt-remote-m", &remote_opts, &ext_model, palette, move |val, _w, cx| {
                    s_rm.update(cx, |s, cx| s.set_setting("translate.model", json!(val), cx));
                }),
            ));
        }

        let probe_bar = div()
            .flex()
            .items_center()
            .justify_between()
            .gap_3()
            .px_4()
            .py_2p5()
            .child(
                div()
                    .flex()
                    .items_center()
                    .gap_2()
                    .child(button_with_icon(
                        "mt-fetch-models",
                        "refresh",
                        if view.mt_fetching_models {
                            "获取中…"
                        } else {
                            "拉取模型"
                        },
                        ButtonVariant::Secondary,
                        view.mt_fetching_models,
                        palette,
                        cx.listener(|this, _ev, _w, cx| {
                            this.fetch_remote_translate_models(cx);
                        }),
                    ))
                    .child(button_with_icon(
                        "mt-probe",
                        "zap",
                        if view.mt_probing {
                            "测试中…"
                        } else {
                            "测试连通性"
                        },
                        ButtonVariant::Primary,
                        view.mt_probing,
                        palette,
                        cx.listener(|this, _ev, _w, cx| {
                            this.probe_translation(cx);
                        }),
                    )),
            )
            .when_some(view.mt_probe_result.clone(), |el, res| {
                el.child(if res.ok {
                    div()
                        .flex()
                        .items_center()
                        .gap_2()
                        .child(status_dot(format!("{:.0} ms", res.latency_ms), "success", palette))
                        .child(
                            div()
                                .text_size(px(12.0))
                                .text_color(palette.text_muted)
                                .child(res.sample),
                        )
                        .into_any_element()
                } else {
                    div()
                        .text_size(px(12.0))
                        .text_color(palette.danger)
                        .child(res.message)
                        .into_any_element()
                })
            });

        ext_group = ext_group.child(hairline(palette)).child(probe_bar);

        col = col
            .child(section_heading("外部接口 / Ollama", palette))
            .child(ext_group);
    }

    // Style & Glossary section
    let gloss_el = view
        .mt_glossary_input
        .update(cx, |i, cx| i.render_styled(palette, window, cx).into_any_element());
    let style_group = surface_group(palette)
        .child(setting_row(
            "口语风格",
            None,
            palette,
            segmented_control(
                "mt-style",
                &[
                    ("直播口语", "live"),
                    ("专业会议", "meeting"),
                    ("精准直译", "literal"),
                ],
                &style,
                palette,
                move |val, _w, cx| {
                    s_st.update(cx, |s, cx| s.set_setting("translate.style", json!(val), cx));
                },
            ),
        ))
        .child(hairline(palette))
        .child(field_row(
            "自定义术语表",
            Some("每行一条 原词 => 译词"),
            None,
            palette,
            gloss_el,
        ));

    col.child(section_heading("风格与术语", palette))
        .child(style_group)
}

/// Strip redundant import suffixes when the row already displays an explicit「导入」button.
fn clean_model_label(label: &str, downloadable: bool) -> String {
    if downloadable {
        return label.to_string();
    }
    label
        .trim()
        .trim_end_matches("（Colab 导入）")
        .trim_end_matches("（需手动导入）")
        .trim_end_matches("(Colab 导入)")
        .trim_end_matches("(需手动导入)")
        .trim()
        .to_string()
}

/// Keep model catalog metadata concise (<= 2 crisp facts, no repetitive import instructions).
fn clean_model_subtitle(languages: &str, size_hint: &str) -> String {
    let mut parts: Vec<&str> = languages
        .split('·')
        .map(str::trim)
        .filter(|seg| {
            !seg.is_empty()
                && !seg.contains("导入")
                && !seg.contains("Colab")
                && !seg.contains("需转换")
        })
        .take(2)
        .collect();
    let size = size_hint.trim();
    if !size.is_empty() {
        if parts.len() >= 2 {
            parts.truncate(1);
        }
        parts.push(size);
    }
    parts.join(" · ")
}
