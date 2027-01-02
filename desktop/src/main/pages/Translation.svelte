<script lang="ts" module>
  import type { Choice, LocalTranslateModelItem } from "../../lib/core";

  export const CUSTOM_MODEL_VALUE = "__custom__";

  function looksLikePath(value: string): boolean {
    return (
      value.includes("/") || value.includes("\\") || /^[A-Za-z]:/.test(value)
    );
  }

  /**
   * Resolves local translation model selection state while keeping an explicit
   * empty string distinct from `"auto"` so validation errors on a cleared
   * custom directory path never snap the Select back to `"自动选择"`.
   */
  export function resolveLocalModelUi(params: {
    rawValue: unknown;
    catalog: readonly LocalTranslateModelItem[];
    installedNames: readonly string[];
    customModelMode: boolean;
  }): {
    rawLocalModel: string;
    localModel: string;
    customInstalledNames: string[];
    isEmptyLocalModel: boolean;
    isCustomPath: boolean;
    showCustomModelInput: boolean;
    selectValue: string;
    options: Choice[];
  } {
    const rawLocalModel =
      params.rawValue === undefined || params.rawValue === null
        ? ""
        : String(params.rawValue).trim();
    const isEmptyLocalModel =
      typeof params.rawValue === "string" && rawLocalModel === "";
    const localModel = rawLocalModel || "auto";

    const catalogNames = new Set(params.catalog.map((m) => m.name));
    const customInstalledNames = params.installedNames.filter(
      (name) => !catalogNames.has(name),
    );
    const isKnownModel =
      params.catalog.some((m) => m.name === rawLocalModel) ||
      customInstalledNames.includes(rawLocalModel);
    const isCustomPath =
      rawLocalModel !== "" &&
      rawLocalModel !== "auto" &&
      !isKnownModel &&
      (params.catalog.length > 0 || looksLikePath(rawLocalModel));
    const showCustomModelInput =
      params.customModelMode || isCustomPath || isEmptyLocalModel;
    const selectValue = showCustomModelInput ? CUSTOM_MODEL_VALUE : localModel;

    const options: Choice[] = [{ label: "自动选择", value: "auto" }];
    for (const item of params.catalog) {
      options.push({
        label: item.installed
          ? `${item.label} · 已安装`
          : item.downloadable === false
            ? `${item.label}（Colab 导入）`
            : `${item.label}（${item.sizeHint}）`,
        value: item.name,
      });
    }
    for (const name of customInstalledNames) {
      options.push({
        label: `${name} · 已导入`,
        value: name,
      });
    }
    if (
      params.catalog.length === 0 &&
      rawLocalModel !== "" &&
      rawLocalModel !== "auto" &&
      !looksLikePath(rawLocalModel) &&
      !customInstalledNames.includes(rawLocalModel)
    ) {
      options.push({ label: rawLocalModel, value: rawLocalModel });
    }
    options.push({
      label: "自定义目录（Colab 导出）",
      value: CUSTOM_MODEL_VALUE,
    });

    return {
      rawLocalModel,
      localModel,
      customInstalledNames,
      isEmptyLocalModel,
      isCustomPath,
      showCustomModelInput,
      selectValue,
      options,
    };
  }
</script>

<script lang="ts">
  import Button from "../../lib/components/Button.svelte";
  import GlassPanel from "../../lib/components/GlassPanel.svelte";
  import Icon from "../../lib/components/Icon.svelte";
  import PageHeading from "../../lib/components/PageHeading.svelte";
  import Select from "../../lib/components/Select.svelte";
  import SettingHint from "../../lib/components/SettingHint.svelte";
  import TextField from "../../lib/components/TextField.svelte";
  import ToggleField from "../../lib/components/ToggleField.svelte";
  import {
    call,
    type TranslateModelsResult,
    type TranslateTestResult,
  } from "../../lib/core";
  import {
    errorFor,
    readBool,
    readPath,
    readString,
    setValue,
  } from "../../lib/settings";
  import { core } from "../../lib/store.svelte";
  import LocalTranslatePanel from "./LocalTranslatePanel.svelte";

  type TranslateBackend = "local" | "hybrid" | "openai";

  const BACKEND_OPTIONS: Array<{
    value: TranslateBackend;
    label: string;
    desc: string;
  }> = [
    { value: "local", label: "内置本地极速", desc: "离线秒译" },
    { value: "hybrid", label: "本地秒译 + LLM 精修", desc: "草稿秒出 · 终稿润色" },
    { value: "openai", label: "外部接口 / Ollama", desc: "仅外部模型" },
  ];

  const LOCAL_DEVICE_OPTIONS: Choice[] = [
    { label: "自动", value: "auto" },
    { label: "CPU", value: "cpu" },
    { label: "NVIDIA GPU · CUDA", value: "cuda" },
  ];

  interface ProviderPreset {
    id: string;
    label: string;
    baseUrl: string;
    model: string;
    defaultApiKey?: string;
  }

  const PROVIDER_PRESETS: ProviderPreset[] = [
    {
      id: "ollama",
      label: "Ollama 本地",
      baseUrl: "http://localhost:11434/v1",
      model: "qwen2.5:7b-instruct",
      defaultApiKey: "ollama",
    },
    {
      id: "lmstudio",
      label: "LM Studio",
      baseUrl: "http://localhost:1234/v1",
      model: "qwen2.5-7b-instruct",
      defaultApiKey: "lm-studio",
    },
    {
      id: "deepseek",
      label: "DeepSeek",
      baseUrl: "https://api.deepseek.com/v1",
      model: "deepseek-chat",
    },
    {
      id: "siliconflow",
      label: "SiliconFlow",
      baseUrl: "https://api.siliconflow.cn/v1",
      model: "Qwen/Qwen2.5-7B-Instruct",
    },
    {
      id: "openai",
      label: "OpenAI",
      baseUrl: "https://api.openai.com/v1",
      model: "gpt-4o-mini",
    },
    {
      id: "groq",
      label: "Groq",
      baseUrl: "https://api.groq.com/openai/v1",
      model: "llama-3.3-70b-versatile",
    },
  ];

  const STYLE_OPTIONS: Array<{
    value: "live" | "meeting" | "literal";
    label: string;
    desc: string;
  }> = [
    { value: "live", label: "直播口语", desc: "自然简洁" },
    { value: "meeting", label: "正式会议", desc: "书面准确" },
    { value: "literal", label: "忠实直译", desc: "贴近原句" },
  ];

  function normalizeBackend(raw: string): TranslateBackend {
    if (raw === "local" || raw === "hybrid" || raw === "openai") return raw;
    return "openai";
  }

  const targetLanguages = $derived(
    core.state?.settings.targetLanguages ?? [],
  );
  const translateEnabled = $derived(readBool("translate.enabled", true));
  const backend = $derived(normalizeBackend(readString("translate.backend")));
  const showLocalSection = $derived(backend === "local" || backend === "hybrid");
  const showExternalSection = $derived(
    backend === "openai" || backend === "hybrid",
  );

  const rawLocalModelValue = $derived(readPath("translate.local_model"));
  const localDevice = $derived(
    readString("translate.local_device").trim() || "auto",
  );
  const catalog = $derived(core.state?.translateModels?.catalog ?? []);
  const installedNames = $derived(
    core.state?.translateModels?.installedNames ?? [],
  );

  let customModelMode = $state(false);
  const localModelUi = $derived(
    resolveLocalModelUi({
      rawValue: rawLocalModelValue,
      catalog,
      installedNames,
      customModelMode,
    }),
  );
  const rawLocalModel = $derived(localModelUi.rawLocalModel);
  const isEmptyLocalModel = $derived(localModelUi.isEmptyLocalModel);
  const isCustomPath = $derived(localModelUi.isCustomPath);
  const showCustomModelInput = $derived(localModelUi.showCustomModelInput);
  const localModelSelectValue = $derived(localModelUi.selectValue);
  const localModelOptions = $derived(localModelUi.options);

  let prevDirty: boolean | null = null;
  $effect(() => {
    const dirty = core.state?.settings.dirty ?? false;
    if (prevDirty === true && !dirty && !isCustomPath && !isEmptyLocalModel) {
      customModelMode = false;
    }
    prevDirty = dirty;
  });

  function onLocalModelSelect(value: string) {
    if (value === CUSTOM_MODEL_VALUE) {
      customModelMode = true;
      return;
    }
    customModelMode = false;
    setValue("translate.local_model", value);
  }

  const baseUrl = $derived(readString("translate.base_url"));
  const apiKey = $derived(readString("translate.api_key"));
  const model = $derived(readString("translate.model"));
  const targetLanguage = $derived(readString("translate.target_language"));
  const style = $derived(
    (readString("translate.style") || "live") as "live" | "meeting" | "literal",
  );
  const glossary = $derived(readString("translate.glossary"));
  const glossaryError = $derived(errorFor("translate.glossary"));

  let glossaryFocused = $state(false);
  let glossaryLocal = $state("");
  $effect(() => {
    if (!glossaryFocused) glossaryLocal = glossary;
  });

  // Inline test & model discovery states (guarded by monotonic sequence counters)
  let testing = $state(false);
  let testResult = $state<TranslateTestResult | null>(null);
  let fetchingModels = $state(false);
  let fetchedModels = $state<string[]>([]);
  let modelsLatency = $state<number | null>(null);
  let modelsError = $state("");
  let testSeq = 0;
  let modelsSeq = 0;

  function invalidateTest() {
    testSeq += 1;
    testing = false;
    testResult = null;
  }

  function invalidateModels() {
    modelsSeq += 1;
    fetchingModels = false;
    fetchedModels = [];
    modelsLatency = null;
    modelsError = "";
  }

  let prevBaseUrl: string | null = null;
  let prevApiKey: string | null = null;
  let prevModel: string | null = null;
  let prevTargetLanguage: string | null = null;
  $effect(() => {
    const curBaseUrl = baseUrl;
    const curApiKey = apiKey;
    const curModel = model;
    const curTargetLanguage = targetLanguage;
    if (prevBaseUrl === null) {
      prevBaseUrl = curBaseUrl;
      prevApiKey = curApiKey;
      prevModel = curModel;
      prevTargetLanguage = curTargetLanguage;
      return;
    }
    const endpointChanged =
      curBaseUrl !== prevBaseUrl || curApiKey !== prevApiKey;
    const testInputChanged =
      endpointChanged ||
      curModel !== prevModel ||
      curTargetLanguage !== prevTargetLanguage;
    prevBaseUrl = curBaseUrl;
    prevApiKey = curApiKey;
    prevModel = curModel;
    prevTargetLanguage = curTargetLanguage;
    if (endpointChanged) invalidateModels();
    if (testInputChanged) invalidateTest();
  });

  function normalizeUrl(url: string): string {
    return url.trim().replace(/\/+$/, "").toLowerCase();
  }

  function isPresetActive(preset: ProviderPreset): boolean {
    return normalizeUrl(baseUrl) === normalizeUrl(preset.baseUrl);
  }

  function applyPreset(preset: ProviderPreset) {
    setValue("translate.base_url", preset.baseUrl);
    setValue("translate.model", preset.model);
    if (preset.defaultApiKey && !apiKey.trim()) {
      setValue("translate.api_key", preset.defaultApiKey);
    }
    invalidateTest();
    invalidateModels();
  }

  async function runConnectionTest() {
    const seq = ++testSeq;
    testing = true;
    testResult = null;
    try {
      const res = await call<TranslateTestResult>("translate.test", {
        base_url: baseUrl.trim(),
        api_key: apiKey,
        model: model.trim(),
        target_language: targetLanguage,
      });
      if (seq !== testSeq) return;
      testResult = res;
    } catch (err) {
      if (seq !== testSeq) return;
      testResult = {
        ok: false,
        latency_ms: 0,
        sample: "",
        error_kind: "rpc",
        message: err instanceof Error ? err.message : String(err),
      };
    } finally {
      if (seq === testSeq) testing = false;
    }
  }

  async function runFetchModels() {
    const seq = ++modelsSeq;
    fetchingModels = true;
    modelsError = "";
    try {
      const res = await call<TranslateModelsResult>("translate.models", {
        base_url: baseUrl.trim(),
        api_key: apiKey,
      });
      if (seq !== modelsSeq) return;
      if (res.ok && res.models.length > 0) {
        fetchedModels = res.models;
        modelsLatency = res.latency_ms;
      } else {
        fetchedModels = [];
        modelsLatency = null;
        modelsError = res.message || "未从该服务获取到可用模型。";
      }
    } catch (err) {
      if (seq !== modelsSeq) return;
      fetchedModels = [];
      modelsLatency = null;
      modelsError = err instanceof Error ? err.message : String(err);
    } finally {
      if (seq === modelsSeq) fetchingModels = false;
    }
  }

  function onRadioGroupKeydown<T extends string>(
    event: KeyboardEvent,
    options: ReadonlyArray<{ value: T }>,
    current: T,
    path: string,
  ) {
    const idx = options.findIndex((o) => o.value === current);
    let next = -1;
    if (event.key === "ArrowRight" || event.key === "ArrowDown") {
      next = (idx + 1) % options.length;
    } else if (event.key === "ArrowLeft" || event.key === "ArrowUp") {
      next = (idx - 1 + options.length) % options.length;
    } else if (event.key === "Home") {
      next = 0;
    } else if (event.key === "End") {
      next = options.length - 1;
    }
    if (next >= 0) {
      event.preventDefault();
      setValue(path, options[next].value);
      const group = event.currentTarget as HTMLElement;
      const buttons = group.querySelectorAll<HTMLElement>('[role="radio"]');
      buttons[next]?.focus();
    }
  }
</script>

<div class="page-col">
  <PageHeading title="翻译" />

  <GlassPanel padding={14} gap={10}>
    <ToggleField
      path="translate.enabled"
      label="启用实时翻译"
      fallback={true}
      hint={translateEnabled
        ? ""
        : "实时翻译已关闭，仅显示原文；下方接口仍可用于 AI 会议纪要。"}
    />

    <div class="setting-block">
      <span class="label" id="lt-backend-label">翻译引擎</span>
      <div
        class="segmented"
        role="radiogroup"
        aria-labelledby="lt-backend-label"
        data-path="translate.backend"
        tabindex="-1"
        onkeydown={(e) =>
          onRadioGroupKeydown(e, BACKEND_OPTIONS, backend, "translate.backend")}
      >
        {#each BACKEND_OPTIONS as opt (opt.value)}
          <button
            type="button"
            role="radio"
            class="seg-btn"
            class:active={backend === opt.value}
            aria-checked={backend === opt.value}
            tabindex={backend === opt.value ? 0 : -1}
            onclick={() => setValue("translate.backend", opt.value)}
          >
            <span class="seg-name">{opt.label}</span>
            <span class="seg-desc">{opt.desc}</span>
          </button>
        {/each}
      </div>
    </div>

    <Select
      label="目标语言"
      path="translate.target_language"
      value={targetLanguage}
      options={targetLanguages}
      onchange={(v) => setValue("translate.target_language", v)}
    />
  </GlassPanel>

  {#if showLocalSection}
    <GlassPanel padding={14} gap={10}>
      <div class="section-head">
        <h2 class="section">本地翻译引擎</h2>
        {#if backend === "hybrid"}
          <span class="section-cue">本地秒出初译 · 外部模型精修</span>
        {/if}
      </div>

      <div class="local-grid">
        <Select
          label="本地模型"
          path={showCustomModelInput ? "" : "translate.local_model"}
          value={localModelSelectValue}
          options={localModelOptions}
          onchange={onLocalModelSelect}
        />
        <Select
          label="计算设备"
          path="translate.local_device"
          value={localDevice}
          options={LOCAL_DEVICE_OPTIONS}
          onchange={(v) => setValue("translate.local_device", v)}
        />
      </div>

      {#if showCustomModelInput}
        <TextField
          label="自定义模型目录"
          path="translate.local_model"
          placeholder="填写 CTranslate2 导出目录的绝对路径"
          value={isCustomPath ? rawLocalModel : ""}
          onchange={(v) => setValue("translate.local_model", v)}
        />
      {/if}

      <ToggleField
        path="translate.draft_translate"
        label="说话中实时翻译草稿"
        fallback={true}
      />

      <LocalTranslatePanel />
    </GlassPanel>
  {/if}

  {#if showExternalSection}
    <GlassPanel gap={14}>
      <div class="section-head">
        <h2 class="section">
          {backend === "hybrid"
            ? "精修与纪要服务（外部接口 / Ollama）"
            : "外部翻译服务"}
        </h2>
        {#if backend === "openai" && !translateEnabled}
          <span class="section-cue">同时用于 AI 会议纪要</span>
        {/if}
      </div>

      <div class="preset-block">
        <span class="preset-label">服务商预设</span>
        <div class="preset-row">
          {#each PROVIDER_PRESETS as preset (preset.id)}
            <button
              type="button"
              class="preset-chip"
              class:active={isPresetActive(preset)}
              aria-pressed={isPresetActive(preset)}
              onclick={() => applyPreset(preset)}
            >
              {preset.label}
            </button>
          {/each}
        </div>
      </div>

      <TextField
        label="服务地址"
        path="translate.base_url"
        value={baseUrl}
        onchange={(v) => {
          setValue("translate.base_url", v);
          invalidateTest();
          invalidateModels();
        }}
      />
      <TextField
        label="API 密钥"
        path="translate.api_key"
        secret
        value={apiKey}
        hint="本地 Ollama 可留默认值 ollama。"
        onchange={(v) => {
          setValue("translate.api_key", v);
          invalidateTest();
          invalidateModels();
        }}
      />
      <TextField
        label="模型"
        path="translate.model"
        value={model}
        onchange={(v) => {
          setValue("translate.model", v);
          invalidateTest();
        }}
      />

      <div class="diag-bar">
        <Button
          variant="raised"
          icon="zap"
          disabled={testing}
          onclick={runConnectionTest}
        >
          {testing ? "测试中…" : "测试连接"}
        </Button>
        <Button
          variant="quiet"
          icon="list"
          disabled={fetchingModels}
          onclick={runFetchModels}
        >
          {fetchingModels ? "获取中…" : "获取模型"}
        </Button>
      </div>

      {#if testResult}
        <div
          class="test-result"
          class:ok={testResult.ok}
          class:fail={!testResult.ok}
          role={testResult.ok ? "status" : "alert"}
        >
          <Icon name={testResult.ok ? "check" : "close"} size={15} />
          <div class="test-body">
            {#if testResult.ok}
              <p class="test-title">
                已连通 · <span class="tabular">{testResult.latency_ms} ms</span>
              </p>
              {#if testResult.sample}
                <p class="test-sample">{testResult.sample}</p>
              {/if}
            {:else}
              <p class="test-title">
                连接失败{#if testResult.latency_ms > 0}
                  · <span class="tabular">{testResult.latency_ms} ms</span>
                {/if}
              </p>
              <p class="test-sample">{testResult.message}</p>
            {/if}
          </div>
        </div>
      {/if}

      {#if modelsError}
        <p class="inline-err" role="alert">{modelsError}</p>
      {/if}

      {#if fetchedModels.length > 0}
        <div class="models-picker">
          <div class="models-head">
            <span class="models-title">
              可用模型 (<span class="tabular">{fetchedModels.length}</span>){#if modelsLatency !== null}
                · <span class="tabular">{modelsLatency} ms</span>
              {/if}
            </span>
            <button
              type="button"
              class="models-close"
              onclick={() => (fetchedModels = [])}
            >
              收起
            </button>
          </div>
          <div class="models-grid">
            {#each fetchedModels as name (name)}
              <button
                type="button"
                class="model-chip"
                class:selected={model.trim() === name}
                onclick={() => {
                  setValue("translate.model", name);
                  invalidateTest();
                }}
              >
                {#if model.trim() === name}
                  <Icon name="check" size={12} />
                {/if}
                <span>{name}</span>
              </button>
            {/each}
          </div>
        </div>
      {/if}
    </GlassPanel>
  {/if}

  <GlassPanel gap={14}>
    <div class="setting-block">
      <span class="label" id="lt-style-label">翻译风格</span>
      <div
        class="segmented"
        role="radiogroup"
        aria-labelledby="lt-style-label"
        data-path="translate.style"
        tabindex="-1"
        onkeydown={(e) =>
          onRadioGroupKeydown(e, STYLE_OPTIONS, style, "translate.style")}
      >
        {#each STYLE_OPTIONS as opt (opt.value)}
          <button
            type="button"
            role="radio"
            class="seg-btn"
            class:active={style === opt.value}
            aria-checked={style === opt.value}
            tabindex={style === opt.value ? 0 : -1}
            onclick={() => setValue("translate.style", opt.value)}
          >
            <span class="seg-name">{opt.label}</span>
            <span class="seg-desc">{opt.desc}</span>
          </button>
        {/each}
      </div>
    </div>

    <div class="glossary-block">
      <div class="glossary-head">
        <label class="label" for="lt-translate-glossary">术语表 / 专有名词</label>
        <span class="format-cue">每行一条：原词 = 译名，或单写保留原词</span>
      </div>
      <textarea
        id="lt-translate-glossary"
        class="glossary-input lt-field"
        class:lt-error={!!glossaryError}
        data-path="translate.glossary"
        rows="4"
        placeholder={"ComfyUI\nSenseVoice = 声纹识别"}
        value={glossaryLocal}
        aria-invalid={!!glossaryError || undefined}
        onfocus={() => (glossaryFocused = true)}
        onblur={() => (glossaryFocused = false)}
        oninput={(e) => {
          glossaryLocal = e.currentTarget.value;
          setValue("translate.glossary", glossaryLocal);
        }}
      ></textarea>
      <SettingHint path="translate.glossary" id="lt-translate-glossary-hint" />
    </div>
  </GlassPanel>
</div>

<style>
  .page-col {
    display: flex;
    flex-direction: column;
    gap: 14px;
  }
  .setting-block,
  .glossary-block {
    display: flex;
    flex-direction: column;
    gap: 6px;
  }
  .local-grid {
    display: grid;
    grid-template-columns: minmax(0, 1.65fr) minmax(0, 1fr);
    gap: 14px;
    align-items: start;
  }
  @media (max-width: 640px) {
    .local-grid {
      grid-template-columns: 1fr;
    }
  }
  .label {
    font-weight: 500;
  }
  .segmented {
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 6px;
    padding: 4px;
    border-radius: var(--lt-radius-control);
    background: var(--md-sys-color-surface-container);
    border: 1px solid var(--md-sys-color-outline-variant);
  }
  .seg-btn {
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    text-align: center;
    gap: 2px;
    padding: 6px 8px;
    border: 1px solid transparent;
    border-radius: var(--lt-radius-sm);
    background: transparent;
    color: var(--md-sys-color-on-surface-variant);
    font: inherit;
    cursor: default;
    user-select: none;
    transition:
      background-color var(--lt-fast) var(--lt-ease),
      color var(--lt-fast) var(--lt-ease),
      border-color var(--lt-fast) var(--lt-ease);
  }
  .seg-btn:hover {
    color: var(--md-sys-color-on-surface);
    background: var(--md-sys-color-surface-container-high);
  }
  .seg-btn.active {
    background: var(--md-sys-color-secondary-container);
    color: var(--md-sys-color-on-secondary-container);
    border-color: color-mix(in oklab, var(--md-sys-color-primary) 28%, transparent);
  }
  .seg-name {
    font-size: 13px;
    font-weight: 600;
    line-height: 1.3;
  }
  .seg-desc {
    font-size: 11px;
    opacity: 0.85;
    line-height: 1.3;
  }
  .section-head {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: 12px;
    flex-wrap: wrap;
  }
  .section {
    margin: 0;
    font-size: 16px;
    font-weight: 600;
  }
  .section-cue {
    font-size: 12px;
    color: var(--md-sys-color-on-surface-variant);
  }
  .preset-block {
    display: flex;
    flex-direction: column;
    gap: 8px;
  }
  .preset-label {
    font-size: 12px;
    font-weight: 500;
    color: var(--md-sys-color-on-surface-variant);
  }
  .preset-row {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
  }
  .preset-chip {
    height: 30px;
    padding: 0 11px;
    border-radius: var(--lt-radius-full);
    border: 1px solid var(--md-sys-color-outline-variant);
    background: var(--md-sys-color-surface-container);
    color: var(--md-sys-color-on-surface);
    font: inherit;
    font-size: 12px;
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
    font-weight: 500;
  }
  .diag-bar {
    display: flex;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
    padding-top: 2px;
  }
  .test-result {
    display: flex;
    align-items: flex-start;
    gap: 10px;
    padding: 10px 12px;
    border-radius: var(--lt-radius-control);
    border: none;
    font-size: 13px;
  }
  .test-result.ok {
    background: color-mix(in oklab, var(--lt-success) 11%, transparent);
    color: var(--md-sys-color-on-surface);
  }
  .test-result.ok :global(.icon) {
    color: var(--lt-success);
  }
  .test-result.fail {
    background: color-mix(
      in oklab,
      var(--md-sys-color-error-container) 78%,
      transparent
    );
    color: var(--md-sys-color-on-error-container);
  }
  .test-result :global(.icon) {
    margin-top: 2px;
  }
  .test-body {
    flex: 1;
    min-width: 0;
    display: flex;
    flex-direction: column;
    gap: 3px;
    user-select: text;
  }
  .test-title {
    margin: 0;
    font-weight: 600;
    font-size: 13px;
  }
  .test-sample {
    margin: 0;
    font-size: 12px;
    opacity: 0.92;
    overflow-wrap: break-word;
  }
  .tabular {
    font-variant-numeric: tabular-nums;
  }
  .inline-err {
    margin: 0;
    font-size: 12px;
    color: var(--md-sys-color-error);
  }
  .models-picker {
    display: flex;
    flex-direction: column;
    gap: 8px;
    padding-top: 8px;
    border-top: 1px solid var(--md-sys-color-outline-variant);
  }
  .models-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    font-size: 12px;
    color: var(--md-sys-color-on-surface-variant);
  }
  .models-close {
    border: none;
    background: transparent;
    color: var(--md-sys-color-primary);
    font: inherit;
    font-size: 12px;
    cursor: default;
    padding: 2px 6px;
    border-radius: var(--lt-radius-xs);
  }
  .models-close:hover {
    background: var(--md-sys-color-surface-container-high);
  }
  .models-grid {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
  }
  .model-chip {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    padding: 5px 10px;
    border-radius: var(--lt-radius-sm);
    border: 1px solid var(--md-sys-color-outline-variant);
    background: var(--md-sys-color-surface-container);
    color: var(--md-sys-color-on-surface);
    font: inherit;
    font-size: 12px;
    cursor: default;
  }
  .model-chip:hover {
    background: var(--md-sys-color-surface-container-high);
    border-color: var(--md-sys-color-outline);
  }
  .model-chip.selected {
    background: var(--md-sys-color-secondary-container);
    color: var(--md-sys-color-on-secondary-container);
    border-color: transparent;
    font-weight: 500;
  }
  .glossary-head {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: 12px;
    flex-wrap: wrap;
  }
  .format-cue {
    font-size: 12px;
    color: var(--md-sys-color-on-surface-variant);
  }
  .glossary-input {
    width: 100%;
    box-sizing: border-box;
    padding: 10px 12px;
    resize: vertical;
    min-height: 92px;
    font-family: ui-monospace, SFMono-Regular, Consolas, "Liberation Mono",
      var(--lt-font);
    font-size: 13px;
    line-height: 1.55;
    color: inherit;
  }
  .glossary-input::placeholder {
    color: var(--md-sys-color-outline);
  }
  @media (forced-colors: active) {
    .seg-btn.active,
    .preset-chip.active,
    .model-chip.selected {
      forced-color-adjust: none;
      background: Highlight;
      color: HighlightText;
      border-color: Highlight;
    }
    .test-result {
      border: 1px solid CanvasText;
    }
  }
</style>
