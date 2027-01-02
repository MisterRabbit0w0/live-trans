<script lang="ts">
  import Button from "../../lib/components/Button.svelte";
  import GlassPanel from "../../lib/components/GlassPanel.svelte";
  import NumberField from "../../lib/components/NumberField.svelte";
  import PageHeading from "../../lib/components/PageHeading.svelte";
  import SubtitleEntry from "../../lib/components/SubtitleEntry.svelte";
  import Toggle from "../../lib/components/Toggle.svelte";
  import ToggleField from "../../lib/components/ToggleField.svelte";
  import { call } from "../../lib/core";
  import { readBool, readNumber, setValue } from "../../lib/settings";
  import { core } from "../../lib/store.svelte";

  const app = $derived(core.state?.app);
  const opacity = $derived(readNumber("subtitle.opacity"));
  const fontSize = $derived(readNumber("subtitle.font_size"));
  const showOriginal = $derived(readBool("subtitle.show_original"));
  const isTransparent = $derived(opacity <= 0.05);
  const clickThrough = $derived(
    app?.subtitleClickThrough ?? readBool("subtitle.click_through", false),
  );

  type BackdropMode = "dark" | "video" | "light";
  let backdrop = $state<BackdropMode>("dark");

  const BACKDROPS: Array<{ id: BackdropMode; label: string }> = [
    { id: "dark", label: "深色" },
    { id: "video", label: "视频画面" },
    { id: "light", label: "浅色页面" },
  ];
</script>

<div class="page-col">
  <div class="page-header-row">
    <PageHeading title="字幕外观" />
    <Button
      variant="raised"
      icon={app?.subtitleVisible ? "eye-off" : "subtitles"}
      onclick={() => void call("app.toggleSubtitles")}
    >
      {app?.subtitleVisible ? "隐藏悬浮窗" : "显示悬浮窗"}
    </Button>
  </div>

  <GlassPanel gap={12}>
    <div class="preview-head">
      <span class="preview-title">即时预览</span>
      <div class="backdrop-switch" role="radiogroup" aria-label="预览背景场景">
        {#each BACKDROPS as item (item.id)}
          <button
            type="button"
            role="radio"
            aria-checked={backdrop === item.id}
            class="backdrop-btn"
            class:active={backdrop === item.id}
            onclick={() => (backdrop = item.id)}
          >
            {item.label}
          </button>
        {/each}
      </div>
    </div>

    <div
      class="preview"
      class:bg-dark={backdrop === "dark"}
      class:bg-video={backdrop === "video"}
      class:bg-light={backdrop === "light"}
    >
      <div
        class="sample-bg"
        class:clear={isTransparent}
        style:background={isTransparent
          ? "transparent"
          : `rgba(6 8 12 / ${opacity})`}
      >
        <SubtitleEntry
          original="The next session starts in five minutes."
          translation="下一场将在五分钟后开始。"
          {showOriginal}
          textSize={fontSize}
          onDark
          transparentBg={isTransparent}
        />
        <SubtitleEntry
          original="And now let's jump straight into the live match…"
          translation=""
          {showOriginal}
          textSize={fontSize}
          draft
          onDark
          transparentBg={isTransparent}
        />
      </div>
    </div>
  </GlassPanel>

  <GlassPanel>
    <ToggleField path="subtitle.show_original" label="同时显示原文与译文" />
    <div class="direct-row">
      <div class="direct-text">
        <span class="direct-label">鼠标点击穿透</span>
        <p class="direct-hint">
          立即生效；开启后鼠标穿过悬浮窗操作底层画面，可在此处或托盘解锁。
        </p>
      </div>
      <Toggle
        checked={clickThrough}
        label="鼠标点击穿透"
        onchange={() => void call("app.toggleClickThrough")}
      />
    </div>
    <NumberField
      label="字幕字号"
      path="subtitle.font_size"
      value={fontSize}
      minimum={10}
      maximum={48}
      suffix="px"
      onchange={(v) => setValue("subtitle.font_size", v)}
    />
    <NumberField
      label="同屏条数"
      path="subtitle.max_lines"
      value={readNumber("subtitle.max_lines")}
      minimum={1}
      maximum={10}
      suffix="条"
      onchange={(v) => setValue("subtitle.max_lines", v)}
    />
    <NumberField
      label="背景不透明度"
      path="subtitle.opacity"
      value={opacity}
      minimum={0}
      maximum={100}
      step={5}
      factor={100}
      decimals={2}
      suffix="%"
      hint={isTransparent ? "全透明模式自动启用深色描边，保持亮色画面清晰可读。" : ""}
      onchange={(v) => setValue("subtitle.opacity", v)}
    />
    <NumberField
      label="悬浮窗宽度"
      path="subtitle.width"
      value={readNumber("subtitle.width")}
      minimum={300}
      maximum={2400}
      step={10}
      suffix="px"
      onchange={(v) => setValue("subtitle.width", v)}
    />
  </GlassPanel>

  <p class="footnote">
    拖动悬浮窗可调整位置，滚轮可回看历史字幕，Ctrl + 滚轮直接调整字号。
  </p>
</div>

<style>
  .page-col {
    display: flex;
    flex-direction: column;
    gap: 20px;
  }
  .page-header-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    flex-wrap: wrap;
  }
  .preview-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    flex-wrap: wrap;
  }
  .preview-title {
    font-weight: 500;
  }
  .backdrop-switch {
    display: inline-flex;
    padding: 2px;
    gap: 2px;
    border-radius: var(--lt-radius-control);
    background: var(--md-sys-color-surface-container);
    border: 1px solid var(--md-sys-color-outline-variant);
    user-select: none;
  }
  .backdrop-btn {
    padding: 4px 10px;
    border: none;
    border-radius: var(--lt-radius-sm);
    background: transparent;
    color: var(--md-sys-color-on-surface-variant);
    font: inherit;
    font-size: 12px;
    cursor: default;
    transition:
      background-color var(--lt-fast) var(--lt-ease),
      color var(--lt-fast) var(--lt-ease);
  }
  .backdrop-btn:hover {
    color: var(--md-sys-color-on-surface);
  }
  .backdrop-btn.active {
    background: var(--md-sys-color-secondary-container);
    color: var(--md-sys-color-on-secondary-container);
    font-weight: 600;
  }
  .preview {
    border-radius: var(--lt-radius-control);
    padding: 20px 14px;
    border: 1px solid var(--md-sys-color-outline-variant);
    transition: background-color var(--lt-fast) var(--lt-ease);
  }
  .preview.bg-dark {
    background: #181d26;
  }
  .preview.bg-video {
    background:
      radial-gradient(62% 75% at 18% 22%, #e67700 0%, transparent 62%),
      radial-gradient(56% 72% at 84% 28%, #1c7ed6 0%, transparent 62%),
      radial-gradient(68% 64% at 54% 88%, #2b8a3e 0%, transparent 62%),
      linear-gradient(135deg, #f1f3f5 0%, #868e96 52%, #212529 100%);
  }
  .preview.bg-light {
    background:
      repeating-linear-gradient(
        0deg,
        transparent,
        transparent 19px,
        rgb(15 23 42 / 0.05) 19px,
        rgb(15 23 42 / 0.05) 20px
      ),
      #f8fafc;
  }
  .sample-bg {
    display: flex;
    flex-direction: column;
    gap: 10px;
    border-radius: var(--lt-radius-control);
    border: 1px solid rgb(255 255 255 / 0.15);
    padding: 14px 16px;
    text-align: center;
    backdrop-filter: blur(16px);
    -webkit-backdrop-filter: blur(16px);
  }
  .sample-bg.clear {
    border-color: transparent;
    backdrop-filter: none;
    -webkit-backdrop-filter: none;
  }
  .footnote {
    margin: 0;
    font-size: 12px;
    color: var(--md-sys-color-outline);
  }
  .direct-row {
    display: flex;
    align-items: center;
    gap: 20px;
  }
  .direct-text {
    flex: 1;
    display: flex;
    flex-direction: column;
    gap: 4px;
    min-width: 0;
  }
  .direct-label {
    font-weight: 500;
  }
  .direct-hint {
    margin: 0;
    font-size: 12px;
    color: var(--md-sys-color-on-surface-variant);
  }
  @media (forced-colors: active) {
    .backdrop-btn.active {
      background: Highlight;
      color: HighlightText;
    }
  }
</style>
