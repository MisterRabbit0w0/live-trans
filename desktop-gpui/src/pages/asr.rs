//! Page 2 — ASR (Speech-to-Text): segmented Local/Cloud backend, unified hairline engine
//! selector table with inline download/progress/delete, and collapsible VAD sliders.
use gpui::{div, prelude::*, px, rgba, Context, FontWeight, Window};
use serde_json::json;

use crate::app_view::ControlCenter;
use crate::components::icons::icon;
use crate::components::slider::slider_row;
use crate::components::widgets::{
    button, button_with_icon, field_row, hairline, icon_button, option_chips, page_header,
    progress_bar, radio_dot, section_heading, segmented_control, setting_row, status_dot,
    surface_group, toggle_row, ButtonVariant,
};
use crate::state::{read_bool, read_f64, read_string};
use crate::theme::{mono_font_family, Palette};

struct AsrCatalogItem {
    id: &'static str,
    label: &'static str,
    meta: &'static str,
}

const ASR_CATALOG: &[AsrCatalogItem] = &[
    AsrCatalogItem {
        id: "x-asr-zh-en",
        label: "X-ASR Zipformer2",
        meta: "中/英混说 · ONNX CPU",
    },
    AsrCatalogItem {
        id: "x-asr-zh-en-streaming",
        label: "X-ASR 480ms 流式",
        meta: "中/英低延迟 · ONNX CPU",
    },
    AsrCatalogItem {
        id: "parakeet-ja-dialogue",
        label: "Parakeet 日语对话 TDT",
        meta: "日语首选 · ONNX CPU/Mac",
    },
    AsrCatalogItem {
        id: "kotoba-whisper-v2",
        label: "Kotoba-Whisper v2",
        meta: "日语高精 · CUDA GPU",
    },
    AsrCatalogItem {
        id: "whisper-turbo-ko",
        label: "Whisper Turbo 韩语",
        meta: "韩语高精 · CUDA GPU",
    },
    AsrCatalogItem {
        id: "sensevoice-small",
        label: "SenseVoice Small",
        meta: "中/英/日/韩/粤 · ONNX",
    },
    AsrCatalogItem {
        id: "parakeet-tdt-0.6b-v3",
        label: "Parakeet TDT v3",
        meta: "英语/24 门欧语 · ONNX",
    },
    AsrCatalogItem {
        id: "large-v3-turbo",
        label: "Whisper Large v3 Turbo",
        meta: "全语种 · CUDA GPU",
    },
    AsrCatalogItem {
        id: "large-v3",
        label: "Whisper Large v3",
        meta: "全语种最高精度 · GPU",
    },
    AsrCatalogItem {
        id: "medium",
        label: "Whisper Medium",
        meta: "全语种均衡 · GPU/CPU",
    },
    AsrCatalogItem {
        id: "small",
        label: "Whisper Small",
        meta: "全语种轻量 · 2 GB+",
    },
    AsrCatalogItem {
        id: "base",
        label: "Whisper Base",
        meta: "极速占位 · CPU",
    },
];

const VAD_PRESETS: &[(&str, &str, f64, f64, f64)] = &[
    ("live", "直播快语速", 300.0, 4.5, 0.35),
    ("meeting", "会议播客", 500.0, 7.0, 0.40),
    ("noisy", "强背景音", 400.0, 5.5, 0.50),
];

pub fn render(
    view: &mut ControlCenter,
    palette: Palette,
    window: &mut Window,
    cx: &mut Context<ControlCenter>,
) -> impl IntoElement {
    let (draft, errors, models) = {
        let store = view.store.read(cx);
        (
            store.state.settings.draft.clone(),
            store.state.settings.errors.clone(),
            store.state.models.clone(),
        )
    };
    let draft = &draft;
    let errors = &errors;

    let backend = {
        let b = read_string(draft, "asr.backend");
        if b.is_empty() {
            "local".to_string()
        } else {
            b
        }
    };
    let local = backend == "local";
    let language = {
        let l = read_string(draft, "asr.language");
        if l.is_empty() {
            "auto".to_string()
        } else {
            l
        }
    };
    let selected_model = {
        let m = read_string(draft, "asr.model");
        if m.is_empty() {
            "auto".to_string()
        } else {
            m
        }
    };
    let device = {
        let d = read_string(draft, "asr.device");
        if d.is_empty() {
            "auto".to_string()
        } else {
            d
        }
    };
    let runtime = read_string(draft, "asr.runtime");
    let live_draft = read_bool(draft, "asr.live_draft", true);
    let hotwords = read_string(draft, "asr.hotwords");
    let cloud_url = read_string(draft, "asr.cloud_base_url");
    let cloud_key = read_string(draft, "asr.cloud_api_key");
    let cloud_model = read_string(draft, "asr.cloud_model");

    let vad_silence = read_f64(draft, "vad_silence_ms", 350.0);
    let vad_max_s = read_f64(draft, "vad_max_segment_s", 5.5);
    let vad_min_ms = read_f64(draft, "vad_min_speech_ms", 250.0);
    let vad_thresh = read_f64(draft, "vad_threshold", 0.35);
    let agc_enabled = read_bool(draft, "audio_gain_enabled", true);

    view.asr_runtime_input
        .update(cx, |i, cx| i.sync_external(&runtime, window, cx));
    view.asr_hotwords_input
        .update(cx, |i, cx| i.sync_external(&hotwords, window, cx));
    view.asr_cloud_url_input
        .update(cx, |i, cx| i.sync_external(&cloud_url, window, cx));
    view.asr_cloud_key_input
        .update(cx, |i, cx| i.sync_external(&cloud_key, window, cx));
    view.asr_cloud_model_input
        .update(cx, |i, cx| i.sync_external(&cloud_model, window, cx));

    let lang_opts = vec![
        ("自动检测".into(), "auto".into()),
        ("英语".into(), "en".into()),
        ("日语".into(), "ja".into()),
        ("韩语".into(), "ko".into()),
        ("中文".into(), "zh".into()),
        ("粤语".into(), "yue".into()),
        ("俄语".into(), "ru".into()),
        ("西班牙语".into(), "es".into()),
        ("法语".into(), "fr".into()),
        ("德语".into(), "de".into()),
    ];

    let low = selected_model.to_lowercase();
    let mismatch_warn: Option<&'static str> = if !local {
        None
    } else if (low == "sensevoice-small" || low.contains("sensevoice"))
        && !matches!(language.as_str(), "auto" | "zh" | "en" | "ja" | "ko" | "yue")
    {
        Some("SenseVoice Small 仅覆盖中/英/日/韩/粤语，建议切换自动选择或 Whisper。")
    } else if low.contains("x-asr") && !matches!(language.as_str(), "auto" | "zh" | "en") {
        Some("X-ASR 专为中/英混说优化，当前语种建议改用 SenseVoice、Parakeet 或 Whisper。")
    } else if low.contains("parakeet")
        && !low.contains("ja")
        && !matches!(language.as_str(), "auto" | "en" | "ru" | "es" | "fr" | "de")
    {
        Some("Parakeet TDT v3 仅覆盖英语与欧洲语言，中/日/韩建议选用对应专用模型。")
    } else if (low.contains("parakeet-ja") || low.contains("kotoba"))
        && !matches!(language.as_str(), "auto" | "ja")
    {
        Some("当前模型为日语专用，识别其他语种请切回自动选择或通用模型。")
    } else if (low.contains("turbo-ko") || low.contains("korean"))
        && !matches!(language.as_str(), "auto" | "ko")
    {
        Some("当前模型为韩语专用，识别其他语种请切回自动选择或通用模型。")
    } else {
        None
    };

    let s_backend = view.store.clone();
    let s_lang = view.store.clone();
    let rt_for_lang = runtime.clone();
    let dev_for_lang = device.clone();

    let header = page_header("语音识别", palette).child(segmented_control(
        "asr-backend",
        &[("本地识别", "local"), ("云端接口", "cloud")],
        &backend,
        palette,
        move |val, _w, cx| {
            s_backend.update(cx, |s, cx| s.set_setting("asr.backend", json!(val), cx));
        },
    ));

    let lang_group = surface_group(palette).child(field_row(
        "源语言",
        None,
        None,
        palette,
        option_chips(
            "asr-lang",
            &lang_opts,
            &language,
            palette,
            move |val, _w, cx| {
                let rt = rt_for_lang.clone();
                let dv = dev_for_lang.clone();
                s_lang.update(cx, |s, cx| {
                    s.set_setting("asr.language", json!(val.clone()), cx);
                    s.call(
                        "models.refresh",
                        Some(json!({ "runtime": rt, "language": val, "device": dv })),
                    );
                });
            },
        ),
    ));

    let mut root_col = div()
        .flex()
        .flex_col()
        .gap_3()
        .child(header)
        .child(lang_group);

    if local {
        let rt_ref = runtime.clone();
        let lg_ref = language.clone();
        let dv_ref = device.clone();

        let engines_header = div()
            .flex()
            .items_center()
            .justify_between()
            .gap_3()
            .pt_2()
            .child(
                div()
                    .flex_1()
                    .min_w(px(0.0))
                    .flex()
                    .items_center()
                    .gap_2()
                    .child(
                        div()
                            .flex_none()
                            .text_size(px(12.5))
                            .font_weight(FontWeight::SEMIBOLD)
                            .text_color(palette.text_muted)
                            .child("本地识别模型"),
                    )
                    .when(!models.directory.is_empty(), |el| {
                        el.child(
                            div()
                                .flex_1()
                                .min_w(px(0.0))
                                .overflow_hidden()
                                .whitespace_nowrap()
                                .font_family(mono_font_family())
                                .text_size(px(11.0))
                                .text_color(palette.text_subtle)
                                .child(models.directory.clone()),
                        )
                    }),
            )
            .child(
                div()
                    .flex()
                    .items_center()
                    .gap_1()
                    .child(icon_button(
                        "asr-m-open",
                        "folder",
                        ButtonVariant::Quiet,
                        models.directory.is_empty(),
                        palette,
                        cx.listener(|this, _ev, _w, cx| {
                            this.store.read(cx).call("models.openDirectory", None);
                        }),
                    ))
                    .child(icon_button(
                        "asr-m-refresh",
                        "refresh",
                        ButtonVariant::Quiet,
                        models.busy,
                        palette,
                        cx.listener(move |this, _ev, _w, cx| {
                            this.store.read(cx).call(
                                "models.refresh",
                                Some(json!({
                                    "runtime": rt_ref,
                                    "language": lg_ref,
                                    "device": dv_ref,
                                })),
                            );
                        }),
                    )),
            );

        root_col = root_col.child(engines_header);

        if let Some(warn) = mismatch_warn {
            root_col = root_col.child(
                div()
                    .text_size(px(12.0))
                    .text_color(palette.warning)
                    .child(warn),
            );
        }
        if !models.error.is_empty() {
            root_col = root_col.child(
                div()
                    .text_size(px(12.0))
                    .text_color(palette.danger)
                    .child(models.error.clone()),
            );
        }

        // Unified selectable hairline model table (replaces both chip wall + separate installed box)
        let mut engine_table = surface_group(palette);

        // Row 0: Auto selection
        let auto_selected = selected_model == "auto";
        let rec_name = models.recommended.clone();
        let rec_installed = !rec_name.is_empty() && models.installed_names.contains(&rec_name);
        let auto_sub = if !models.auto_model.is_empty() {
            format!("当前就绪：{}", models.auto_model)
        } else if !rec_name.is_empty() {
            format!("将选用：{rec_name}（未下载）")
        } else {
            "按源语言与硬件自动匹配".to_string()
        };
        let s_auto = view.store.clone();
        let rt_rec = runtime.clone();
        let lg_rec = language.clone();
        let dv_rec = device.clone();
        let rec_dl_name = rec_name.clone();

        engine_table = engine_table.child(
            div()
                .id("asr-row-auto")
                .flex()
                .items_center()
                .justify_between()
                .gap_3()
                .min_h(px(48.0))
                .px_4()
                .py_2()
                .bg(if auto_selected {
                    palette.accent_soft
                } else {
                    rgba(0x00000000)
                })
                .hover(move |s| {
                    if auto_selected {
                        s
                    } else {
                        s.bg(palette.surface_alt)
                    }
                })
                .on_click(move |_ev, _w, cx| {
                    s_auto.update(cx, |s, cx| s.set_setting("asr.model", json!("auto"), cx));
                })
                .child(
                    div()
                        .flex()
                        .items_center()
                        .gap_3()
                        .min_w(px(0.0))
                        .child(radio_dot(auto_selected, palette))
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
                                        .text_color(palette.text_muted)
                                        .child(auto_sub),
                                ),
                        ),
                )
                .child(if !models.auto_model.is_empty() {
                    status_dot("就绪", "success", palette).into_any_element()
                } else if !rec_name.is_empty() && !rec_installed && models.state != "downloading" {
                    button_with_icon(
                        "asr-dl-rec",
                        "download",
                        format!("下载 {rec_name}"),
                        ButtonVariant::Primary,
                        models.busy || !models.writable,
                        palette,
                        cx.listener(move |this, _ev, _w, cx| {
                            this.store.read(cx).call(
                                "models.download",
                                Some(json!({
                                    "runtime": rt_rec,
                                    "name": rec_dl_name,
                                    "language": lg_rec,
                                    "device": dv_rec,
                                })),
                            );
                        }),
                    )
                } else {
                    div().into_any_element()
                }),
        );

        for (idx, item) in ASR_CATALOG.iter().enumerate() {
            engine_table = engine_table.child(hairline(palette));
            let is_sel = selected_model == item.id;
            let installed_item = models.installed.iter().find(|m| m.name == item.id);
            let is_installed = installed_item.is_some();
            let size_text = installed_item.map(|m| m.size.clone()).unwrap_or_default();
            let is_downloading_this = models.state == "downloading" && models.target == item.id;

            let s_pick = view.store.clone();
            let id_pick = item.id.to_string();
            let id_dl = item.id.to_string();
            let id_del = item.id.to_string();
            let rt_dl = runtime.clone();
            let lg_dl = language.clone();
            let dv_dl = device.clone();
            let rt_del = runtime.clone();
            let lg_del = language.clone();
            let dv_del = device.clone();

            let right_control = if is_downloading_this {
                button(
                    ("asr-cancel", idx),
                    "取消",
                    ButtonVariant::Secondary,
                    false,
                    palette,
                    cx.listener(|this, _ev, _w, cx| {
                        this.store.read(cx).call("models.cancel", None);
                    }),
                )
            } else if is_installed {
                div()
                    .flex()
                    .items_center()
                    .gap_2p5()
                    .child(
                        div()
                            .font_family(mono_font_family())
                            .text_size(px(11.5))
                            .text_color(palette.text_subtle)
                            .child(size_text),
                    )
                    .child(status_dot("已安装", "success", palette))
                    .child(icon_button(
                        ("asr-del", idx),
                        "trash",
                        ButtonVariant::Quiet,
                        models.busy,
                        palette,
                        cx.listener(move |this, _ev, _w, cx| {
                            this.store.read(cx).call(
                                "models.remove",
                                Some(json!({
                                    "runtime": rt_del,
                                    "name": id_del,
                                    "language": lg_del,
                                    "device": dv_del,
                                })),
                            );
                        }),
                    ))
                    .into_any_element()
            } else {
                button_with_icon(
                    ("asr-dl", idx),
                    "download",
                    "下载",
                    if is_sel {
                        ButtonVariant::Primary
                    } else {
                        ButtonVariant::Secondary
                    },
                    models.busy || !models.writable,
                    palette,
                    cx.listener(move |this, _ev, _w, cx| {
                        this.store.read(cx).call(
                            "models.download",
                            Some(json!({
                                "runtime": rt_dl,
                                "name": id_dl,
                                "language": lg_dl,
                                "device": dv_dl,
                            })),
                        );
                    }),
                )
            };

            let mut row = div()
                .id(("asr-row", idx))
                .flex()
                .flex_col()
                .gap_2()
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
                    s_pick.update(cx, |s, cx| s.set_setting("asr.model", json!(id_pick.clone()), cx));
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
                                                .child(item.label),
                                        )
                                        .child(
                                            div()
                                                .text_size(px(11.5))
                                                .text_color(palette.text_subtle)
                                                .child(item.meta),
                                        ),
                                ),
                        )
                        .child(right_control),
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
                                .child(format!("正在下载 {}", models.progress_text)),
                        )
                        .child(progress_bar(models.progress, palette)),
                );
            }
            engine_table = engine_table.child(row);
        }

        if let Some(err) = errors.get("asr.model") {
            engine_table = engine_table
                .child(hairline(palette))
                .child(div().px_4().py_2().text_size(px(12.0)).text_color(palette.danger).child(err.clone()));
        }

        root_col = root_col.child(engine_table);
    } else {
        let url_el = view
            .asr_cloud_url_input
            .update(cx, |i, cx| i.render_styled(palette, window, cx).into_any_element());
        let key_el = view
            .asr_cloud_key_input
            .update(cx, |i, cx| i.render_styled(palette, window, cx).into_any_element());
        let mod_el = view
            .asr_cloud_model_input
            .update(cx, |i, cx| i.render_styled(palette, window, cx).into_any_element());

        let cloud_group = surface_group(palette)
            .child(field_row(
                "服务地址",
                Some("/audio/transcriptions"),
                errors.get("asr.cloud_base_url").map(String::as_str),
                palette,
                url_el,
            ))
            .child(hairline(palette))
            .child(field_row("API 密钥", None, None, palette, key_el))
            .child(hairline(palette))
            .child(field_row(
                "云端模型",
                None,
                errors.get("asr.cloud_model").map(String::as_str),
                palette,
                mod_el,
            ));
        root_col = root_col
            .child(section_heading("云端转写接口", palette))
            .child(cloud_group);
    }

    // Collapsible Advanced section (Device / Runtime / Hotwords / VAD Sliders)
    root_col = root_col.child(
        div()
            .id("asr-adv-toggle")
            .pt_2()
            .flex()
            .items_center()
            .gap_1p5()
            .text_size(px(12.5))
            .font_weight(FontWeight::MEDIUM)
            .text_color(palette.text_muted)
            .hover(move |s| s.text_color(palette.text))
            .on_click(cx.listener(|this, _ev, _w, cx| {
                this.asr_advanced = !this.asr_advanced;
                cx.notify();
            }))
            .child(icon(
                if view.asr_advanced {
                    "chevron_down"
                } else {
                    "chevron_right"
                },
                14.0,
                palette.text_muted,
            ))
            .child("高级设置 · 设备、热词与 VAD 切句"),
    );

    if view.asr_advanced {
        let mut dev_opts: Vec<(&str, &str)> = vec![("自动", "auto"), ("CUDA", "cuda"), ("CPU", "cpu")];
        if cfg!(target_os = "macos") || device == "mps" {
            dev_opts.insert(2, ("CoreML", "mps"));
        }

        let s_dev = view.store.clone();
        let rt_for_dev = runtime.clone();
        let lg_for_dev = language.clone();
        let s_draft = view.store.clone();
        let s_agc = view.store.clone();
        let s_sil = view.store.clone();
        let s_max = view.store.clone();
        let s_min = view.store.clone();
        let s_thr = view.store.clone();

        let mut adv_group = surface_group(palette);
        if local {
            let rt_el = view
                .asr_runtime_input
                .update(cx, |i, cx| i.render_styled(palette, window, cx).into_any_element());
            adv_group = adv_group
                .child(setting_row(
                    "计算设备",
                    errors.get("asr.device").map(String::as_str),
                    palette,
                    segmented_control(
                        "asr-dev",
                        &dev_opts,
                        &device,
                        palette,
                        move |val, _w, cx| {
                            let rt = rt_for_dev.clone();
                            let lg = lg_for_dev.clone();
                            s_dev.update(cx, |s, cx| {
                                s.set_setting("asr.device", json!(val.clone()), cx);
                                s.call(
                                    "models.refresh",
                                    Some(json!({ "runtime": rt, "language": lg, "device": val })),
                                );
                            });
                        },
                    ),
                ))
                .child(hairline(palette))
                .child(field_row(
                    "外部 Python 运行环境",
                    Some("留空用内置环境"),
                    errors.get("asr.runtime").map(String::as_str),
                    palette,
                    rt_el,
                ))
                .child(hairline(palette))
                .child(toggle_row(
                    "asr-live-draft",
                    "句中实时草稿字幕",
                    None,
                    live_draft,
                    palette,
                    move |val, _w, cx| {
                        s_draft.update(cx, |s, cx| s.set_setting("asr.live_draft", json!(val), cx));
                    },
                ))
                .child(hairline(palette));
        }

        let hw_el = view
            .asr_hotwords_input
            .update(cx, |i, cx| i.render_styled(palette, window, cx).into_any_element());
        adv_group = adv_group
            .child(field_row(
                "热词与纠错规则",
                Some("逗号分隔，支持 错词 => 正词"),
                None,
                palette,
                hw_el,
            ))
            .child(hairline(palette));

        let active_preset = VAD_PRESETS
            .iter()
            .find(|(_, _, sil, max_s, thr)| {
                (vad_silence - *sil).abs() < 1.0
                    && (vad_max_s - *max_s).abs() < 0.05
                    && (vad_thresh - *thr).abs() < 0.01
            })
            .map(|(id, ..)| *id)
            .unwrap_or("");
        let s_pre = view.store.clone();
        adv_group = adv_group
            .child(setting_row(
                "切句预设",
                None,
                palette,
                segmented_control(
                    "vad-preset",
                    &[
                        ("直播快语速", "live"),
                        ("会议播客", "meeting"),
                        ("强背景音", "noisy"),
                    ],
                    active_preset,
                    palette,
                    move |val, _w, cx| {
                        if let Some((_, _, sil, max_s, thr)) =
                            VAD_PRESETS.iter().find(|(id, ..)| *id == val)
                        {
                            let (sil_v, max_v, thr_v) = (*sil, *max_s, *thr);
                            s_pre.update(cx, |s, cx| {
                                s.set_setting("vad_silence_ms", json!(sil_v as i64), cx);
                                s.set_setting("vad_max_segment_s", json!(max_v), cx);
                                s.set_setting("vad_threshold", json!(thr_v), cx);
                            });
                        }
                    },
                ),
            ))
            .child(hairline(palette))
            .child(slider_row(
                "vad-sil",
                "切句停顿",
                format!("{:.0} ms", vad_silence),
                vad_silence,
                250.0,
                1000.0,
                50.0,
                None,
                palette,
                move |next, _w, cx| {
                    s_sil.update(cx, |s, cx| {
                        s.set_setting("vad_silence_ms", json!(next.round() as i64), cx)
                    });
                },
            ))
            .child(hairline(palette))
            .child(slider_row(
                "vad-max",
                "最长单句",
                format!("{:.1} s", vad_max_s),
                vad_max_s,
                1.0,
                30.0,
                0.5,
                None,
                palette,
                move |next, _w, cx| {
                    s_max.update(cx, |s, cx| s.set_setting("vad_max_segment_s", json!(next), cx));
                },
            ))
            .child(hairline(palette))
            .child(slider_row(
                "vad-min",
                "最短语音",
                format!("{:.0} ms", vad_min_ms),
                vad_min_ms,
                50.0,
                1000.0,
                50.0,
                None,
                palette,
                move |next, _w, cx| {
                    s_min.update(cx, |s, cx| {
                        s.set_setting("vad_min_speech_ms", json!(next.round() as i64), cx)
                    });
                },
            ))
            .child(hairline(palette))
            .child(slider_row(
                "vad-thr",
                "VAD 触发阈值",
                format!("{:.2}", vad_thresh),
                vad_thresh,
                0.10,
                0.90,
                0.05,
                Some("数值越小越灵敏，嘈杂环境可调高"),
                palette,
                move |next, _w, cx| {
                    s_thr.update(cx, |s, cx| s.set_setting("vad_threshold", json!(next), cx));
                },
            ))
            .child(hairline(palette))
            .child(toggle_row(
                "vad-agc",
                "自适应音频增益 (AGC)",
                None,
                agc_enabled,
                palette,
                move |val, _w, cx| {
                    s_agc.update(cx, |s, cx| s.set_setting("audio_gain_enabled", json!(val), cx));
                },
            ));

        root_col = root_col.child(adv_group);
    }

    root_col
}
