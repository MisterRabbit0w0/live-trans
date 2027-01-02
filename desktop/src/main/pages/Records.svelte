<script lang="ts">
  import { onMount } from "svelte";

  import Button from "../../lib/components/Button.svelte";
  import Dialog from "../../lib/components/Dialog.svelte";
  import Icon from "../../lib/components/Icon.svelte";
  import IconButton from "../../lib/components/IconButton.svelte";
  import MarkdownView from "../../lib/components/MarkdownView.svelte";
  import SubtitleEntry from "../../lib/components/SubtitleEntry.svelte";
  import Toggle from "../../lib/components/Toggle.svelte";
  import {
    call,
    onEvent,
    type ExportFormat,
    type ExportResult,
    type ExportTrack,
    type SummaryRecord,
  } from "../../lib/core";
  import { core } from "../../lib/store.svelte";
  import { SummaryTracker } from "../../lib/summary.svelte";
  import { entryOrigin, formatRelTime } from "../../lib/time";

  interface RecordItem {
    name: string;
    stem: string;
    size: number;
    size_label: string;
    modified: number;
    date_str: string;
    utterances: number;
    has_summary: boolean;
    is_current: boolean;
  }

  interface RecordEntry {
    seq: number;
    start: number;
    end: number;
    language?: string;
    text: string;
    translation?: string;
  }

  interface RecordDetail {
    name: string;
    stem: string;
    meta: Record<string, unknown>;
    entries: RecordEntry[];
    summary: SummaryRecord | null;
    summaries?: Record<string, SummaryRecord>;
    size_label: string;
    date_str: string;
  }

  const EXPORT_FORMATS: Array<{ value: ExportFormat; label: string }> = [
    { value: "md", label: "Markdown (.md)" },
    { value: "srt", label: "SRT 字幕 (.srt)" },
    { value: "vtt", label: "WebVTT (.vtt)" },
    { value: "txt", label: "纯文本 (.txt)" },
  ];

  const EXPORT_TRACKS: Array<{ value: ExportTrack; label: string }> = [
    { value: "bilingual", label: "双语" },
    { value: "translation", label: "仅译文" },
    { value: "original", label: "仅原文" },
  ];

  const MIME_BY_FORMAT: Record<ExportFormat, string> = {
    md: "text/markdown;charset=utf-8",
    srt: "application/x-subrip;charset=utf-8",
    vtt: "text/vtt;charset=utf-8",
    txt: "text/plain;charset=utf-8",
  };

  let records = $state<RecordItem[]>([]);
  let loadingList = $state(false);
  let selectedName = $state<string | null>(null);
  let selectedDetail = $state<RecordDetail | null>(null);
  let loadingDetail = $state(false);
  let selectSeq = 0;

  let summaryMode = $state<"minutes" | "concise">("minutes");
  let activeTab = $state<"summary" | "transcript">("summary");
  let deleteDialogOpen = $state(false);

  // Transcript search + per-utterance copy state
  let searchQuery = $state("");
  let copiedSeq = $state<number | null>(null);
  let copiedSeqTimer: ReturnType<typeof setTimeout> | null = null;

  // Multi-format export popover state
  let exportOpen = $state(false);
  let exportFormat = $state<ExportFormat>("md");
  let exportTrack = $state<ExportTrack>("bilingual");
  let exporting = $state(false);
  let exportAnchor: HTMLElement | undefined = $state();
  let exportPopover: HTMLElement | undefined = $state();
  let exportStyle = $state("");

  // Inline feedback banner (success or error — never silent console-only)
  let feedback = $state<{ text: string; error: boolean } | null>(null);
  let feedbackTimer: ReturnType<typeof setTimeout> | null = null;

  function showFeedback(text: string, error = false) {
    feedback = { text, error };
    if (feedbackTimer) clearTimeout(feedbackTimer);
    if (!error) {
      feedbackTimer = setTimeout(() => {
        feedback = null;
      }, 2600);
    }
  }

  function clearFeedback() {
    if (feedbackTimer) clearTimeout(feedbackTimer);
    feedback = null;
  }

  const tracker = new SummaryTracker({ call, onEvent }, (mode, summary) => {
    if (selectedDetail && tracker.recordName === selectedDetail.name) {
      selectedDetail.summaries = {
        ...(selectedDetail.summaries ?? {}),
        [mode]: summary,
      };
      if (summaryMode === mode) {
        selectedDetail.summary = summary;
      }
    }
    const item = records.find((r) => r.name === tracker.recordName);
    if (item) item.has_summary = true;
  });

  const app = $derived(core.state?.app);
  const recordEnabled = $derived(
    app?.recordEnabled ?? Boolean(app?.committed?.record?.enabled ?? false),
  );

  const selectedItem = $derived(
    records.find((r) => r.name === selectedName) ?? null,
  );
  const isCurrentRecord = $derived(Boolean(selectedItem?.is_current));

  const currentJob = $derived(tracker.jobs[summaryMode]);
  const summarizing = $derived(
    currentJob?.status === "queued" || currentJob?.status === "running",
  );
  const summaryError = $derived(
    currentJob?.status === "error" ? currentJob.error : "",
  );
  const summaryCancelled = $derived(currentJob?.status === "cancelled");

  const activeSummary = $derived(
    tracker.summaryFor(summaryMode) ??
      selectedDetail?.summaries?.[summaryMode] ??
      (selectedDetail?.summary?.mode === summaryMode
        ? selectedDetail.summary
        : null),
  );

  const hasAnySummary = $derived(
    Boolean(
      selectedDetail &&
        (Object.keys(selectedDetail.summaries ?? {}).length > 0 ||
          Object.keys(tracker.summaries).length > 0 ||
          selectedDetail.summary),
    ),
  );

  const timeOrigin = $derived(
    selectedDetail
      ? entryOrigin(selectedDetail.meta, selectedDetail.entries)
      : 0,
  );

  const normalizedQuery = $derived(searchQuery.trim().toLowerCase());
  const filteredEntries = $derived.by(() => {
    const entries = selectedDetail?.entries ?? [];
    if (!normalizedQuery) return entries;
    return entries.filter(
      (entry) =>
        entry.text.toLowerCase().includes(normalizedQuery) ||
        (entry.translation ?? "").toLowerCase().includes(normalizedQuery),
    );
  });

  const modeLabel = $derived(
    summaryMode === "minutes" ? "完整会议纪要" : "极简速览",
  );

  function splitDateLabel(dateStr: string): { year: string; rest: string } {
    const match = /^(\d{4}-)(\d{2}-\d{2}\s+\d{2}:\d{2})(?::\d{2})?$/.exec(
      dateStr.trim(),
    );
    if (!match) return { year: "", rest: dateStr };
    return { year: match[1], rest: match[2] };
  }

  function portal(node: HTMLElement) {
    document.body.appendChild(node);
    return { destroy: () => node.remove() };
  }

  function positionExportPopover() {
    if (!exportAnchor) return;
    const rect = exportAnchor.getBoundingClientRect();
    const popWidth = 286;
    const margin = 12;
    const left = Math.max(
      margin,
      Math.min(rect.right - popWidth, window.innerWidth - popWidth - margin),
    );
    const spaceBelow = window.innerHeight - rect.bottom - margin - 6;
    if (spaceBelow < 220 && rect.top > spaceBelow) {
      const bottom = Math.max(margin, window.innerHeight - rect.top + 6);
      exportStyle = `left:${left}px;bottom:${bottom}px;width:${popWidth}px`;
    } else {
      exportStyle = `left:${left}px;top:${rect.bottom + 6}px;width:${popWidth}px`;
    }
  }

  function toggleExportPopover() {
    if (exportOpen) {
      exportOpen = false;
      return;
    }
    exportOpen = true;
    positionExportPopover();
  }

  function onWindowPointerDown(event: PointerEvent) {
    if (!exportOpen) return;
    const target = event.target as Node;
    if (!exportAnchor?.contains(target) && !exportPopover?.contains(target)) {
      exportOpen = false;
    }
  }

  function onWindowKeydown(event: KeyboardEvent) {
    if (exportOpen && event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      exportOpen = false;
    }
  }

  async function refreshRecords() {
    loadingList = true;
    try {
      const res = (await call<RecordItem[]>("records.list")) ?? [];
      records = res;
      if (selectedName && !records.some((r) => r.name === selectedName)) {
        selectedName = null;
        selectedDetail = null;
        tracker.select(null);
      } else if (!selectedName && records.length > 0) {
        void selectRecord(records[0].name);
      }
    } catch (err) {
      showFeedback(
        `加载记录列表失败：${err instanceof Error ? err.message : String(err)}`,
        true,
      );
    } finally {
      loadingList = false;
    }
  }

  async function selectRecord(name: string) {
    const seq = ++selectSeq;
    selectedName = name;
    exportOpen = false;
    searchQuery = "";
    tracker.select(name);
    loadingDetail = true;
    try {
      const detail = await call<RecordDetail>("records.get", { name });
      if (seq !== selectSeq) return;

      const map: Record<string, SummaryRecord> = {
        ...(detail.summaries ?? {}),
      };
      if (detail.summary) {
        const key = detail.summary.mode || "minutes";
        if (!map[key]) map[key] = detail.summary;
      }
      detail.summaries = map;
      selectedDetail = detail;
      tracker.seed(map, detail.summary);

      if (map.minutes) {
        summaryMode = "minutes";
        activeTab = "summary";
      } else if (map.concise) {
        summaryMode = "concise";
        activeTab = "summary";
      } else if (detail.summary) {
        summaryMode =
          (detail.summary.mode as "minutes" | "concise") || "minutes";
        activeTab = "summary";
      } else {
        summaryMode = "minutes";
        activeTab = detail.entries.length > 0 ? "transcript" : "summary";
      }

      void tracker.refresh(summaryMode);
    } catch (err) {
      if (seq !== selectSeq) return;
      selectedDetail = null;
      showFeedback(
        `获取记录详情失败：${err instanceof Error ? err.message : String(err)}`,
        true,
      );
    } finally {
      if (seq === selectSeq) loadingDetail = false;
    }
  }

  function switchSummaryMode(nextMode: "minutes" | "concise") {
    if (summaryMode === nextMode) return;
    summaryMode = nextMode;
    // Always restore in-flight jobs on modes not yet tracked in this session
    // (including regenerations running on a previously cached mode).
    if (!tracker.jobs[nextMode]) {
      void tracker.refresh(nextMode);
    }
  }

  function handleSummarize(force = false) {
    clearFeedback();
    void tracker.submit(summaryMode, force);
    activeTab = "summary";
  }

  function handleCancelSummary() {
    if (!selectedName) return;
    void tracker.cancel(selectedName, summaryMode);
  }

  async function handleCopy() {
    if (!selectedDetail) return;
    let textToCopy = "";
    if (activeTab === "summary" && activeSummary?.content) {
      textToCopy = activeSummary.content;
    } else {
      textToCopy = filteredEntries
        .map((e) => {
          const t = formatRelTime(e.start, timeOrigin);
          return `${t} ${e.text}${e.translation ? `\n      ${e.translation}` : ""}`;
        })
        .join("\n\n");
    }
    if (!textToCopy) {
      showFeedback("当前无可复制的内容。", true);
      return;
    }
    try {
      await navigator.clipboard.writeText(textToCopy);
      showFeedback(
        activeTab === "summary" && activeSummary
          ? "已复制会议纪要"
          : "已复制对话内容",
      );
    } catch (err) {
      showFeedback(
        `复制失败：${err instanceof Error ? err.message : String(err)}`,
        true,
      );
    }
  }

  async function copySingleUtterance(entry: RecordEntry) {
    const t = formatRelTime(entry.start, timeOrigin);
    const text = entry.translation
      ? `${t} ${entry.text}\n${entry.translation}`
      : `${t} ${entry.text}`;
    try {
      await navigator.clipboard.writeText(text);
      copiedSeq = entry.seq;
      if (copiedSeqTimer) clearTimeout(copiedSeqTimer);
      copiedSeqTimer = setTimeout(() => {
        copiedSeq = null;
      }, 1600);
    } catch (err) {
      showFeedback(
        `复制失败：${err instanceof Error ? err.message : String(err)}`,
        true,
      );
    }
  }

  async function handleExport() {
    if (!selectedName || exporting) return;
    exporting = true;
    try {
      const res = await call<ExportResult>("records.export", {
        name: selectedName,
        format: exportFormat,
        track: exportTrack,
      });
      const blob = new Blob([res.content], {
        type: MIME_BY_FORMAT[exportFormat],
      });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = res.filename;
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      exportOpen = false;
      showFeedback(`已导出 ${res.filename}`);
    } catch (err) {
      showFeedback(
        `导出失败：${err instanceof Error ? err.message : String(err)}`,
        true,
      );
    } finally {
      exporting = false;
    }
  }

  async function confirmDelete() {
    if (!selectedName) return;
    const targetName = selectedName;
    try {
      await call("records.delete", { name: targetName });
      deleteDialogOpen = false;
      tracker.select(null);
      selectedName = null;
      selectedDetail = null;
      showFeedback("已删除记录");
      await refreshRecords();
    } catch (err) {
      deleteDialogOpen = false;
      showFeedback(
        `删除失败：${err instanceof Error ? err.message : String(err)}`,
        true,
      );
    }
  }

  onMount(() => {
    void tracker.listen().then(() => refreshRecords());
    return () => {
      tracker.dispose();
      if (feedbackTimer) clearTimeout(feedbackTimer);
      if (copiedSeqTimer) clearTimeout(copiedSeqTimer);
    };
  });
</script>

<svelte:window
  onpointerdown={onWindowPointerDown}
  onkeydown={onWindowKeydown}
  onresize={() => exportOpen && positionExportPopover()}
/>

<div class="workbench-root">
  {#if feedback}
    <div
      class="feedback-bar"
      class:error={feedback.error}
      role={feedback.error ? "alert" : "status"}
    >
      <Icon name={feedback.error ? "close" : "check"} size={14} />
      <span class="feedback-text">{feedback.text}</span>
      <button
        type="button"
        class="feedback-close"
        aria-label="关闭提示"
        onclick={clearFeedback}
      >
        <Icon name="close" size={13} />
      </button>
    </div>
  {/if}

  <div class="layout">
    <!-- Left Column: Master List -->
    <aside class="master lt-panel" aria-label="历史会话列表">
      <div class="master-head">
        <span class="master-title">
          历史记录 <span class="count-num">({records.length})</span>
        </span>
        <div class="master-actions">
          <IconButton
            icon="folder"
            label="打开记录文件夹"
            size={28}
            iconSize={15}
            onclick={() => void call("app.openRecordDirectory")}
          />
          <IconButton
            icon="refresh"
            label="刷新记录"
            size={28}
            iconSize={15}
            disabled={loadingList}
            onclick={refreshRecords}
          />
        </div>
      </div>

      <div class="master-record-toggle">
        <span class="toggle-label">自动保存会话</span>
        <Toggle
          checked={recordEnabled}
          label="自动保存会话"
          onchange={() => void call("app.toggleRecord")}
        />
      </div>

      <div class="record-list">
        {#if records.length === 0}
          <div class="empty-list">
            <Icon name="document" size={26} />
            <p class="empty-title">暂无保存的记录</p>
            <p class="empty-desc">
              开启上方「自动保存会话」后，开始翻译即会自动归档会话记录。
            </p>
          </div>
        {:else}
          {#each records as record (record.name)}
            {@const dateParts = splitDateLabel(record.date_str)}
            <button
              type="button"
              class="record-card"
              class:selected={selectedName === record.name}
              class:current={record.is_current}
              aria-current={selectedName === record.name ? "true" : undefined}
              onclick={() => void selectRecord(record.name)}
            >
              <div class="card-top">
                <span class="card-date" title={record.date_str}>
                  {#if dateParts.year}<span class="date-year">{dateParts.year}</span>{/if}{dateParts.rest}
                </span>
                {#if record.is_current}
                  <span class="badge live">录制中</span>
                {:else if record.has_summary}
                  <span class="badge ai">
                    <Icon name="sparkles" size={10} /> 纪要
                  </span>
                {/if}
              </div>
              <div class="card-meta">
                <span>{record.utterances} 句</span>
                <span>·</span>
                <span>{record.size_label}</span>
              </div>
            </button>
          {/each}
        {/if}
      </div>
    </aside>

    <!-- Right Column: Detail Workbench -->
    <section class="detail lt-panel" aria-label="记录详情">
      {#if loadingDetail && !selectedDetail}
        <div class="detail-empty">
          <p class="empty-prompt">正在加载记录…</p>
        </div>
      {:else if !selectedDetail}
        <div class="detail-empty">
          <Icon name="document" size={34} />
          <p class="empty-prompt">选择左侧会话以查看纪要与逐句记录</p>
        </div>
      {:else}
        <!-- Detail Header -->
        <div class="detail-head">
          <div class="detail-info">
            <h2 class="detail-title">{selectedDetail.date_str}</h2>
            <div class="detail-sub">
              <span>{selectedDetail.entries.length} 句对话</span>
              <span>·</span>
              <span>{selectedDetail.size_label}</span>
              {#if isCurrentRecord}
                <span>·</span>
                <span class="live-inline">正在录制</span>
              {/if}
            </div>
          </div>

          <div class="detail-tools">
            {#if summarizing}
              <Button
                variant="raised"
                icon="stop"
                onclick={handleCancelSummary}
              >
                取消生成
              </Button>
            {:else}
              <Button
                variant="primary"
                icon="sparkles"
                disabled={selectedDetail.entries.length === 0}
                onclick={() => handleSummarize(Boolean(activeSummary))}
              >
                {activeSummary ? "重新生成" : "生成纪要"}
              </Button>
            {/if}

            <Button
              variant="raised"
              icon="copy"
              disabled={selectedDetail.entries.length === 0}
              onclick={handleCopy}
            >
              复制
            </Button>

            <div class="export-anchor" bind:this={exportAnchor}>
              <Button
                variant="quiet"
                icon="download"
                aria-expanded={exportOpen}
                aria-haspopup="dialog"
                disabled={selectedDetail.entries.length === 0}
                onclick={toggleExportPopover}
              >
                导出
              </Button>
            </div>

            <IconButton
              icon="trash"
              label={isCurrentRecord ? "正在录制的会话无法删除" : "删除记录"}
              size={34}
              iconSize={16}
              disabled={isCurrentRecord}
              onclick={() => (deleteDialogOpen = true)}
            />
          </div>
        </div>

        <!-- Detail Tabs Navigation -->
        <div class="tab-bar" role="tablist" aria-label="记录视图">
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "summary"}
            class="tab-btn"
            class:active={activeTab === "summary"}
            onclick={() => (activeTab = "summary")}
          >
            <Icon name="sparkles" size={14} />
            <span>会议纪要</span>
            {#if hasAnySummary}
              <span class="tab-dot" aria-hidden="true"></span>
            {/if}
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "transcript"}
            class="tab-btn"
            class:active={activeTab === "transcript"}
            onclick={() => (activeTab = "transcript")}
          >
            <Icon name="document" size={14} />
            <span>
              逐句记录 <span class="count-num">({selectedDetail.entries.length})</span>
            </span>
          </button>
        </div>

        <!-- Tab Content -->
        <div class="tab-content">
          {#if activeTab === "summary"}
            <div class="summary-wrapper">
              <div class="mode-bar">
                <div
                  class="mode-toggles"
                  role="radiogroup"
                  aria-label="纪要类型"
                >
                  <button
                    type="button"
                    role="radio"
                    aria-checked={summaryMode === "minutes"}
                    class="mode-btn"
                    class:active={summaryMode === "minutes"}
                    onclick={() => switchSummaryMode("minutes")}
                  >
                    完整会议纪要
                    {#if tracker.summaryFor("minutes")}
                      <span class="cached-dot" aria-hidden="true"></span>
                    {/if}
                  </button>
                  <button
                    type="button"
                    role="radio"
                    aria-checked={summaryMode === "concise"}
                    class="mode-btn"
                    class:active={summaryMode === "concise"}
                    onclick={() => switchSummaryMode("concise")}
                  >
                    极简速览
                    {#if tracker.summaryFor("concise")}
                      <span class="cached-dot" aria-hidden="true"></span>
                    {/if}
                  </button>
                </div>

                {#if activeSummary}
                  <span class="model-tag">
                    {activeSummary.model} · {activeSummary.utterance_count} 句
                  </span>
                {/if}
              </div>

              {#if summarizing}
                <div class="state-panel">
                  <Icon name="sparkles" size={24} />
                  <p class="state-title">
                    {currentJob?.status === "queued"
                      ? `正在排队生成${modeLabel}…`
                      : `正在生成${modeLabel}…`}
                  </p>
                  <p class="state-hint">
                    可随时切换查看逐句记录，或点击取消中止当前任务。
                  </p>
                  <Button
                    variant="raised"
                    icon="stop"
                    onclick={handleCancelSummary}
                  >
                    取消生成
                  </Button>
                </div>
              {:else if summaryError}
                <div class="error-box" role="alert">
                  <Icon name="close" size={18} />
                  <div class="error-text">
                    <p class="error-title">生成{modeLabel}失败</p>
                    <p class="error-desc">{summaryError}</p>
                  </div>
                  <Button
                    variant="raised"
                    onclick={() => handleSummarize(true)}
                  >
                    重试
                  </Button>
                </div>
              {:else if activeSummary}
                {#if summaryCancelled}
                  <div class="cancelled-note" role="status">
                    已取消本次重新生成，保留上次生成的纪要内容。
                  </div>
                {/if}
                <div class="markdown-pane">
                  <MarkdownView content={activeSummary.content} />
                </div>
              {:else}
                <div class="state-panel">
                  <Icon name="sparkles" size={26} />
                  <p class="state-title">
                    {summaryCancelled
                      ? `已取消生成${modeLabel}`
                      : `尚未生成${modeLabel}`}
                  </p>
                  <p class="state-hint">
                    使用当前翻译接口提炼讨论重点、结论与待办事项。
                  </p>
                  <Button
                    variant="primary"
                    icon="sparkles"
                    disabled={selectedDetail.entries.length === 0}
                    onclick={() => handleSummarize(false)}
                  >
                    生成{modeLabel}
                  </Button>
                </div>
              {/if}
            </div>
          {:else}
            <!-- Transcript Search & Timeline -->
            <div class="transcript-pane">
              {#if selectedDetail.entries.length > 0}
                <div class="search-bar">
                  <div class="search-field lt-field">
                    <Icon name="search" size={15} />
                    <input
                      type="search"
                      class="search-input"
                      aria-label="搜索对话关键词"
                      placeholder="搜索原文或译文关键词…"
                      bind:value={searchQuery}
                    />
                    {#if searchQuery}
                      <button
                        type="button"
                        class="search-clear"
                        aria-label="清空搜索"
                        onclick={() => (searchQuery = "")}
                      >
                        <Icon name="close" size={13} />
                      </button>
                    {/if}
                  </div>
                  {#if normalizedQuery}
                    <span class="match-count">
                      匹配 {filteredEntries.length} / {selectedDetail.entries.length} 条
                    </span>
                  {/if}
                </div>
              {/if}

              <div class="timeline-wrapper">
                {#if selectedDetail.entries.length === 0}
                  <p class="empty-timeline">此记录中没有捕获到有效语音。</p>
                {:else if filteredEntries.length === 0}
                  <div class="empty-search">
                    <p class="empty-timeline">
                      未找到包含「{searchQuery.trim()}」的对话。
                    </p>
                    <Button variant="quiet" onclick={() => (searchQuery = "")}>
                      清空搜索
                    </Button>
                  </div>
                {:else}
                  {#each filteredEntries as entry (entry.seq)}
                    <div class="utterance-row">
                      <span class="time-badge">
                        {formatRelTime(entry.start, timeOrigin)}
                      </span>
                      <div class="utterance-text">
                        <SubtitleEntry
                          original={entry.text}
                          translation={entry.translation || ""}
                          showOriginal={true}
                          textSize={14}
                        />
                      </div>
                      <div class="utterance-actions">
                        <IconButton
                          icon={copiedSeq === entry.seq ? "check" : "copy"}
                          label={copiedSeq === entry.seq ? "已复制" : "复制此句"}
                          size={28}
                          iconSize={14}
                          onclick={() => void copySingleUtterance(entry)}
                        />
                      </div>
                    </div>
                  {/each}
                {/if}
              </div>
            </div>
          {/if}
        </div>
      {/if}
    </section>
  </div>
</div>

{#if exportOpen}
  <div
    bind:this={exportPopover}
    use:portal
    class="export-popover"
    role="dialog"
    aria-label="导出记录选项"
    style={exportStyle}
  >
    <div class="pop-section">
      <span class="pop-label">导出格式</span>
      <div class="pop-grid">
        {#each EXPORT_FORMATS as fmt (fmt.value)}
          <button
            type="button"
            class="pop-chip"
            class:selected={exportFormat === fmt.value}
            aria-pressed={exportFormat === fmt.value}
            onclick={() => (exportFormat = fmt.value)}
          >
            {fmt.label}
          </button>
        {/each}
      </div>
    </div>

    <div class="pop-section">
      <span class="pop-label">内容轨道</span>
      <div class="pop-row">
        {#each EXPORT_TRACKS as tr (tr.value)}
          <button
            type="button"
            class="pop-chip"
            class:selected={exportTrack === tr.value}
            aria-pressed={exportTrack === tr.value}
            onclick={() => (exportTrack = tr.value)}
          >
            {tr.label}
          </button>
        {/each}
      </div>
    </div>

    <div class="pop-actions">
      <Button variant="quiet" onclick={() => (exportOpen = false)}>取消</Button>
      <Button
        variant="primary"
        icon="download"
        disabled={exporting}
        onclick={handleExport}
      >
        {exporting ? "导出中…" : `导出 .${exportFormat}`}
      </Button>
    </div>
  </div>
{/if}

<Dialog
  open={deleteDialogOpen}
  title="确认删除该条记录？"
  onclose={() => (deleteDialogOpen = false)}
>
  删除后记录文件及已生成的会议纪要将从磁盘彻底移除，无法恢复。
  {#snippet actions()}
    <Button variant="raised" onclick={() => (deleteDialogOpen = false)}>
      取消
    </Button>
    <Button variant="danger" onclick={confirmDelete}>确认删除</Button>
  {/snippet}
</Dialog>

<style>
  .workbench-root {
    flex: 1;
    height: 100%;
    min-height: 0;
    display: flex;
    flex-direction: column;
    gap: 10px;
    overflow: hidden;
  }

  .feedback-bar {
    flex: none;
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 8px 12px;
    border-radius: var(--lt-radius-control);
    background: color-mix(
      in oklab,
      var(--lt-success) 13%,
      var(--md-sys-color-surface-container-lowest)
    );
    color: var(--md-sys-color-on-surface);
    border: 1px solid color-mix(in oklab, var(--lt-success) 40%, transparent);
    font-size: 12.5px;
  }
  .feedback-bar:not(.error) :global(.icon) {
    color: var(--lt-success);
  }
  .feedback-bar.error {
    background: var(--md-sys-color-error-container);
    color: var(--md-sys-color-on-error-container);
    border-color: color-mix(in oklab, var(--md-sys-color-error) 45%, transparent);
  }
  .feedback-text {
    flex: 1;
    min-width: 0;
    user-select: text;
  }
  .feedback-close {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 24px;
    height: 24px;
    border: none;
    border-radius: var(--lt-radius-xs);
    background: transparent;
    color: inherit;
    cursor: default;
  }
  .feedback-close:hover {
    background: color-mix(in oklab, currentColor 12%, transparent);
  }

  .layout {
    flex: 1;
    min-height: 0;
    display: flex;
    gap: 12px;
    overflow: hidden;
  }

  /* Master list */
  .master {
    width: 240px;
    flex: none;
    display: flex;
    flex-direction: column;
    min-height: 0;
    overflow: hidden;
  }
  .master-head {
    flex: none;
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 10px 12px;
    border-bottom: 1px solid var(--md-sys-color-outline-variant);
    user-select: none;
  }
  .master-title {
    font-size: 13px;
    font-weight: 600;
  }
  .count-num {
    font-variant-numeric: tabular-nums;
  }
  .master-actions {
    display: flex;
    gap: 2px;
  }
  .master-record-toggle {
    flex: none;
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 8px 12px;
    background: var(--md-sys-color-surface-container);
    border-bottom: 1px solid var(--md-sys-color-outline-variant);
    font-size: 12px;
    user-select: none;
  }
  .toggle-label {
    color: var(--md-sys-color-on-surface-variant);
    font-weight: 500;
  }
  .record-list {
    flex: 1;
    min-height: 0;
    overflow-y: auto;
    padding: 8px;
    display: flex;
    flex-direction: column;
    gap: 4px;
  }
  .empty-list {
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    padding: 32px 14px;
    text-align: center;
    color: var(--md-sys-color-on-surface-variant);
  }
  .empty-title {
    margin: 10px 0 4px;
    font-size: 13px;
    font-weight: 500;
  }
  .empty-desc {
    margin: 0;
    font-size: 11.5px;
    line-height: 1.45;
    color: var(--md-sys-color-outline);
  }
  .record-card {
    width: 100%;
    text-align: left;
    font: inherit;
    color: inherit;
    padding: 9px 10px;
    border-radius: var(--lt-radius-control);
    background: transparent;
    border: 1px solid transparent;
    cursor: default;
    user-select: none;
    transition:
      background-color var(--lt-fast) var(--lt-ease),
      border-color var(--lt-fast) var(--lt-ease);
  }
  .record-card:hover {
    background: var(--md-sys-color-surface-container-high);
  }
  .record-card.selected {
    background: var(--md-sys-color-secondary-container);
    color: var(--md-sys-color-on-secondary-container);
    border-color: transparent;
  }
  .card-top {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 6px;
  }
  .card-date {
    font-size: 12px;
    font-weight: 500;
    font-variant-numeric: tabular-nums;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .badge {
    flex: none;
    display: inline-flex;
    align-items: center;
    gap: 3px;
    font-size: 10.5px;
    padding: 1px 6px;
    border-radius: var(--lt-radius-full);
  }
  .badge.live {
    background: color-mix(in oklab, var(--lt-success) 20%, transparent);
    color: var(--lt-success);
    font-weight: 600;
  }
  .badge.ai {
    background: color-mix(in oklab, var(--md-sys-color-primary) 16%, transparent);
    color: var(--md-sys-color-primary);
  }
  .card-meta {
    display: flex;
    gap: 5px;
    margin-top: 3px;
    font-size: 11px;
    color: var(--md-sys-color-on-surface-variant);
    font-variant-numeric: tabular-nums;
  }
  .record-card.selected .card-meta {
    color: inherit;
    opacity: 0.8;
  }

  /* Detail workbench */
  .detail {
    flex: 1;
    min-width: 0;
    min-height: 0;
    display: flex;
    flex-direction: column;
    overflow: hidden;
  }
  .detail-empty {
    flex: 1;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    color: var(--md-sys-color-on-surface-variant);
    gap: 10px;
  }
  .empty-prompt {
    margin: 0;
    font-size: 13.5px;
  }

  .detail-head {
    flex: none;
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 11px 14px;
    border-bottom: 1px solid var(--md-sys-color-outline-variant);
    gap: 10px;
    flex-wrap: wrap;
  }
  .detail-info {
    min-width: 0;
  }
  .detail-title {
    margin: 0;
    font-size: 15px;
    font-weight: 600;
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
  }
  .detail-sub {
    display: flex;
    gap: 6px;
    margin-top: 2px;
    font-size: 12px;
    color: var(--md-sys-color-on-surface-variant);
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
  }
  .live-inline {
    color: var(--lt-success);
    font-weight: 500;
  }
  .detail-tools {
    display: flex;
    align-items: center;
    gap: 5px;
    flex-wrap: nowrap;
  }
  .detail-tools :global(.lt-btn) {
    min-height: 32px;
    padding: 0 11px;
    font-size: 13px;
  }
  .export-anchor {
    display: inline-flex;
  }

  /* Tabs */
  .tab-bar {
    flex: none;
    display: flex;
    padding: 0 14px;
    border-bottom: 1px solid var(--md-sys-color-outline-variant);
    gap: 6px;
    user-select: none;
  }
  .tab-btn {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 9px 12px;
    border: none;
    background: transparent;
    font: inherit;
    font-size: 13px;
    color: var(--md-sys-color-on-surface-variant);
    cursor: default;
    border-bottom: 2px solid transparent;
    transition: color var(--lt-fast) var(--lt-ease);
  }
  .tab-btn:hover {
    color: var(--md-sys-color-on-surface);
  }
  .tab-btn.active {
    color: var(--md-sys-color-primary);
    border-bottom-color: var(--md-sys-color-primary);
    font-weight: 600;
  }
  .tab-dot {
    width: 6px;
    height: 6px;
    border-radius: var(--lt-radius-full);
    background: var(--md-sys-color-primary);
  }

  /* Scrollable detail body */
  .tab-content {
    flex: 1;
    min-height: 0;
    overflow-y: auto;
    padding: 16px 20px;
  }

  .summary-wrapper {
    display: flex;
    flex-direction: column;
    gap: 14px;
  }
  .mode-bar {
    display: flex;
    align-items: center;
    gap: 10px;
    flex-wrap: wrap;
    font-size: 12px;
    user-select: none;
  }
  .mode-toggles {
    display: inline-flex;
    border-radius: var(--lt-radius-control);
    background: var(--md-sys-color-surface-container);
    border: 1px solid var(--md-sys-color-outline-variant);
    padding: 2px;
    gap: 2px;
  }
  .mode-btn {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    border: none;
    background: transparent;
    padding: 5px 11px;
    border-radius: var(--lt-radius-sm);
    font: inherit;
    font-size: 12px;
    color: var(--md-sys-color-on-surface-variant);
    cursor: default;
  }
  .mode-btn:hover {
    color: var(--md-sys-color-on-surface);
  }
  .mode-btn.active {
    background: var(--md-sys-color-surface-container-highest);
    color: var(--md-sys-color-on-surface);
    font-weight: 600;
  }
  .cached-dot {
    width: 5px;
    height: 5px;
    border-radius: var(--lt-radius-full);
    background: var(--lt-success);
  }
  .model-tag {
    margin-left: auto;
    color: var(--md-sys-color-on-surface-variant);
    font-variant-numeric: tabular-nums;
  }

  .markdown-pane {
    padding: 4px 2px 12px;
  }

  .cancelled-note {
    padding: 8px 12px;
    border-radius: var(--lt-radius-control);
    background: var(--md-sys-color-surface-container);
    border: 1px solid var(--md-sys-color-outline-variant);
    font-size: 12px;
    color: var(--md-sys-color-on-surface-variant);
  }

  .state-panel {
    display: flex;
    flex-direction: column;
    align-items: center;
    text-align: center;
    padding: 40px 20px;
    gap: 10px;
    color: var(--md-sys-color-on-surface-variant);
  }
  .state-panel :global(.icon) {
    color: var(--md-sys-color-primary);
  }
  .state-title {
    margin: 0;
    font-size: 15px;
    font-weight: 600;
    color: var(--md-sys-color-on-surface);
  }
  .state-hint {
    margin: 0 0 6px;
    max-width: 420px;
    font-size: 12.5px;
    line-height: 1.5;
  }

  .error-box {
    display: flex;
    align-items: center;
    gap: 12px;
    padding: 12px 14px;
    border-radius: var(--lt-radius-control);
    background: var(--md-sys-color-error-container);
    color: var(--md-sys-color-on-error-container);
    border: 1px solid color-mix(in oklab, var(--md-sys-color-error) 40%, transparent);
  }
  .error-text {
    flex: 1;
    min-width: 0;
    user-select: text;
  }
  .error-title {
    margin: 0 0 2px;
    font-weight: 600;
    font-size: 13px;
  }
  .error-desc {
    margin: 0;
    font-size: 12px;
  }

  /* Transcript search & rows */
  .transcript-pane {
    display: flex;
    flex-direction: column;
    gap: 12px;
  }
  .search-bar {
    display: flex;
    align-items: center;
    gap: 10px;
    flex-wrap: wrap;
  }
  .search-field {
    flex: 1;
    min-width: 180px;
    display: flex;
    align-items: center;
    gap: 8px;
    height: 36px;
    padding: 0 8px 0 10px;
    color: var(--md-sys-color-on-surface-variant);
  }
  .search-input {
    flex: 1;
    min-width: 0;
    border: none;
    background: transparent;
    font: inherit;
    font-size: 13px;
    color: var(--md-sys-color-on-surface);
    outline: none;
  }
  .search-input::placeholder {
    color: var(--md-sys-color-outline);
  }
  .search-clear {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 24px;
    height: 24px;
    border: none;
    border-radius: var(--lt-radius-xs);
    background: transparent;
    color: var(--md-sys-color-on-surface-variant);
    cursor: default;
  }
  .search-clear:hover {
    background: var(--md-sys-color-surface-container-high);
    color: var(--md-sys-color-on-surface);
  }
  .match-count {
    font-size: 12px;
    color: var(--md-sys-color-on-surface-variant);
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
  }

  .timeline-wrapper {
    display: flex;
    flex-direction: column;
    gap: 6px;
  }
  .empty-timeline {
    text-align: center;
    padding: 28px 16px 8px;
    margin: 0;
    color: var(--md-sys-color-on-surface-variant);
  }
  .empty-search {
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 8px;
  }

  .utterance-row {
    display: flex;
    gap: 12px;
    align-items: flex-start;
    padding: 9px 10px;
    border-radius: var(--lt-radius-control);
    border-bottom: 1px solid
      color-mix(in oklab, var(--md-sys-color-outline-variant) 55%, transparent);
    transition: background-color var(--lt-fast) var(--lt-ease);
  }
  .utterance-row:hover {
    background: var(--md-sys-color-surface-container);
  }
  .time-badge {
    font-size: 11px;
    font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
    font-variant-numeric: tabular-nums;
    color: var(--md-sys-color-primary);
    background: var(--md-sys-color-surface-container-high);
    padding: 2px 6px;
    border-radius: var(--lt-radius-xs);
    flex: none;
    margin-top: 2px;
  }
  .utterance-text {
    flex: 1;
    min-width: 0;
    user-select: text;
  }
  .utterance-actions {
    flex: none;
    opacity: 0;
    transition: opacity var(--lt-fast) var(--lt-ease);
  }
  .utterance-row:hover .utterance-actions,
  .utterance-row:focus-within .utterance-actions {
    opacity: 1;
  }
  @media (hover: none) {
    .utterance-actions {
      opacity: 1;
    }
  }

  /* Export popover */
  .export-popover {
    position: fixed;
    z-index: 70;
    padding: 14px;
    border-radius: var(--lt-radius-popup);
    background: var(--md-sys-color-surface-container-high);
    border: 1px solid var(--md-sys-color-outline-variant);
    display: flex;
    flex-direction: column;
    gap: 12px;
    user-select: none;
  }
  .pop-section {
    display: flex;
    flex-direction: column;
    gap: 6px;
  }
  .pop-label {
    font-size: 12px;
    font-weight: 500;
    color: var(--md-sys-color-on-surface-variant);
  }
  .pop-grid {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 6px;
  }
  .pop-row {
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 6px;
  }
  .pop-chip {
    padding: 6px 8px;
    border-radius: var(--lt-radius-sm);
    border: 1px solid var(--md-sys-color-outline-variant);
    background: var(--md-sys-color-surface-container);
    color: var(--md-sys-color-on-surface);
    font: inherit;
    font-size: 12px;
    cursor: default;
    text-align: center;
    white-space: nowrap;
  }
  .pop-chip:hover {
    background: var(--md-sys-color-surface-container-highest);
    border-color: var(--md-sys-color-outline);
  }
  .pop-chip.selected {
    background: var(--md-sys-color-secondary-container);
    color: var(--md-sys-color-on-secondary-container);
    border-color: transparent;
    font-weight: 600;
  }
  .pop-actions {
    display: flex;
    justify-content: flex-end;
    gap: 8px;
    padding-top: 4px;
    border-top: 1px solid var(--md-sys-color-outline-variant);
  }

  @media (max-width: 860px) {
    .layout {
      gap: 8px;
    }
    .master {
      width: 164px;
    }
    .master-head {
      padding: 8px 10px;
    }
    .master-record-toggle {
      padding: 7px 10px;
    }
    .record-list {
      padding: 6px;
    }
    .record-card {
      padding: 8px;
    }
    .date-year {
      display: none;
    }
    .detail-head {
      flex-direction: column;
      align-items: stretch;
      padding: 8px 10px;
      gap: 6px;
    }
    .detail-info {
      display: flex;
      align-items: baseline;
      justify-content: space-between;
      gap: 8px;
    }
    .detail-title {
      font-size: 13.5px;
    }
    .detail-sub {
      margin-top: 0;
      font-size: 11.5px;
    }
    .detail-tools {
      flex-wrap: nowrap;
      gap: 4px;
    }
    .detail-tools :global(.lt-btn) {
      min-height: 28px;
      padding: 0 8px;
      font-size: 12px;
      gap: 4px;
    }
    .detail-tools :global(.lt-icon-btn) {
      width: 28px !important;
      height: 28px !important;
      margin-left: auto;
    }
    .tab-bar {
      padding: 0 10px;
    }
    .tab-btn {
      padding: 6px 10px;
      font-size: 12.5px;
    }
    .tab-content {
      padding: 10px 12px;
    }
    .summary-wrapper {
      gap: 10px;
    }
    .mode-bar {
      gap: 6px;
    }
    .mode-btn {
      padding: 4px 9px;
      font-size: 11.5px;
    }
  }

  @media (forced-colors: active) {
    .badge {
      border: 1px solid CanvasText;
    }
    .record-card.selected,
    .pop-chip.selected {
      forced-color-adjust: none;
      background: Highlight;
      color: HighlightText;
      border-color: Highlight;
    }
    .export-popover {
      border-color: ButtonBorder;
    }
  }
</style>
