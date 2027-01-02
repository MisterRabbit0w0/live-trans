//! Typed mirror of Python `livetrans.app.server` snapshots, subtitles, records,
//! draft settings navigation, and dirty-page detection.
#![allow(dead_code)]
use std::collections::{HashMap, HashSet};

use serde::Deserialize;
use serde_json::{Map, Value};

#[derive(Debug, Clone, Default, Deserialize)]
pub struct Choice {
    #[serde(default)]
    pub label: String,
    #[serde(default)]
    pub value: String,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct AudioHints {
    #[serde(default)]
    pub system: String,
    #[serde(default)]
    pub app: String,
}

#[derive(Debug, Clone, Default, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct AppSnapshot {
    #[serde(default = "default_idle")]
    pub state: String,
    #[serde(default)]
    pub status_title: String,
    #[serde(default)]
    pub status_detail: String,
    #[serde(default)]
    pub busy: bool,
    #[serde(default)]
    pub recording: bool,
    #[serde(default)]
    pub translating: bool,
    #[serde(default = "default_true")]
    pub translate_enabled: bool,
    #[serde(default)]
    pub record_enabled: bool,
    #[serde(default)]
    pub subtitle_visible: bool,
    #[serde(default)]
    pub subtitle_click_through: bool,
    #[serde(default)]
    pub notice: String,
    #[serde(default)]
    pub notice_is_error: bool,
    #[serde(default)]
    pub committed: Value,
    #[serde(default)]
    pub source_label: String,
    #[serde(default)]
    pub model_label: String,
    #[serde(default)]
    pub source_language_label: String,
    #[serde(default)]
    pub translation_model_label: String,
    #[serde(default)]
    pub target_language_label: String,
    #[serde(default)]
    pub devices: Vec<Choice>,
    #[serde(default)]
    pub processes: Vec<Choice>,
    #[serde(default)]
    pub refreshing: bool,
    #[serde(default)]
    pub discovery_error: String,
    #[serde(default)]
    pub audio_hints: AudioHints,
}

#[derive(Debug, Clone, Default, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct SettingsSnapshot {
    #[serde(default)]
    pub draft: Value,
    #[serde(default)]
    pub errors: HashMap<String, String>,
    #[serde(default)]
    pub dirty: bool,
    #[serde(default)]
    pub target_languages: Vec<Choice>,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct InstalledModel {
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub size: String,
}

#[derive(Debug, Clone, Default, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct ModelsSnapshot {
    #[serde(default = "default_idle")]
    pub state: String,
    #[serde(default)]
    pub busy: bool,
    #[serde(default)]
    pub error: String,
    #[serde(default)]
    pub directory: String,
    #[serde(default = "default_true")]
    pub writable: bool,
    #[serde(default)]
    pub recommended: String,
    #[serde(default)]
    pub auto_model: String,
    #[serde(default)]
    pub installed: Vec<InstalledModel>,
    #[serde(default)]
    pub installed_names: Vec<String>,
    #[serde(default)]
    pub target: String,
    #[serde(default = "default_neg_one")]
    pub progress: f64,
    #[serde(default)]
    pub progress_text: String,
}

#[derive(Debug, Clone, Default, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct LocalTranslateModelItem {
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub label: String,
    #[serde(default)]
    pub tier: String,
    #[serde(default)]
    pub arch: String,
    #[serde(default)]
    pub size_hint: String,
    #[serde(default)]
    pub languages: String,
    #[serde(default)]
    pub installed: bool,
    #[serde(default)]
    pub installed_size: String,
    #[serde(default = "default_true")]
    pub downloadable: bool,
}

#[derive(Debug, Clone, Default, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct LocalTranslateModelsSnapshot {
    #[serde(default = "default_idle")]
    pub state: String,
    #[serde(default)]
    pub busy: bool,
    #[serde(default)]
    pub error: String,
    #[serde(default)]
    pub directory: String,
    #[serde(default = "default_true")]
    pub writable: bool,
    #[serde(default)]
    pub recommended: String,
    #[serde(default)]
    pub installed_names: Vec<String>,
    #[serde(default)]
    pub catalog: Vec<LocalTranslateModelItem>,
    #[serde(default)]
    pub target: String,
    #[serde(default = "default_neg_one")]
    pub progress: f64,
    #[serde(default)]
    pub progress_text: String,
}

#[derive(Debug, Clone, Default, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct CoreState {
    #[serde(default)]
    pub app: AppSnapshot,
    #[serde(default)]
    pub settings: SettingsSnapshot,
    #[serde(default)]
    pub models: ModelsSnapshot,
    #[serde(default)]
    pub translate_models: LocalTranslateModelsSnapshot,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct SubtitleRow {
    #[serde(default)]
    pub id: i64,
    #[serde(default)]
    pub original: String,
    #[serde(default)]
    pub translation: String,
    #[serde(default)]
    pub language: String,
    #[serde(default)]
    pub draft: bool,
    #[serde(default)]
    pub streaming: bool,
    #[serde(default)]
    pub unstable: String,
}

#[derive(Debug, Clone, Copy, Default)]
pub struct AudioLevel {
    pub rms_db: f64,
    pub vad_prob: f64,
    pub in_speech: bool,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct RecordItem {
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub stem: String,
    #[serde(default)]
    pub size: u64,
    #[serde(default)]
    pub size_label: String,
    #[serde(default)]
    pub modified: f64,
    #[serde(default)]
    pub date_str: String,
    #[serde(default)]
    pub utterances: usize,
    #[serde(default)]
    pub has_summary: bool,
    #[serde(default)]
    pub is_current: bool,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct RecordEntry {
    #[serde(default)]
    pub seq: i64,
    #[serde(default)]
    pub start: f64,
    #[serde(default)]
    pub end: f64,
    #[serde(default)]
    pub language: String,
    #[serde(default)]
    pub text: String,
    #[serde(default)]
    pub translation: String,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct SummaryRecord {
    #[serde(default)]
    pub content: String,
    #[serde(default)]
    pub mode: String,
    #[serde(default)]
    pub model: String,
    #[serde(default)]
    pub created_at: f64,
    #[serde(default)]
    pub utterance_count: usize,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct RecordDetail {
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub stem: String,
    #[serde(default)]
    pub entries: Vec<RecordEntry>,
    #[serde(default)]
    pub summary: Option<SummaryRecord>,
    #[serde(default)]
    pub summaries: HashMap<String, SummaryRecord>,
    #[serde(default)]
    pub size_label: String,
    #[serde(default)]
    pub date_str: String,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct TranslateTestResult {
    #[serde(default)]
    pub ok: bool,
    #[serde(default)]
    pub latency_ms: f64,
    #[serde(default)]
    pub sample: String,
    #[serde(default)]
    pub error_kind: String,
    #[serde(default)]
    pub message: String,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct TranslateModelsResult {
    #[serde(default)]
    pub ok: bool,
    #[serde(default)]
    pub models: Vec<String>,
    #[serde(default)]
    pub latency_ms: f64,
    #[serde(default)]
    pub message: String,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct ExportResult {
    #[serde(default)]
    pub filename: String,
    #[serde(default)]
    pub content: String,
    #[serde(default)]
    pub format: String,
}

fn default_idle() -> String {
    "idle".to_string()
}

fn default_true() -> bool {
    true
}

fn default_neg_one() -> f64 {
    -1.0
}

// ----- Draft / Committed JSON path helpers -----

pub fn read_path<'a>(root: &'a Value, path: &str) -> Option<&'a Value> {
    let mut node = root;
    for key in path.split('.') {
        node = node.as_object()?.get(key)?;
    }
    Some(node)
}

pub fn read_string(root: &Value, path: &str) -> String {
    match read_path(root, path) {
        Some(Value::String(s)) => s.clone(),
        Some(Value::Number(n)) => n.to_string(),
        Some(Value::Bool(b)) => b.to_string(),
        _ => String::new(),
    }
}

pub fn read_bool(root: &Value, path: &str, fallback: bool) -> bool {
    read_path(root, path)
        .and_then(Value::as_bool)
        .unwrap_or(fallback)
}

pub fn read_f64(root: &Value, path: &str, fallback: f64) -> f64 {
    read_path(root, path)
        .and_then(Value::as_f64)
        .unwrap_or(fallback)
}

pub fn write_path(root: &mut Value, path: &str, value: Value) {
    let parts: Vec<&str> = path.split('.').collect();
    if parts.is_empty() {
        return;
    }
    let mut node = root;
    for &key in &parts[..parts.len() - 1] {
        if !node.is_object() {
            *node = Value::Object(Map::new());
        }
        node = node
            .as_object_mut()
            .unwrap()
            .entry(key.to_string())
            .or_insert_with(|| Value::Object(Map::new()));
    }
    if let Some(obj) = node.as_object_mut() {
        obj.insert(parts[parts.len() - 1].to_string(), value);
    }
}

/// Maps a validation-failed or dirty path to its owning sidebar page index.
pub fn page_for_path(path: &str) -> usize {
    if path.starts_with("audio_") && !path.starts_with("audio_gain_") {
        return 1;
    }
    if path.starts_with("asr.") || path.starts_with("vad_") || path.starts_with("audio_gain_") {
        return 2;
    }
    if path.starts_with("translate.") {
        return 3;
    }
    if path.starts_with("subtitle.") {
        return 4;
    }
    if path.starts_with("record.") {
        return 6;
    }
    6
}

/// Whether the failing field lives inside the ASR collapsible advanced section.
pub fn needs_advanced(path: &str) -> bool {
    path.starts_with("vad_")
        || path.starts_with("audio_gain_")
        || matches!(
            path,
            "asr.device" | "asr.runtime" | "asr.live_draft" | "asr.hotwords"
        )
}

fn is_secret_path(path: &str) -> bool {
    matches!(path, "asr.cloud_api_key" | "translate.api_key")
}

/// Returns sidebar page indices containing unsaved differences between draft and committed.
pub fn dirty_pages(draft: &Value, committed: &Value) -> HashSet<usize> {
    let mut pages = HashSet::new();
    let (Some(d), Some(c)) = (draft.as_object(), committed.as_object()) else {
        return pages;
    };

    fn walk(
        d: &Map<String, Value>,
        c: &Map<String, Value>,
        prefix: &str,
        pages: &mut HashSet<usize>,
    ) {
        let mut keys: HashSet<&str> = d.keys().map(String::as_str).collect();
        keys.extend(c.keys().map(String::as_str));
        for key in keys {
            let full = if prefix.is_empty() {
                key.to_string()
            } else {
                format!("{prefix}.{key}")
            };
            if is_secret_path(&full) {
                continue;
            }
            match (d.get(key), c.get(key)) {
                (Some(Value::Object(do_)), Some(Value::Object(co_))) => {
                    walk(do_, co_, &full, pages);
                }
                (dv, cv) if dv != cv => {
                    pages.insert(page_for_path(&full));
                }
                _ => {}
            }
        }
    }

    walk(d, c, "", &mut pages);
    pages
}

/// Format relative elapsed seconds as `MM:SS` or `HH:MM:SS`.
pub fn format_rel_time(seconds: f64) -> String {
    let total = seconds.max(0.0).floor() as u64;
    let h = total / 3600;
    let m = (total % 3600) / 60;
    let s = total % 60;
    if h > 0 {
        format!("{h:02}:{m:02}:{s:02}")
    } else {
        format!("{m:02}:{s:02}")
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn dirty_pages_skips_secrets_and_maps_sections() {
        let committed = json!({
            "audio_source_mode": "system",
            "asr": { "model": "auto", "language": "ja" },
            "translate": { "backend": "local", "target_language": "中文" },
            "subtitle": { "font_size": 22 }
        });
        let mut draft = committed.clone();
        write_path(&mut draft, "asr.cloud_api_key", json!("secret-val"));
        write_path(&mut draft, "translate.api_key", json!("secret-val"));
        assert!(dirty_pages(&draft, &committed).is_empty());

        write_path(&mut draft, "asr.language", json!("ko"));
        write_path(&mut draft, "subtitle.font_size", json!(26));
        let pages = dirty_pages(&draft, &committed);
        assert!(pages.contains(&2));
        assert!(pages.contains(&4));
        assert!(!pages.contains(&3));
    }

    #[test]
    fn page_mapping_matches_desktop_contract() {
        assert_eq!(page_for_path("audio_device"), 1);
        assert_eq!(page_for_path("audio_gain_enabled"), 2);
        assert_eq!(page_for_path("vad_silence_ms"), 2);
        assert_eq!(page_for_path("asr.model"), 2);
        assert_eq!(page_for_path("translate.backend"), 3);
        assert_eq!(page_for_path("subtitle.opacity"), 4);
        assert_eq!(page_for_path("record.enabled"), 6);
        assert!(needs_advanced("vad_threshold"));
        assert!(needs_advanced("asr.hotwords"));
        assert!(!needs_advanced("asr.model"));
    }

    #[test]
    fn snapshot_fixture_deserializes_cleanly() {
        let fixture = include_str!("../../desktop/src/lib/fixtures/snapshot.json");
        let parsed: Value = serde_json::from_str(fixture).expect("valid fixture JSON");
        let state: CoreState =
            serde_json::from_value(parsed["state"].clone()).expect("deserializes CoreState");
        assert_eq!(state.app.state, "idle");
        assert_eq!(state.settings.target_languages.len(), 19);
        assert_eq!(state.translate_models.catalog.len(), 5);
        assert_eq!(read_f64(&state.settings.draft, "subtitle.font_size", 0.0), 22.0);
    }
}
