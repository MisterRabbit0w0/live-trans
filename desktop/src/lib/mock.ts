/**
 * Browser stand-in for the Python core, used for development and visual QA
 * when the page runs outside Tauri. Mirrors real Python JSON-RPC contracts 1:1.
 */
import type {
  CoreEvent,
  CoreState,
  ExportFormat,
  ExportTrack,
  SubtitleRow,
  SummaryRecord,
  SystemAppearance,
  TranslateModelsResult,
  TranslateTestResult,
} from "./core";
import fixture from "./fixtures/snapshot.json";
import { entryOrigin, formatRelTime } from "./time";

type Listener<T> = (value: T) => void;

const stateListeners = new Set<Listener<CoreState>>();
const subtitleListeners = new Set<Listener<SubtitleRow[]>>();
const eventListeners = new Set<Listener<CoreEvent>>();
const exitListeners = new Set<Listener<number | null>>();
const appearanceListeners = new Set<Listener<SystemAppearance>>();

function clone<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}

const params = new URLSearchParams(window.location.search);

const state: CoreState = clone(fixture.state) as unknown as CoreState;
const subtitles: SubtitleRow[] = clone(fixture.subtitles);
let subtitleSeq = 0;
let subtitleTimer: ReturnType<typeof setInterval> | null = null;
let audioLevelTimer: ReturnType<typeof setInterval> | null = null;
let audioPhase = 0;

const MAX_SUBTITLE_HISTORY = 50;

const SAMPLES: Array<[string, string, string]> = [
  ["The next session starts in five minutes.", "下一场将在五分钟后开始。", "en"],
  ["Please remember to bring your laptop.", "请记得带上笔记本电脑。", "en"],
  ["会場の受付は2階です。", "会场接待处位于二楼。", "ja"],
  ["We will review the release plan tomorrow.", "明天我们将评审发布计划。", "en"],
  [
    "Audio routing latency dropped below forty milliseconds after tuning.",
    "调优后音频路由延迟已降至 40 毫秒以内。",
    "en",
  ],
  [
    "Let's lock the glossary terms before the keynote stream begins.",
    "请在主题演讲直播开始前锁定术语表词条。",
    "en",
  ],
];

if (!state.app.processes || state.app.processes.length === 0) {
  state.app.processes = [
    { label: "cloudmusic.exe · 发声中", value: "cloudmusic.exe" },
    { label: "QQ.exe", value: "QQ.exe" },
    { label: "chrome.exe", value: "chrome.exe" },
    { label: "steam.exe", value: "steam.exe" },
  ];
}

// ---- scenario query parameters (visual QA) -------------------------------
if (params.get("theme") === "light" || params.get("theme") === "dark") {
  state.app.committed.ui.theme = params.get("theme")!;
  (state.settings.draft.ui as Record<string, unknown>).theme =
    state.app.committed.ui.theme;
}
if (params.get("accent")) {
  state.app.committed.ui.accent = params.get("accent")!;
  (state.settings.draft.ui as Record<string, unknown>).accent =
    state.app.committed.ui.accent;
}
if (params.has("opacity")) {
  const op = Number(params.get("opacity"));
  if (Number.isFinite(op) && op >= 0 && op <= 1) {
    state.app.committed.subtitle.opacity = op;
    (state.settings.draft.subtitle as Record<string, unknown>).opacity = op;
  }
}
if (params.get("notice")) {
  state.app.notice =
    params.get("notice") === "error"
      ? "翻译服务连接失败，请检查服务地址。"
      : "模型文件夹已更新。";
  state.app.noticeIsError = params.get("notice") === "error";
}
if (params.get("dirty")) {
  (state.settings.draft.subtitle as Record<string, unknown>).font_size = 24;
  state.settings.dirty = true;
}
const errPath = params.get("err");
if (errPath) {
  if (errPath === "vad_silence_ms") {
    state.settings.draft.vad_silence_ms = 100;
    state.settings.errors[errPath] = "请输入 250–1000 之间的数值";
  } else {
    state.settings.errors[errPath] = "输入无效，请检查后再应用。";
  }
  state.settings.dirty = true;
}
function updateTranslationModelLabel() {
  const tr = state.app.committed.translate;
  const backend = String(tr.backend ?? "openai");
  const localModel = String(tr.local_model ?? "auto");
  const remoteModel = String(tr.model ?? "");
  const localDisplay = localModel === "auto" ? "自动选择" : localModel;
  if (backend === "local") {
    state.app.translationModelLabel = `内置本地 · ${localDisplay}`;
  } else if (backend === "hybrid") {
    state.app.translationModelLabel = `本地秒译 + ${remoteModel || "LLM"}`;
  } else {
    state.app.translationModelLabel = remoteModel;
  }
}

const tbackend = params.get("tbackend");
if (tbackend === "local" || tbackend === "hybrid" || tbackend === "openai") {
  state.app.committed.translate.backend = tbackend;
  (state.settings.draft.translate as Record<string, unknown>).backend =
    tbackend;
  updateTranslationModelLabel();
}
const seedSubs = Math.min(MAX_SUBTITLE_HISTORY, Math.max(0, Number(params.get("subs") ?? "0")));
for (let i = 0; i < seedSubs; i++) {
  const [original, translation, language] = SAMPLES[i % SAMPLES.length];
  subtitles.push({ id: ++subtitleSeq, original, translation, language });
}
if (params.get("draft") === "1") {
  subtitles.push({
    id: -1,
    original: "And next we will inspect the live streaming draft…",
    translation: "",
    language: "en",
    draft: true,
  });
}
if (params.get("bilingualDraft") === "1") {
  const draftIdx = subtitles.findIndex((r) => r.draft || r.id === -1);
  if (draftIdx >= 0) subtitles.splice(draftIdx, 1);
  subtitles.push({
    id: -1,
    original:
      "We are switching to the built-in local CTranslate2 engine for low latency captions",
    unstable: "for low latency captions",
    translation: "我们正在切换到内置本地 CTranslate2 引擎以获得低延迟",
    language: "en",
    draft: true,
    streaming: true,
  });
}
const startRunning = params.get("running") === "1";

function emitState() {
  const snap = clone(state);
  for (const cb of stateListeners) cb(snap);
}

function emitSubtitles() {
  const rows = clone(subtitles);
  for (const cb of subtitleListeners) cb(rows);
}

function emitEvent(name: string, payload: Record<string, unknown> = {}) {
  const event: CoreEvent = { name, payload };
  for (const cb of eventListeners) cb(event);
}

function setNested(path: string, value: unknown) {
  const keys = path.split(".");
  let node = state.settings.draft as Record<string, unknown>;
  for (const key of keys.slice(0, -1)) {
    const next = node[key];
    if (next === null || typeof next !== "object") return;
    node = next as Record<string, unknown>;
  }
  node[keys[keys.length - 1]] = value;
}

function stripSecrets(source: Record<string, unknown>) {
  const copy = clone(source);
  delete (copy.asr as Record<string, unknown>).cloud_api_key;
  delete (copy.translate as Record<string, unknown>).api_key;
  return copy;
}

function recomputeDirty() {
  state.settings.dirty =
    JSON.stringify(stripSecrets(state.settings.draft)) !==
    JSON.stringify(state.app.committed);
}

function pushSubtitle() {
  // Remove transient live draft before committing the next finalized utterance.
  const draftIdx = subtitles.findIndex((r) => r.draft || r.id === -1);
  if (draftIdx >= 0) subtitles.splice(draftIdx, 1);

  const [original, translation, language] = SAMPLES[subtitleSeq % SAMPLES.length];
  subtitles.push({
    id: ++subtitleSeq,
    original,
    translation: state.app.translateEnabled ? translation : "",
    language,
  });
  while (subtitles.length > MAX_SUBTITLE_HISTORY) subtitles.shift();
  emitSubtitles();
}

function emitSimulatedAudioLevel() {
  if (state.app.state !== "running") return;
  audioPhase += 0.45;
  const wave = (Math.sin(audioPhase) + 1) * 0.5;
  const speechBurst = Math.sin(audioPhase * 0.42) > -0.15;
  const rms_db = speechBurst
    ? Math.round((-32 + wave * 18) * 10) / 10
    : Math.round((-54 + wave * 6) * 10) / 10;
  const vad_prob = speechBurst
    ? Math.round((0.45 + wave * 0.48) * 100) / 100
    : Math.round((0.04 + wave * 0.12) * 100) / 100;
  emitEvent("audioLevel", {
    rms_db,
    vad_prob,
    in_speech: vad_prob >= 0.35,
  });
}

function startTimers() {
  subtitleTimer ??= setInterval(pushSubtitle, 2500);
  if (!audioLevelTimer) {
    emitSimulatedAudioLevel();
    audioLevelTimer = setInterval(emitSimulatedAudioLevel, 200);
  }
}

function stopTimers() {
  if (subtitleTimer) {
    clearInterval(subtitleTimer);
    subtitleTimer = null;
  }
  if (audioLevelTimer) {
    clearInterval(audioLevelTimer);
    audioLevelTimer = null;
  }
}

const STATUS: Record<string, [string, string]> = {
  idle: ["尚未开始", "确认声音来源和模型后，点击开始翻译。"],
  starting: ["准备中", "正在初始化识别与翻译管线。"],
  running: ["正在翻译", "正在捕获音频并生成双语字幕。"],
  paused: ["已暂停", "翻译已暂停，字幕保留在悬浮窗中。"],
  stopping: ["停止中", "正在停止识别与翻译。"],
  error: ["需要检查", "发生错误，请查看日志或调整设置后重试。"],
};

function syncRuntimeFlags() {
  const active = state.app.state === "running" || state.app.state === "paused";
  state.app.recording = active && state.app.recordEnabled;
  state.app.translating = active && state.app.translateEnabled;
}

function setRuntime(next: CoreState["app"]["state"]) {
  state.app.state = next;
  syncRuntimeFlags();
  const [title, detail] = STATUS[next];
  state.app.statusTitle = title;
  state.app.statusDetail = detail;
  emitState();
}

const SENSEVOICE_LANGS = new Set(["", "auto", "zh", "en", "ja", "ko", "yue"]);
const mockInstalled: { name: string; size: string }[] = [
  { name: "sensevoice-small", size: "239 MB" },
  { name: "small", size: "466 MB" },
];

function computeModelSelection(language = "", device = "auto") {
  const lang = language.trim().toLowerCase();
  const dev = device.trim().toLowerCase() || "auto";
  const installedNames = mockInstalled.map((m) => m.name);
  let recommended: string;
  if (dev === "cuda") {
    if (lang === "ja") {
      recommended = "kotoba-whisper-v2";
    } else if (lang === "ko") {
      recommended = "whisper-turbo-ko";
    } else {
      recommended = "large-v3-turbo";
    }
  } else if (lang === "zh" || lang === "en") {
    recommended = "x-asr-zh-en";
  } else if (lang === "ja") {
    recommended = "parakeet-ja-dialogue";
  } else {
    recommended = SENSEVOICE_LANGS.has(lang) ? "sensevoice-small" : "small";
  }
  const autoModel = installedNames.includes(recommended)
    ? recommended
    : installedNames.includes("sensevoice-small") && SENSEVOICE_LANGS.has(lang)
      ? "sensevoice-small"
      : (installedNames.find((n) => n !== "sensevoice-small") ??
        installedNames[0] ??
        "");
  state.models.recommended = recommended;
  state.models.autoModel = autoModel;
  state.models.installed = clone(mockInstalled);
  state.models.installedNames = installedNames;
}

function refreshModels(language = "", device = "auto") {
  state.models.state = "loading";
  state.models.busy = true;
  emitState();
  setTimeout(() => {
    state.models.state = "idle";
    state.models.busy = false;
    state.models.directory = "D:\\LiveTrans\\runtime\\models";
    state.models.writable = true;
    computeModelSelection(language, device);
    emitState();
  }, 300);
}

let downloadCanceller: (() => void) | null = null;

function downloadModel(name: string, language = "", device = "auto") {
  state.models.state = "downloading";
  state.models.busy = true;
  state.models.target = name;
  state.models.progress = -1;
  state.models.progressText = "连接中…";
  emitState();
  let tick = 0;
  const timer = setInterval(() => {
    tick += 1;
    state.models.progress = Math.min(1, tick * 0.12);
    state.models.progressText = `${Math.round(state.models.progress * 100)}%`;
    emitState();
    if (state.models.progress >= 1) {
      clearInterval(timer);
      state.models.state = "idle";
      state.models.busy = false;
      state.models.progress = -1;
      state.models.progressText = "";
      if (!mockInstalled.some((m) => m.name === name)) {
        mockInstalled.push({ name, size: "1.5 GB" });
      }
      computeModelSelection(language, device);
      emitState();
    }
  }, 300);
  downloadCanceller = () => clearInterval(timer);
}

// ---- Local CTranslate2 Translation Models Mock ---------------------------
let translateDownloadCanceller: (() => void) | null = null;

function ensureTranslateModels() {
  if (!state.translateModels) {
    state.translateModels = {
      state: "idle",
      busy: false,
      error: "",
      directory: "D:\\LiveTrans\\runtime\\translate-models",
      writable: true,
      recommended: "ct2-nllb-200-distilled-600m",
      installedNames: [],
      catalog: [],
      target: "",
      progress: -1,
      progressText: "",
    };
  }
  return state.translateModels;
}

function syncTranslateInstalledNames(removedCustomName?: string) {
  const tm = ensureTranslateModels();
  const catalogNames = new Set(tm.catalog.map((item) => item.name));
  const customNames = tm.installedNames.filter(
    (name) => !catalogNames.has(name) && name !== removedCustomName,
  );
  const installedCatalog = tm.catalog
    .filter((item) => item.installed)
    .map((item) => item.name);
  tm.installedNames = Array.from(new Set([...installedCatalog, ...customNames])).sort();
}

function refreshTranslateModels(device?: string) {
  const tm = ensureTranslateModels();
  const dev = String(device ?? "auto").trim().toLowerCase() || "auto";
  const qwenInstalled = tm.catalog.some(
    (item) => item.name === "ct2-qwen2.5-0.5b-mt" && item.installed,
  );
  tm.recommended =
    dev === "cuda" && qwenInstalled
      ? "ct2-qwen2.5-0.5b-mt"
      : "ct2-nllb-200-distilled-600m";
  if (!tm.busy) tm.error = "";
  syncTranslateInstalledNames();
  emitState();
}

function downloadTranslateModel(name: string) {
  const tm = ensureTranslateModels();
  if (tm.busy) return;
  const item = tm.catalog.find((m) => m.name === name);
  if (!item) {
    tm.error = `未找到本地翻译模型 ${name}。`;
    emitState();
    return;
  }
  if (item.downloadable === false) {
    tm.error = `模型 ${name} 暂无公开直连仓库，请通过 Colab 导出后放入本地模型目录。`;
    emitState();
    return;
  }
  tm.state = "downloading";
  tm.busy = true;
  tm.error = "";
  tm.target = name;
  tm.progress = -1;
  tm.progressText = "连接中…";
  emitState();

  let tick = 0;
  const timer = setInterval(() => {
    tick += 1;
    tm.progress = Math.min(1, tick * 0.15);
    tm.progressText = `${Math.round(tm.progress * 100)}%`;
    emitState();
    if (tm.progress >= 1) {
      clearInterval(timer);
      translateDownloadCanceller = null;
      item.installed = true;
      item.installedSize = item.sizeHint.replace(/^~\s*/, "") || "120 MB";
      tm.state = "idle";
      tm.busy = false;
      tm.target = "";
      tm.progress = -1;
      tm.progressText = "";
      syncTranslateInstalledNames();
      emitState();
    }
  }, 260);
  translateDownloadCanceller = () => clearInterval(timer);
}

function removeTranslateModel(name: string) {
  const tm = ensureTranslateModels();
  if (tm.busy) return;
  const item = tm.catalog.find((m) => m.name === name);
  if (item) {
    item.installed = false;
    item.installedSize = "";
  }
  tm.error = "";
  syncTranslateInstalledNames(item ? undefined : name);
  emitState();
}

function cancelTranslateDownload() {
  const tm = ensureTranslateModels();
  translateDownloadCanceller?.();
  translateDownloadCanceller = null;
  tm.state = "idle";
  tm.busy = false;
  tm.target = "";
  tm.progress = -1;
  tm.progressText = "";
  emitState();
}

// ---- Mock Records & Summary Store ---------------------------------------
interface MockRecordEntry {
  seq: number;
  start: number;
  end: number;
  language?: string;
  text: string;
  translation?: string;
}

interface MockRecord {
  name: string;
  stem: string;
  size: number;
  size_label: string;
  modified: number;
  date_str: string;
  is_current: boolean;
  meta: Record<string, unknown>;
  entries: MockRecordEntry[];
  summaries: Record<string, SummaryRecord>;
}

const MINUTES_SAMPLE = `### 主题与核心主旨
本次同步会确认了下一阶段会议日程、现场接待安排，以及明日 \`v0.4\` 发布计划评审的前置准备。

### 重点讨论议题
- **日程与场地**：下一场分会议将于五分钟后准时开始，接待处设于大楼二层。
- **参会准备**：所有研发与产品成员需携带个人笔记本电脑，提前拉取最新分支。
- **延迟优化**：音频路由延迟调优后已稳定控制在 *40 ms* 以内。

> 请在发布评审前完成术语表词条锁定，确保直播演示期间专有名词一致。

### 关键结论
1. 明日上午正式开展版本发布计划评审。
2. 术语表优先覆盖 \`SenseVoice\` 与 \`ComfyUI\` 等高频专有名词。

---

### 待办事项
- [x] 验证本地 \`qwen2.5:7b-instruct\` 翻译延迟与流式输出
- [ ] **参会人员** 带齐笔记本电脑准时进入下一场会议
- [ ] **项目团队** 今晚 20:00 前提交发布评审材料`;

const CONCISE_SAMPLE = `### 极简速览
- 下场分会议 5 分钟后在二楼接待处附近开始，需携带笔记本电脑。
- 音频路由延迟已降至 **40 ms** 以内，明日开展 \`v0.4\` 发布计划评审。
- [ ] 今晚前锁定术语表并提交评审材料。`;

const mockRecords: MockRecord[] = [
  {
    name: "20260928-223000.jsonl",
    stem: "20260928-223000",
    size: 4200,
    size_label: "4.2 KB",
    modified: Date.now() / 1000 - 600,
    date_str: "2026-09-28 22:30:00",
    is_current: false,
    meta: { source: "system", t: 1760000000 },
    entries: [
      {
        seq: 1,
        start: 1760000002.5,
        end: 1760000006.8,
        language: "en",
        text: "The next session starts in five minutes.",
        translation: "下一场将在五分钟后开始。",
      },
      {
        seq: 2,
        start: 1760000008.0,
        end: 1760000012.4,
        language: "en",
        text: "Please remember to bring your laptop.",
        translation: "请记得带上笔记本电脑。",
      },
      {
        seq: 3,
        start: 1760000014.1,
        end: 1760000018.9,
        language: "ja",
        text: "会場の受付は2階です。",
        translation: "会场接待处位于二楼。",
      },
      {
        seq: 4,
        start: 1760000020.2,
        end: 1760000024.5,
        language: "en",
        text: "Audio routing latency dropped below forty milliseconds after tuning.",
        translation: "调优后音频路由延迟已降至 40 毫秒以内。",
      },
      {
        seq: 5,
        start: 1760000026.0,
        end: 1760000031.2,
        language: "en",
        text: "We will review the release plan tomorrow.",
        translation: "明天我们将评审发布计划。",
      },
    ],
    summaries: {
      minutes: {
        content: MINUTES_SAMPLE,
        mode: "minutes",
        model: "qwen2.5:7b-instruct",
        created_at: Date.now() / 1000 - 300,
        utterance_count: 5,
      },
    },
  },
  {
    name: "20260928-211500.jsonl",
    stem: "20260928-211500",
    size: 12800,
    size_label: "12.8 KB",
    modified: Date.now() / 1000 - 5400,
    date_str: "2026-09-28 21:15:00",
    is_current: false,
    meta: { source: "process", process: "chrome.exe", t: 1759995000 },
    entries: [
      {
        seq: 1,
        start: 1759995004.0,
        end: 1759995009.2,
        language: "en",
        text: "Welcome everyone to the quarterly architecture walkthrough.",
        translation: "欢迎各位参加本季度架构评审会。",
      },
      {
        seq: 2,
        start: 1759995011.5,
        end: 1759995017.8,
        language: "en",
        text: "Let's lock the glossary terms before the keynote stream begins.",
        translation: "请在主题演讲直播开始前锁定术语表词条。",
      },
    ],
    summaries: {},
  },
];

interface SummaryJobEntry {
  status: "queued" | "running" | "done" | "error" | "cancelled";
  timers: ReturnType<typeof setTimeout>[];
}

const summaryJobs = new Map<string, SummaryJobEntry>();

function formatTimestampSrt(seconds: number, sep: "," | "."): string {
  const msTotal = Math.max(0, Math.round(seconds * 1000));
  const ms = msTotal % 1000;
  const sTotal = Math.floor(msTotal / 1000);
  const s = sTotal % 60;
  const m = Math.floor(sTotal / 60) % 60;
  const h = Math.floor(sTotal / 3600);
  return `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}${sep}${String(ms).padStart(3, "0")}`;
}

function trackLines(entry: MockRecordEntry, track: ExportTrack): string[] {
  const orig = entry.text.trim();
  const trans = (entry.translation ?? "").trim();
  if (track === "original") return orig ? [orig] : [];
  if (track === "translation") return [trans || orig].filter(Boolean);
  if (trans && trans !== orig) return [orig, trans].filter(Boolean);
  return [orig || trans].filter(Boolean);
}

function subtitleTrackLines(
  entry: MockRecordEntry,
  track: ExportTrack,
): string[] {
  const orig = entry.text.trim();
  const trans = (entry.translation ?? "").trim();
  if (track === "original") return orig ? [orig] : [];
  if (track === "translation") return [trans || orig].filter(Boolean);
  if (trans && orig && trans !== orig) return [trans, orig];
  return [trans || orig].filter(Boolean);
}

function formatRecordExport(
  record: MockRecord,
  format: ExportFormat,
  track: ExportTrack,
): { filename: string; content: string; format: ExportFormat } {
  const origin = entryOrigin(record.meta, record.entries);

  if (format === "srt" || format === "vtt") {
    const sep = format === "srt" ? "," : ".";
    const cues = record.entries.map((entry, idx) => {
      const start = formatTimestampSrt(Math.max(0, entry.start - origin), sep);
      const end = formatTimestampSrt(
        Math.max(entry.start - origin + 0.5, entry.end - origin),
        sep,
      );
      const body = subtitleTrackLines(entry, track).join("\n");
      return format === "srt"
        ? `${idx + 1}\n${start} --> ${end}\n${body}`
        : `${start} --> ${end}\n${body}`;
    });
    const content =
      format === "vtt" ? `WEBVTT\n\n${cues.join("\n\n")}\n` : `${cues.join("\n\n")}\n`;
    return { filename: `${record.stem}.${format}`, content, format };
  }

  if (format === "txt") {
    const lines = record.entries.map((entry) => {
      const ts = formatRelTime(entry.start, origin);
      return `${ts} ${trackLines(entry, track).join(" / ")}`;
    });
    return {
      filename: `${record.stem}.txt`,
      content: `${lines.join("\n")}\n`,
      format,
    };
  }

  // Markdown
  const parts: string[] = [
    `# LiveTrans 会话记录 · ${record.date_str}`,
    "",
    `- 对话条数：${record.entries.length}`,
  ];
  const primarySummary =
    record.summaries.minutes ?? Object.values(record.summaries)[0];
  if (primarySummary) {
    parts.push("", "## AI 会议纪要", "", primarySummary.content);
  }
  parts.push("", "## 逐句记录", "");
  for (const entry of record.entries) {
    const ts = formatRelTime(entry.start, origin);
    const lines = trackLines(entry, track);
    parts.push(`- ${ts} ${lines.join("  \n  ")}`);
  }
  return {
    filename: `${record.stem}.md`,
    content: `${parts.join("\n")}\n`,
    format: "md",
  };
}

function validHttpUrl(url: string): boolean {
  return /^https?:\/\/[^/\s]+/i.test(url.trim());
}

function mockModelsForUrl(baseUrl: string): string[] {
  const lower = baseUrl.toLowerCase();
  if (lower.includes("deepseek")) return ["deepseek-chat", "deepseek-reasoner"];
  if (lower.includes("siliconflow")) {
    return [
      "Qwen/Qwen2.5-7B-Instruct",
      "Qwen/Qwen2.5-14B-Instruct",
      "deepseek-ai/DeepSeek-V3",
    ];
  }
  if (lower.includes("openai.com")) {
    return ["gpt-4o-mini", "gpt-4.1-mini", "gpt-4.1-nano"];
  }
  if (lower.includes("groq.com")) {
    return ["llama-3.3-70b-versatile", "llama-3.1-8b-instant", "qwen/qwen3-32b"];
  }
  if (lower.includes(":1234")) {
    return ["qwen2.5-7b-instruct", "gemma-3-4b-it", "llama-3.2-3b-instruct"];
  }
  return ["qwen2.5:7b-instruct", "qwen2.5:3b", "gemma3:4b", "deepseek-r1:8b"];
}

const METHODS: Record<string, (params: Record<string, unknown>) => unknown> = {
  "app.snapshot": () => ({ state: clone(state), subtitles: clone(subtitles) }),
  "app.startup": () => null,
  "app.start": () => null,
  "app.togglePause": () => {
    const s = state.app.state;
    if (s === "idle" || s === "error") {
      setRuntime("starting");
      setTimeout(() => {
        setRuntime("running");
        startTimers();
      }, 450);
    } else if (s === "running") {
      stopTimers();
      setRuntime("paused");
    } else if (s === "paused") {
      setRuntime("running");
      startTimers();
    }
    return null;
  },
  "app.stop": () => {
    if (state.app.state === "idle") return null;
    setRuntime("stopping");
    setTimeout(() => {
      stopTimers();
      setRuntime("idle");
    }, 450);
    return null;
  },
  "app.toggleTranslation": () => {
    const next = !state.app.translateEnabled;
    state.app.translateEnabled = next;
    syncRuntimeFlags();
    state.app.committed.translate.enabled = next;
    (state.settings.draft.translate as Record<string, unknown>).enabled = next;
    recomputeDirty();
    emitState();
    return null;
  },
  "app.toggleRecord": () => {
    const next = !state.app.recordEnabled;
    state.app.recordEnabled = next;
    syncRuntimeFlags();
    state.app.committed.record.enabled = next;
    (state.settings.draft.record as Record<string, unknown>).enabled = next;
    recomputeDirty();
    emitState();
    return null;
  },
  "app.clearSubtitles": () => {
    subtitles.length = 0;
    emitSubtitles();
    return null;
  },
  "app.toggleSubtitles": () => {
    state.app.subtitleVisible = !state.app.subtitleVisible;
    emitState();
    return null;
  },
  "app.toggleClickThrough": () => {
    const next = !Boolean(state.app.subtitleClickThrough);
    state.app.subtitleClickThrough = next;
    state.app.committed.subtitle.click_through = next;
    (state.settings.draft.subtitle as Record<string, unknown>).click_through =
      next;
    recomputeDirty();
    emitState();
    return null;
  },
  "app.applySettings": () => {
    state.app.committed = stripSecrets(
      state.settings.draft,
    ) as unknown as CoreState["app"]["committed"];
    state.app.subtitleClickThrough = Boolean(
      state.app.committed.subtitle.click_through,
    );
    state.app.translateEnabled = Boolean(
      state.app.committed.translate.enabled ?? true,
    );
    state.app.recordEnabled = Boolean(state.app.committed.record.enabled);
    syncRuntimeFlags();
    updateTranslationModelLabel();
    state.app.targetLanguageLabel = String(
      state.app.committed.translate.target_language ?? "",
    );
    state.settings.errors = {};
    state.settings.dirty = false;
    emitState();
    return null;
  },
  "app.discardSettings": () => {
    const committed = clone(state.app.committed);
    (committed.asr as Record<string, unknown>).cloud_api_key =
      (state.settings.draft.asr as Record<string, unknown>).cloud_api_key ?? "";
    (committed.translate as Record<string, unknown>).api_key =
      (state.settings.draft.translate as Record<string, unknown>).api_key ??
      "ollama";
    state.settings.draft = committed as unknown as Record<string, unknown>;
    state.settings.errors = {};
    state.settings.dirty = false;
    emitState();
    return null;
  },
  "app.adjustFont": (p) => {
    const delta = Number(p.delta) || 0;
    const sub = state.app.committed.subtitle;
    sub.font_size = Math.min(48, Math.max(10, sub.font_size + delta));
    (state.settings.draft.subtitle as Record<string, unknown>).font_size =
      sub.font_size;
    recomputeDirty();
    emitState();
    return null;
  },
  "app.dismissNotice": () => {
    state.app.notice = "";
    emitState();
    return null;
  },
  "app.refreshDevices": () => {
    state.app.refreshing = true;
    emitState();
    setTimeout(() => {
      state.app.refreshing = false;
      emitState();
    }, 500);
    return null;
  },
  "app.openLogDirectory": () => null,
  "app.openRecordDirectory": () => null,
  "app.requestQuit": () => {
    if (state.settings.dirty) emitEvent("quitConfirmationRequested");
    return null;
  },
  "app.confirmQuit": () => null,
  "app.shutdown": () => null,
  "app.showControlCenter": () => null,
  "app.copyText": () => ({ ok: true }),
  "settings.set": (p) => {
    setNested(String(p.path), p.value);
    recomputeDirty();
    emitState();
    return null;
  },
  "translate.test": (p): Promise<TranslateTestResult> => {
    const draftTranslate = state.settings.draft.translate as Record<
      string,
      unknown
    >;
    const baseUrl = String(p.base_url ?? draftTranslate.base_url ?? "").trim();
    const model = String(p.model ?? draftTranslate.model ?? "").trim();
    const targetLang = String(
      p.target_language ?? draftTranslate.target_language ?? "中文",
    ).trim();

    return new Promise((resolve) => {
      setTimeout(() => {
        if (!validHttpUrl(baseUrl)) {
          resolve({
            ok: false,
            latency_ms: 8,
            sample: "",
            error_kind: "invalid_url",
            message: "服务地址必须以 http:// 或 https:// 开头。",
          });
          return;
        }
        if (!model) {
          resolve({
            ok: false,
            latency_ms: 12,
            sample: "",
            error_kind: "missing_model",
            message: "请先填写或选择一个模型名称。",
          });
          return;
        }
        if (baseUrl.includes("bad") || baseUrl.includes("invalid")) {
          resolve({
            ok: false,
            latency_ms: 94,
            sample: "",
            error_kind: "connection",
            message: "无法连接到翻译服务，请确认服务已启动且端口正确。",
          });
          return;
        }
        const sample =
          targetLang === "英语"
            ? "Hello, this is a live translation connectivity test."
            : targetLang === "日语"
              ? "こんにちは、リアルタイム翻訳の接続テストです。"
              : "你好，这是一条实时翻译连通性测试。";
        resolve({
          ok: true,
          latency_ms: 142,
          sample,
          error_kind: "",
          message: "",
        });
      }, 220);
    });
  },
  "translate.models": (p): Promise<TranslateModelsResult> => {
    const draftTranslate = state.settings.draft.translate as Record<
      string,
      unknown
    >;
    const baseUrl = String(p.base_url ?? draftTranslate.base_url ?? "").trim();

    return new Promise((resolve) => {
      setTimeout(() => {
        if (!validHttpUrl(baseUrl)) {
          resolve({
            ok: false,
            models: [],
            latency_ms: 9,
            message: "服务地址格式无效，无法获取模型列表。",
          });
          return;
        }
        resolve({
          ok: true,
          models: mockModelsForUrl(baseUrl),
          latency_ms: 68,
          message: "",
        });
      }, 180);
    });
  },
  "translate.models.refresh": (p) => {
    refreshTranslateModels(
      p.device !== undefined ? String(p.device) : undefined,
    );
    return null;
  },
  "translate.models.download": (p) => {
    downloadTranslateModel(String(p.name ?? ""));
    return null;
  },
  "translate.models.remove": (p) => {
    removeTranslateModel(String(p.name ?? ""));
    return null;
  },
  "translate.models.cancel": () => {
    cancelTranslateDownload();
    return null;
  },
  "translate.models.openDirectory": () => null,
  "models.refresh": (p) => {
    refreshModels(String(p.language ?? ""), String(p.device ?? "auto"));
    return null;
  },
  "models.download": (p) => {
    downloadModel(
      String(p.name),
      String(p.language ?? ""),
      String(p.device ?? "auto"),
    );
    return null;
  },
  "models.remove": (p) => {
    const name = String(p.name);
    const idx = mockInstalled.findIndex((m) => m.name === name);
    if (idx >= 0) mockInstalled.splice(idx, 1);
    computeModelSelection(String(p.language ?? ""), String(p.device ?? "auto"));
    emitState();
    return null;
  },
  "models.cancel": () => {
    downloadCanceller?.();
    state.models.state = "idle";
    state.models.busy = false;
    emitState();
    return null;
  },
  "models.openDirectory": () => null,
  "records.list": () =>
    mockRecords.map((rec) => ({
      name: rec.name,
      stem: rec.stem,
      size: rec.size,
      size_label: rec.size_label,
      modified: rec.modified,
      date_str: rec.date_str,
      utterances: rec.entries.length,
      has_summary: Object.keys(rec.summaries).length > 0,
      is_current: rec.is_current,
    })),
  "records.get": (p) => {
    const name = String(p.name || "");
    const rec = mockRecords.find((r) => r.name === name) ?? mockRecords[0];
    if (!rec) throw new Error("记录不存在");
    const summaries = clone(rec.summaries);
    const primary = summaries.minutes ?? Object.values(summaries)[0] ?? null;
    return {
      name: rec.name,
      stem: rec.stem,
      meta: clone(rec.meta),
      size_label: rec.size_label,
      date_str: rec.date_str,
      entries: clone(rec.entries),
      summary: primary,
      summaries,
    };
  },
  "records.delete": (p) => {
    const name = String(p.name || "");
    const idx = mockRecords.findIndex((r) => r.name === name);
    if (idx >= 0) {
      if (mockRecords[idx].is_current) {
        throw new Error("当前正在录制的会话无法删除");
      }
      mockRecords.splice(idx, 1);
    }
    for (const [key, job] of [...summaryJobs.entries()]) {
      if (key.startsWith(`${name}:`)) {
        for (const t of job.timers) clearTimeout(t);
        summaryJobs.delete(key);
      }
    }
    return true;
  },
  "records.summarize": (p) => {
    const name = String(p.name || "");
    const mode = String(p.mode || "minutes");
    const force = Boolean(p.force);
    const rec = mockRecords.find((r) => r.name === name);
    if (!rec) throw new Error("记录不存在");

    if (!force && rec.summaries[mode]) {
      return {
        status: "done",
        record_id: name,
        mode,
        cached: true,
        summary: clone(rec.summaries[mode]),
      };
    }

    const key = `${name}:${mode}`;
    const existing = summaryJobs.get(key);
    if (
      existing &&
      (existing.status === "queued" || existing.status === "running")
    ) {
      return { status: existing.status, record_id: name, mode };
    }

    const job: SummaryJobEntry = { status: "queued", timers: [] };
    summaryJobs.set(key, job);

    const tRun = setTimeout(() => {
      if (summaryJobs.get(key) !== job) return;
      job.status = "running";
      emitEvent("record.summary", {
        record_id: name,
        mode,
        status: "running",
      });
    }, 150);

    const tDone = setTimeout(() => {
      if (summaryJobs.get(key) !== job) return;
      job.status = "done";
      const model =
        String(state.app.committed.translate.model ?? "") ||
        "qwen2.5:7b-instruct";
      const summary: SummaryRecord = {
        content: mode === "concise" ? CONCISE_SAMPLE : MINUTES_SAMPLE,
        mode,
        model,
        created_at: Date.now() / 1000,
        utterance_count: rec.entries.length,
      };
      rec.summaries[mode] = summary;
      emitEvent("record.summary", {
        record_id: name,
        mode,
        status: "done",
        summary: clone(summary),
      });
    }, 950);

    job.timers.push(tRun, tDone);
    return { status: "queued", record_id: name, mode };
  },
  "records.summary": (p) => {
    const name = String(p.record_id ?? p.name ?? "");
    const mode = String(p.mode || "minutes");
    const rec = mockRecords.find((r) => r.name === name);
    const job = summaryJobs.get(`${name}:${mode}`);
    if (job) {
      return {
        status: job.status,
        record_id: name,
        mode,
        ...(job.status === "done" && rec?.summaries[mode]
          ? { summary: clone(rec.summaries[mode]) }
          : {}),
      };
    }
    if (rec?.summaries[mode]) {
      return {
        status: "done",
        record_id: name,
        mode,
        summary: clone(rec.summaries[mode]),
      };
    }
    return { status: "idle", record_id: name, mode };
  },
  "records.summary.cancel": (p) => {
    const name = String(p.record_id ?? p.name ?? "");
    const mode = String(p.mode || "minutes");
    const key = `${name}:${mode}`;
    const job = summaryJobs.get(key);
    if (!job || (job.status !== "queued" && job.status !== "running")) {
      return { record_id: name, mode, status: "idle" };
    }
    for (const t of job.timers) clearTimeout(t);
    job.timers = [];
    job.status = "cancelled";
    emitEvent("record.summary", {
      record_id: name,
      mode,
      status: "cancelled",
    });
    return { record_id: name, mode, status: "cancelled" };
  },
  "records.export": (p) => {
    const name = String(p.name || "");
    const format = (["md", "srt", "vtt", "txt"].includes(String(p.format))
      ? String(p.format)
      : "md") as ExportFormat;
    const track = (["bilingual", "translation", "original"].includes(
      String(p.track),
    )
      ? String(p.track)
      : "bilingual") as ExportTrack;
    const rec = mockRecords.find((r) => r.name === name) ?? mockRecords[0];
    if (!rec) throw new Error("记录不存在");
    return formatRecordExport(rec, format, track);
  },
};

export function call<T = null>(
  method: string,
  params?: Record<string, unknown>,
): Promise<T> {
  const handler = METHODS[method];
  if (!handler) return Promise.reject(new Error(`Unknown method ${method}`));
  try {
    return Promise.resolve(handler(params ?? {}) as T);
  } catch (error) {
    return Promise.reject(
      error instanceof Error ? error : new Error(String(error)),
    );
  }
}

export function restartCore(): Promise<void> {
  return Promise.resolve();
}

export function setMaterial(
  _window: string,
  _enabled: boolean,
  _dark: boolean,
): Promise<boolean> {
  return Promise.resolve(false);
}

export function systemAppearance(): Promise<SystemAppearance> {
  return Promise.resolve({
    accent: "#1767db",
    transparency: params.get("material") !== "solid",
  });
}

function listen<T>(
  set: Set<Listener<T>>,
  cb: Listener<T>,
): Promise<() => void> {
  set.add(cb);
  return Promise.resolve(() => set.delete(cb));
}

export function onState(cb: Listener<CoreState>) {
  return listen(stateListeners, cb);
}
export function onSubtitles(cb: Listener<SubtitleRow[]>) {
  return listen(subtitleListeners, cb);
}
export function onEvent(cb: Listener<CoreEvent>) {
  return listen(eventListeners, cb);
}
export function onExited(cb: Listener<number | null>) {
  return listen(exitListeners, cb);
}
export function onSystemAppearance(cb: Listener<SystemAppearance>) {
  return listen(appearanceListeners, cb);
}

if (startRunning) {
  state.app.state = "running";
  syncRuntimeFlags();
  state.app.subtitleVisible = true;
  const [title, detail] = STATUS.running;
  state.app.statusTitle = title;
  state.app.statusDetail = detail;
  startTimers();
}
