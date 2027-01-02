<script lang="ts">
  import { tick } from "svelte";

  import Button from "../../lib/components/Button.svelte";
  import GlassPanel from "../../lib/components/GlassPanel.svelte";
  import Icon from "../../lib/components/Icon.svelte";
  import PageHeading from "../../lib/components/PageHeading.svelte";
  import SubtitleEntry from "../../lib/components/SubtitleEntry.svelte";
  import { call } from "../../lib/core";
  import { core } from "../../lib/store.svelte";

  interface Props {
    onnavigate?: (index: number) => void;
  }
  let { onnavigate }: Props = $props();

  const app = $derived(core.state?.app);
  const committed = $derived(app?.committed);

  const isRunning = $derived(app?.state === "running");
  const isPaused = $derived(app?.state === "paused");
  const isError = $derived(app?.state === "error");

  // Always read committed flags from core.state.app (never uncommitted draft).
  const translateOn = $derived(
    app?.translateEnabled ?? Boolean(committed?.translate?.enabled ?? true),
  );
  const recordOn = $derived(
    app?.recordEnabled ?? Boolean(committed?.record?.enabled ?? false),
  );
  const recordLabel = $derived(
    app?.recording
      ? isPaused
        ? "已暂停"
        : "录制中"
      : recordOn
        ? "开启"
        : "未开启",
  );
  const showLiveFirst = $derived(isRunning || isPaused);

  const actionStem = $derived(
    translateOn && recordOn
      ? "翻译与记录"
      : translateOn
        ? "实时翻译"
        : recordOn
          ? "识别与记录"
          : "语音识别",
  );

  const primaryLabel = $derived(
    isRunning
      ? `暂停${actionStem}`
      : isPaused
        ? `继续${actionStem}`
        : isError
          ? "重试"
          : `开始${actionStem}`,
  );
  const primaryIcon = $derived(isRunning ? "pause" : "play");
  const canStop = $derived(
    ["starting", "running", "paused", "stopping"].includes(
      app?.state ?? "idle",
    ),
  );

  // Live audio / VAD level readout while running.
  const audioLevel = $derived(core.audioLevel);
  const levelPct = $derived(
    Math.max(0, Math.min(100, ((audioLevel.rms_db + 60) / 60) * 100)),
  );
  const dbText = $derived(
    audioLevel.rms_db <= -59.5 ? "-60 dB" : `${Math.round(audioLevel.rms_db)} dB`,
  );

  // Scrollable recent subtitles (up to 50 rows), auto-scroll unless hovered or scrolled up.
  const recentRows = $derived(core.subtitles.slice(-50));
  const finalizedCount = $derived(
    recentRows.filter((row) => !row.draft).length,
  );
  const draftRow = $derived(
    recentRows.find((row) => Boolean(row.draft)) ?? null,
  );
  const hasDraft = $derived(draftRow !== null);
  const hasBilingualDraft = $derived(
    Boolean(
      draftRow &&
        draftRow.translation &&
        draftRow.translation !== draftRow.original,
    ),
  );

  let listEl: HTMLElement | undefined = $state();
  let listHovered = $state(false);
  let listPinnedUp = $state(false);
  let copiedAll = $state(false);
  let copyTimer: ReturnType<typeof setTimeout> | null = null;

  function onListScroll() {
    if (!listEl) return;
    const dist = listEl.scrollHeight - listEl.scrollTop - listEl.clientHeight;
    listPinnedUp = dist > 28;
  }

  $effect(() => {
    void recentRows.length;
    const last = recentRows[recentRows.length - 1];
    void last?.translation;
    void last?.original;
    void last?.unstable;
    if (recentRows.length === 0) {
      listPinnedUp = false;
      return;
    }
    tick().then(() => {
      if (!listEl || listHovered || listPinnedUp) return;
      listEl.scrollTop = listEl.scrollHeight;
    });
  });

  async function copyAllSubtitles() {
    if (recentRows.length === 0) return;
    const showOrig = committed?.subtitle.show_original ?? true;
    const text = recentRows
      .filter((r) => !r.draft)
      .map((r) => {
        const hasTrans = r.translation && r.translation !== r.original;
        if (showOrig && hasTrans && r.original) {
          return `${r.original}\n${r.translation}`;
        }
        return r.translation || r.original;
      })
      .filter(Boolean)
      .join("\n\n");
    if (!text) return;
    try {
      await navigator.clipboard.writeText(text);
      copiedAll = true;
      if (copyTimer) clearTimeout(copyTimer);
      copyTimer = setTimeout(() => {
        copiedAll = false;
      }, 1800);
    } catch {
      // Clipboard API unavailable in restricted context.
    }
  }
</script>

<div class="page-col">
  <PageHeading title="实时处理" />

  <GlassPanel padding={22} gap={14}>
    <div class="status-panel">
      <div class="status-head">
        <h2>{app?.statusTitle ?? "…"}</h2>
        {#if isRunning}
          <div class="vad-strip" aria-label="实时音频输入电平">
            <span
              class="vad-dot"
              class:speech={audioLevel.in_speech}
              aria-hidden="true"
            ></span>
            <span class="vad-label">
              {audioLevel.in_speech ? "人声" : "静音"}
            </span>
            <div class="vad-track" aria-hidden="true">
              <div
                class="vad-fill"
                class:speech={audioLevel.in_speech}
                style:width="{levelPct}%"
              ></div>
            </div>
            <span class="vad-db">{dbText}</span>
          </div>
        {/if}
      </div>

      <p class="detail">{app?.statusDetail ?? ""}</p>

      <div class="mode-chips">
        <button
          type="button"
          class="chip"
          class:active={translateOn}
          aria-pressed={translateOn}
          onclick={() => void call("app.toggleTranslation")}
          title="即时切换实时翻译"
        >
          <Icon name="translate" size={13} />
          <span>实时翻译：{translateOn ? "开启" : "关闭"}</span>
        </button>

        <button
          type="button"
          class="chip"
          class:active={recordOn}
          aria-pressed={recordOn}
          onclick={() => void call("app.toggleRecord")}
          title="即时切换会话记录"
        >
          <Icon name="document" size={13} />
          <span>保存记录：{recordOn ? "开启" : "未开启"}</span>
        </button>
      </div>

      <div class="actions">
        <Button
          variant="primary"
          icon={primaryIcon}
          disabled={app?.busy}
          onclick={() => void call("app.togglePause")}
        >
          {primaryLabel}
        </Button>
        {#if canStop}
          <Button
            variant="quiet"
            icon="stop"
            disabled={app?.state === "stopping"}
            onclick={() => void call("app.stop")}
          >
            停止
          </Button>
        {/if}
      </div>
    </div>
  </GlassPanel>

  {#snippet recentPanel()}
    <GlassPanel padding={18} gap={10}>
      <div class="recent-head">
        <div class="recent-title-group">
          <h3>最近字幕</h3>
          {#if finalizedCount > 0 || hasDraft}
            <span class="recent-count">
              {#if finalizedCount > 0}{finalizedCount} 条{/if}{#if finalizedCount > 0 && hasDraft}{" · "}{/if}{#if hasDraft}{hasBilingualDraft ? "实时译出中" : "实时识别中"}{/if}
            </span>
          {/if}
        </div>
        <div class="recent-tools">
          <Button
            variant="quiet"
            icon={copiedAll ? "check" : "copy"}
            disabled={finalizedCount === 0}
            onclick={copyAllSubtitles}
          >
            {copiedAll ? "已复制" : "复制全部"}
          </Button>
          <Button
            variant="quiet"
            icon="trash"
            disabled={recentRows.length === 0}
            onclick={() => void call("app.clearSubtitles")}
          >
            清空
          </Button>
          <Button
            variant="quiet"
            icon="subtitles"
            onclick={() => void call("app.toggleSubtitles")}
          >
            {app?.subtitleVisible ? "隐藏悬浮字幕" : "显示悬浮字幕"}
          </Button>
        </div>
      </div>

      {#if recentRows.length === 0}
        <div class="empty">
          <p class="empty-title">暂无字幕</p>
          <p class="empty-hint">开始会话后，识别原文和译文会在此滚动显示。</p>
        </div>
      {:else}
        <!-- svelte-ignore a11y_no_static_element_interactions -->
        <div
          class="recent-list"
          class:compact={showLiveFirst}
          bind:this={listEl}
          onscroll={onListScroll}
          onpointerenter={() => (listHovered = true)}
          onpointerleave={() => (listHovered = false)}
        >
          {#each recentRows as row (row.id)}
            <div class="recent-row" class:is-draft={Boolean(row.draft)}>
              {#if row.draft}
                <span class="draft-dot" aria-hidden="true"></span>
              {/if}
              <div class="recent-row-body">
                <SubtitleEntry
                  original={row.original}
                  translation={row.translation}
                  unstable={row.unstable ?? ""}
                  showOriginal={committed?.subtitle.show_original ?? true}
                  textSize={16}
                  draft={Boolean(row.draft)}
                  streaming={Boolean(row.streaming)}
                />
              </div>
            </div>
          {/each}
        </div>
      {/if}
    </GlassPanel>
  {/snippet}

  {#if showLiveFirst}
    {@render recentPanel()}
  {/if}

  <div class="cards">
    <GlassPanel padding={16} gap={6} class="card">
      <div class="card-head">
        <Icon name="audio" size={16} />
        <span class="card-title">声音来源</span>
      </div>
      <p class="card-value">{app?.sourceLabel ?? ""}</p>
      <div class="card-action">
        <Button variant="quiet" icon="arrow" onclick={() => onnavigate?.(1)}>
          更改来源
        </Button>
      </div>
    </GlassPanel>
    <GlassPanel padding={16} gap={6} class="card">
      <div class="card-head">
        <Icon name="mic" size={16} />
        <span class="card-title">语音识别</span>
      </div>
      <p class="card-value">{app?.modelLabel ?? ""}</p>
      <p class="card-sub">源语言 · {app?.sourceLanguageLabel ?? ""}</p>
      <div class="card-action">
        <Button variant="quiet" icon="arrow" onclick={() => onnavigate?.(2)}>
          调整识别
        </Button>
      </div>
    </GlassPanel>
    <GlassPanel padding={16} gap={6} class="card">
      <div class="card-head">
        <Icon name="translate" size={16} />
        <span class="card-title">实时翻译</span>
        <span class="status-tag" class:active={translateOn}>
          {translateOn ? "开启" : "关闭"}
        </span>
      </div>
      <p class="card-value">
        {translateOn ? (app?.translationModelLabel ?? "") : "已关闭"}
      </p>
      <p class="card-sub">目标语言 · {app?.targetLanguageLabel ?? ""}</p>
      <div class="card-action">
        <Button variant="quiet" icon="arrow" onclick={() => onnavigate?.(3)}>
          配置翻译
        </Button>
      </div>
    </GlassPanel>
    <GlassPanel padding={16} gap={6} class="card">
      <div class="card-head">
        <Icon name="document" size={16} />
        <span class="card-title">记录与纪要</span>
        <span class="status-tag" class:active={recordOn}>
          {recordLabel}
        </span>
      </div>
      <p class="card-value">{recordOn ? "自动保存会话" : "不自动保存"}</p>
      <p class="card-sub">会议纪要与导出</p>
      <div class="card-action">
        <Button variant="quiet" icon="arrow" onclick={() => onnavigate?.(5)}>
          查看纪要
        </Button>
      </div>
    </GlassPanel>
  </div>

  {#if !showLiveFirst}
    {@render recentPanel()}
  {/if}
</div>

<style>
  .page-col {
    display: flex;
    flex-direction: column;
    gap: 18px;
  }
  .status-panel {
    display: flex;
    flex-direction: column;
    gap: 10px;
  }
  .status-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 16px;
    flex-wrap: wrap;
  }
  .status-head h2 {
    margin: 0;
    font-size: 22px;
    font-weight: 600;
  }
  .vad-strip {
    display: inline-flex;
    align-items: center;
    gap: 8px;
    padding: 5px 10px;
    border-radius: var(--lt-radius-control);
    background: var(--md-sys-color-surface-container);
    border: 1px solid var(--md-sys-color-outline-variant);
    font-size: 12px;
    font-variant-numeric: tabular-nums;
  }
  .vad-dot {
    width: 7px;
    height: 7px;
    border-radius: var(--lt-radius-full);
    background: var(--md-sys-color-outline);
    flex: none;
    transition: background-color var(--lt-fast) var(--lt-ease);
  }
  .vad-dot.speech {
    background: var(--lt-success);
  }
  .vad-label {
    color: var(--md-sys-color-on-surface-variant);
    min-width: 26px;
  }
  .vad-track {
    width: 108px;
    height: 6px;
    border-radius: var(--lt-radius-full);
    background: var(--md-sys-color-surface-container-highest);
    overflow: hidden;
  }
  .vad-fill {
    height: 100%;
    border-radius: var(--lt-radius-full);
    background: var(--md-sys-color-primary);
    transition:
      width 120ms linear,
      background-color var(--lt-fast) var(--lt-ease);
  }
  .vad-fill.speech {
    background: var(--lt-success);
  }
  .vad-db {
    min-width: 44px;
    text-align: right;
    color: var(--md-sys-color-on-surface-variant);
    font-variant-numeric: tabular-nums;
  }
  .detail {
    margin: 0;
    color: var(--md-sys-color-on-surface-variant);
  }
  .mode-chips {
    display: flex;
    gap: 8px;
    flex-wrap: wrap;
  }
  .chip {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 5px 11px;
    border-radius: var(--lt-radius-full);
    border: 1px solid var(--md-sys-color-outline-variant);
    background: var(--md-sys-color-surface-container);
    font: inherit;
    font-size: 12px;
    color: var(--md-sys-color-on-surface-variant);
    cursor: default;
    user-select: none;
    transition:
      background-color var(--lt-fast) var(--lt-ease),
      border-color var(--lt-fast) var(--lt-ease),
      color var(--lt-fast) var(--lt-ease);
  }
  .chip:hover {
    background: var(--md-sys-color-surface-container-high);
  }
  .chip.active {
    background: color-mix(in oklab, var(--md-sys-color-primary) 14%, transparent);
    border-color: color-mix(in oklab, var(--md-sys-color-primary) 50%, transparent);
    color: var(--md-sys-color-primary);
    font-weight: 500;
  }
  .status-tag {
    font-size: 11px;
    padding: 1px 6px;
    border-radius: var(--lt-radius-full);
    background: var(--md-sys-color-surface-container);
    color: var(--md-sys-color-on-surface-variant);
    margin-left: auto;
  }
  .status-tag.active {
    background: color-mix(in oklab, var(--lt-success) 20%, transparent);
    color: var(--lt-success);
    font-weight: 500;
  }
  .actions {
    display: flex;
    gap: 10px;
    margin-top: 4px;
  }
  .cards {
    display: grid;
    grid-template-columns: repeat(2, 1fr);
    gap: 14px;
  }
  .cards :global(.card) {
    min-width: 0;
    display: flex;
    flex-direction: column;
    align-items: flex-start;
  }
  .card-action {
    margin-top: auto;
    padding-top: 4px;
  }
  .card-head {
    display: flex;
    align-items: center;
    gap: 8px;
    width: 100%;
    color: var(--md-sys-color-on-surface-variant);
  }
  .card-title {
    font-size: 14px;
    font-weight: 500;
  }
  .card-value {
    margin: 0;
    font-weight: 600;
    font-size: 14px;
    line-height: 1.4;
    word-break: break-all;
    overflow-wrap: anywhere;
    display: -webkit-box;
    -webkit-line-clamp: 2;
    line-clamp: 2;
    -webkit-box-orient: vertical;
    overflow: hidden;
  }
  .card-sub {
    margin: 0;
    font-size: 12px;
    color: var(--md-sys-color-on-surface-variant);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    max-width: 100%;
  }
  .recent-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    flex-wrap: wrap;
  }
  .recent-title-group {
    display: flex;
    align-items: baseline;
    gap: 8px;
  }
  .recent-head h3 {
    margin: 0;
    font-size: 16px;
    font-weight: 600;
  }
  .recent-count {
    font-size: 12px;
    color: var(--md-sys-color-on-surface-variant);
    font-variant-numeric: tabular-nums;
  }
  .recent-tools {
    display: flex;
    align-items: center;
    gap: 4px;
    flex-wrap: wrap;
  }
  .recent-list {
    max-height: 280px;
    overflow-y: auto;
    display: flex;
    flex-direction: column;
    gap: 10px;
    padding-right: 4px;
    user-select: text;
  }
  .recent-list.compact {
    max-height: 208px;
  }
  .recent-row {
    display: flex;
    align-items: flex-start;
    gap: 8px;
    padding-bottom: 10px;
    border-bottom: 1px solid
      color-mix(in oklab, var(--md-sys-color-outline-variant) 55%, transparent);
  }
  .recent-row:has(+ .is-draft) {
    border-bottom-color: transparent;
    padding-bottom: 2px;
  }
  .recent-row:last-child {
    padding-bottom: 0;
    border-bottom: none;
  }
  .recent-row-body {
    flex: 1;
    min-width: 0;
  }
  .recent-row.is-draft {
    padding: 8px 10px;
    border-bottom: none;
    border-radius: var(--lt-radius-control);
    background: color-mix(in oklab, var(--md-sys-color-primary) 5%, transparent);
  }
  .draft-dot {
    width: 6px;
    height: 6px;
    margin-top: 6px;
    border-radius: var(--lt-radius-full);
    background: var(--md-sys-color-primary);
    flex: none;
  }
  .empty-title {
    margin: 0 0 6px;
    color: var(--md-sys-color-on-surface-variant);
  }
  .empty-hint {
    margin: 0 0 4px;
    font-size: 12px;
    color: var(--md-sys-color-outline);
  }
  @media (forced-colors: active) {
    .chip {
      border-color: ButtonBorder;
    }
    .chip[aria-pressed="true"] {
      forced-color-adjust: none;
      background: Highlight;
      color: HighlightText;
      border-color: Highlight;
    }
    .status-tag {
      border: 1px solid CanvasText;
    }
    .status-tag.active {
      forced-color-adjust: none;
      background: Highlight;
      color: HighlightText;
      border-color: Highlight;
    }
    .vad-track {
      border: 1px solid ButtonBorder;
    }
    .vad-fill,
    .vad-fill.speech {
      forced-color-adjust: none;
      background: Highlight;
    }
    .vad-dot.speech {
      forced-color-adjust: none;
      background: Highlight;
    }
    .recent-row.is-draft {
      border: 1px solid Highlight;
    }
    .draft-dot {
      forced-color-adjust: none;
      background: Highlight;
    }
  }
</style>
