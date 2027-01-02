//! Shared reactive GPUI `AppStore` entity bridging Python core JSON-RPC snapshots,
//! live subtitles, audio levels, and shell actions across both windows.
use std::sync::Arc;

use gpui::{Context, EventEmitter};
use serde_json::{json, Value};

use crate::core::{Core, CoreMessage};
use crate::state::{write_path, AudioLevel, CoreState, SubtitleRow};

#[derive(Debug, Clone)]
pub enum StoreEvent {
    ValidationFailed { path: String },
    ShowControlCenter,
    SyncShell {
        state: String,
        busy: bool,
        subtitle_visible: bool,
        click_through: bool,
        subtitle_opacity: f64,
        subtitle_width: f64,
        subtitle_font_size: f64,
        subtitle_max_lines: usize,
        subtitle_show_original: bool,
    },
    SummaryEvent {
        name: String,
        payload: Value,
    },
    QuitReady,
}

pub struct AppStore {
    pub core: Arc<Core>,
    pub state: CoreState,
    pub subtitles: Vec<SubtitleRow>,
    pub audio_level: AudioLevel,
    pub core_exited: Option<Option<i32>>,
    pub quit_confirm_open: bool,
}

impl EventEmitter<StoreEvent> for AppStore {}

impl AppStore {
    pub fn new(core: Arc<Core>) -> Self {
        Self {
            core,
            state: CoreState::default(),
            subtitles: Vec::new(),
            audio_level: AudioLevel::default(),
            core_exited: None,
            quit_confirm_open: false,
        }
    }

    pub fn call(&self, method: &'static str, params: Option<Value>) {
        self.core.call_detached(method, params);
    }

    pub fn set_setting(&mut self, path: &str, value: Value, cx: &mut Context<Self>) {
        write_path(&mut self.state.settings.draft, path, value.clone());
        self.state.settings.dirty = true;
        self.core
            .call_detached("settings.set", Some(json!({ "path": path, "value": value })));
        cx.notify();
    }

    pub fn apply_snapshot(&mut self, snap: Value, cx: &mut Context<Self>) {
        if let Some(state_val) = snap.get("state") {
            if let Ok(parsed) = serde_json::from_value::<CoreState>(state_val.clone()) {
                self.state = parsed;
            }
        }
        if let Some(subs_val) = snap.get("subtitles") {
            if let Ok(parsed) = serde_json::from_value::<Vec<SubtitleRow>>(subs_val.clone()) {
                self.subtitles = parsed;
            }
        }
        self.core_exited = None;
        self.emit_shell_sync(cx);
        cx.notify();
    }

    fn emit_shell_sync(&self, cx: &mut Context<Self>) {
        let c = &self.state.app.committed;
        let opacity = crate::state::read_f64(c, "subtitle.opacity", 0.75);
        let width = crate::state::read_f64(c, "subtitle.width", 900.0);
        let font_size = crate::state::read_f64(c, "subtitle.font_size", 22.0);
        let max_lines = (crate::state::read_f64(c, "subtitle.max_lines", 3.0).round() as usize)
            .clamp(1, 10);
        let show_original = crate::state::read_bool(c, "subtitle.show_original", true);
        cx.emit(StoreEvent::SyncShell {
            state: self.state.app.state.clone(),
            busy: self.state.app.busy,
            subtitle_visible: self.state.app.subtitle_visible,
            click_through: self.state.app.subtitle_click_through,
            subtitle_opacity: opacity,
            subtitle_width: width,
            subtitle_font_size: font_size,
            subtitle_max_lines: max_lines,
            subtitle_show_original: show_original,
        });
    }

    pub fn apply_message(&mut self, msg: CoreMessage, cx: &mut Context<Self>) {
        match msg {
            CoreMessage::State(val) => {
                if let Ok(parsed) = serde_json::from_value::<CoreState>(val) {
                    if parsed.app.state != "running" {
                        self.audio_level = AudioLevel {
                            rms_db: -60.0,
                            vad_prob: 0.0,
                            in_speech: false,
                        };
                    }
                    self.state = parsed;
                    self.core_exited = None;
                    self.emit_shell_sync(cx);
                    cx.notify();
                }
            }
            CoreMessage::Subtitles(val) => {
                if let Some(entries) = val.get("entries") {
                    if let Ok(rows) = serde_json::from_value::<Vec<SubtitleRow>>(entries.clone()) {
                        self.subtitles = rows;
                        cx.notify();
                    }
                }
            }
            CoreMessage::Event { name, payload } => match name.as_str() {
                "audioLevel" => {
                    self.audio_level = AudioLevel {
                        rms_db: payload
                            .get("rms_db")
                            .and_then(Value::as_f64)
                            .unwrap_or(-60.0),
                        vad_prob: payload
                            .get("vad_prob")
                            .and_then(Value::as_f64)
                            .unwrap_or(0.0),
                        in_speech: payload
                            .get("in_speech")
                            .and_then(Value::as_bool)
                            .unwrap_or(false),
                    };
                    cx.notify();
                }
                "quitConfirmationRequested" => {
                    self.quit_confirm_open = true;
                    cx.emit(StoreEvent::ShowControlCenter);
                    cx.notify();
                }
                "validationFailed" => {
                    let path = payload
                        .get("path")
                        .and_then(Value::as_str)
                        .unwrap_or_default()
                        .to_string();
                    cx.emit(StoreEvent::ValidationFailed { path });
                    cx.notify();
                }
                "showRequested" => {
                    cx.emit(StoreEvent::ShowControlCenter);
                }
                "quitReady" => {
                    cx.emit(StoreEvent::QuitReady);
                }
                other if other.starts_with("summary") || other.starts_with("record") => {
                    cx.emit(StoreEvent::SummaryEvent { name, payload });
                }
                _ => {}
            },
            CoreMessage::Exited { code } => {
                self.core_exited = Some(code);
                self.state.app.subtitle_visible = false;
                self.emit_shell_sync(cx);
                cx.notify();
            }
        }
    }
}
