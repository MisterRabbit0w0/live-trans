<script lang="ts">
  import { onMount } from "svelte";

  import Button from "../../lib/components/Button.svelte";
  import Dialog from "../../lib/components/Dialog.svelte";
  import GlassPanel from "../../lib/components/GlassPanel.svelte";
  import Icon from "../../lib/components/Icon.svelte";
  import ProgressBar from "../../lib/components/ProgressBar.svelte";
  import { call } from "../../lib/core";
  import { readString } from "../../lib/settings";
  import { core } from "../../lib/store.svelte";

  const models = $derived(core.state?.models);

  const runtime = $derived(readString("asr.runtime").trim());
  const language = $derived(readString("asr.language").trim() || "auto");
  const device = $derived(readString("asr.device").trim() || "auto");
  const selected = $derived(readString("asr.model").trim());
  // "auto" resolves to the best installed model, so offer the recommended one.
  const wanted = $derived(
    selected === "auto" ? (models?.recommended ?? "") : selected,
  );
  const ready = $derived(
    selected === "auto"
      ? (models?.autoModel ?? "") !== ""
      : isInstalled(selected),
  );

  let deleteTarget = $state<{ name: string; size: string } | null>(null);

  function isInstalled(name: string): boolean {
    return models?.installedNames.includes(name) ?? false;
  }

  let lastRequestedKey = "";

  function refresh() {
    lastRequestedKey = `${runtime}|${language}|${device}`;
    void call("models.refresh", { runtime, language, device });
  }

  function confirmRemove() {
    if (!deleteTarget) return;
    const name = deleteTarget.name;
    deleteTarget = null;
    void call("models.remove", { runtime, name, language, device });
  }

  onMount(refresh);

  // Debounce runtime path edits (600 ms), refresh promptly when source language
  // or compute device changes, and catch up if a query was in flight.
  let prevRuntime: string | null = null;
  let prevLanguage: string | null = null;
  let prevDevice: string | null = null;
  $effect(() => {
    const curRuntime = runtime;
    const curLanguage = language;
    const curDevice = device;
    const busy = models?.busy ?? false;
    const key = `${curRuntime}|${curLanguage}|${curDevice}`;
    if (prevRuntime === null) {
      prevRuntime = curRuntime;
      prevLanguage = curLanguage;
      prevDevice = curDevice;
      return;
    }
    const runtimeChanged = curRuntime !== prevRuntime;
    const languageChanged = curLanguage !== prevLanguage;
    const deviceChanged = curDevice !== prevDevice;
    prevRuntime = curRuntime;
    prevLanguage = curLanguage;
    prevDevice = curDevice;
    if (busy || key === lastRequestedKey) return;
    if (!runtimeChanged && !languageChanged && !deviceChanged) {
      refresh();
      return;
    }
    const delay = runtimeChanged ? 600 : 50;
    const timer = setTimeout(refresh, delay);
    return () => clearTimeout(timer);
  });

  const statusText = $derived(
    models?.error
      ? models.error
      : models && !models.writable
        ? "该目录不可写，请改用可写的运行环境。"
        : ready
          ? selected === "auto"
            ? `自动模式将使用 ${models?.autoModel}。`
            : "所选模型已就绪。"
          : wanted
            ? `所选模型 ${wanted} 尚未下载，开始翻译前需要先下载。`
            : "",
  );
  const statusError = $derived(
    !!models?.error || (!ready && !!models?.directory && !models?.busy),
  );
</script>

<GlassPanel gap={14}>
  <div class="head">
    <div class="head-text">
      <span class="title">已下载的模型</span>
      <span class="dir" title={models?.directory ?? ""}>
        {models?.directory
          ? `保存在 ${models.directory}`
          : "正在读取运行环境…"}
      </span>
    </div>
    <Button
      variant="quiet"
      icon="folder"
      disabled={!models?.directory}
      onclick={() => void call("models.openDirectory")}
    >
      打开文件夹
    </Button>
    <Button
      variant="quiet"
      icon="refresh"
      disabled={models?.busy}
      onclick={refresh}
    >
      刷新
    </Button>
  </div>

  {#each models?.installed ?? [] as model (model.name)}
    <div class="installed">
      <Icon name="check" size={16} />
      <span class="name" title={model.name}>{model.name}</span>
      <span class="size">{model.size}</span>
      <Button
        variant="quiet"
        icon="trash"
        disabled={models?.busy}
        label="删除模型 {model.name}"
        onclick={() => (deleteTarget = model)}
      >
        删除
      </Button>
    </div>
  {/each}
  {#if models?.directory && models.installed.length === 0}
    <p class="empty">此运行环境中还没有模型。</p>
  {/if}

  {#if models?.state === "downloading"}
    <div class="download">
      <p class="download-text">
        正在下载 {models.target}{"  "}{models.progressText}
      </p>
      <ProgressBar
        value={Math.max(0, models.progress)}
        indeterminate={models.progress < 0}
      />
    </div>
  {/if}

  <div class="status-row">
    <p class="status" class:error={statusError}>{statusText}</p>
    {#if models?.state === "downloading"}
      <Button
        variant="raised"
        icon="stop"
        onclick={() => void call("models.cancel")}
      >
        取消下载
      </Button>
    {:else}
      <Button
        variant={ready ? "raised" : "primary"}
        icon="arrow"
        disabled={!models ||
          models.busy ||
          wanted === "" ||
          !models.writable ||
          isInstalled(wanted)}
        onclick={() =>
          void call("models.download", {
            runtime,
            name: wanted,
            language,
            device,
          })}
      >
        下载 {wanted}
      </Button>
    {/if}
  </div>
</GlassPanel>

<Dialog
  open={deleteTarget !== null}
  title="确认删除本地模型？"
  onclose={() => (deleteTarget = null)}
>
  {#if deleteTarget}
    将从磁盘删除模型「{deleteTarget.name}」（{deleteTarget.size}），之后再次使用需重新下载。
  {/if}
  {#snippet actions()}
    <Button variant="raised" onclick={() => (deleteTarget = null)}>取消</Button>
    <Button variant="danger" onclick={confirmRemove}>确认删除</Button>
  {/snippet}
</Dialog>

<style>
  .head {
    display: flex;
    align-items: center;
    gap: 12px;
  }
  .head-text {
    flex: 1;
    min-width: 0;
    display: flex;
    flex-direction: column;
    gap: 4px;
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
  .installed {
    display: flex;
    align-items: center;
    gap: 12px;
  }
  .installed :global(.icon) {
    color: var(--lt-success);
  }
  .name {
    flex: 1;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .size {
    font-size: 12px;
    color: var(--md-sys-color-on-surface-variant);
    font-variant-numeric: tabular-nums;
  }
  .empty {
    margin: 0;
    font-size: 12px;
    color: var(--md-sys-color-on-surface-variant);
  }
  .download-text {
    margin: 0 0 6px;
    font-size: 12px;
    font-variant-numeric: tabular-nums;
  }
  .status-row {
    display: flex;
    align-items: center;
    gap: 12px;
  }
  .status {
    flex: 1;
    margin: 0;
    font-size: 12px;
    color: var(--md-sys-color-on-surface-variant);
    overflow-wrap: break-word;
  }
  .status.error {
    color: var(--md-sys-color-error);
  }
</style>
