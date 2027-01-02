<script lang="ts">
  import { onMount, tick } from "svelte";
  import { getCurrentWindow, LogicalSize } from "@tauri-apps/api/window";

  import Icon from "../lib/components/Icon.svelte";
  import SubtitleEntry from "../lib/components/SubtitleEntry.svelte";
  import { call, showControlCenter } from "../lib/core";
  import { core } from "../lib/store.svelte";
  import {
    appearanceState,
    initAppearance,
  } from "../lib/theme/appearance.svelte";

  const inTauri =
    typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;
  const win = inTauri ? getCurrentWindow() : null;

  const committed = $derived(core.state?.app.committed);
  const subtitle = $derived(committed?.subtitle);
  const fontSize = $derived(subtitle?.font_size ?? 22);
  const opacity = $derived(subtitle?.opacity ?? 0.75);
  const showOriginal = $derived(subtitle?.show_original ?? true);
  const maxLines = $derived(Math.max(1, subtitle?.max_lines ?? 3));
  const clickThrough = $derived(
    core.state?.app.subtitleClickThrough ?? subtitle?.click_through ?? false,
  );
  const isTransparent = $derived(opacity <= 0.05);

  initAppearance("subtitle", {
    forceDark: true,
    materialEnabled: () => opacity > 0.05,
  });

  const width = $derived(
    Math.min(subtitle?.width ?? 900, screen.availWidth - 32),
  );

  // Render ALL finalized history rows (up to 50) plus optional live draft so
  // users can smoothly scroll back through earlier sentences in the overlay.
  const finalizedRows = $derived(
    core.subtitles.filter((row) => !row.draft).slice(-50),
  );
  const draftRow = $derived(
    core.subtitles.find((row) => Boolean(row.draft)) ?? null,
  );
  const rows = $derived(
    draftRow ? [...finalizedRows, draftRow] : finalizedRows,
  );

  const appState = $derived(core.state?.app.state ?? "idle");
  const statusTitle = $derived(core.state?.app.statusTitle ?? "");
  const isRunning = $derived(appState === "running");

  const showStatus = $derived(
    rows.length === 0 ||
      ["paused", "starting", "stopping", "error"].includes(appState),
  );
  const statusText = $derived(
    rows.length === 0
      ? appState === "running"
        ? "等待声音…"
        : statusTitle
      : statusTitle,
  );
  const statusSize = $derived(Math.max(12, fontSize * 0.7));

  // Native material already supplies translucency; without it, darken more.
  const alpha = $derived(
    isTransparent
      ? 0
      : appearanceState.material === "native"
        ? opacity * 0.55
        : opacity * 0.85,
  );

  const ROW_GAP = 12;
  const TOP_BAR_HEIGHT = 36;
  const VIEWPORT_TOP_PAD = 2;
  const VIEWPORT_BOTTOM_PAD = 14;
  const BOX_BORDER_Y = 2;

  const estimatedViewportHeight = $derived.by(() => {
    const transH = Math.ceil(fontSize * 1.4);
    const origH = showOriginal
      ? Math.ceil(Math.max(11, fontSize * 0.72) * 1.4) + 5
      : 0;
    const singleRow = transH + origH;
    const slots = Math.max(1, maxLines) + (draftRow ? 1 : 0);
    return Math.ceil(
      slots * singleRow +
        Math.max(0, slots - 1) * ROW_GAP +
        VIEWPORT_TOP_PAD +
        VIEWPORT_BOTTOM_PAD,
    );
  });

  let measuredViewportMax = $state<number | null>(null);
  const screenCap = $derived(
    Math.max(
      120,
      Math.floor(screen.availHeight * 0.6) - TOP_BAR_HEIGHT - BOX_BORDER_Y,
    ),
  );
  const viewportMaxHeight = $derived(
    Math.min(screenCap, measuredViewportMax ?? estimatedViewportHeight),
  );

  let box: HTMLElement | undefined = $state();
  let viewport: HTMLElement | undefined = $state();
  let lines: HTMLElement | undefined = $state();

  // Keep user's scroll position when reading earlier history.
  let userPinned = $state(false);
  let programmaticScroll = false;
  const PIN_THRESHOLD_PX = 36;

  let copiedLatest = $state(false);
  let copyTimer: ReturnType<typeof setTimeout> | null = null;

  function scrollToBottom() {
    if (!viewport) return;
    programmaticScroll = true;
    viewport.scrollTop = viewport.scrollHeight;
    requestAnimationFrame(() => {
      programmaticScroll = false;
    });
  }

  function measureMaxLinesHeight() {
    if (!lines) {
      measuredViewportMax = null;
      return;
    }
    const children = Array.from(lines.children) as HTMLElement[];
    if (children.length === 0) {
      measuredViewportMax = null;
      return;
    }
    const visibleSlots = Math.min(
      children.length,
      maxLines + (draftRow ? 1 : 0) + (showStatus ? 1 : 0),
    );
    const tail = children.slice(-visibleSlots);
    let total = 0;
    for (let i = 0; i < tail.length; i += 1) {
      total += tail[i].getBoundingClientRect().height;
      if (i > 0) total += ROW_GAP;
    }
    measuredViewportMax =
      total > 0
        ? Math.ceil(total + VIEWPORT_TOP_PAD + VIEWPORT_BOTTOM_PAD + 2)
        : null;
  }

  function syncNativeSize() {
    if (!win || !box) return;
    const measuredBoxH = Math.ceil(box.getBoundingClientRect().height);
    const totalHeight = Math.min(
      Math.max(76, measuredBoxH),
      Math.floor(screen.availHeight * 0.6),
    );
    void win.setSize(new LogicalSize(width, totalHeight));
  }

  $effect(() => {
    const count = rows.length;
    const locked = clickThrough;
    void rows;
    void draftRow?.original;
    void draftRow?.translation;
    void draftRow?.unstable;
    void maxLines;
    void fontSize;
    void showOriginal;
    void width;
    tick().then(() => {
      measureMaxLinesHeight();
      tick().then(() => {
        syncNativeSize();
        if (!viewport) return;
        const maxScroll = viewport.scrollHeight - viewport.clientHeight;
        if (locked || count === 0 || maxScroll <= 1) userPinned = false;
        if (!userPinned) scrollToBottom();
      });
    });
  });

  function onViewportScroll() {
    if (!viewport || clickThrough || programmaticScroll) return;
    const maxScroll = viewport.scrollHeight - viewport.clientHeight;
    const distFromBottom = maxScroll - viewport.scrollTop;
    const threshold = Math.min(PIN_THRESHOLD_PX, maxScroll / 2);
    userPinned = maxScroll > 1 && distFromBottom > threshold;
  }

  function jumpToLatest() {
    userPinned = false;
    tick().then(() => scrollToBottom());
  }

  async function copyLatestSubtitle() {
    const target =
      finalizedRows[finalizedRows.length - 1] ?? rows[rows.length - 1];
    if (!target) return;
    const text = target.translation || target.original;
    if (!text) return;
    let copied = false;
    try {
      await navigator.clipboard.writeText(text);
      copied = true;
    } catch {
      try {
        const res = await call<{ ok: boolean }>("app.copyText", { text });
        copied = Boolean(res?.ok);
      } catch {
        copied = false;
      }
    }
    if (copied) {
      copiedLatest = true;
      if (copyTimer) clearTimeout(copyTimer);
      copyTimer = setTimeout(() => {
        copiedLatest = false;
      }, 1600);
    }
  }

  onMount(() => {
    if (!lines) return;
    const observer = new ResizeObserver(() => {
      measureMaxLinesHeight();
      syncNativeSize();
    });
    observer.observe(lines);
    return () => {
      observer.disconnect();
      if (copyTimer) clearTimeout(copyTimer);
    };
  });

  function onMouseDown(event: MouseEvent) {
    if (clickThrough || event.button !== 0) return;
    if ((event.target as HTMLElement).closest(".pill-toolbar, .jump-latest")) {
      return;
    }
    void win?.startDragging();
  }

  function onWheel(event: WheelEvent) {
    if (event.ctrlKey) {
      event.preventDefault();
      void call("app.adjustFont", { delta: event.deltaY > 0 ? -1 : 1 });
    }
  }
</script>

<div
  class="overlay"
  role="presentation"
  onmousedown={onMouseDown}
  onwheel={onWheel}
>
  <div
    class="box"
    bind:this={box}
    class:clear={isTransparent}
    class:click-through={clickThrough}
    style:width="{width}px"
    style:background={alpha > 0 ? `rgba(6 8 12 / ${alpha})` : "transparent"}
  >
    <!-- Dedicated top pill strip prevents the hover bar from ever occluding line 1 -->
    <div class="top-bar">
      {#if !clickThrough}
        <div class="pill-toolbar" role="toolbar" aria-label="字幕悬浮窗控制">
          <button
            type="button"
            class="pill-btn"
            aria-label={isRunning ? "暂停会话" : "开始或继续会话"}
            title={isRunning ? "暂停" : "继续"}
            onclick={() => void call("app.togglePause")}
          >
            <Icon name={isRunning ? "pause" : "play"} size={13} />
          </button>
          <button
            type="button"
            class="pill-btn"
            aria-label="缩小字号"
            title="缩小字号"
            onclick={() => void call("app.adjustFont", { delta: -2 })}
          >
            <Icon name="minus" size={13} />
          </button>
          <button
            type="button"
            class="pill-btn"
            aria-label="放大字号"
            title="放大字号"
            onclick={() => void call("app.adjustFont", { delta: 2 })}
          >
            <Icon name="plus" size={13} />
          </button>
          <button
            type="button"
            class="pill-btn"
            disabled={rows.length === 0}
            aria-label={copiedLatest ? "已复制最新译文" : "复制最新译文"}
            title={copiedLatest ? "已复制" : "复制最新译文"}
            onclick={copyLatestSubtitle}
          >
            <Icon name={copiedLatest ? "check" : "copy"} size={13} />
          </button>
          <button
            type="button"
            class="pill-btn"
            disabled={rows.length === 0}
            aria-label="清空字幕"
            title="清空字幕"
            onclick={() => void call("app.clearSubtitles")}
          >
            <Icon name="trash" size={13} />
          </button>
          <span class="pill-sep" aria-hidden="true"></span>
          <button
            type="button"
            class="pill-btn"
            aria-label="锁定点击穿透"
            title="锁定穿透"
            onclick={() => void call("app.toggleClickThrough")}
          >
            <Icon name="lock" size={13} />
          </button>
          <button
            type="button"
            class="pill-btn"
            aria-label="打开控制中心"
            title="控制中心"
            onclick={() => void showControlCenter()}
          >
            <Icon name="panel" size={13} />
          </button>
          <button
            type="button"
            class="pill-btn"
            aria-label="隐藏悬浮字幕"
            title="隐藏"
            onclick={() => void call("app.toggleSubtitles")}
          >
            <Icon name="eye-off" size={13} />
          </button>
        </div>
      {/if}
    </div>

    <div
      class="viewport"
      bind:this={viewport}
      style:max-height="{viewportMaxHeight}px"
      onscroll={onViewportScroll}
    >
      <div class="lines" bind:this={lines}>
        {#each rows as row (row.id)}
          <div class="line-item">
            <SubtitleEntry
              original={row.original}
              translation={row.translation}
              unstable={row.unstable ?? ""}
              {showOriginal}
              textSize={fontSize}
              draft={Boolean(row.draft)}
              streaming={Boolean(row.streaming)}
              onDark
              transparentBg={isTransparent}
            />
          </div>
        {/each}
        {#if showStatus}
          <p
            class="status"
            class:transparent-bg={isTransparent}
            style:font-size="{statusSize}px"
          >
            {statusText}
          </p>
        {/if}
      </div>
    </div>

    {#if userPinned && !clickThrough}
      <button type="button" class="jump-latest" onclick={jumpToLatest}>
        ↓ 回到最新
      </button>
    {/if}
  </div>
</div>

<style>
  .overlay {
    display: flex;
    justify-content: center;
    padding: 0;
    overflow: hidden;
  }
  .box {
    position: relative;
    box-sizing: border-box;
    display: flex;
    flex-direction: column;
    border-radius: var(--lt-radius-card);
    overflow: hidden;
    contain: layout paint;
    backdrop-filter: blur(16px);
    -webkit-backdrop-filter: blur(16px);
    border: 1px solid rgb(255 255 255 / 0.14);
    box-shadow: none;
    cursor: move;
    user-select: none;
    transition: border-color var(--lt-fast) var(--lt-ease);
  }
  .box.clear {
    border-color: transparent;
    backdrop-filter: none;
    -webkit-backdrop-filter: none;
  }
  .box.click-through {
    cursor: default;
    pointer-events: none;
  }
  :global(html[data-contrast="high"]) .box,
  :global(html[data-material="solid"]) .box {
    backdrop-filter: none;
    -webkit-backdrop-filter: none;
  }
  :global(html[data-contrast="high"]) .box {
    background: #000 !important;
    border: 2px solid #fff;
  }

  .top-bar {
    box-sizing: border-box;
    height: 36px;
    flex: none;
    display: flex;
    align-items: center;
    justify-content: center;
    padding: 4px 12px 0;
  }

  .pill-toolbar {
    display: inline-flex;
    align-items: center;
    gap: 2px;
    padding: 3px 6px;
    border-radius: var(--lt-radius-full);
    background: rgb(16 20 28 / 0.88);
    border: 1px solid rgb(255 255 255 / 0.16);
    opacity: 0;
    pointer-events: none;
    transition: opacity var(--lt-fast) var(--lt-ease);
  }
  .box:hover .pill-toolbar,
  .pill-toolbar:focus-within {
    opacity: 1;
    pointer-events: auto;
  }
  .pill-btn {
    width: 24px;
    height: 24px;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    border: none;
    border-radius: var(--lt-radius-full);
    background: transparent;
    color: #dbe4f0;
    cursor: default;
    transition:
      background-color var(--lt-fast) var(--lt-ease),
      color var(--lt-fast) var(--lt-ease);
  }
  .pill-btn:hover:not(:disabled) {
    background: rgb(255 255 255 / 0.14);
    color: #ffffff;
  }
  .pill-btn:disabled {
    opacity: 0.35;
  }
  .pill-sep {
    width: 1px;
    height: 14px;
    margin: 0 3px;
    background: rgb(255 255 255 / 0.18);
  }

  .viewport {
    box-sizing: border-box;
    overflow-y: auto;
    overflow-x: hidden;
    padding: 0;
    contain: layout paint;
    scrollbar-width: none;
  }
  .viewport::-webkit-scrollbar {
    display: none;
  }
  .lines {
    box-sizing: border-box;
    display: flex;
    flex-direction: column;
    gap: 12px;
    padding: 2px 18px 14px;
    text-align: center;
  }
  .line-item {
    min-width: 0;
  }
  .status {
    margin: 0;
    color: #c4d1e4;
  }
  .status.transparent-bg {
    color: #ffffff;
    -webkit-text-stroke: 2px rgba(0, 0, 0, 0.88);
    paint-order: stroke fill;
    text-shadow: 0 1px 2px rgba(0, 0, 0, 0.9);
  }
  .jump-latest {
    position: absolute;
    bottom: 10px;
    left: 50%;
    transform: translateX(-50%);
    height: 26px;
    padding: 0 12px;
    border: 1px solid rgb(255 255 255 / 0.18);
    border-radius: var(--lt-radius-full);
    background: rgb(16 20 28 / 0.92);
    color: #eef4fc;
    font: inherit;
    font-size: 12px;
    cursor: default;
  }
  .jump-latest:hover {
    background: rgb(36 44 58 / 0.96);
    color: #ffffff;
  }
  @media (forced-colors: active) {
    .status.transparent-bg {
      -webkit-text-stroke: 0;
    }
    .pill-toolbar,
    .jump-latest {
      background: Canvas;
      border-color: ButtonBorder;
      color: ButtonText;
    }
    .pill-btn {
      color: ButtonText;
    }
  }
</style>
