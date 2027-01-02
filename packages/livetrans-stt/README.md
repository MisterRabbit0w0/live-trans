# livetrans-stt

Standalone speech-to-text package extracted from LiveTrans. It has zero dependency on `livetrans` or `livetrans-mt` and runs on `numpy`, `onnxruntime`, `faster-whisper`, and `httpx` without PyTorch.

## Engines

- `ZipformerTransducerEngine`: 2026 X-ASR Zipformer2 offline and 480ms cache-streaming models (`x-asr-zh-en`, `x-asr-zh-en-streaming`).
- `ParakeetTdtEngine`: NVIDIA Parakeet TDT v3 for English and 24 European languages (`parakeet-tdt-0.6b-v3`), plus DeNA Parakeet Dialogue TDT for conversational Japanese (`parakeet-ja-dialogue`).
- `SenseVoiceEngine`: Multi-language pure-ONNX engine covering Chinese, English, Japanese, Korean, and Cantonese (`sensevoice-small`, #1 pure-ONNX Korean accuracy at 0.92% CER).
- `WhisperEngine`: CTranslate2 Whisper with single-pass auto-language detection, 2-strike hysteresis, and hallucination gating (`kotoba-whisper-v2`, `whisper-turbo-ko`, `large-v3-turbo`, `small`, etc.).
- `StreamingOnnxEngine`: Generic streaming CTC and Moonshine ONNX runtime.
- `CloudWhisper`: OpenAI-compatible `/audio/transcriptions` client.

## Quick start

```python
from livetrans_stt import load_engine, transcribe_wav

engine = load_engine("auto", device="cpu", cuda=False, language="ja")
result = transcribe_wav(engine, "sample.wav", language="ja")
print(result.language, result.text)
```

## CLI

```bash
livetrans-stt models --lang ja --device cpu
livetrans-stt download parakeet-ja-dialogue
livetrans-stt transcribe sample.wav --lang ja --device cpu
```
