<script lang="ts">
  import GlassPanel from "../../lib/components/GlassPanel.svelte";
  import NumberField from "../../lib/components/NumberField.svelte";
  import PageHeading from "../../lib/components/PageHeading.svelte";
  import SubtitleEntry from "../../lib/components/SubtitleEntry.svelte";
  import Toggle from "../../lib/components/Toggle.svelte";
  import ToggleField from "../../lib/components/ToggleField.svelte";
  import { call } from "../../lib/core";
  import {
    readBool,
    readNumber,
    setValue,
  } from "../../lib/settings";
  import { core } from "../../lib/store.svelte";

  const opacity = $derived(readNumber("subtitle.opacity"));
  const fontSize = $derived(readNumber("subtitle.font_size"));
  const showOriginal = $derived(readBool("subtitle.show_original"));
  const clickThrough = $derived(
    core.state?.app.subtitleClickThrough ??
      readBool("subtitle.click_through", false),
  );
</script>

<div class="page-col">
  <PageHeading
    title="字幕外观"
    subtitle="预览字幕样式，应用后更新悬浮窗。"
  />

  <GlassPanel gap={14}>
    <div class="preview-head">
      <span class="preview-title">即时预览</span>
      <span class="preview-note">应用后更新悬浮窗</span>
    </div>
    <div class="preview">
      <div
        class="sample-bg"
        style:background="rgba(6 8 12 / {opacity})"
      >
        <SubtitleEntry
          original="The next session starts in five minutes."
          translation="下一场将在五分钟后开始。"
          {showOriginal}
          textSize={fontSize}
          onDark
        />
        <SubtitleEntry
          original="And now let's jump straight into the live match…"
          translation=""
          {showOriginal}
          textSize={fontSize}
          draft
          onDark
        />
      </div>
    </div>
  </GlassPanel>

  <GlassPanel>
    <ToggleField
      path="subtitle.show_original"
      label="显示原文"
      hint="同时显示原文和译文。"
    />
    <div class="direct-row">
      <div class="direct-text">
        <span class="direct-label">鼠标点击穿透</span>
        <p class="direct-hint">
          立即生效：开启后字幕浮层不拦截鼠标点击，方便操作底层视频播放器或直播画面；可在此处或系统托盘右键菜单随时解锁拖动。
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

  <p class="footnote">拖动悬浮窗可调整位置，Ctrl + 滚轮可直接调整字号；开启点击穿透后可在系统托盘菜单随时解锁。</p>
</div>

<style>
  .page-col {
    display: flex;
    flex-direction: column;
    gap: 24px;
  }
  .preview-head {
    display: flex;
    align-items: baseline;
  }
  .preview-title {
    flex: 1;
    font-weight: 500;
  }
  .preview-note {
    font-size: 11px;
    color: var(--md-sys-color-on-surface-variant);
  }
  .preview {
    border-radius: var(--lt-radius-card);
    padding: 20px 12px;
    background: #181d26;
    border: 1px solid var(--md-sys-color-outline-variant);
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
    gap: 5px;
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
</style>
