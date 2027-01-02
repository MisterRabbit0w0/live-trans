//! Page 3 — Translation: Local CTranslate2, Hybrid (local + LLM), and OpenAI-compatible
//! backends, target language, style presets, glossary, local model catalog, and live probe.
use gpui::{div, prelude::*, px, Context, FontWeight, Window};
use serde_json::json;

use crate::app_view::ControlCenter;
use crate::components::widgets::{
    button, card, field_block, option_chips, page_heading, progress_bar, section_title,
    status_badge, toggle_row, ButtonVariant,
};
use crate::state::{read_bool, read_string};
use crate::theme::Palette;

const PROVIDER_PRESETS: &[(&str, &str, &str, Option<&str>)] = &[
    ("Ollama 本地", "http://localhost:11434/v1", "qwen2.5:7b-instruct", Some("ollama")),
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
            .map(|c| (c.label.clone(), c.value.clone()))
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
    let s_lm = view.store.clone();
    let s_dt = view.store.clone();
    let s_st = view.store.clone();

    let backend_opts = vec![
        ("内置本地极速（离线秒译）".to_string(), "local".to_string()),
        ("本地秒译 + LLM 精修".to_string(), "hybrid".to_string()),
        ("外部接口 / Ollama".to_string(), "openai".to_string()),
    ];
    let local_dev_opts = vec![
        ("自动".to_string(), "auto".to_string()),
        ("CPU".to_string(), "cpu".to_string()),
        ("NVIDIA GPU · CUDA".to_string(), "cuda".to_string()),
    ];
    let style_opts = vec![
        ("直播口语".to_string(), "live".to_string()),
        ("专业会议".to_string(), "meeting".to_string()),
        ("精准直译".to_string(), "literal".to_string()),
    ];

    let mut top_card = card(palette).child(toggle_row(
        "mt-enabled",
        "开启实时翻译",
        Some("关闭后仅显示与记录原文，不调用翻译引擎。"),
        enabled,
        palette,
        move |val, _w, cx| {
            s_en.update(cx, |s, cx| s.set_setting("translate.enabled", json!(val), cx));
        },
    ));

    let mut col = div()
        .flex()
        .flex_col()
        .gap_4()
        .child(page_heading("翻译", None, palette));

    if !enabled {
        return col.child(top_card);
    }

    top_card = top_card
        .child(field_block(
            "翻译模式",
            None,
            errors.get("translate.backend").map(String::as_str),
            palette,
            option_chips("mt-backend", &backend_opts, &backend, palette, move |val, _w, cx| {
                s_be.update(cx, |s, cx| s.set_setting("translate.backend", json!(val), cx));
            }),
        ))
        .child(field_block(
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

    col = col.child(top_card);

    // Local CTranslate2 section for `local` and `hybrid` modes
    if backend == "local" || backend == "hybrid" {
        let mut local_model_opts: Vec<(String, String)> =
            vec![("自动选择".to_string(), "auto".to_string())];
        for item in &tm.catalog {
            let lbl = if item.installed {
                format!("{} · 已安装", item.label)
            } else {
                format!("{}（{}）", item.label, item.size_hint)
            };
            local_model_opts.push((lbl, item.name.clone()));
        }
        for name in &tm.installed_names {
            if !tm.catalog.iter().any(|c| &c.name == name) {
                local_model_opts.push((format!("{name} · 已导入"), name.clone()));
            }
        }

        let dev_for_refresh = local_device.clone();
        let mut local_card = card(palette)
            .child(
                div()
                    .flex()
                    .items_center()
                    .justify_between()
                    .child(section_title("本地 CTranslate2 翻译模型", palette))
                    .child(
                        div()
                            .flex()
                            .gap_1p5()
                            .child(button(
                                "mt-m-open",
                                "打开目录",
                                ButtonVariant::Quiet,
                                tm.directory.is_empty(),
                                palette,
                                cx.listener(|this, _ev, _w, cx| {
                                    this.store
                                        .read(cx)
                                        .call("translate.models.openDirectory", None);
                                }),
                            ))
                            .child(button(
                                "mt-m-refresh",
                                "刷新",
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
                    ),
            )
            .child(field_block(
                "本地计算设备",
                None,
                None,
                palette,
                option_chips("mt-local-dev", &local_dev_opts, &local_device, palette, move |val, _w, cx| {
                    s_ld.update(cx, |s, cx| {
                        s.set_setting("translate.local_device", json!(val.clone()), cx);
                        s.call("translate.models.refresh", Some(json!({ "device": val })));
                    });
                }),
            ))
            .child(field_block(
                "本地模型",
                Some("已导入的 Hy-MT3-1.8B 等微调模型会自动出现在此处。"),
                errors.get("translate.local_model").map(String::as_str),
                palette,
                option_chips(
                    "mt-local-model",
                    &local_model_opts,
                    &local_model,
                    palette,
                    move |val, _w, cx| {
                        s_lm.update(cx, |s, cx| {
                            s.set_setting("translate.local_model", json!(val), cx)
                        });
                    },
                ),
            ))
            .child(toggle_row(
                "mt-draft-tr",
                "句中草稿同步翻译（含日/韩 SOV 语序防翻转）",
                Some("边说边出淡色译文草稿，定稿命中时 0 ms 直接复用。"),
                draft_translate,
                palette,
                move |val, _w, cx| {
                    s_dt.update(cx, |s, cx| {
                        s.set_setting("translate.draft_translate", json!(val), cx)
                    });
                },
            ));

        // Catalog management rows
        for (idx, item) in tm.catalog.iter().enumerate() {
            let name = item.name.clone();
            let name_del = item.name.clone();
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
                button(
                    ("mt-cat-del", idx),
                    "删除",
                    ButtonVariant::Quiet,
                    tm.busy,
                    palette,
                    cx.listener(move |this, _ev, _w, cx| {
                        this.store
                            .read(cx)
                            .call("translate.models.remove", Some(json!({ "name": name_del })));
                    }),
                )
            } else if item.downloadable {
                button(
                    ("mt-cat-dl", idx),
                    "下载",
                    ButtonVariant::Primary,
                    tm.busy || !tm.writable,
                    palette,
                    cx.listener(move |this, _ev, _w, cx| {
                        this.store
                            .read(cx)
                            .call("translate.models.download", Some(json!({ "name": name })));
                    }),
                )
            } else {
                button(
                    ("mt-cat-dir", idx),
                    "打开导入目录",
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

            local_card = local_card.child(
                div()
                    .flex()
                    .items_center()
                    .justify_between()
                    .gap_3()
                    .px_2p5()
                    .py_2()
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
                                    .flex()
                                    .items_center()
                                    .gap_2()
                                    .child(
                                        div()
                                            .text_sm()
                                            .font_weight(FontWeight::MEDIUM)
                                            .text_color(palette.text)
                                            .child(item.label.clone()),
                                    )
                                    .when(item.installed, |this| {
                                        this.child(status_badge(
                                            if item.installed_size.is_empty() {
                                                "已安装".to_string()
                                            } else {
                                                item.installed_size.clone()
                                            },
                                            "success",
                                            palette,
                                        ))
                                    }),
                            )
                            .child(
                                div()
                                    .text_xs()
                                    .text_color(palette.text_muted)
                                    .child(format!("{} · {}", item.languages, item.size_hint)),
                            ),
                    )
                    .child(action),
            );
        }

        if tm.state == "downloading" {
            local_card = local_card
                .child(
                    div()
                        .text_xs()
                        .text_color(palette.text)
                        .child(format!("正在下载 {}  {}", tm.target, tm.progress_text)),
                )
                .child(progress_bar(tm.progress, palette));
        }
        if !tm.error.is_empty() {
            local_card = local_card.child(
                div()
                    .text_xs()
                    .text_color(palette.danger)
                    .child(tm.error.clone()),
            );
        }
        col = col.child(local_card);
    }

    // OpenAI-compatible external endpoint section for `openai` and `hybrid`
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

        let mut ext_card = card(palette)
            .child(section_title("外部接口 / Ollama 配置", palette))
            .child(field_block("常用预设", None, None, palette, preset_row))
            .child(field_block(
                "接口地址",
                None,
                errors.get("translate.base_url").map(String::as_str),
                palette,
                url_el,
            ))
            .child(field_block("API 密钥", None, None, palette, key_el))
            .child(field_block(
                "模型名称",
                None,
                errors.get("translate.model").map(String::as_str),
                palette,
                mdl_el,
            ))
            .child(
                div()
                    .flex()
                    .items_center()
                    .gap_2()
                    .child(button(
                        "mt-fetch-models",
                        if view.mt_fetching_models {
                            "获取中…"
                        } else {
                            "拉取可用模型"
                        },
                        ButtonVariant::Secondary,
                        view.mt_fetching_models,
                        palette,
                        cx.listener(|this, _ev, _w, cx| {
                            this.fetch_remote_translate_models(cx);
                        }),
                    ))
                    .child(button(
                        "mt-probe",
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
            );

        if !view.mt_remote_models.is_empty() {
            let remote_opts: Vec<(String, String)> = view
                .mt_remote_models
                .iter()
                .take(16)
                .map(|m| (m.clone(), m.clone()))
                .collect();
            let s_rm = view.store.clone();
            ext_card = ext_card.child(field_block(
                "已拉取模型（点击填入）",
                None,
                None,
                palette,
                option_chips("mt-remote-m", &remote_opts, &ext_model, palette, move |val, _w, cx| {
                    s_rm.update(cx, |s, cx| s.set_setting("translate.model", json!(val), cx));
                }),
            ));
        }

        if let Some(res) = &view.mt_probe_result {
            let msg = if res.ok {
                format!("连接正常 ({:.0} ms)：{}", res.latency_ms, res.sample)
            } else {
                format!("测试失败：{}", res.message)
            };
            ext_card = ext_card.child(
                div()
                    .text_xs()
                    .text_color(if res.ok {
                        palette.success
                    } else {
                        palette.danger
                    })
                    .child(msg),
            );
        }
        col = col.child(ext_card);
    }

    // Style & Glossary card
    let gloss_el = view
        .mt_glossary_input
        .update(cx, |i, cx| i.render_styled(palette, window, cx).into_any_element());
    let style_card = card(palette)
        .child(section_title("翻译风格与术语表", palette))
        .child(field_block(
            "口语风格",
            None,
            None,
            palette,
            option_chips("mt-style", &style_opts, &style, palette, move |val, _w, cx| {
                s_st.update(cx, |s, cx| s.set_setting("translate.style", json!(val), cx));
            }),
        ))
        .child(field_block(
            "自定义术语表",
            Some("每行一条（如 LiveTrans => 实时同传），支持 # 注释，同时作用于本地和外部翻译。"),
            None,
            palette,
            gloss_el,
        ));

    col.child(style_card)
}
