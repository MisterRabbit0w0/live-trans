<div align="center">

# LiveTrans

[中文](README.md) | **English**

Real-time bilingual floating subtitles for foreign-language livestreams, raw videos, online classes and meetings, with AI meeting notes.

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Release](https://img.shields.io/github/v/release/MisterRabbit0w0/live-trans?include_prereleases)](https://github.com/MisterRabbit0w0/live-trans/releases)
[![Platform](https://img.shields.io/badge/platform-Windows%20x64-0078d4.svg)](#install)
[![Tauri v2](https://img.shields.io/badge/Tauri-v2-orange.svg)](https://tauri.app/)
[![Svelte 5](https://img.shields.io/badge/Svelte-5-ff3e00.svg)](https://svelte.dev/)

<!-- Screenshot slot: docs/assets/overlay.png — see docs/assets/README.md -->

</div>

LiveTrans captures system audio, segments speech with clause-aware streaming VAD, transcribes locally with pure-ONNX **SenseVoice-Small** (~30–80 ms on CPU for ZH/EN/JA/KO/YUE) or **faster-whisper**, streams live drafts and SSE translations, and floats bilingual subtitles over any window with optional **mouse click-through**. With recording on, browse a timestamped transcript afterwards and generate AI meeting notes in one click.

> The UI is currently Chinese only. Labels below are given as「中文」(English).

---

## Features

- **System-wide audio capture**: works with any app — livestream clients, meeting software, video players. On Windows, capture the whole system or a single app.
- **Dual-engine ultra-low-latency local ASR (zero new native dependencies)**:
  - **SenseVoice-Small (recommended CPU default)**: runs directly on the bundled `onnxruntime` with no 30-second padding tax (**30–80 ms** per utterance on CPU), native `<|BGM|>` / `<|nospeech|>` hallucination gating, and live in-speech draft captions;
  - **faster-whisper (99 languages / GPU)**: isolated worker process with single-pass `auto` language detection, 2-strike language hysteresis, hallucination gating, hotwords prompt, and NVIDIA CUDA / Apple Silicon MPS acceleration.
- **SSE streaming translation with ordered context**: dual-worker concurrency prevents head-of-line blocking, streams tokens live to the overlay, maintains monotonic history ordering with in-flight predecessor hints, and retries transient errors automatically.
- **Livestream-ready overlay**: always-on-top bilingual subtitles with live draft styling and **mouse click-through** (one-click lock from overlay or unlock anytime from the system tray).
- **Four run modes**, hot-swappable while running without restarting the speech engine (see [Choosing a mode](#choosing-a-mode)).
- **AI meeting notes**: topic and core message, per-topic highlights, key decisions and action items. Full or brief (<200 characters) versions, exportable as Markdown.
- **Lightweight shell**: Tauri v2 + Svelte 5, lives in the system tray.

<!-- Screenshot slots: docs/assets/main-window.png, docs/assets/records.png -->

## Install

Download from [Releases](https://github.com/MisterRabbit0w0/live-trans/releases):

| File | Description |
|---|---|
| `LiveTrans-x.y.z-windows-x64-setup.exe` | Installer (NSIS) with Start menu entry and uninstaller |
| `LiveTrans-x.y.z-windows-x64-portable.zip` | Portable, unzip and run |
| `SHA256SUMS.txt` | Checksums to verify your download |

- Installer and portable builds share settings in `%APPDATA%\livetrans`.
- Release builds are CPU only. For NVIDIA GPU acceleration, [run from source](#development) with `.[cuda]`.
- Binaries are unsigned; Windows SmartScreen may warn on first launch — choose "More info → Run anyway".
- The single-file `standalone.exe` from 0.1.0 is no longer shipped since 0.2.0.

> **Platforms**: Windows 10/11 x64 is the only official release target. macOS (ScreenCaptureKit) and Linux (PulseAudio / PipeWire) capture backends exist in source but are experimental and not release-tested.

## Quick start

1. **Download a speech model** (local recognition only): open「语音识别」(Speech recognition) and click download in the model panel (a few hundred MB and up; needs access to Hugging Face). Models are not bundled. Skip this if you only use cloud transcription.
2. **Set up translation**: in「翻译」(Translation), fill in Base URL, API key and model, and pick a target language (see [Translation](#translation)).
3. **Pick an audio source** in「声音来源」(Audio source): whole system or a specific app.
4. **Turn on recording if you want notes**: enable「保存翻译记录」(Save transcripts) in「通用」(General). It is off by default; without it nothing is saved and Records & notes stays empty.
5. **Go**: click「应用设置」(Apply, `Ctrl + Enter`), start from「概览」(Overview), and the overlay appears.
6. **Afterwards**: open「记录与纪要」(Records & notes) to generate and export notes. Sessions recorded with translation on are bilingual; mode 3 records contain the original text only.

<!-- Demo GIF slot: docs/assets/quickstart.gif -->

## Choosing a mode

| Use case | Mode | What it does |
|---|---|---|
| International meetings, keep a record | 1 · Translate + record | Live bilingual subtitles, saved line by line |
| Livestreams / raw videos | 2 · Translate only | Subtitles only, no session transcript saved |
| Meeting minutes without spending tokens | 3 · Record only | No translation API calls while transcribing; large original-language subtitles |
| Plain dictation | 4 · Original subtitles | Original-language captions only, no translation or recording |

## Recognition and translation

### Speech recognition

- **Local recognition (default)**. The「自动」(Auto) setting picks by hardware and source language:
  - **No NVIDIA GPU (CPU release default)**: recommends `sensevoice-small` (pure-ONNX int8, ~240 MB, ZH/EN/JA/KO/YUE; automatically falls back to Whisper `small` CPU int8 when an unsupported language such as German/French/Russian is explicitly selected)
  - ≥ 5000 MB VRAM: `large-v3-turbo` (CUDA float16)
  - 2000–4999 MB VRAM: `small` (CUDA float16)
  - Apple Silicon source installs can optionally choose `Apple Silicon · MPS` in Advanced Options
- **Live draft captions**: enabled by default on fast engines (SenseVoice / CUDA / MPS), showing tentative italic original text while speaking before locking the final line and streaming its translation (drafts are never written to `.jsonl` transcripts).
- **Hotwords / terminology prompt**: optional names or domain terms in Advanced Options for Whisper / cloud transcription.
- **Cloud transcription**: any OpenAI-compatible `/audio/transcriptions` endpoint. **Audio is sent to that service.**

### Translation

Both local and cloud use the OpenAI-compatible API — only Base URL / key / model differ.

- **SSE streaming, ordered context & retry**: streams tokens live (`stream: true`), keeps a 3-turn ordered bilingual context window with in-flight predecessor source hints to prevent concurrent context races, and automatically retries transient network errors once.
- **Local Ollama (default, free, offline)**: install [Ollama](https://ollama.com/), run `ollama pull qwen2.5:7b-instruct` (or `qwen3.5` / `qwen2.5:3b-instruct`). The defaults work as-is: Base URL `http://localhost:11434/v1`, key `ollama`.
- **Cloud**:

| Provider | Base URL | Example model |
|---|---|---|
| DeepSeek | `https://api.deepseek.com/v1` | `deepseek-chat` |
| Groq (free tier) | `https://api.groq.com/openai/v1` | `llama-3.3-70b-versatile` |
| OpenAI | `https://api.openai.com/v1` | `gpt-4o-mini` |

19 built-in target languages. AI meeting notes reuse the same endpoint.

## Overlay and shortcuts

- **Move**: drag any non-text area of the overlay.
- **Click-through**: lock click-through from the overlay toolbar,「字幕外观」(Subtitle appearance), or the system tray menu so mouse clicks pass directly to videos/streams underneath. Unlock dragging anytime from the tray menu or Control Center.
- **Font size**: `Ctrl + mouse wheel` over the subtitles. More options in「字幕外观」(Subtitle appearance): show original, lines on screen, background opacity, width.
- **Always on top**.
- **Control center**: `Ctrl + Enter` applies settings, `Ctrl + Q` quits and releases the model process.
- **Tray**: closing the control center hides it to the tray; left-click the icon to reopen. The tray menu starts/stops translation, toggles subtitles, locks/unlocks click-through, or quits.

## Benchmarks (CPU 1× real-time replay)

Measured on Apple M2 (CPU only, no discrete GPU) over real 16 kHz human speech (46s continuous monologue + 47s rapid low-volume turns) and a 30s pure non-speech BGM trap with calibrated local Ollama 7B latency (0.65s TTFT / 22 tok/s). Reproduce the local VAD + ASR latency, RTF, live draft, and non-speech hallucination gate benchmarks on your own machine with `scripts/bench_pipeline.py`:

| Metric (default `language="auto"`) | v0.2.0 (`whisper small` CPU) | v0.3 (`sensevoice-small` ONNX + Draft + SSE) | Delta |
|---|---:|---:|---:|
| Continuous speech onset → 1st text p50 / p95 | 10.59s / 10.74s | **1.34s / 1.89s** | **-87% / -82%** |
| Continuous speech end → 1st translated token p50 / p95 | 4.66s / 5.72s | **1.34s / 1.91s** | **-71% / -67%** |
| Rapid turns onset → 1st text p50 / p95 | 3.49s / 6.94s | **0.97s / 1.01s** | **-72% / -85%** |
| Direct non-speech hallucination rate | 5/6 (83%) | **0/6 (0%)** | **Eliminated** |
| Mean CPU / Peak RSS | 186% / 965 MB | **99% / 416 MB** | **-47% / -57%** |
| 17.4-min continuous soak (320 finals + 872 drafts) | — | **57.5s compute (`RTF 0.055`), -2.5% RSS drift** | Zero drops |

```powershell
python scripts/bench_pipeline.py --wav your_16k_mono.wav --model sensevoice-small --realtime
python scripts/bench_pipeline.py --synthetic-nonspeech --model sensevoice-small
```

## Troubleshooting

| Symptom | Check |
|---|---|
| No subtitles | Correct audio source? Volume too low (below -60 dBFS the auto gain stops amplifying — raise the source volume, or lower「触发灵敏度 (VAD 阈值)」(VAD threshold) in Speech recognition)? Local model downloaded? |
| Per-app capture misses audio | Process Loopback works best on Windows 11 / Build 20348+ |
| High latency | Use a smaller model or a faster translation endpoint |
| Bad translations | Check the target language; try a stronger model |
| Anything else | 「通用」(General) →「打开日志目录」(Open log folder), attach logs to an [issue](https://github.com/MisterRabbit0w0/live-trans/issues) — check them for secrets first |

## Privacy

- Audio capture, VAD and local recognition never leave your machine.
- What goes out depends only on your settings:
  - **Translation / notes**: recognized text goes to your configured endpoint (local Ollama by default).
  - **Cloud transcription**: if selected, audio goes to that service.
  - **Model download**: contacts Hugging Face.
- With local recognition + local Ollama, everyday use needs no internet.
- API keys are stored in plain text in your local config (`%APPDATA%\livetrans`) and only passed between local processes; they are never uploaded anywhere except the endpoint you configured. No telemetry.

## Development

Requires Python 3.10+, Rust 1.92+, Node.js 22.12+ (24 recommended, same as CI).

```powershell
git clone https://github.com/MisterRabbit0w0/live-trans.git
cd live-trans
python -m venv .venv
.venv\Scripts\activate
pip install -e ".[cuda]"   # or: pip install -e .  (CPU / cloud only)

cd desktop
npm ci
npm run tauri:dev          # or double-click start.bat in the repo root
```

- Architecture and layout: [docs/architecture.md](docs/architecture.md) (Chinese)
- Building release packages and the release process: [docs/releasing.md](docs/releasing.md) (Chinese)
- Contributing: [CONTRIBUTING.md](CONTRIBUTING.md)

```powershell
pip install ruff==0.15.17   # same version as CI
python -m unittest discover -s tests -v
npm test --prefix desktop
npm run check --prefix desktop
cargo test --locked --manifest-path desktop/src-tauri/Cargo.toml
ruff check .
```

## License

[MIT](LICENSE). Third-party components are under their own licenses — see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
