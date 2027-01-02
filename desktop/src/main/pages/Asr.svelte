<script lang="ts">
  import Button from "../../lib/components/Button.svelte";
  import GlassPanel from "../../lib/components/GlassPanel.svelte";
  import NumberField from "../../lib/components/NumberField.svelte";
  import PageHeading from "../../lib/components/PageHeading.svelte";
  import Select from "../../lib/components/Select.svelte";
  import TextField from "../../lib/components/TextField.svelte";
  import ToggleField from "../../lib/components/ToggleField.svelte";
  import { readNumber, readString, setValue } from "../../lib/settings";
  import ModelPanel from "./ModelPanel.svelte";

  interface Props {
    advanced?: boolean;
  }
  let { advanced = $bindable(false) }: Props = $props();

  const backend = $derived(readString("asr.backend"));
  const local = $derived(backend === "local");
  const selectedLanguage = $derived(readString("asr.language").trim() || "auto");
  const selectedModel = $derived(readString("asr.model").trim());
  const selectedDevice = $derived(readString("asr.device").trim() || "auto");
  const SENSEVOICE_LANGS = new Set(["auto", "zh", "en", "ja", "ko", "yue"]);
  const XASR_LANGS = new Set(["auto", "zh", "en"]);
  const PARAKEET_LANGS = new Set([
    "auto", "en", "ru", "es", "fr", "de",
  ]);
  const loweredModel = $derived(selectedModel.toLowerCase());
  const sensevoiceLangMismatch = $derived(
    local &&
      (loweredModel === "sensevoice-small" ||
        loweredModel.includes("sensevoice") ||
        loweredModel.includes("sense-voice")) &&
      !SENSEVOICE_LANGS.has(selectedLanguage),
  );
  const xasrLangMismatch = $derived(
    local &&
      (loweredModel === "x-asr-zh-en" ||
        loweredModel === "x-asr-zh-en-streaming" ||
        loweredModel.includes("x-asr")) &&
      !XASR_LANGS.has(selectedLanguage),
  );
  const parakeetEuLangMismatch = $derived(
    local &&
      loweredModel.includes("parakeet") &&
      !loweredModel.includes("ja") &&
      !PARAKEET_LANGS.has(selectedLanguage),
  );
  const jaOnlyLangMismatch = $derived(
    local &&
      (loweredModel === "parakeet-ja-dialogue" ||
        (loweredModel.includes("parakeet") && loweredModel.includes("ja")) ||
        loweredModel.includes("kotoba")) &&
      selectedLanguage !== "ja" &&
      selectedLanguage !== "auto",
  );
  const koOnlyLangMismatch = $derived(
    local &&
      (loweredModel === "whisper-turbo-ko" ||
        loweredModel.includes("turbo-ko") ||
        loweredModel.includes("korean")) &&
      selectedLanguage !== "ko" &&
      selectedLanguage !== "auto",
  );

  const isMac =
    typeof navigator !== "undefined" && /Mac/i.test(navigator.userAgent);

  const BACKEND_OPTIONS = [
    { label: "本地识别", value: "local" },
    { label: "云端识别 · OpenAI 兼容", value: "cloud" },
  ];
  const LANGUAGE_OPTIONS = [
    { label: "自动检测", value: "auto" },
    { label: "英语", value: "en" },
    { label: "日语", value: "ja" },
    { label: "韩语", value: "ko" },
    { label: "中文", value: "zh" },
    { label: "粤语", value: "yue" },
    { label: "俄语", value: "ru" },
    { label: "西班牙语", value: "es" },
    { label: "法语", value: "fr" },
    { label: "德语", value: "de" },
  ];
  const MODEL_OPTIONS = [
    { label: "自动选择", value: "auto" },
    {
      label: "X-ASR Zipformer2 (2026) · 极速中英混说 + 标点（168 MB）",
      value: "x-asr-zh-en",
    },
    {
      label: "X-ASR 流式 480ms (2026) · O(1) 缓存流式中英",
      value: "x-asr-zh-en-streaming",
    },
    {
      label: "Parakeet TDT v3 (2026) · 顶配英语 / 25 门欧洲语",
      value: "parakeet-tdt-0.6b-v3",
    },
    {
      label: "Parakeet 日语对话 TDT · 日语 CPU/Mac 顶配（抗噪 + 标点）",
      value: "parakeet-ja-dialogue",
    },
    {
      label: "Kotoba-Whisper v2 · 日语独显顶配（6.3x 提速）",
      value: "kotoba-whisper-v2",
    },
    {
      label: "Whisper Turbo 韩语微调 · 韩语独显顶配",
      value: "whisper-turbo-ko",
    },
    {
      label: "SenseVoice Small · 多语轻量（韩语 CPU/Mac 顶配 · 中英日韩粤）",
      value: "sensevoice-small",
    },
    { label: "large-v3-turbo", value: "large-v3-turbo" },
    { label: "large-v3", value: "large-v3" },
    { label: "medium", value: "medium" },
    { label: "small", value: "small" },
    { label: "base", value: "base" },
  ];

  const deviceOptions = $derived([
    { label: "自动", value: "auto" },
    { label: "NVIDIA GPU · CUDA", value: "cuda" },
    ...(isMac || selectedDevice === "mps"
      ? [{ label: "Apple Silicon · CoreML / Accelerate（仅 macOS）", value: "mps" }]
      : []),
    { label: "CPU", value: "cpu" },
  ]);

  interface VadPreset {
    id: string;
    label: string;
    silenceMs: number;
    maxSegmentS: number;
    threshold: number;
  }

  const VAD_PRESETS: VadPreset[] = [
    {
      id: "live",
      label: "直播快语速",
      silenceMs: 300,
      maxSegmentS: 4.5,
      threshold: 0.35,
    },
    {
      id: "meeting",
      label: "会议播客",
      silenceMs: 500,
      maxSegmentS: 7.0,
      threshold: 0.4,
    },
    {
      id: "noisy",
      label: "强背景音",
      silenceMs: 400,
      maxSegmentS: 5.5,
      threshold: 0.5,
    },
  ];

  const vadSilenceMs = $derived(readNumber("vad_silence_ms"));
  const vadMaxSegmentS = $derived(readNumber("vad_max_segment_s"));
  const vadThreshold = $derived(readNumber("vad_threshold") || 0.35);

  function presetMatches(preset: VadPreset): boolean {
    return (
      Math.abs(vadSilenceMs - preset.silenceMs) < 1 &&
      Math.abs(vadMaxSegmentS - preset.maxSegmentS) < 0.05 &&
      Math.abs(vadThreshold - preset.threshold) < 0.01
    );
  }

  function applyVadPreset(preset: VadPreset) {
    setValue("vad_silence_ms", preset.silenceMs);
    setValue("vad_max_segment_s", preset.maxSegmentS);
    setValue("vad_threshold", preset.threshold);
  }
</script>

<div class="page-col">
  <PageHeading title="语音识别" />

  <GlassPanel>
    <Select
      label="识别方式"
      path="asr.backend"
      value={backend}
      options={BACKEND_OPTIONS}
      onchange={(v) => setValue("asr.backend", v)}
    />
    <Select
      label="源语言"
      path="asr.language"
      value={readString("asr.language")}
      options={LANGUAGE_OPTIONS}
      onchange={(v) => setValue("asr.language", v)}
    />
    {#if local}
      <Select
        label="本地模型"
        path="asr.model"
        editable
        value={selectedModel}
        options={MODEL_OPTIONS}
        hint="无独显时中文/英语优先 X-ASR，日语优先 Parakeet 日语对话，韩语/多语优先 SenseVoice；有独显按语种选用 Kotoba / Turbo 韩语 / Whisper。"
        onchange={(v) => setValue("asr.model", v)}
      />
      {#if sensevoiceLangMismatch}
        <p class="warn">
          SenseVoice Small 仅支持中/英/日/韩/粤语；当前源语言建议改为「自动选择」、Parakeet TDT v3 或 Whisper。
        </p>
      {/if}
      {#if xasrLangMismatch}
        <p class="warn">
          X-ASR Zipformer2 专为中文、英语及中英混说优化；当前源语言建议改用 SenseVoice Small、Parakeet 或 Whisper。
        </p>
      {/if}
      {#if parakeetEuLangMismatch}
        <p class="warn">
          Parakeet TDT v3 仅支持英语及 24 门欧洲语言；中文建议 X-ASR，日语建议 Parakeet 日语对话，韩/粤语建议 SenseVoice。
        </p>
      {/if}
      {#if jaOnlyLangMismatch}
        <p class="warn">
          当前所选模型为日语专用；如需识别其他语种，请改为「自动选择」、SenseVoice 或 Whisper。
        </p>
      {/if}
      {#if koOnlyLangMismatch}
        <p class="warn">
          当前所选模型为韩语专用；如需识别其他语种，请改为「自动选择」、SenseVoice 或 Whisper。
        </p>
      {/if}
    {:else}
      <TextField
        label="服务地址"
        path="asr.cloud_base_url"
        value={readString("asr.cloud_base_url")}
        hint="OpenAI 兼容语音转写接口。"
        onchange={(v) => setValue("asr.cloud_base_url", v)}
      />
      <TextField
        label="API 密钥"
        path="asr.cloud_api_key"
        secret
        value={readString("asr.cloud_api_key")}
        onchange={(v) => setValue("asr.cloud_api_key", v)}
      />
      <TextField
        label="云端模型"
        path="asr.cloud_model"
        value={readString("asr.cloud_model")}
        onchange={(v) => setValue("asr.cloud_model", v)}
      />
    {/if}
  </GlassPanel>

  {#if local}<ModelPanel />{/if}

  <div>
    <Button
      variant="quiet"
      icon="settings"
      onclick={() => (advanced = !advanced)}
    >
      {advanced ? "收起高级选项" : "高级选项"}
    </Button>
  </div>

  {#if advanced}
    <GlassPanel>
      {#if local}
        <Select
          label="计算设备"
          path="asr.device"
          value={selectedDevice}
          options={deviceOptions}
          onchange={(v) => setValue("asr.device", v)}
        />
        <TextField
          label="模型运行环境"
          path="asr.runtime"
          value={readString("asr.runtime")}
          hint="留空使用内置环境，或填写含 faster-whisper 的 Python 路径。"
          onchange={(v) => setValue("asr.runtime", v)}
        />
        <ToggleField
          label="实时草稿字幕"
          path="asr.live_draft"
          fallback={true}
          hint="高速引擎上先显示淡色草稿，切句后定稿并补全译文。"
        />
      {/if}
      <TextField
        label="热词 / 专有名词"
        path="asr.hotwords"
        value={readString("asr.hotwords")}
        hint="逗号分隔（如 ComfyUI, 错词 => 正词），适用于 X-ASR、Parakeet、SenseVoice、Whisper 与云端。"
        onchange={(v) => setValue("asr.hotwords", v)}
      />

      <div class="preset-block">
        <div class="preset-head">
          <span class="preset-label">切句场景预设</span>
          <span class="preset-cue">一键同步停顿、句长与灵敏度</span>
        </div>
        <div class="preset-row">
          {#each VAD_PRESETS as preset (preset.id)}
            <button
              type="button"
              class="preset-chip"
              class:active={presetMatches(preset)}
              aria-pressed={presetMatches(preset)}
              onclick={() => applyVadPreset(preset)}
            >
              <span class="preset-name">{preset.label}</span>
              <span class="preset-meta">
                {preset.silenceMs}ms · {preset.maxSegmentS.toFixed(1)}s · {preset.threshold.toFixed(2)}
              </span>
            </button>
          {/each}
        </div>
      </div>

      <NumberField
        label="切句停顿"
        path="vad_silence_ms"
        value={vadSilenceMs}
        minimum={250}
        maximum={1000}
        step={50}
        suffix="ms"
        onchange={(v) => setValue("vad_silence_ms", v)}
      />
      <NumberField
        label="最长句子"
        path="vad_max_segment_s"
        value={vadMaxSegmentS}
        minimum={1}
        maximum={30}
        step={0.5}
        decimals={2}
        suffix="秒"
        onchange={(v) => setValue("vad_max_segment_s", v)}
      />
      <NumberField
        label="最短语音"
        path="vad_min_speech_ms"
        value={readNumber("vad_min_speech_ms")}
        minimum={50}
        maximum={1000}
        step={50}
        suffix="ms"
        onchange={(v) => setValue("vad_min_speech_ms", v)}
      />
      <NumberField
        label="触发灵敏度 (VAD 阈值)"
        path="vad_threshold"
        value={vadThreshold}
        minimum={0.1}
        maximum={0.9}
        step={0.05}
        decimals={2}
        reserveSuffix
        hint="数值越小越灵敏，环境嘈杂时调高。"
        onchange={(v) => setValue("vad_threshold", v)}
      />
      <ToggleField
        label="自适应音频增益 (AGC)"
        path="audio_gain_enabled"
        fallback={true}
        hint="自动平衡偏弱输入音量并抑制底噪爆音。"
      />
    </GlassPanel>
  {/if}
</div>

<style>
  .page-col {
    display: flex;
    flex-direction: column;
    gap: 24px;
  }
  .warn {
    margin: 0;
    font-size: 12px;
    color: var(--md-sys-color-error);
  }
  .preset-block {
    display: flex;
    flex-direction: column;
    gap: 8px;
    padding-top: 4px;
  }
  .preset-head {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: 12px;
  }
  .preset-label {
    font-weight: 500;
  }
  .preset-cue {
    font-size: 12px;
    color: var(--md-sys-color-on-surface-variant);
  }
  .preset-row {
    display: flex;
    gap: 8px;
    flex-wrap: wrap;
  }
  .preset-chip {
    display: inline-flex;
    flex-direction: column;
    align-items: flex-start;
    gap: 2px;
    padding: 7px 12px;
    border-radius: var(--lt-radius-control);
    border: 1px solid var(--md-sys-color-outline-variant);
    background: var(--md-sys-color-surface-container);
    color: var(--md-sys-color-on-surface);
    font: inherit;
    cursor: default;
    user-select: none;
    transition:
      background-color var(--lt-fast) var(--lt-ease),
      border-color var(--lt-fast) var(--lt-ease),
      color var(--lt-fast) var(--lt-ease);
  }
  .preset-chip:hover {
    background: var(--md-sys-color-surface-container-high);
    border-color: var(--md-sys-color-outline);
  }
  .preset-chip.active {
    background: color-mix(in oklab, var(--md-sys-color-primary) 14%, transparent);
    border-color: color-mix(in oklab, var(--md-sys-color-primary) 55%, transparent);
    color: var(--md-sys-color-primary);
  }
  .preset-name {
    font-size: 13px;
    font-weight: 500;
  }
  .preset-meta {
    font-size: 11px;
    color: var(--md-sys-color-on-surface-variant);
    font-variant-numeric: tabular-nums;
  }
  .preset-chip.active .preset-meta {
    color: var(--md-sys-color-primary);
  }
</style>
