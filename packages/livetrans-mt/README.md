# livetrans-mt

Standalone real-time spoken translation package extracted from LiveTrans. It has zero dependency on `livetrans` or `livetrans-stt` and supports pure-local CTranslate2 models, OpenAI-compatible SSE endpoints (Ollama or cloud), glossary injection, and SOV clause-aware speculative draft translation.

## Components

- `LocalCT2Translator`: Pure-local CTranslate2 INT8 engine supporting causal spoken-MT models (`Hy-MT3-1.8B`, `Qwen`) and seq2seq models (`NLLB-200`, `OPUS`) with cooperative token-level cancellation and adaptive max length.
- `OpenAICompatTranslator`: Streaming SSE client for Ollama and OpenAI-compatible APIs with glossary prompts, reasoning-tag stripping, and ordered conversation history.
- `SpeculativeDraftTranslator` + `MonotonicDraftStabilizer`: Single-slot mid-sentence draft translator with Japanese/Korean SOV clause-boundary gating to suppress affirmative-to-negative polarity flips.
- `models`: Model catalog, discovery, atomic download, and directory management.

## Quick start

```python
from livetrans_mt import LocalCT2Translator

translator = LocalCT2Translator(model="auto", target_language="中文")
print(translator.translate("彼はその計画には賛成していないと思います。", source_language="ja"))
translator.close()
```

## CLI

```bash
livetrans-mt models
livetrans-mt translate "Hello everyone, welcome back to the stream." --to 中文
livetrans-mt translate "오늘 방송 와주셔서 진짜 감사합니다." --from ko --to 中文
```
