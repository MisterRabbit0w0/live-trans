/** Draft settings helpers: nested path access + validation navigation. */
import { call } from "./core";
import { core } from "./store.svelte";

const SECRET_PATHS = new Set(["asr.cloud_api_key", "translate.api_key"]);

export function readPath(path: string): unknown {
  let node: unknown = core.state?.settings.draft;
  for (const key of path.split(".")) {
    if (node === null || typeof node !== "object") return undefined;
    node = (node as Record<string, unknown>)[key];
  }
  return node;
}

export function readString(path: string): string {
  const value = readPath(path);
  return value === undefined || value === null ? "" : String(value);
}

export function readBool(path: string, fallback = false): boolean {
  const value = readPath(path);
  return value === undefined || value === null ? fallback : Boolean(value);
}

export function readNumber(path: string): number {
  return Number(readPath(path)) || 0;
}

export function errorFor(path: string): string {
  return core.state?.settings.errors[path] ?? "";
}

/** Optimistically update the draft, then let the core push the truth. */
export function setValue(path: string, value: unknown): void {
  const draft = core.state?.settings.draft;
  if (draft) {
    const keys = path.split(".");
    let node = draft as Record<string, unknown>;
    for (const key of keys.slice(0, -1)) {
      const next = node[key];
      if (next === null || typeof next !== "object") return;
      node = next as Record<string, unknown>;
    }
    node[keys[keys.length - 1]] = value;
  }
  void call("settings.set", { path, value });
}

/** Maps a validation-failed or dirty path to the owning sidebar page index. */
export function pageForPath(path: string): number {
  if (path.startsWith("audio_") && !path.startsWith("audio_gain_")) return 1;
  if (
    path.startsWith("asr.") ||
    path.startsWith("vad_") ||
    path.startsWith("audio_gain_")
  ) {
    return 2;
  }
  if (path.startsWith("translate.")) return 3;
  if (path.startsWith("subtitle.")) return 4;
  if (path.startsWith("record.")) return 6;
  return 6;
}

/** Whether the failing field lives inside the ASR advanced section. */
export function needsAdvanced(path: string): boolean {
  return (
    path.startsWith("vad_") ||
    path.startsWith("audio_gain_") ||
    path === "asr.device" ||
    path === "asr.runtime" ||
    path === "asr.live_draft" ||
    path === "asr.hotwords"
  );
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/**
 * Returns sidebar page indices that contain unsaved draft differences compared
 * to the committed configuration. Secret keys (omitted from committed) are
 * skipped so pristine drafts never produce false-positive dots.
 */
export function dirtyPages(
  draft: Record<string, unknown> | null | undefined,
  committed: Record<string, unknown> | null | undefined,
): Set<number> {
  const pages = new Set<number>();
  if (!draft || !committed) return pages;

  function walk(
    d: Record<string, unknown>,
    c: Record<string, unknown>,
    prefix: string,
  ): void {
    const keys = new Set([...Object.keys(d), ...Object.keys(c)]);
    for (const key of keys) {
      const fullPath = prefix ? `${prefix}.${key}` : key;
      if (SECRET_PATHS.has(fullPath)) continue;
      const dv = d[key];
      const cv = c[key];
      if (isPlainObject(dv) && isPlainObject(cv)) {
        walk(dv, cv, fullPath);
      } else if (dv !== cv) {
        pages.add(pageForPath(fullPath));
      }
    }
  }

  walk(draft, committed, "");
  return pages;
}
