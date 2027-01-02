//! Main Control Center shell: OS-native integrated titlebar (Windows 11 Snap Layouts &
//! macOS traffic-light inset), vector-icon 7-page navigation rail, live transport dock,
//! notice & crash-recovery banners, sticky Apply/Discard footer, and Quit dialog.
use std::sync::Arc;

use gpui::{
    canvas, div, fill, point, prelude::*, px, rgb, rgba, size, Bounds, ClipboardItem, Context,
    Entity, FocusHandle, Focusable, FontWeight, KeyDownEvent, Render, ScrollHandle, Subscription,
    Window, WindowControlArea,
};
use serde_json::{json, Value};

use crate::components::icons::{brand_mark, icon, icon_inherited};
use crate::components::text_input::TextInput;
use crate::components::widgets::{
    button, button_with_icon, icon_button, notice_banner, status_dot, ButtonVariant,
};
use crate::pages;
use crate::state::{
    dirty_pages, needs_advanced, page_for_path, read_string, ExportResult, RecordDetail,
    RecordItem, TranslateModelsResult, TranslateTestResult,
};
use crate::store::{AppStore, StoreEvent};
use crate::theme::{mono_font_family, resolve_palette, ui_font_family, Palette};

const NAV_ITEMS: &[(&str, &str)] = &[
    ("概览", "overview"),
    ("声音来源", "audio"),
    ("语音识别", "mic"),
    ("翻译", "translate"),
    ("字幕外观", "subtitles"),
    ("记录与纪要", "history"),
    ("通用", "settings"),
];

const SIDEBAR_WIDTH: f32 = 216.0;
const TITLEBAR_HEIGHT: f32 = 38.0;

pub struct ControlCenter {
    pub store: Entity<AppStore>,
    focus_handle: FocusHandle,
    main_scroll: ScrollHandle,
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
    monospace: bool,
    cx: &mut Context<ControlCenter>,
) -> Entity<TextInput> {
    let initial = read_string(&store.read(cx).state.settings.draft, path);
    let store_handle = store.clone();
    cx.new(move |cx| {
        TextInput::new(cx, placeholder, initial)
            .secret(secret)
            .multiline(multiline)
            .monospace(monospace)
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

        let audio_process_input = make_setting_input(
            &store,
            "audio_process_name",
            "chrome.exe / obs64.exe",
            false,
            false,
            true,
            cx,
        );
        let asr_runtime_input = make_setting_input(
            &store,
            "asr.runtime",
            "留空使用内置环境，或填写 Python 路径",
            false,
            false,
            true,
            cx,
        );
        let asr_hotwords_input = make_setting_input(
            &store,
            "asr.hotwords",
            "ComfyUI, 错词 => 正词",
            false,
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
            true,
            cx,
        );
        let asr_cloud_key_input = make_setting_input(
            &store,
            "asr.cloud_api_key",
            "sk-...",
            true,
            false,
            true,
            cx,
        );
        let asr_cloud_model_input = make_setting_input(
            &store,
            "asr.cloud_model",
            "whisper-large-v3-turbo",
            false,
            false,
            true,
            cx,
        );
        let mt_base_url_input = make_setting_input(
            &store,
            "translate.base_url",
            "http://localhost:11434/v1",
            false,
            false,
            true,
            cx,
        );
        let mt_api_key_input = make_setting_input(
            &store,
            "translate.api_key",
            "API Key（本地填 ollama）",
            true,
            false,
            true,
            cx,
        );
        let mt_model_input = make_setting_input(
            &store,
            "translate.model",
            "qwen2.5:7b-instruct",
            false,
            false,
            true,
            cx,
        );
        let mt_glossary_input = make_setting_input(
            &store,
            "translate.glossary",
            "LiveTrans => 实时同传\n# 支持井号注释",
            false,
            true,
            false,
            cx,
        );
        let record_search_input = cx.new(|cx| {
            TextInput::new(cx, "搜索原文或译文…", "").search(true)
        });

        Self {
            store,
            focus_handle,
            main_scroll: ScrollHandle::new(),
            _subscriptions: vec![sub_obs, sub_evt],
            current_page: 0,
            asr_advanced: false,
            subtitle_preview_backdrop: "video".to_string(),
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

    pub fn focus_root(&self, window: &mut Window, cx: &mut Context<Self>) {
        self.focus_handle.focus(window, cx);
    }

    pub fn navigate(&mut self, index: usize, cx: &mut Context<Self>) {
        let clamped = index.min(NAV_ITEMS.len() - 1);
        self.current_page = clamped;
        self.main_scroll.set_offset(point(px(0.0), px(0.0)));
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
                                format!("已复制 {}", exported.filename),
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
            "1" => self.navigate(0, cx),
            "2" => self.navigate(1, cx),
            "3" => self.navigate(2, cx),
            "4" => self.navigate(3, cx),
            "5" => self.navigate(4, cx),
            "6" => self.navigate(5, cx),
            "7" | "," => self.navigate(6, cx),
            "enter" | "s" => {
                let s = self.store.read(cx);
                if s.state.settings.dirty && !s.state.app.busy {
                    s.call("app.applySettings", None);
                }
            }
            "q" => self.store.read(cx).call("app.requestQuit", None),
            _ => {}
        }
    }

    fn render_titlebar(
        &self,
        palette: Palette,
        runtime_state: &str,
        rms_db: f64,
        maximized: bool,
    ) -> impl IntoElement {
        let is_macos = cfg!(target_os = "macos");
        let is_windows = cfg!(target_os = "windows");
        let is_running = runtime_state == "running";

        let mut left_brand = div()
            .w(px(SIDEBAR_WIDTH))
            .flex_none()
            .h_full()
            .flex()
            .items_center()
            .gap_2()
            .bg(palette.sidebar)
            .border_r_1()
            .border_color(palette.border)
            .window_control_area(WindowControlArea::Drag);

        left_brand = if is_macos {
            left_brand.pl(px(78.0)).pr_3()
        } else {
            left_brand.px_4()
        };

        left_brand = left_brand
            .child(brand_mark(18.0, palette))
            .child(
                div()
                    .text_size(px(13.5))
                    .font_weight(FontWeight::SEMIBOLD)
                    .text_color(palette.text)
                    .child("LiveTrans"),
            )
            .child(
                div()
                    .font_family(mono_font_family())
                    .text_size(px(11.0))
                    .text_color(palette.text_subtle)
                    .child(concat!("v", env!("CARGO_PKG_VERSION"))),
            );

        let db_str = if rms_db <= -59.5 {
            "-60 dB".to_string()
        } else {
            format!("{:.0} dB", rms_db)
        };

        let right_drag = div()
            .flex_1()
            .h_full()
            .flex()
            .items_center()
            .justify_between()
            .pl_6()
            .bg(palette.canvas)
            .window_control_area(WindowControlArea::Drag)
            .child(
                div()
                    .flex()
                    .items_center()
                    .gap_2p5()
                    .when(is_running, |el| {
                        el.child(status_dot("实时运行中", "success", palette))
                            .child(
                                div()
                                    .font_family(mono_font_family())
                                    .text_size(px(11.5))
                                    .text_color(palette.text_subtle)
                                    .child(db_str),
                            )
                    }),
            )
            .when(is_windows, |el| {
                el.child(
                    div()
                        .flex()
                        .items_center()
                        .h_full()
                        .child(
                            div()
                                .id("win-min")
                                .w(px(46.0))
                                .h_full()
                                .flex()
                                .items_center()
                                .justify_center()
                                .window_control_area(WindowControlArea::Min)
                                .hover(move |s| s.bg(palette.surface_hover))
                                .child(icon("minus", 12.0, palette.text_muted)),
                        )
                        .child(
                            div()
                                .id("win-max")
                                .w(px(46.0))
                                .h_full()
                                .flex()
                                .items_center()
                                .justify_center()
                                .window_control_area(WindowControlArea::Max)
                                .hover(move |s| s.bg(palette.surface_hover))
                                .child(icon(
                                    if maximized { "restore" } else { "maximize" },
                                    11.5,
                                    palette.text_muted,
                                )),
                        )
                        .child(
                            div()
                                .id("win-close")
                                .w(px(46.0))
                                .h_full()
                                .flex()
                                .items_center()
                                .justify_center()
                                .window_control_area(WindowControlArea::Close)
                                .text_color(palette.text_muted)
                                .hover(|s| s.bg(rgb(0xc42b1c)).text_color(rgb(0xffffff)))
                                .child(icon_inherited("close", 12.5)),
                        ),
                )
            });

        div()
            .w_full()
            .h(px(TITLEBAR_HEIGHT))
            .flex_none()
            .flex()
            .items_center()
            .border_b_1()
            .border_color(palette.border)
            .child(left_brand)
            .child(right_drag)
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
            rms_db,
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
                s.audio_level.rms_db,
            )
        };

        let palette = resolve_palette(&theme_pref, &accent_pref, window.appearance());
        let is_running = runtime_state == "running";
        let is_paused = runtime_state == "paused";
        let can_stop = matches!(
            runtime_state.as_str(),
            "starting" | "running" | "paused" | "stopping"
        );
        let state_label = match runtime_state.as_str() {
            "running" => "运行中",
            "paused" => "已暂停",
            "starting" => "准备中",
            "stopping" => "停止中",
            "error" => "需要检查",
            _ => "待机",
        };
        let state_tone = match runtime_state.as_str() {
            "running" => "success",
            "paused" | "starting" | "stopping" => "warning",
            "error" => "danger",
            _ => "neutral",
        };
        let mode_badge = match (translate_on, record_on) {
            (true, true) => "翻译 · 记录",
            (true, false) => "双语翻译",
            (false, true) => "识别 · 记录",
            (false, false) => "仅识别",
        };
        let custom_titlebar = cfg!(any(target_os = "windows", target_os = "macos"));

        // Navigation rail items with SVG icons and crisp active indicator bar
        let mut nav_list = div().flex().flex_col().gap_0p5();
        for (idx, (title, icon_name)) in NAV_ITEMS.iter().enumerate() {
            let active = idx == self.current_page;
            let has_dirty = dirty_set.contains(&idx);
            let fg = if active { palette.text } else { palette.text_muted };
            let ic_color = if active { palette.accent } else { palette.text_muted };

            nav_list = nav_list.child(
                div()
                    .id(("nav-item", idx))
                    .relative()
                    .flex()
                    .items_center()
                    .justify_between()
                    .px_2p5()
                    .h(px(34.0))
                    .rounded(px(7.0))
                    .bg(if active {
                        palette.surface
                    } else {
                        rgba(0x00000000)
                    })
                    .border_1()
                    .border_color(if active {
                        palette.border
                    } else {
                        rgba(0x00000000)
                    })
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
                    .when(active, |el| {
                        el.child(
                            div()
                                .absolute()
                                .left(px(0.0))
                                .top(px(8.0))
                                .w(px(3.0))
                                .h(px(16.0))
                                .rounded_r(px(2.0))
                                .bg(palette.accent),
                        )
                    })
                    .child(
                        div()
                            .flex()
                            .items_center()
                            .gap_2p5()
                            .child(icon(icon_name, 15.0, ic_color))
                            .child(
                                div()
                                    .text_size(px(13.0))
                                    .font_weight(if active {
                                        FontWeight::SEMIBOLD
                                    } else {
                                        FontWeight::NORMAL
                                    })
                                    .text_color(fg)
                                    .child(*title),
                            ),
                    )
                    .when(has_dirty, |this| {
                        this.child(
                            div()
                                .size(px(6.0))
                                .rounded(px(3.0))
                                .bg(palette.accent),
                        )
                    }),
            );
        }

        // Bottom live transport dock (always Secondary so page-level CTA stays the sole primary)
        let mut dock_actions = div().flex().items_center().gap_1p5().child(
            div().flex_1().child(button_with_icon(
                "dock-play",
                if is_running { "pause" } else { "play" },
                if is_running {
                    "暂停"
                } else if is_paused {
                    "继续"
                } else {
                    "开始"
                },
                ButtonVariant::Secondary,
                busy,
                palette,
                cx.listener(|this, _ev, _w, cx| {
                    this.store.read(cx).call("app.togglePause", None);
                }),
            )),
        );

        if can_stop {
            dock_actions = dock_actions.child(icon_button(
                "dock-stop",
                "stop",
                ButtonVariant::Secondary,
                busy,
                palette,
                cx.listener(|this, _ev, _w, cx| {
                    this.store.read(cx).call("app.stop", None);
                }),
            ));
        }

        dock_actions = dock_actions.child(icon_button(
            "dock-sub",
            "subtitles",
            if subtitle_visible {
                ButtonVariant::Active
            } else {
                ButtonVariant::Secondary
            },
            false,
            palette,
            cx.listener(|this, _ev, _w, cx| {
                this.store.read(cx).call("app.toggleSubtitles", None);
            }),
        ));

        let dock = div()
            .flex()
            .flex_col()
            .gap_2p5()
            .pt_3()
            .border_t_1()
            .border_color(palette.border)
            .child(
                div()
                    .flex()
                    .items_center()
                    .justify_between()
                    .px_1()
                    .child(status_dot(state_label, state_tone, palette))
                    .child(
                        div()
                            .text_size(px(11.5))
                            .text_color(palette.text_muted)
                            .child(mode_badge),
                    ),
            )
            .child(dock_actions);

        let mut sidebar_top = div().flex().flex_col().gap_2();
        if !custom_titlebar {
            sidebar_top = sidebar_top.child(
                div()
                    .flex()
                    .items_center()
                    .gap_2()
                    .px_2()
                    .pb_2()
                    .child(brand_mark(20.0, palette))
                    .child(
                        div()
                            .text_size(px(14.0))
                            .font_weight(FontWeight::BOLD)
                            .text_color(palette.text)
                            .child("LiveTrans"),
                    ),
            );
        }
        sidebar_top = sidebar_top.child(nav_list);

        let sidebar_width = if window.viewport_size().width < px(920.0) {
            174.0
        } else {
            SIDEBAR_WIDTH
        };
        let sidebar = div()
            .flex()
            .flex_col()
            .justify_between()
            .w(px(sidebar_width))
            .flex_none()
            .h_full()
            .p_3()
            .bg(palette.sidebar)
            .border_r_1()
            .border_color(palette.border)
            .child(sidebar_top)
            // Keep the sidebar mini-dock on secondary pages; Overview already hosts primary transport controls.
            .when(self.current_page != 0, |el| el.child(dock));

        // Active page content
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
            .min_h(px(0.0))
            .bg(palette.canvas);

        // Crash / notice banner
        if core_exited.is_some() {
            content_col = content_col.child(
                div()
                    .px_6()
                    .pt_4()
                    .flex()
                    .items_center()
                    .gap_2()
                    .child(div().flex_1().child(notice_banner(
                        "核心进程已退出，请点击重启恢复连接。",
                        true,
                        palette,
                        None,
                    )))
                    .child(button_with_icon(
                        "core-restart",
                        "refresh",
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
            content_col = content_col.child(div().px_6().pt_3().child(notice_banner(
                &notice,
                notice_err,
                palette,
                Some(Box::new(move |_ev, _w, cx| {
                    dismiss_store.read(cx).call("app.dismissNotice", None);
                })),
            )));
        }

        // Full-height fluid workspaces (Overview & Records) vs centered reading column (Settings)
        let is_fluid_workspace = self.current_page == 0 || self.current_page == 5;
        if is_fluid_workspace {
            content_col = content_col.child(
                div()
                    .flex_1()
                    .min_h(px(0.0))
                    .w_full()
                    .flex()
                    .flex_col()
                    .overflow_hidden()
                    .child(page_body),
            );
        } else {
            let scroll_handle = self.main_scroll.clone();
            let track_color = if palette.dark {
                rgba(0xffffff0c)
            } else {
                rgba(0x0f172a0d)
            };
            let thumb_color = if palette.dark {
                rgba(0xffffff64)
            } else {
                rgba(0x0f172a52)
            };
            let scrollbar_cue = div()
                .absolute()
                .top_0()
                .right_0()
                .bottom_0()
                .w(px(14.0))
                .child(
                    canvas(
                        |_bounds, _window, _cx| {},
                        move |bounds, _, window, _cx| {
                            let max_y: f32 = scroll_handle.max_offset().y.into();
                            if max_y <= 2.0 {
                                return;
                            }
                            let view_h: f32 = bounds.size.height.into();
                            if view_h <= 20.0 {
                                return;
                            }
                            let track_bounds = Bounds::new(
                                point(bounds.origin.x + px(4.0), bounds.origin.y + px(4.0)),
                                size(px(6.0), px(view_h - 8.0)),
                            );
                            window.paint_quad(fill(track_bounds, track_color).corner_radii(px(3.0)));

                            let total_h = view_h + max_y;
                            let thumb_h =
                                ((view_h / total_h) * (view_h - 12.0)).clamp(32.0, view_h - 12.0);
                            let offset_y: f32 = (-scroll_handle.offset().y).into();
                            let ratio = (offset_y / max_y).clamp(0.0, 1.0);
                            let track_travel = (view_h - 12.0 - thumb_h).max(0.0);
                            let top = bounds.origin.y + px(6.0 + ratio * track_travel);
                            let thumb_bounds = Bounds::new(
                                point(bounds.origin.x + px(4.0), top),
                                size(px(6.0), px(thumb_h)),
                            );
                            window.paint_quad(fill(thumb_bounds, thumb_color).corner_radii(px(3.0)));
                        },
                    )
                    .size_full(),
                );

            content_col = content_col.child(
                div()
                    .relative()
                    .flex_1()
                    .min_h(px(0.0))
                    .w_full()
                    .flex()
                    .flex_col()
                    .child(
                        div()
                            .id("main-scroll")
                            .flex_1()
                            .min_h(px(0.0))
                            .overflow_y_scroll()
                            .track_scroll(&self.main_scroll)
                            .px_8()
                            .py_6()
                            .flex()
                            .flex_col()
                            .items_center()
                            .child(
                                div()
                                    .flex_none()
                                    .w_full()
                                    .max_w(px(760.0))
                                    .pb_8()
                                    .child(page_body),
                            ),
                    )
                    .child(scrollbar_cue),
            );
        }

        // Sticky Apply / Discard bar when edits are staged
        if dirty {
            let shortcut_hint = if cfg!(target_os = "macos") {
                "⌘↩"
            } else {
                "Ctrl+Enter"
            };
            let count = dirty_set.len().max(1);
            content_col = content_col.child(
                div()
                    .flex_none()
                    .flex()
                    .items_center()
                    .justify_between()
                    .gap_3()
                    .px_6()
                    .py_2p5()
                    .bg(palette.surface)
                    .border_t_1()
                    .border_color(palette.border_strong)
                    .child(
                        div()
                            .flex()
                            .items_center()
                            .gap_2()
                            .child(div().size(px(7.0)).rounded(px(4.0)).bg(palette.accent))
                            .child(
                                div()
                                    .text_size(px(12.5))
                                    .font_weight(FontWeight::MEDIUM)
                                    .text_color(palette.text)
                                    .child(format!("{count} 处配置待应用")),
                            )
                            .child(
                                div()
                                    .font_family(mono_font_family())
                                    .text_size(px(11.0))
                                    .text_color(palette.text_subtle)
                                    .child(shortcut_hint),
                            ),
                    )
                    .child(
                        div()
                            .flex()
                            .items_center()
                            .gap_2()
                            .child(button(
                                "footer-discard",
                                "还原",
                                ButtonVariant::Quiet,
                                busy,
                                palette,
                                cx.listener(|this, _ev, _w, cx| {
                                    this.store.read(cx).call("app.discardSettings", None);
                                }),
                            ))
                            .child(button_with_icon(
                                "footer-apply",
                                "check",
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

        let body_row = div()
            .flex_1()
            .min_h(px(0.0))
            .w_full()
            .flex()
            .child(sidebar)
            .child(content_col);

        let mut root = div()
            .relative()
            .flex()
            .flex_col()
            .size_full()
            .font_family(ui_font_family())
            .bg(palette.canvas)
            .text_color(palette.text)
            .track_focus(&self.focus_handle)
            .on_key_down(cx.listener(Self::handle_key_down));

        if custom_titlebar {
            root = root.child(self.render_titlebar(
                palette,
                &runtime_state,
                rms_db,
                window.is_maximized(),
            ));
        }

        root = root.child(body_row);

        // OS-native Quit confirmation dialog
        if quit_open {
            let cancel_btn = button(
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
            );
            let confirm_btn = button(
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
            );
            let mut dialog_actions = div().flex().justify_end().gap_2().pt_2();
            if cfg!(target_os = "macos") {
                dialog_actions = dialog_actions.child(cancel_btn).child(confirm_btn);
            } else {
                dialog_actions = dialog_actions.child(confirm_btn).child(cancel_btn);
            }

            root = root.child(
                div()
                    .absolute()
                    .inset_0()
                    .bg(rgba(0x00000090))
                    .flex()
                    .items_center()
                    .justify_center()
                    .child(
                        div()
                            .w(px(380.0))
                            .p_5()
                            .rounded(px(12.0))
                            .bg(palette.surface)
                            .border_1()
                            .border_color(palette.border_strong)
                            .flex()
                            .flex_col()
                            .gap_2p5()
                            .child(
                                div()
                                    .text_size(px(15.0))
                                    .font_weight(FontWeight::SEMIBOLD)
                                    .text_color(palette.text)
                                    .child("还有未应用的修改"),
                            )
                            .child(
                                div()
                                    .text_size(px(12.5))
                                    .text_color(palette.text_muted)
                                    .child("直接退出将丢弃草稿修改，已生效的配置会保留。"),
                            )
                            .child(dialog_actions),
                    ),
            );
        }

        root
    }
}
