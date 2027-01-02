//! Page 2 — ASR (Speech-to-Text): local & cloud backends, language/model routing with
//! 2026 ZH/EN/JA/KO/EU models, model download/delete panel, and collapsible VAD/hotwords.
use gpui::{div, prelude::*, px, Context, FontWeight, Window};
use serde_json::json;

use crate::app_view::ControlCenter;
use crate::components::widgets::{
    button, card, field_block, number_stepper, option_chips, page_heading, progress_bar,
    section_title, status_badge, toggle_row, ButtonVariant,
};
use crate::state::{read_bool, read_f64, read_string};
use crate::theme::Palette;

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

    let backend_opts = vec![
        ("本地识别".to_string(), "local".to_string()),
        ("云端识别 · OpenAI 兼容".to_string(), "cloud".to_string()),
    ];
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
    let model_opts = vec![
        ("自动选择".into(), "auto".into()),
        ("X-ASR Zipformer2 · 中英混说".into(), "x-asr-zh-en".into()),
        ("X-ASR 480ms 流式".into(), "x-asr-zh-en-streaming".into()),
        ("Parakeet TDT v3 · 英语/欧语".into(), "parakeet-tdt-0.6b-v3".into()),
        ("Parakeet 日语对话 TDT".into(), "parakeet-ja-dialogue".into()),
        ("Kotoba-Whisper v2 · 日语 GPU".into(), "kotoba-whisper-v2".into()),
        ("Whisper Turbo 韩语 · GPU".into(), "whisper-turbo-ko".into()),
        ("SenseVoice Small · 多语/韩语".into(), "sensevoice-small".into()),
        ("large-v3-turbo".into(), "large-v3-turbo".into()),
        ("large-v3".into(), "large-v3".into()),
        ("medium".into(), "medium".into()),
        ("small".into(), "small".into()),
        ("base".into(), "base".into()),
    ];

    let low = selected_model.to_lowercase();
    let mismatch_warn: Option<&'static str> = if !local {
        None
    } else if (low == "sensevoice-small" || low.contains("sensevoice"))
        && !matches!(language.as_str(), "auto" | "zh" | "en" | "ja" | "ko" | "yue")
    {
        Some("SenseVoice Small 仅支持中/英/日/韩/粤语；当前语种建议改用自动选择、Parakeet TDT v3 或 Whisper。")
    } else if low.contains("x-asr") && !matches!(language.as_str(), "auto" | "zh" | "en") {
        Some("X-ASR Zipformer2 专为中文、英语及中英混说优化；当前语种建议改用 SenseVoice、Parakeet 或 Whisper。")
    } else if low.contains("parakeet")
        && !low.contains("ja")
        && !matches!(language.as_str(), "auto" | "en" | "ru" | "es" | "fr" | "de")
    {
        Some("Parakeet TDT v3 仅支持英语及 24 门欧洲语言；中文建议 X-ASR，日语建议 Parakeet 日语对话，韩/粤语建议 SenseVoice。")
    } else if (low.contains("parakeet-ja") || low.contains("kotoba"))
        && !matches!(language.as_str(), "auto" | "ja")
    {
        Some("当前所选模型为日语专用；识别其他语种请切回自动选择、SenseVoice 或 Whisper。")
    } else if (low.contains("turbo-ko") || low.contains("korean"))
        && !matches!(language.as_str(), "auto" | "ko")
    {
        Some("当前所选模型为韩语专用；识别其他语种请切回自动选择、SenseVoice 或 Whisper。")
    } else {
        None
    };

    let s_backend = view.store.clone();
    let s_lang = view.store.clone();
    let s_model = view.store.clone();
    let rt_for_lang = runtime.clone();
    let dev_for_lang = device.clone();

    let mut primary_card = card(palette)
        .child(field_block(
            "识别方式",
            None,
            errors.get("asr.backend").map(String::as_str),
            palette,
            option_chips(
                "asr-backend",
                &backend_opts,
                &backend,
                palette,
                move |val, _w, cx| {
                    s_backend.update(cx, |s, cx| s.set_setting("asr.backend", json!(val), cx));
                },
            ),
        ))
        .child(field_block(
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

    if local {
        primary_card = primary_card.child(field_block(
            "本地模型",
            Some("无独显时中文/英语优先 X-ASR，日语优先 Parakeet 日语对话，韩语/多语优先 SenseVoice；有独显按语种选用 Kotoba / Turbo 韩语 / Whisper。"),
            errors.get("asr.model").map(String::as_str),
            palette,
            option_chips(
                "asr-model",
                &model_opts,
                &selected_model,
                palette,
                move |val, _w, cx| {
                    s_model.update(cx, |s, cx| s.set_setting("asr.model", json!(val), cx));
                },
            ),
        ));
        if let Some(warn) = mismatch_warn {
            primary_card = primary_card.child(
                div()
                    .text_xs()
                    .text_color(palette.warning)
                    .child(warn),
            );
        }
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
        primary_card = primary_card
            .child(field_block(
                "服务地址",
                Some("OpenAI 兼容语音转写接口（/audio/transcriptions）。"),
                errors.get("asr.cloud_base_url").map(String::as_str),
                palette,
                url_el,
            ))
            .child(field_block("API 密钥", None, None, palette, key_el))
            .child(field_block(
                "云端模型",
                None,
                errors.get("asr.cloud_model").map(String::as_str),
                palette,
                mod_el,
            ));
    }

    // Local ASR Model management panel
    let mut root_col = div()
        .flex()
        .flex_col()
        .gap_4()
        .child(page_heading("语音识别", None, palette))
        .child(primary_card);

    if local {
        let wanted = if selected_model == "auto" {
            models.recommended.clone()
        } else {
            selected_model.clone()
        };
        let wanted_installed = !wanted.is_empty() && models.installed_names.contains(&wanted);
        let ready = if selected_model == "auto" {
            !models.auto_model.is_empty()
        } else {
            wanted_installed
        };

        let status_text = if !models.error.is_empty() {
            models.error.clone()
        } else if !models.writable {
            "该目录不可写，请改用可写的运行环境。".to_string()
        } else if ready {
            if selected_model == "auto" {
                format!("自动模式将使用 {}。", models.auto_model)
            } else {
                "所选模型已就绪。".to_string()
            }
        } else if !wanted.is_empty() {
            format!("所选模型 {wanted} 尚未下载，开始识别前需要先下载。")
        } else {
            "正在读取运行环境…".to_string()
        };

        let rt_ref = runtime.clone();
        let lg_ref = language.clone();
        let dv_ref = device.clone();
        let mut model_card = card(palette).child(
            div()
                .flex()
                .items_center()
                .justify_between()
                .gap_3()
                .child(
                    div()
                        .flex_1()
                        .flex()
                        .flex_col()
                        .gap_0p5()
                        .child(section_title("本地语音模型管理", palette))
                        .child(div().text_xs().text_color(palette.text_muted).child(
                            if models.directory.is_empty() {
                                "正在读取模型目录…".to_string()
                            } else {
                                format!("保存在 {}", models.directory)
                            },
                        )),
                )
                .child(
                    div()
                        .flex()
                        .gap_1p5()
                        .child(button(
                            "asr-m-open",
                            "打开文件夹",
                            ButtonVariant::Quiet,
                            models.directory.is_empty(),
                            palette,
                            cx.listener(|this, _ev, _w, cx| {
                                this.store.read(cx).call("models.openDirectory", None);
                            }),
                        ))
                        .child(button(
                            "asr-m-refresh",
                            "刷新",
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
                ),
        );

        if models.installed.is_empty() && !models.directory.is_empty() {
            model_card = model_card.child(
                div()
                    .text_xs()
                    .text_color(palette.text_muted)
                    .child("此运行环境中还没有已下载的语音模型。"),
            );
        } else {
            for (idx, item) in models.installed.iter().enumerate() {
                let name = item.name.clone();
                let rt_del = runtime.clone();
                let lg_del = language.clone();
                let dv_del = device.clone();
                model_card = model_card.child(
                    div()
                        .flex()
                        .items_center()
                        .justify_between()
                        .gap_3()
                        .px_2p5()
                        .py_1p5()
                        .rounded(px(8.0))
                        .bg(palette.surface_alt)
                        .child(
                            div()
                                .flex()
                                .items_center()
                                .gap_2()
                                .child(status_badge("已安装", "success", palette))
                                .child(
                                    div()
                                        .text_sm()
                                        .font_weight(FontWeight::MEDIUM)
                                        .text_color(palette.text)
                                        .child(item.name.clone()),
                                ),
                        )
                        .child(
                            div()
                                .flex()
                                .items_center()
                                .gap_2()
                                .child(
                                    div()
                                        .text_xs()
                                        .text_color(palette.text_muted)
                                        .child(item.size.clone()),
                                )
                                .child(button(
                                    ("asr-m-del", idx),
                                    "删除",
                                    ButtonVariant::Quiet,
                                    models.busy,
                                    palette,
                                    cx.listener(move |this, _ev, _w, cx| {
                                        this.store.read(cx).call(
                                            "models.remove",
                                            Some(json!({
                                                "runtime": rt_del,
                                                "name": name,
                                                "language": lg_del,
                                                "device": dv_del,
                                            })),
                                        );
                                    }),
                                )),
                        ),
                );
            }
        }

        if models.state == "downloading" {
            model_card = model_card
                .child(
                    div()
                        .text_xs()
                        .text_color(palette.text)
                        .child(format!("正在下载 {}  {}", models.target, models.progress_text)),
                )
                .child(progress_bar(models.progress, palette));
        }

        let rt_dl = runtime.clone();
        let lg_dl = language.clone();
        let dv_dl = device.clone();
        let wanted_dl = wanted.clone();
        let action_btn = if models.state == "downloading" {
            button(
                "asr-m-cancel",
                "取消下载",
                ButtonVariant::Secondary,
                false,
                palette,
                cx.listener(|this, _ev, _w, cx| {
                    this.store.read(cx).call("models.cancel", None);
                }),
            )
        } else {
            button(
                "asr-m-dl",
                if wanted.is_empty() {
                    "下载模型".to_string()
                } else {
                    format!("下载 {wanted}")
                },
                if ready {
                    ButtonVariant::Secondary
                } else {
                    ButtonVariant::Primary
                },
                models.busy || wanted.is_empty() || !models.writable || wanted_installed,
                palette,
                cx.listener(move |this, _ev, _w, cx| {
                    this.store.read(cx).call(
                        "models.download",
                        Some(json!({
                            "runtime": rt_dl,
                            "name": wanted_dl,
                            "language": lg_dl,
                            "device": dv_dl,
                        })),
                    );
                }),
            )
        };

        model_card = model_card.child(
            div()
                .flex()
                .items_center()
                .justify_between()
                .gap_3()
                .child(
                    div()
                        .flex_1()
                        .text_xs()
                        .text_color(if !models.error.is_empty() || (!ready && !models.busy) {
                            palette.danger
                        } else {
                            palette.text_muted
                        })
                        .child(status_text),
                )
                .child(action_btn),
        );

        root_col = root_col.child(model_card);
    }

    // Collapsible Advanced section
    root_col = root_col.child(div().flex().child(button(
        "asr-adv-toggle",
        if view.asr_advanced {
            "收起高级选项"
        } else {
            "展开高级选项（设备 / 热词 / VAD 切句）"
        },
        ButtonVariant::Quiet,
        false,
        palette,
        cx.listener(|this, _ev, _w, cx| {
            this.asr_advanced = !this.asr_advanced;
            cx.notify();
        }),
    )));

    if view.asr_advanced {
        let mut dev_opts = vec![
            ("自动".to_string(), "auto".to_string()),
            ("NVIDIA GPU · CUDA".to_string(), "cuda".to_string()),
            ("CPU".to_string(), "cpu".to_string()),
        ];
        if cfg!(target_os = "macos") || device == "mps" {
            dev_opts.insert(
                2,
                ("Apple Silicon · CoreML / Accelerate".to_string(), "mps".to_string()),
            );
        }

        let s_dev = view.store.clone();
        let rt_for_dev = runtime.clone();
        let lg_for_dev = language.clone();
        let s_draft = view.store.clone();
        let s_agc = view.store.clone();

        let mut adv_card = card(palette);
        if local {
            let rt_el = view
                .asr_runtime_input
                .update(cx, |i, cx| i.render_styled(palette, window, cx).into_any_element());
            adv_card = adv_card
                .child(field_block(
                    "计算设备",
                    None,
                    errors.get("asr.device").map(String::as_str),
                    palette,
                    option_chips("asr-dev", &dev_opts, &device, palette, move |val, _w, cx| {
                        let rt = rt_for_dev.clone();
                        let lg = lg_for_dev.clone();
                        s_dev.update(cx, |s, cx| {
                            s.set_setting("asr.device", json!(val.clone()), cx);
                            s.call(
                                "models.refresh",
                                Some(json!({ "runtime": rt, "language": lg, "device": val })),
                            );
                        });
                    }),
                ))
                .child(field_block(
                    "模型运行环境",
                    Some("留空使用内置环境，或填写含 faster-whisper 的 Python 路径。"),
                    errors.get("asr.runtime").map(String::as_str),
                    palette,
                    rt_el,
                ))
                .child(toggle_row(
                    "asr-live-draft",
                    "实时草稿字幕",
                    Some("高速引擎上先显示淡色草稿，切句后定稿并补全译文。"),
                    live_draft,
                    palette,
                    move |val, _w, cx| {
                        s_draft.update(cx, |s, cx| s.set_setting("asr.live_draft", json!(val), cx));
                    },
                ));
        }

        let hw_el = view
            .asr_hotwords_input
            .update(cx, |i, cx| i.render_styled(palette, window, cx).into_any_element());
        adv_card = adv_card.child(field_block(
            "热词 / 专有名词",
            Some("逗号分隔（如 ComfyUI, 错词 => 正词），适用于 X-ASR、Parakeet、SenseVoice、Whisper 与云端。"),
            None,
            palette,
            hw_el,
        ));

        // VAD presets row
        let mut preset_row = div().flex().flex_wrap().gap_2();
        for (idx, (_id, label, sil, max_s, thr)) in VAD_PRESETS.iter().enumerate() {
            let active = (vad_silence - *sil).abs() < 1.0
                && (vad_max_s - *max_s).abs() < 0.05
                && (vad_thresh - *thr).abs() < 0.01;
            let s_pre = view.store.clone();
            let (sil_v, max_v, thr_v) = (*sil, *max_s, *thr);
            preset_row = preset_row.child(
                div()
                    .id(("vad-preset", idx))
                    .px_3()
                    .py_1p5()
                    .rounded(px(8.0))
                    .border_1()
                    .bg(if active {
                        palette.accent_soft
                    } else {
                        palette.surface_alt
                    })
                    .border_color(if active {
                        palette.accent
                    } else {
                        palette.border
                    })
                    .on_click(move |_ev, _w, cx| {
                        s_pre.update(cx, |s, cx| {
                            s.set_setting("vad_silence_ms", json!(sil_v as i64), cx);
                            s.set_setting("vad_max_segment_s", json!(max_v), cx);
                            s.set_setting("vad_threshold", json!(thr_v), cx);
                        });
                    })
                    .child(
                        div()
                            .text_xs()
                            .font_weight(FontWeight::MEDIUM)
                            .text_color(if active { palette.accent } else { palette.text })
                            .child(*label),
                    )
                    .child(
                        div()
                            .text_xs()
                            .text_color(palette.text_muted)
                            .child(format!("{:.0}ms · {:.1}s · {:.2}", sil_v, max_v, thr_v)),
                    ),
            );
        }

        adv_card = adv_card.child(field_block("切句场景预设", None, None, palette, preset_row));

        let s_sil_d = view.store.clone();
        let s_sil_i = view.store.clone();
        let s_max_d = view.store.clone();
        let s_max_i = view.store.clone();
        let s_min_d = view.store.clone();
        let s_min_i = view.store.clone();
        let s_thr_d = view.store.clone();
        let s_thr_i = view.store.clone();

        adv_card = adv_card
            .child(number_stepper(
                "vad-sil",
                "切句停顿",
                format!("{:.0} ms", vad_silence),
                vad_silence > 250.0,
                vad_silence < 1000.0,
                None,
                palette,
                move |_ev, _w, cx| {
                    let next = (vad_silence - 50.0).max(250.0) as i64;
                    s_sil_d.update(cx, |s, cx| s.set_setting("vad_silence_ms", json!(next), cx));
                },
                move |_ev, _w, cx| {
                    let next = (vad_silence + 50.0).min(1000.0) as i64;
                    s_sil_i.update(cx, |s, cx| s.set_setting("vad_silence_ms", json!(next), cx));
                },
            ))
            .child(number_stepper(
                "vad-max",
                "最长句子",
                format!("{:.1} 秒", vad_max_s),
                vad_max_s > 1.0,
                vad_max_s < 30.0,
                None,
                palette,
                move |_ev, _w, cx| {
                    let next = ((vad_max_s - 0.5).max(1.0) * 10.0).round() / 10.0;
                    s_max_d.update(cx, |s, cx| s.set_setting("vad_max_segment_s", json!(next), cx));
                },
                move |_ev, _w, cx| {
                    let next = ((vad_max_s + 0.5).min(30.0) * 10.0).round() / 10.0;
                    s_max_i.update(cx, |s, cx| s.set_setting("vad_max_segment_s", json!(next), cx));
                },
            ))
            .child(number_stepper(
                "vad-min",
                "最短语音",
                format!("{:.0} ms", vad_min_ms),
                vad_min_ms > 50.0,
                vad_min_ms < 1000.0,
                None,
                palette,
                move |_ev, _w, cx| {
                    let next = (vad_min_ms - 50.0).max(50.0) as i64;
                    s_min_d.update(cx, |s, cx| s.set_setting("vad_min_speech_ms", json!(next), cx));
                },
                move |_ev, _w, cx| {
                    let next = (vad_min_ms + 50.0).min(1000.0) as i64;
                    s_min_i.update(cx, |s, cx| s.set_setting("vad_min_speech_ms", json!(next), cx));
                },
            ))
            .child(number_stepper(
                "vad-thr",
                "触发灵敏度 (VAD 阈值)",
                format!("{:.2}", vad_thresh),
                vad_thresh > 0.101,
                vad_thresh < 0.899,
                Some("数值越小越灵敏，环境嘈杂时调高。"),
                palette,
                move |_ev, _w, cx| {
                    let next = ((vad_thresh - 0.05).max(0.10) * 100.0).round() / 100.0;
                    s_thr_d.update(cx, |s, cx| s.set_setting("vad_threshold", json!(next), cx));
                },
                move |_ev, _w, cx| {
                    let next = ((vad_thresh + 0.05).min(0.90) * 100.0).round() / 100.0;
                    s_thr_i.update(cx, |s, cx| s.set_setting("vad_threshold", json!(next), cx));
                },
            ))
            .child(toggle_row(
                "vad-agc",
                "自适应音频增益 (AGC)",
                Some("自动平衡偏弱输入音量并抑制底噪爆音。"),
                agc_enabled,
                palette,
                move |val, _w, cx| {
                    s_agc.update(cx, |s, cx| s.set_setting("audio_gain_enabled", json!(val), cx));
                },
            ));

        root_col = root_col.child(adv_card);
    }

    root_col
}
