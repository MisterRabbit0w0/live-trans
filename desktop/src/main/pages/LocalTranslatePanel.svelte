<script lang="ts">
  import { onMount } from "svelte";

  import Button from "../../lib/components/Button.svelte";
  import Dialog from "../../lib/components/Dialog.svelte";
  import Icon from "../../lib/components/Icon.svelte";
  import ProgressBar from "../../lib/components/ProgressBar.svelte";
  import { call, type LocalTranslateModelItem } from "../../lib/core";
  import { readPath, readString } from "../../lib/settings";
  import { core } from "../../lib/store.svelte";

  interface DeleteTarget {
    name: string;
    label: string;
    sizeText: string;
    isCustom?: boolean;
  }

  const tm = $derived(core.state?.translateModels);
  const catalog = $derived(tm?.catalog ?? []);
  const busy = $derived(tm?.busy ?? false);
  const isDownloading = $derived(tm?.state === "downloading");

  const localDevice = $derived(
    readString("translate.local_device").trim() || "auto",
  );
  const rawSelectedModelValue = $derived(readPath("translate.local_model"));
  const rawSelectedModel = $derived(readString("translate.local_model").trim());
  const selectedModel = $derived(
    typeof rawSelectedModelValue === "string"
      ? rawSelectedModel
      : rawSelectedModel || "auto",
  );

  const catalogNames = $derived(new Set(catalog.map((m) => m.name)));
  const customInstalledNames = $derived(
    (tm?.installedNames ?? []).filter((name) => !catalogNames.has(name)),
  );

  const hasAnyInstalled = $derived(
    (tm?.installedNames?.length ?? 0) > 0 || catalog.some((m) => m.installed),
  );

  const selectedCatalogItem = $derived(
    catalog.find((m) => m.name === selectedModel) ?? null,
  );

  function isDownloadable(item: LocalTranslateModelItem): boolean {
    return item.downloadable !== false;
  }

  const primaryDownloadName = $derived.by(() => {
    if (selectedModel === "auto") {
      if (hasAnyInstalled) return "";
      const recommended = catalog.find(
        (m) => m.name === tm?.recommended && isDownloadable(m),
      );
      if (recommended) return recommended.name;
      return catalog.find((m) => !m.installed && isDownloadable(m))?.name ?? "";
    }
    if (
      selectedCatalogItem &&
      !selectedCatalogItem.installed &&
      isDownloadable(selectedCatalogItem)
    ) {
      return selectedCatalogItem.name;
    }
    return "";
  });

  const targetInCatalog = $derived(
    isDownloading &&
      Boolean(tm?.target) &&
      catalog.some((m) => m.name === tm?.target),
  );

  const missingSelectionNotice = $derived.by(() => {
    if (!tm || tm.error || !tm.writable || isDownloading) return "";
    if (selectedModel === "auto" && catalog.length > 0 && !hasAnyInstalled) {
      return "尚未安装本地翻译模型，请先下载可直连模型或导入 Colab 导出模型。";
    }
    if (selectedCatalogItem && !selectedCatalogItem.installed) {
      if (!isDownloadable(selectedCatalogItem)) {
        return `所选模型「${selectedCatalogItem.label}」尚未安装，请通过 Colab 导出并放入模型目录。`;
      }
      return `所选模型「${selectedCatalogItem.label}」尚未下载。`;
    }
    return "";
  });

  let deleteTarget = $state<DeleteTarget | null>(null);
  let lastRequestedDevice = "";

  function refresh() {
    lastRequestedDevice = localDevice;
    void call("translate.models.refresh", { device: localDevice });
  }

  function confirmRemove() {
    if (!deleteTarget) return;
    const name = deleteTarget.name;
    deleteTarget = null;
    void call("translate.models.remove", { name });
  }

  onMount(refresh);

  let prevDevice: string | null = null;
  $effect(() => {
    const curDevice = localDevice;
    const isBusy = busy;
    if (prevDevice === null) {
      prevDevice = curDevice;
      return;
    }
    const changed = curDevice !== prevDevice;
    prevDevice = curDevice;
    if (isBusy || curDevice === lastRequestedDevice) return;
    if (!changed) {
      refresh();
      return;
    }
    const timer = setTimeout(refresh, 50);
    return () => clearTimeout(timer);
  });
</script>

<div class="local-models">
  <div class="head">
    <div class="head-text">
      <span class="title">本地翻译模型</span>
      <span class="dir" title={tm?.directory ?? ""}>
        {tm?.directory ? `保存在 ${tm.directory}` : "正在读取模型目录…"}
      </span>
    </div>
    <div class="head-actions">
      <Button
        variant="quiet"
        icon="folder"
        disabled={!tm?.directory}
        onclick={() => void call("translate.models.openDirectory")}
      >
        打开目录
      </Button>
      <Button
        variant="quiet"
        icon="refresh"
        disabled={busy}
        onclick={refresh}
      >
        刷新
      </Button>
    </div>
  </div>

  {#if catalog.length > 0}
    <div class="catalog" role="list" aria-label="内置本地翻译模型">
      {#each catalog as item (item.name)}
        {@const downloadingThis = isDownloading && tm?.target === item.name}
        <div class="row" role="listitem">
          <div class="row-main">
            <div class="row-info">
              <div class="row-title">
                {#if item.installed}
                  <span class="installed-mark" aria-label="已安装">
                    <Icon name="check" size={15} />
                  </span>
                {/if}
                <span class="name" title={item.name}>{item.label}</span>
                <span
                  class="tier-badge"
                  class:quality={item.tier === "quality"}
                >
                  {item.tier === "quality" ? "口语高质" : "极速 CPU"}
                </span>
              </div>
              <div class="row-meta">
                <span>{item.languages}</span>
                <span aria-hidden="true">·</span>
                <span class="tabular">
                  {item.installed
                    ? item.installedSize || item.sizeHint
                    : item.sizeHint}
                </span>
              </div>
            </div>

            <div class="row-actions">
              {#if downloadingThis}
                <Button
                  variant="raised"
                  icon="stop"
                  onclick={() => void call("translate.models.cancel")}
                >
                  取消
                </Button>
              {:else if item.installed}
                <Button
                  variant="quiet"
                  icon="trash"
                  disabled={busy}
                  label="删除模型 {item.label}"
                  onclick={() =>
                    (deleteTarget = {
                      name: item.name,
                      label: item.label,
                      sizeText: item.installedSize || item.sizeHint,
                    })}
                >
                  删除
                </Button>
              {:else if !isDownloadable(item)}
                <div class="manual-import">
                  <span class="import-cue">Colab 导出导入</span>
                  <Button
                    variant="quiet"
                    icon="folder"
                    disabled={!tm?.directory}
                    label="打开目录以导入 {item.label}"
                    onclick={() => void call("translate.models.openDirectory")}
                  >
                    打开目录
                  </Button>
                </div>
              {:else}
                <Button
                  variant={primaryDownloadName === item.name
                    ? "primary"
                    : "raised"}
                  icon="download"
                  disabled={!tm || busy || !tm.writable}
                  label="下载模型 {item.label}"
                  onclick={() =>
                    void call("translate.models.download", { name: item.name })}
                >
                  下载
                </Button>
              {/if}
            </div>
          </div>

          {#if downloadingThis}
            <div class="download">
              <p class="download-text">
                正在下载{#if tm?.progressText}
                  · <span class="tabular">{tm.progressText}</span>
                {/if}
              </p>
              <ProgressBar
                value={Math.max(0, tm?.progress ?? 0)}
                indeterminate={(tm?.progress ?? -1) < 0}
              />
            </div>
          {/if}
        </div>
      {/each}
    </div>
  {:else if tm?.directory}
    <p class="empty">暂无可用的本地翻译模型。</p>
  {/if}

  {#if customInstalledNames.length > 0}
    <div class="custom-section">
      <span class="custom-title">已导入自定义模型</span>
      <div class="catalog" role="list" aria-label="已导入自定义模型">
        {#each customInstalledNames as name (name)}
          <div class="row" role="listitem">
            <div class="row-main">
              <div class="row-info">
                <div class="row-title">
                  <span class="installed-mark" aria-label="已导入">
                    <Icon name="check" size={15} />
                  </span>
                  <span class="name" title={name}>{name}</span>
                </div>
              </div>
              <div class="row-actions">
                <Button
                  variant="quiet"
                  icon="trash"
                  disabled={busy}
                  label="删除自定义模型 {name}"
                  onclick={() =>
                    (deleteTarget = {
                      name,
                      label: name,
                      sizeText: "",
                      isCustom: true,
                    })}
                >
                  删除
                </Button>
              </div>
            </div>
          </div>
        {/each}
      </div>
    </div>
  {/if}

  {#if isDownloading && !targetInCatalog}
    <div class="fallback-download">
      <div class="fallback-head">
        <p class="download-text">
          正在下载 {tm?.target}{#if tm?.progressText}
            · <span class="tabular">{tm.progressText}</span>
          {/if}
        </p>
        <Button
          variant="raised"
          icon="stop"
          onclick={() => void call("translate.models.cancel")}
        >
          取消
        </Button>
      </div>
      <ProgressBar
        value={Math.max(0, tm?.progress ?? 0)}
        indeterminate={(tm?.progress ?? -1) < 0}
      />
    </div>
  {/if}

  {#if tm?.error}
    <p class="status error" role="alert">{tm.error}</p>
  {:else if tm && !tm.writable}
    <p class="status error" role="alert">模型目录不可写，请检查目录权限。</p>
  {:else if missingSelectionNotice}
    <p class="status error">{missingSelectionNotice}</p>
  {/if}
</div>

<Dialog
  open={deleteTarget !== null}
  title="确认删除本地翻译模型？"
  onclose={() => (deleteTarget = null)}
>
  {#if deleteTarget}
    {#if deleteTarget.isCustom}
      将从磁盘删除自定义模型「{deleteTarget.label}」，删除后需重新导入才能使用。
    {:else}
      将从磁盘删除模型「{deleteTarget.label}」（{deleteTarget.sizeText}），之后再次使用需重新下载或导入。
    {/if}
  {/if}
  {#snippet actions()}
    <Button variant="raised" onclick={() => (deleteTarget = null)}>取消</Button>
    <Button variant="danger" onclick={confirmRemove}>确认删除</Button>
  {/snippet}
</Dialog>

<style>
  .local-models {
    display: flex;
    flex-direction: column;
    gap: 8px;
    padding-top: 10px;
    border-top: 1px solid var(--md-sys-color-outline-variant);
  }
  .head {
    display: flex;
    align-items: center;
    gap: 12px;
    flex-wrap: wrap;
  }
  .head-text {
    flex: 1;
    min-width: 180px;
    display: flex;
    flex-direction: column;
    gap: 2px;
  }
  .head-actions {
    display: flex;
    align-items: center;
    gap: 4px;
    flex: none;
  }
  .title {
    font-weight: 500;
  }
  .dir {
    font-size: 12px;
    color: var(--md-sys-color-on-surface-variant);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .catalog {
    display: flex;
    flex-direction: column;
  }
  .row {
    display: flex;
    flex-direction: column;
    gap: 8px;
    padding: 8px 0;
    border-top: 1px solid
      color-mix(in oklab, var(--md-sys-color-outline-variant) 65%, transparent);
  }
  .row:last-child {
    padding-bottom: 0;
  }
  .row-main {
    display: flex;
    align-items: center;
    gap: 12px;
    flex-wrap: wrap;
  }
  .row-info {
    flex: 1;
    min-width: 0;
    display: flex;
    flex-direction: column;
    gap: 2px;
  }
  .row-title {
    display: flex;
    align-items: center;
    gap: 8px;
    min-width: 0;
    flex-wrap: wrap;
  }
  .installed-mark {
    display: inline-flex;
    align-items: center;
    color: var(--lt-success);
    flex: none;
  }
  .name {
    font-weight: 500;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .tier-badge {
    display: inline-flex;
    align-items: center;
    padding: 1px 7px;
    border-radius: var(--lt-radius-full);
    font-size: 11px;
    font-weight: 500;
    line-height: 1.5;
    flex: none;
    background: color-mix(in oklab, var(--md-sys-color-primary) 13%, transparent);
    color: var(--md-sys-color-primary);
  }
  .tier-badge.quality {
    background: color-mix(
      in oklab,
      var(--md-sys-color-tertiary) 15%,
      transparent
    );
    color: var(--md-sys-color-tertiary);
  }
  .row-meta {
    display: flex;
    align-items: center;
    gap: 6px;
    font-size: 12px;
    color: var(--md-sys-color-on-surface-variant);
  }
  .row-actions {
    flex: none;
    display: flex;
    align-items: center;
  }
  .manual-import {
    display: inline-flex;
    align-items: center;
    gap: 6px;
  }
  .import-cue {
    font-size: 12px;
    color: var(--md-sys-color-on-surface-variant);
    white-space: nowrap;
  }
  .custom-section {
    display: flex;
    flex-direction: column;
    gap: 6px;
    padding-top: 10px;
    border-top: 1px solid
      color-mix(in oklab, var(--md-sys-color-outline-variant) 65%, transparent);
  }
  .custom-title {
    font-size: 12px;
    font-weight: 500;
    color: var(--md-sys-color-on-surface-variant);
  }
  .download {
    display: flex;
    flex-direction: column;
    gap: 6px;
  }
  .fallback-download {
    display: flex;
    flex-direction: column;
    gap: 8px;
    padding-top: 10px;
    border-top: 1px solid
      color-mix(in oklab, var(--md-sys-color-outline-variant) 65%, transparent);
  }
  .fallback-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
  }
  .download-text {
    margin: 0;
    font-size: 12px;
    color: var(--md-sys-color-on-surface-variant);
    font-variant-numeric: tabular-nums;
  }
  .tabular {
    font-variant-numeric: tabular-nums;
  }
  .empty {
    margin: 0;
    font-size: 12px;
    color: var(--md-sys-color-on-surface-variant);
  }
  .status {
    margin: 0;
    font-size: 12px;
    color: var(--md-sys-color-on-surface-variant);
    overflow-wrap: break-word;
  }
  .status.error {
    color: var(--md-sys-color-error);
  }
  @media (forced-colors: active) {
    .tier-badge,
    .tier-badge.quality {
      background: Canvas;
      color: CanvasText;
      border: 1px solid CanvasText;
    }
    .installed-mark {
      color: Highlight;
    }
  }
</style>
