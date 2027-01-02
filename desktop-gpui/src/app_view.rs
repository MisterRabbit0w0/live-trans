//! Main Control Center window view: 7-page sidebar navigation, live transport dock,
//! notice & crash-recovery banners, sticky Apply/Discard footer, and Quit dialog.
use std::sync::Arc;

use gpui::{
    div, prelude::*, px, rgba, ClipboardItem, Context, Entity, FocusHandle, Focusable, FontWeight,
    KeyDownEvent, Render, Subscription, Window,
};
use serde_json::{json, Value};

use crate::components::text_input::TextInput;
use crate::components::widgets::{button, notice_banner, ButtonVariant};
use crate::pages;
use crate::state::{
    dirty_pages, needs_advanced, page_for_path, read_string, ExportResult, RecordDetail,
    RecordItem, TranslateModelsResult, TranslateTestResult,
};
use crate::store::{AppStore, StoreEvent};
use crate::theme::resolve_palette;

const NAV_PAGES: &[&str] = &[
    "概览",
    "声音来源",
    "语音识别",
    "翻译",
    "字幕外观",
    "记录与纪要",
    "通用",
];

pub struct ControlCenter {
    pub store: Entity<AppStore>,
    focus_handle: FocusHandle,
    _subscriptions: Vec<Subscription>,

    pub current_page: usize,
    pub asr_advanced: bool,
    pub subtitle_preview_backdrop: String,

    // Persistent focusable inputs across pages
    pub audio_process_input: Entity<TextInput>,
    pub asr_runtime_input: Entity<TextInput>,
    pub asr_hotwords_input: Entity<TextInput>,
    pub asr_cloud_url_input: Entity<TextInput>,
    pub asr_cloud_key_input: Entity<TextInput>,
    pub asr_cloud_model_input: Entity<TextInput>,
    pub mt_base_url_input: Entity<TextInput>,
    pub mt_api_key_input: Entity<TextInput>,
    pub mt_model_input: Entity<TextInput>,
    pub mt_glossary_input: Entity<TextInput>,
    pub record_search_input: Entity<TextInput>,

    // Async Translation page state
    pub mt_fetching_models: bool,
    pub mt_remote_models: Vec<String>,
    pub mt_probing: bool,
    pub mt_probe_result: Option<TranslateTestResult>,

    // Async Records & AI Summary workbench state
    pub records: Vec<RecordItem>,
    pub records_loading: bool,
    pub selected_record: Option<String>,
    pub selected_detail: Option<RecordDetail>,
    pub record_tab: String,
    pub summary_mode: String,
    pub summarizing: bool,
    pub export_format: String,
    pub export_track: String,
    pub record_feedback: Option<(String, bool)>,
}

fn make_setting_input(
    store: &Entity<AppStore>,
    path: &'static str,
    placeholder: &'static str,
    secret: bool,
    multiline: bool,
    cx: &mut Context<ControlCenter>,
) -> Entity<TextInput> {
    let initial = read_string(&store.read(cx).state.settings.draft, path);
    let store_handle = store.clone();
    cx.new(move |cx| {
        TextInput::new(cx, placeholder, initial)
            .secret(secret)
            .multiline(multiline)
            .on_change(move |val, _window, cx| {
                let text = val.to_string();
                store_handle.update(cx, |s, cx| {
                    s.set_setting(path, json!(text), cx);
                });
            })
    })
}

impl ControlCenter {
    pub fn new(store: Entity<AppStore>, cx: &mut Context<Self>) -> Self {
        let focus_handle = cx.focus_handle();

        let sub_obs = cx.observe(&store, |_this, _store, cx| cx.notify());
        let sub_evt = cx.subscribe(&store, |this, _store, event: &StoreEvent, cx| match event {
            StoreEvent::ValidationFailed { path } => {
                let idx = page_for_path(path);
                if idx == 2 && needs_advanced(path) {
                    this.asr_advanced = true;
                }
                this.current_page = idx;
                cx.notify();
            }
            StoreEvent::SummaryEvent { name, payload } => {
                if name == "summaryDone" || name == "summaryUpdated" {
                    this.summarizing = false;
                    if let Some(rec) = this.selected_record.clone() {
                        this.select_record(rec, cx);
                    }
                    this.refresh_records(cx);
                } else if name == "summaryError" {
                    this.summarizing = false;
                    let msg = payload
                        .get("error")
                        .and_then(Value::as_str)
                        .unwrap_or("纪要生成失败")
                        .to_string();
                    this.record_feedback = Some((msg, true));
                    cx.notify();
                } else if name == "summaryCancelled" {
                    this.summarizing = false;
                    this.record_feedback = Some(("已取消纪要生成".to_string(), false));
                    cx.notify();
                }
            }
            _ => {}
        });

        let audio_process_input =
            make_setting_input(&store, "audio_process_name", "输入进程名，如 chrome.exe", false, false, cx);
        let asr_runtime_input = make_setting_input(
            &store,
            "asr.runtime",
            "留空使用内置运行环境，或填写 Python 路径",
            false,
            false,
            cx,
        );
        let asr_hotwords_input = make_setting_input(
            &store,
            "asr.hotwords",
            "ComfyUI, 错词 => 正词",
            false,
            false,
            cx,
        );
        let asr_cloud_url_input = make_setting_input(
            &store,
            "asr.cloud_base_url",
            "https://api.groq.com/openai/v1",
            false,
            false,
            cx,
        );
        let asr_cloud_key_input =
            make_setting_input(&store, "asr.cloud_api_key", "API Key", true, false, cx);
        let asr_cloud_model_input = make_setting_input(
            &store,
            "asr.cloud_model",
            "whisper-large-v3-turbo",
            false,
            false,
            cx,
        );
        let mt_base_url_input = make_setting_input(
            &store,
            "translate.base_url",
            "http://localhost:11434/v1",
            false,
            false,
            cx,
        );
        let mt_api_key_input =
            make_setting_input(&store, "translate.api_key", "API Key（本地可填 ollama）", true, false, cx);
        let mt_model_input = make_setting_input(
            &store,
            "translate.model",
            "qwen2.5:7b-instruct",
            false,
            false,
            cx,
        );
        let mt_glossary_input = make_setting_input(
            &store,
            "translate.glossary",
            "每行一条术语映射，例如 LiveTrans => 实时同传",
            false,
            true,
            cx,
        );
        let record_search_input = cx.new(|cx| TextInput::new(cx, "搜索原文或译文关键词…", ""));

        Self {
            store,
            focus_handle,
            _subscriptions: vec![sub_obs, sub_evt],
            current_page: 0,
            asr_advanced: false,
            subtitle_preview_backdrop: "dark".to_string(),
            audio_process_input,
            asr_runtime_input,
            asr_hotwords_input,
            asr_cloud_url_input,
            asr_cloud_key_input,
            asr_cloud_model_input,
            mt_base_url_input,
            mt_api_key_input,
            mt_model_input,
            mt_glossary_input,
            record_search_input,
            mt_fetching_models: false,
            mt_remote_models: Vec::new(),
            mt_probing: false,
            mt_probe_result: None,
            records: Vec::new(),
            records_loading: false,
            selected_record: None,
            selected_detail: None,
            record_tab: "summary".to_string(),
            summary_mode: "minutes".to_string(),
            summarizing: false,
            export_format: "md".to_string(),
            export_track: "bilingual".to_string(),
            record_feedback: None,
        }
    }

    pub fn navigate(&mut self, index: usize, cx: &mut Context<Self>) {
        let clamped = index.min(NAV_PAGES.len() - 1);
        self.current_page = clamped;
        match clamped {
            1 => self.store.read(cx).call("app.refreshDevices", None),
            2 => {
                let s = self.store.read(cx);
                let draft = &s.state.settings.draft;
                let rt = read_string(draft, "asr.runtime");
                let lang = read_string(draft, "asr.language");
                let dev = read_string(draft, "asr.device");
                s.call(
                    "models.refresh",
                    Some(json!({ "runtime": rt, "language": lang, "device": dev })),
                );
            }
            3 => {
                let s = self.store.read(cx);
                let dev = read_string(&s.state.settings.draft, "translate.local_device");
                s.call("translate.models.refresh", Some(json!({ "device": dev })));
            }
            5 => self.refresh_records(cx),
            _ => {}
        }
        cx.notify();
    }

    pub fn fetch_remote_translate_models(&mut self, cx: &mut Context<Self>) {
        if self.mt_fetching_models {
            return;
        }
        self.mt_fetching_models = true;
        cx.notify();
        let core = Arc::clone(&self.store.read(cx).core);
        let draft = self.store.read(cx).state.settings.draft.clone();
        let base_url = read_string(&draft, "translate.base_url");
        let api_key = read_string(&draft, "translate.api_key");

        cx.spawn(async move |this, cx| {
            let res = smol::unblock(move || {
                core.call_blocking(
                    "translate.models",
                    Some(json!({ "base_url": base_url, "api_key": api_key })),
                )
            })
            .await;
            let _ = this.update(cx, |view, cx| {
                view.mt_fetching_models = false;
                if let Ok(val) = res {
                    if let Ok(parsed) = serde_json::from_value::<TranslateModelsResult>(val) {
                        if parsed.ok {
                            view.mt_remote_models = parsed.models;
                        } else {
                            view.mt_probe_result = Some(TranslateTestResult {
                                ok: false,
                                message: parsed.message,
                                ..Default::default()
                            });
                        }
                    }
                }
                cx.notify();
            });
        })
        .detach();
    }

    pub fn probe_translation(&mut self, cx: &mut Context<Self>) {
        if self.mt_probing {
            return;
        }
        self.mt_probing = true;
        self.mt_probe_result = None;
        cx.notify();
        let core = Arc::clone(&self.store.read(cx).core);
        let draft = self.store.read(cx).state.settings.draft.clone();
        let params = json!({
            "base_url": read_string(&draft, "translate.base_url"),
            "api_key": read_string(&draft, "translate.api_key"),
            "model": read_string(&draft, "translate.model"),
            "target_language": read_string(&draft, "translate.target_language"),
        });

        cx.spawn(async move |this, cx| {
            let res = smol::unblock(move || core.call_blocking("translate.test", Some(params))).await;
            let _ = this.update(cx, |view, cx| {
                view.mt_probing = false;
                view.mt_probe_result = match res {
                    Ok(val) => serde_json::from_value::<TranslateTestResult>(val).ok(),
                    Err(err) => Some(TranslateTestResult {
                        ok: false,
                        message: err,
                        ..Default::default()
                    }),
                };
                cx.notify();
            });
        })
        .detach();
    }

    pub fn refresh_records(&mut self, cx: &mut Context<Self>) {
        self.records_loading = true;
        cx.notify();
        let core = Arc::clone(&self.store.read(cx).core);
        cx.spawn(async move |this, cx| {
            let res = smol::unblock(move || core.call_blocking("records.list", None)).await;
            let _ = this.update(cx, |view, cx| {
                view.records_loading = false;
                if let Ok(val) = res {
                    if let Ok(items) = serde_json::from_value::<Vec<RecordItem>>(val) {
                        view.records = items;
                        if view.selected_record.is_none() {
                            if let Some(first) = view.records.first().map(|r| r.name.clone()) {
                                view.select_record(first, cx);
                            }
                        }
                    }
                }
                cx.notify();
            });
        })
        .detach();
    }

    pub fn select_record(&mut self, name: String, cx: &mut Context<Self>) {
        self.selected_record = Some(name.clone());
        self.record_feedback = None;
        cx.notify();
        let core = Arc::clone(&self.store.read(cx).core);
        cx.spawn(async move |this, cx| {
            let res = smol::unblock(move || {
                core.call_blocking("records.get", Some(json!({ "name": name })))
            })
            .await;
            let _ = this.update(cx, |view, cx| {
                if let Ok(val) = res {
                    if let Ok(detail) = serde_json::from_value::<RecordDetail>(val) {
                        view.selected_detail = Some(detail);
                    }
                }
                cx.notify();
            });
        })
        .detach();
    }

    pub fn delete_record(&mut self, name: String, cx: &mut Context<Self>) {
        let core = Arc::clone(&self.store.read(cx).core);
        cx.spawn(async move |this, cx| {
            let res = smol::unblock(move || {
                core.call_blocking("records.delete", Some(json!({ "name": name })))
            })
            .await;
            let _ = this.update(cx, |view, cx| {
                match res {
                    Ok(_) => {
                        view.selected_record = None;
                        view.selected_detail = None;
                        view.record_feedback = Some(("已删除记录".to_string(), false));
                        view.refresh_records(cx);
                    }
                    Err(err) => {
                        view.record_feedback = Some((format!("删除失败：{err}"), true));
                    }
                }
                cx.notify();
            });
        })
        .detach();
    }

    pub fn summarize_record(&mut self, name: String, cx: &mut Context<Self>) {
        self.summarizing = true;
        self.record_feedback = None;
        let mode = self.summary_mode.clone();
        cx.notify();
        let core = Arc::clone(&self.store.read(cx).core);
        cx.spawn(async move |this, cx| {
            let res = smol::unblock(move || {
                core.call_blocking(
                    "records.summarize",
                    Some(json!({ "name": name, "mode": mode, "force": true })),
                )
            })
            .await;
            let _ = this.update(cx, |view, cx| {
                if let Err(err) = res {
                    view.summarizing = false;
                    view.record_feedback = Some((format!("触发纪要失败：{err}"), true));
                }
                cx.notify();
            });
        })
        .detach();
    }

    pub fn cancel_summary(&mut self, name: String, cx: &mut Context<Self>) {
        let mode = self.summary_mode.clone();
        self.store.read(cx).call(
            "records.summary.cancel",
            Some(json!({ "name": name, "mode": mode })),
        );
        self.summarizing = false;
        cx.notify();
    }

    pub fn export_record_to_clipboard(&mut self, name: String, cx: &mut Context<Self>) {
        let fmt = self.export_format.clone();
        let track = self.export_track.clone();
        let core = Arc::clone(&self.store.read(cx).core);
        cx.spawn(async move |this, cx| {
            let res = smol::unblock(move || {
                core.call_blocking(
                    "records.export",
                    Some(json!({ "name": name, "format": fmt, "track": track })),
                )
            })
            .await;
            let _ = this.update(cx, |view, cx| {
                match res {
                    Ok(val) => {
                        if let Ok(exported) = serde_json::from_value::<ExportResult>(val) {
                            cx.write_to_clipboard(ClipboardItem::new_string(exported.content));
                            view.record_feedback = Some((
                                format!("已复制 {} 内容到剪贴板", exported.filename),
                                false,
                            ));
                        }
                    }
                    Err(err) => {
                        view.record_feedback = Some((format!("导出失败：{err}"), true));
                    }
                }
                cx.notify();
            });
        })
        .detach();
    }

    fn restart_core(&mut self, cx: &mut Context<Self>) {
        let core = Arc::clone(&self.store.read(cx).core);
        cx.spawn(async move |this, cx| {
            let snap = smol::unblock(move || {
                core.spawn()?;
                let _ = core.call_blocking("app.startup", None);
                core.call_blocking("app.snapshot", None)
            })
            .await;
            let _ = this.update(cx, |view, cx| {
                if let Ok(val) = snap {
                    view.store.update(cx, |s, cx| s.apply_snapshot(val, cx));
                }
                cx.notify();
            });
        })
        .detach();
    }

    fn handle_key_down(
        &mut self,
        event: &KeyDownEvent,
        _window: &mut Window,
        cx: &mut Context<Self>,
    ) {
        let ks = &event.keystroke;
        if ks.key == "escape" && self.store.read(cx).quit_confirm_open {
            self.store.update(cx, |s, cx| {
                s.quit_confirm_open = false;
                cx.notify();
            });
            return;
        }
        let cmd = ks.modifiers.control || ks.modifiers.platform;
        if !cmd {
            return;
        }
        match ks.key.as_str() {
            "," => self.navigate(6, cx),
            "enter" => {
                let s = self.store.read(cx);
                if s.state.settings.dirty && !s.state.app.busy {
                    s.call("app.applySettings", None);
                }
            }
            "q" => self.store.read(cx).call("app.requestQuit", None),
            _ => {}
        }
    }
}

impl Focusable for ControlCenter {
    fn focus_handle(&self, _cx: &gpui::App) -> FocusHandle {
        self.focus_handle.clone()
    }
}

impl Render for ControlCenter {
    fn render(&mut self, window: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        let (
            theme_pref,
            accent_pref,
            dirty,
            dirty_set,
            busy,
            runtime_state,
            translate_on,
            record_on,
            subtitle_visible,
            notice,
            notice_err,
            core_exited,
            quit_open,
        ) = {
            let s = self.store.read(cx);
            let draft = &s.state.settings.draft;
            let app = &s.state.app;
            (
                read_string(draft, "ui.theme"),
                read_string(draft, "ui.accent"),
                s.state.settings.dirty,
                if s.state.settings.dirty {
                    dirty_pages(draft, &app.committed)
                } else {
                    Default::default()
                },
                app.busy,
                app.state.clone(),
                app.translate_enabled,
                app.record_enabled,
                app.subtitle_visible,
                app.notice.clone(),
                app.notice_is_error,
                s.core_exited,
                s.quit_confirm_open,
            )
        };

        let palette = resolve_palette(&theme_pref, &accent_pref, window.appearance());
        let is_running = runtime_state == "running";
        let is_paused = runtime_state == "paused";
        let state_label = match runtime_state.as_str() {
            "running" => "正在运行",
            "paused" => "已暂停",
            "starting" => "准备中",
            "stopping" => "停止中",
            "error" => "需要检查",
            _ => "尚未开始",
        };
        let mode_badge = match (translate_on, record_on) {
            (true, true) => "翻译 · 记录",
            (true, false) => "双语翻译",
            (false, true) => "识别 · 记录",
            (false, false) => "仅识别",
        };
        let led_color = match runtime_state.as_str() {
            "running" => palette.success,
            "paused" | "starting" | "stopping" => palette.warning,
            "error" => palette.danger,
            _ => palette.text_subtle,
        };

        // Sidebar navigation rail
        let mut nav_list = div().flex().flex_col().gap_1();
        for (idx, title) in NAV_PAGES.iter().enumerate() {
            let active = idx == self.current_page;
            let has_dirty = dirty_set.contains(&idx);
            nav_list = nav_list.child(
                div()
                    .id(("nav-item", idx))
                    .flex()
                    .items_center()
                    .justify_between()
                    .px_3()
                    .h(px(36.0))
                    .rounded(px(8.0))
                    .bg(if active {
                        palette.accent_soft
                    } else {
                        rgba(0x00000000)
                    })
                    .text_sm()
                    .font_weight(if active {
                        FontWeight::SEMIBOLD
                    } else {
                        FontWeight::NORMAL
                    })
                    .text_color(if active { palette.accent } else { palette.text })
                    .hover(move |s| {
                        if active {
                            s
                        } else {
                            s.bg(palette.surface_hover)
                        }
                    })
                    .on_click(cx.listener(move |this, _ev, _w, cx| {
                        this.navigate(idx, cx);
                    }))
                    .child(*title)
                    .when(has_dirty, |this| {
                        this.child(
                            div()
                                .w(px(6.0))
                                .h(px(6.0))
                                .rounded(px(3.0))
                                .bg(palette.accent),
                        )
                    }),
            );
        }

        let dock = div()
            .flex()
            .flex_col()
            .gap_2()
            .pt_3()
            .border_t_1()
            .border_color(palette.border)
            .child(
                div()
                    .flex()
                    .items_center()
                    .gap_2()
                    .px_1()
                    .child(div().w(px(8.0)).h(px(8.0)).rounded(px(4.0)).bg(led_color))
                    .child(
                        div()
                            .flex()
                            .flex_col()
                            .child(
                                div()
                                    .text_xs()
                                    .font_weight(FontWeight::MEDIUM)
                                    .text_color(palette.text)
                                    .child(state_label),
                            )
                            .child(
                                div()
                                    .text_xs()
                                    .text_color(palette.text_muted)
                                    .child(mode_badge),
                            ),
                    ),
            )
            .child(
                div()
                    .flex()
                    .gap_1p5()
                    .child(div().flex_1().child(button(
                        "dock-play",
                        if is_running {
                            "暂停"
                        } else if is_paused {
                            "继续"
                        } else {
                            "开始"
                        },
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
                    )))
                    .child(button(
                        "dock-sub",
                        if subtitle_visible { "隐" } else { "字" },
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
                    )),
            );

        let sidebar = div()
            .flex()
            .flex_col()
            .justify_between()
            .w(px(208.0))
            .flex_none()
            .h_full()
            .p_3()
            .bg(palette.sidebar)
            .border_r_1()
            .border_color(palette.border)
            .child(
                div()
                    .flex()
                    .flex_col()
                    .gap_3()
                    .child(
                        div()
                            .flex()
                            .items_center()
                            .gap_2()
                            .px_2()
                            .py_1()
                            .child(
                                div()
                                    .w(px(10.0))
                                    .h(px(10.0))
                                    .rounded(px(3.0))
                                    .bg(palette.accent),
                            )
                            .child(
                                div()
                                    .text_base()
                                    .font_weight(FontWeight::BOLD)
                                    .text_color(palette.text)
                                    .child("LiveTrans"),
                            )
                            .child(
                                div()
                                    .text_xs()
                                    .text_color(palette.text_subtle)
                                    .child("GPUI"),
                            ),
                    )
                    .child(nav_list),
            )
            .child(dock);

        // Active page body
        let page_body = match self.current_page {
            0 => pages::overview::render(self, palette, window, cx).into_any_element(),
            1 => pages::audio::render(self, palette, window, cx).into_any_element(),
            2 => pages::asr::render(self, palette, window, cx).into_any_element(),
            3 => pages::translation::render(self, palette, window, cx).into_any_element(),
            4 => pages::subtitle::render(self, palette, window, cx).into_any_element(),
            5 => pages::records::render(self, palette, window, cx).into_any_element(),
            _ => pages::general::render(self, palette, window, cx).into_any_element(),
        };

        let mut content_col = div()
            .flex_1()
            .flex()
            .flex_col()
            .h_full()
            .min_w(px(0.0))
            .bg(palette.canvas);

        // Crash / notice strip
        if core_exited.is_some() {
            content_col = content_col.child(
                div()
                    .px_6()
                    .pt_4()
                    .flex()
                    .items_center()
                    .gap_2()
                    .child(
                        div().flex_1().child(notice_banner(
                            "核心进程已退出，请点击重启恢复连接。",
                            true,
                            palette,
                            None,
                        )),
                    )
                    .child(button(
                        "core-restart",
                        "重启核心",
                        ButtonVariant::Primary,
                        false,
                        palette,
                        cx.listener(|this, _ev, _w, cx| {
                            this.restart_core(cx);
                        }),
                    )),
            );
        } else if !notice.is_empty() {
            let dismiss_store = self.store.clone();
            content_col = content_col.child(div().px_6().pt_4().child(notice_banner(
                &notice,
                notice_err,
                palette,
                Some(Box::new(move |_ev, _w, cx| {
                    dismiss_store.read(cx).call("app.dismissNotice", None);
                })),
            )));
        }

        // Scrollable page content
        let max_page_w = if self.current_page == 5 {
            px(1200.0)
        } else {
            px(760.0)
        };
        content_col = content_col.child(
            div()
                .id("main-scroll")
                .flex_1()
                .overflow_y_scroll()
                .px_6()
                .py_5()
                .child(div().w_full().max_w(max_page_w).child(page_body)),
        );

        // Sticky Apply / Discard footer when settings are staged
        if dirty {
            content_col = content_col.child(
                div()
                    .flex()
                    .items_center()
                    .justify_between()
                    .gap_3()
                    .px_6()
                    .py_3()
                    .bg(palette.surface)
                    .border_t_1()
                    .border_color(palette.border_strong)
                    .child(
                        div()
                            .text_xs()
                            .font_weight(FontWeight::MEDIUM)
                            .text_color(palette.text_muted)
                            .child("有未应用的设置修改（Ctrl + Enter 立即应用）"),
                    )
                    .child(
                        div()
                            .flex()
                            .gap_2()
                            .child(button(
                                "footer-discard",
                                "还原修改",
                                ButtonVariant::Quiet,
                                busy,
                                palette,
                                cx.listener(|this, _ev, _w, cx| {
                                    this.store.read(cx).call("app.discardSettings", None);
                                }),
                            ))
                            .child(button(
                                "footer-apply",
                                "应用设置",
                                ButtonVariant::Primary,
                                busy,
                                palette,
                                cx.listener(|this, _ev, _w, cx| {
                                    this.store.read(cx).call("app.applySettings", None);
                                }),
                            )),
                    ),
            );
        }

        let mut root = div()
            .relative()
            .flex()
            .size_full()
            .bg(palette.canvas)
            .text_color(palette.text)
            .track_focus(&self.focus_handle)
            .on_key_down(cx.listener(Self::handle_key_down))
            .child(sidebar)
            .child(content_col);

        // Quit confirmation modal overlay
        if quit_open {
            root = root.child(
                div()
                    .absolute()
                    .inset_0()
                    .bg(rgba(0x00000088))
                    .flex()
                    .items_center()
                    .justify_center()
                    .child(
                        div()
                            .w(px(400.0))
                            .p_5()
                            .rounded(px(12.0))
                            .bg(palette.surface)
                            .border_1()
                            .border_color(palette.border_strong)
                            .flex()
                            .flex_col()
                            .gap_3()
                            .child(
                                div()
                                    .text_base()
                                    .font_weight(FontWeight::SEMIBOLD)
                                    .text_color(palette.text)
                                    .child("还有未应用的修改"),
                            )
                            .child(
                                div()
                                    .text_xs()
                                    .text_color(palette.text_muted)
                                    .child("退出将丢弃设置草稿，已应用的配置会保留。"),
                            )
                            .child(
                                div()
                                    .flex()
                                    .justify_end()
                                    .gap_2()
                                    .pt_2()
                                    .child(button(
                                        "quit-cancel",
                                        "返回设置",
                                        ButtonVariant::Secondary,
                                        false,
                                        palette,
                                        cx.listener(|this, _ev, _w, cx| {
                                            this.store.update(cx, |s, cx| {
                                                s.quit_confirm_open = false;
                                                cx.notify();
                                            });
                                        }),
                                    ))
                                    .child(button(
                                        "quit-confirm",
                                        "丢弃并退出",
                                        ButtonVariant::Danger,
                                        false,
                                        palette,
                                        cx.listener(|this, _ev, _w, cx| {
                                            this.store.update(cx, |s, _cx| {
                                                s.quit_confirm_open = false;
                                                s.call("app.confirmQuit", None);
                                            });
                                        }),
                                    )),
                            ),
                    ),
            );
        }

        root
    }
}
