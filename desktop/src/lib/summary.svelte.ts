/**
 * Async ``records.summarize`` job tracking, one tracker per viewed record.
 *
 * Contract (shared with the core):
 * - ``records.summarize`` returns ``{status: "done", cached: true, summary}``
 *   on cache hit, or ``{status: "queued" | "running", record_id, mode}``
 *   immediately; the result arrives later as a ``record.summary`` event with
 *   ``{record_id, mode, status: "queued" | "running" | "done" | "error" | "cancelled", summary?, error?}``.
 * - ``records.summary`` GET ``{record_id, mode}`` restores an in-flight or
 *   finished job after navigating back to the page.
 * - ``records.summary.cancel`` ``{record_id, mode}`` cancels active generation.
 * - Submitting the same record+mode while queued/running is blocked.
 *
 * The bridge is injected so the tracker is testable without Tauri.
 */
import type { CoreEvent, SummaryRecord } from "./core";

export type SummaryStatus =
  | "idle"
  | "queued"
  | "running"
  | "done"
  | "error"
  | "cancelled";

export type SummaryResult = SummaryRecord;

export interface SummaryJob {
  mode: string;
  status: SummaryStatus;
  error: string;
  summary: SummaryResult | null;
}

export interface SummaryBridge {
  call<T>(method: string, params?: Record<string, unknown>): Promise<T>;
  onEvent(cb: (event: CoreEvent) => void): Promise<() => void>;
}

function isActiveStatus(status: SummaryStatus | undefined): boolean {
  return status === "queued" || status === "running";
}

function isTerminalStatus(status: SummaryStatus | undefined): boolean {
  return status === "done" || status === "error" || status === "cancelled";
}

function errorText(payload: Record<string, unknown>): string {
  const error = payload.error;
  if (typeof error === "string" && error) return error;
  if (error && typeof error === "object") {
    const message = (error as Record<string, unknown>).message;
    if (typeof message === "string" && message) return message;
  }
  return "纪要生成失败";
}

export class SummaryTracker {
  /** Currently viewed record; the tracker only tracks this record's jobs. */
  recordName = $state<string | null>(null);
  /** mode -> job for the current record. */
  jobs = $state<Record<string, SummaryJob>>({});
  /** mode -> cached/completed summary for the current record. */
  summaries = $state<Record<string, SummaryResult>>({});

  private readonly bridge: SummaryBridge;
  private readonly onDone?: (mode: string, summary: SummaryResult) => void;
  private unlisten: (() => void) | null = null;

  constructor(
    bridge: SummaryBridge,
    onDone?: (mode: string, summary: SummaryResult) => void,
  ) {
    this.bridge = bridge;
    this.onDone = onDone;
  }

  /** Subscribe to ``record.summary`` events. Must run before any GET/submit. */
  async listen(): Promise<void> {
    if (this.unlisten) return;
    this.unlisten = await this.bridge.onEvent((event) => {
      if (event.name !== "record.summary") return;
      this.handle(event.payload ?? {});
    });
  }

  dispose(): void {
    this.unlisten?.();
    this.unlisten = null;
  }

  /** Switch the tracked record; unrelated in-flight jobs and caches are dropped. */
  select(name: string | null): void {
    if (name === this.recordName) return;
    this.recordName = name;
    this.jobs = {};
    this.summaries = {};
  }

  /** Seed cached per-mode summaries loaded from ``records.get``. */
  seed(
    map?: Record<string, SummaryResult> | null,
    fallback?: SummaryResult | null,
  ): void {
    const next: Record<string, SummaryResult> = { ...(map ?? {}) };
    if (fallback) {
      const mode = fallback.mode || "minutes";
      if (!next[mode]) next[mode] = fallback;
    }
    this.summaries = next;
  }

  job(mode: string): SummaryJob | undefined {
    return this.jobs[mode];
  }

  summaryFor(mode: string): SummaryResult | null {
    return this.jobs[mode]?.summary ?? this.summaries[mode] ?? null;
  }

  isActive(mode: string): boolean {
    return isActiveStatus(this.jobs[mode]?.status);
  }

  get runningModes(): string[] {
    return Object.keys(this.jobs).filter((m) =>
      isActiveStatus(this.jobs[m].status),
    );
  }

  get anyRunning(): boolean {
    return this.runningModes.length > 0;
  }

  /**
   * Submit ``records.summarize``; returns false when this record+mode is
   * already queued or running (single-flight guard).
   */
  async submit(mode: string, force = false): Promise<boolean> {
    const name = this.recordName;
    if (!name) return false;
    if (this.isActive(mode)) return false;

    const initialJob: SummaryJob = {
      mode,
      status: "queued",
      error: "",
      summary: null,
    };
    this.jobs = { ...this.jobs, [mode]: initialJob };

    try {
      const res =
        (await this.bridge.call<Record<string, unknown>>("records.summarize", {
          name,
          mode,
          force,
        })) ?? {};
      if (this.recordName !== name) return true;

      if (res.status === "done" && res.summary) {
        this.settle(mode, "done", { summary: res.summary });
      } else if (res.status === "error") {
        this.settle(mode, "error", res);
      } else if (res.status === "cancelled") {
        this.settle(mode, "cancelled", res);
      } else if (res.status === "queued" || res.status === "running") {
        // Don't regress if an event already transitioned this job to terminal.
        if (this.jobs[mode] === initialJob) {
          this.settle(mode, res.status, res);
        }
      }
      return true;
    } catch (err) {
      if (this.recordName === name) {
        this.settle(mode, "error", {
          error: err instanceof Error ? err.message : String(err),
        });
      }
      return true;
    }
  }

  /** Cancel an active summary generation job via ``records.summary.cancel``. */
  async cancel(recordId: string, mode: string): Promise<boolean> {
    if (!recordId || !mode) return false;
    try {
      await this.bridge.call("records.summary.cancel", {
        record_id: recordId,
        mode,
      });
      if (this.recordName === recordId && this.isActive(mode)) {
        this.settle(mode, "cancelled", {});
      }
      return true;
    } catch (err) {
      if (this.recordName === recordId) {
        this.settle(mode, "error", {
          error: err instanceof Error ? err.message : String(err),
        });
      }
      return false;
    }
  }

  /** Restore in-flight/finished state for a mode after navigation. */
  async refresh(mode: string): Promise<void> {
    const name = this.recordName;
    if (!name) return;
    try {
      const res =
        (await this.bridge.call<Record<string, unknown>>("records.summary", {
          record_id: name,
          mode,
        })) ?? {};
      if (this.recordName !== name) return;
      const status = res.status;
      if (
        status === "queued" ||
        status === "running" ||
        status === "done" ||
        status === "error" ||
        status === "cancelled"
      ) {
        // A newer event already won; don't overwrite a terminal state with a stale GET.
        const existing = this.jobs[mode];
        if (existing && isTerminalStatus(existing.status) && isActiveStatus(status)) {
          return;
        }
        this.settle(mode, status, res);
      }
    } catch {
      // Core predates records.summary, or the record vanished: leave idle.
    }
  }

  /** Handle a ``record.summary`` event payload. */
  handle(payload: Record<string, unknown>): void {
    const id = payload.record_id ?? payload.name;
    if (id !== this.recordName) return;
    let mode = typeof payload.mode === "string" ? payload.mode : "";
    if (!mode) {
      const running = this.runningModes;
      if (running.length === 1) mode = running[0];
      else return;
    }
    const status = payload.status;
    if (
      status === "queued" ||
      status === "running" ||
      status === "done" ||
      status === "error" ||
      status === "cancelled"
    ) {
      this.settle(mode, status, payload);
    }
  }

  private settle(
    mode: string,
    status: SummaryStatus,
    payload: Record<string, unknown>,
  ): void {
    const summary =
      status === "done"
        ? ((payload.summary ?? null) as SummaryResult | null)
        : null;
    const job: SummaryJob = {
      mode,
      status,
      error: status === "error" ? errorText(payload) : "",
      summary,
    };
    this.jobs = { ...this.jobs, [mode]: job };
    if (status === "done" && summary) {
      this.summaries = { ...this.summaries, [mode]: summary };
      this.onDone?.(mode, summary);
    }
  }
}
