<script lang="ts">
  import { onMount, tick } from "svelte";
  import { getCurrentWindow, LogicalSize } from "@tauri-apps/api/window";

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

  initAppearance("subtitle", {
    forceDark: true,
    materialEnabled: () => opacity > 0,
  });

  const width = $derived(
    Math.min(subtitle?.width ?? 900, screen.availWidth - 32),
  );
  // Keep committed rows intact up to maxLines so a transient live draft never
  // evicts the just-finished sentence or actively streaming SSE translation.
  const committedRows = $derived(
    core.subtitles.filter((row) => !row.draft).slice(-maxLines),
  );
  const draftRow = $derived(
    core.subtitles.find((row) => Boolean(row.draft)) ?? null,
  );
  const rows = $derived(
    draftRow ? [...committedRows, draftRow] : committedRows,
  );
  const appState = $derived(core.state?.app.state ?? "idle");
  const statusTitle = $derived(core.state?.app.statusTitle ?? "");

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
    opacity <= 0
      ? 0
      : appearanceState.material === "native"
        ? opacity * 0.55
        : opacity * 0.85,
  );

  let viewport: HTMLElement | undefined = $state();
  let lines: HTMLElement | undefined = $state();

  // 用户往上滚动看历史字幕时不再被新字幕拽回底部。
  let userPinned = $state(false);
  let programmaticScroll = false;
  const PIN_THRESHOLD_PX = 48;

  function scrollToBottom() {
    if (!viewport) return;
    programmaticScroll = true;
    viewport.scrollTop = viewport.scrollHeight;
    requestAnimationFrame(() => {
      programmaticScroll = false;
    });
  }

  // Keep the newest row visible (Flickable contentY behavior),
  // unless the user scrolled up to read history.
  $effect(() => {
    const count = core.subtitles.length;
    const locked = clickThrough;
    void core.subtitles;
    void maxLines;
    void fontSize;
    tick().then(() => {
      if (!viewport) return;
      // 锁定穿透时用户无法滚轮滚动，必须立即解除固定回到最新；
      // 历史被清空或内容不再溢出时也解除固定，避免下一场会话卡在顶部。
      const maxScroll = viewport.scrollHeight - viewport.clientHeight;
      if (locked || count === 0 || maxScroll <= 1) userPinned = false;
      if (!userPinned) scrollToBottom();
    });
  });

  function onViewportScroll() {
    if (!viewport || clickThrough || programmaticScroll) return;
    const maxScroll = viewport.scrollHeight - viewport.clientHeight;
    const distFromBottom = maxScroll - viewport.scrollTop;
    // 溢出很浅（<= 2 * 阈值）时按比例缩小容差，保证滚到顶部一定能进入固定状态。
    const threshold = Math.min(PIN_THRESHOLD_PX, maxScroll / 2);
    userPinned = maxScroll > 1 && distFromBottom > threshold;
  }

  function jumpToLatest() {
    userPinned = false;
    tick().then(() => scrollToBottom());
  }

  // Resize the native window to content: min(content + 32, 0.6 * availHeight).
  onMount(() => {
    if (!win || !lines) return;
    const observer = new ResizeObserver(() => {
      const height = Math.min(
        Math.ceil((lines?.scrollHeight ?? 0) + 32),
        Math.floor(screen.availHeight * 0.6),
      );
      void win.setSize(new LogicalSize(width, Math.max(56, height)));
    });
    observer.observe(lines);
    return () => observer.disconnect();
  });

  function onMouseDown(event: MouseEvent) {
    if (clickThrough || event.button !== 0) return;
    // 按钮区域不触发窗口拖动，否则 startDragging 会吞掉按钮的 click。
    if ((event.target as HTMLElement).closest(".toolbar, .jump-latest")) return;
    void win?.startDragging();
  }

  function onWheel(event: WheelEvent) {
    if (event.ctrlKey) {
      event.preventDefault();
      void call("app.adjustFont", { delta: event.deltaY > 0 ? -1 : 1 });
    }
    // Plain wheel scrolls natively inside the viewport.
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
    class:clear={opacity <= 0}
    class:click-through={clickThrough}
    style:width="{width}px"
    style:background={alpha > 0 ? `rgba(6 8 12 / ${alpha})` : "transparent"}
  >
    <div class="viewport" bind:this={viewport} onscroll={onViewportScroll}>
      <div class="lines" bind:this={lines}>
        {#each rows as row (row.id)}
          <SubtitleEntry
            original={row.original}
            translation={row.translation}
            {showOriginal}
            textSize={fontSize}
            draft={Boolean(row.draft)}
            streaming={Boolean(row.streaming)}
            onDark
          />
        {/each}
        {#if showStatus}
          <p class="status" style:font-size="{statusSize}px">{statusText}</p>
        {/if}
      </div>
    </div>
    {#if userPinned && !clickThrough}
      <button class="jump-latest" onclick={jumpToLatest}>↓ 回到最新</button>
    {/if}
    {#if !clickThrough}
      <div class="toolbar">
        <button class="tool" onclick={() => void call("app.toggleClickThrough")}>
          锁定穿透
        </button>
        <button class="tool" onclick={() => void showControlCenter()}>
          控制中心
        </button>
        <button class="tool" onclick={() => void call("app.toggleSubtitles")}>
          隐藏
        </button>
      </div>
    {/if}
  </div>
</div>

<style>
  .overlay {
    display: flex;
    justify-content: center;
    padding: 0;
  }
  .box {
    position: relative;
    border-radius: var(--lt-radius-overlay, 12px);
    overflow: hidden;
    backdrop-filter: blur(16px);
    -webkit-backdrop-filter: blur(16px);
    box-shadow: 0 8px 24px -4px rgb(0 0 0 / 0.4);
    border: 1px solid rgb(255 255 255 / 0.14);
    cursor: move;
    user-select: none;
    transition:
      border-color var(--lt-fast) var(--lt-ease),
      box-shadow var(--lt-fast) var(--lt-ease);
  }
  .box.clear {
    border-color: transparent;
    box-shadow: none;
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
    box-shadow: none;
  }
  .viewport {
    max-height: calc(100vh - 32px);
    overflow-y: auto;
    overflow-x: hidden;
    margin: 16px;
    scrollbar-width: none;
  }
  .viewport::-webkit-scrollbar {
    display: none;
  }
  .lines {
    display: flex;
    flex-direction: column;
    gap: 14px;
    text-align: center;
  }
  .status {
    margin: 0;
    color: #c4d1e4;
  }
  .toolbar {
    position: absolute;
    top: 4px;
    right: 8px;
    display: flex;
    gap: 4px;
    opacity: 0;
    transition: opacity var(--lt-fast) var(--lt-ease);
  }
  .box:hover .toolbar,
  .toolbar:focus-within {
    opacity: 1;
  }
  .tool {
    height: 28px;
    padding: 0 10px;
    border: 1px solid rgb(255 255 255 / 0.12);
    border-radius: var(--lt-radius-sm);
    background: rgb(20 25 35 / 0.85);
    color: #dce5f2;
    font: inherit;
    font-size: 12px;
    cursor: pointer;
    transition:
      background-color var(--lt-fast) var(--lt-ease),
      border-color var(--lt-fast) var(--lt-ease),
      color var(--lt-fast) var(--lt-ease);
  }
  .tool:hover {
    background: rgb(40 48 64 / 0.95);
    border-color: rgb(255 255 255 / 0.25);
    color: #fff;
  }
  .jump-latest {
    position: absolute;
    bottom: 10px;
    left: 50%;
    transform: translateX(-50%);
    height: 28px;
    padding: 0 12px;
    border: 1px solid rgb(255 255 255 / 0.12);
    border-radius: var(--lt-radius-sm);
    background: rgb(20 25 35 / 0.9);
    color: #dce5f2;
    font: inherit;
    font-size: 12px;
    cursor: pointer;
  }
  .jump-latest:hover {
    background: rgb(40 48 64 / 0.95);
    color: #fff;
  }
</style>
