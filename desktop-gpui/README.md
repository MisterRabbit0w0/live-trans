# LiveTrans GPUI Native Desktop Shell

Pure-Rust GPU-accelerated desktop frontend for LiveTrans built on Zed's `gpui` (`0.3.0`), replacing the Tauri WebView shell without modifying the Python STT/MT core (`livetrans.app.server`).

## Architecture

- `src/core.rs`: NDJSON-RPC 2.0 stdio bridge to `livetrans.app` (dev `.venv`) or frozen `livetrans-core` (release).
- `src/state.rs` & `src/store.rs`: Typed mirror of `CoreState`, `SubtitleRow`, `AudioLevel`, `RecordDetail`, dirty-page detection, and reactive `AppStore`.
- `src/platform.rs`: Cross-platform native overlay hooks (Windows `WS_EX_TOPMOST | WS_EX_TRANSPARENT` + DWM rounded corners, macOS `NSFloatingWindowLevel` + `ignoresMouseEvents`, Linux transparent `WindowKind::PopUp`) and Windows/macOS system tray (`tray-icon`).
- `src/app_view.rs` & `src/pages/`: Control Center with all 7 pages (Overview, Audio, ASR, Translation, Subtitle, Records & AI Summary, General), sticky Apply/Discard bar, and quit confirmation modal.
- `src/overlay_view.rs`: Transparent always-on-top bilingual subtitle overlay with hover pill toolbar, drag-to-move, and `Ctrl + ScrollWheel` font resizing.

## Build and Run

```bash
cd desktop-gpui

# Development (uses repo .venv Python core)
cargo run

# Preview mode with simulated audio and subtitles (no mic/models required)
LIVETRANS_PREVIEW=1 cargo run

# Unit tests
cargo test

# Release build
cargo build --release
```
