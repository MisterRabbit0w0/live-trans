import { describe, expect, it, vi } from "vitest";

import type { CoreEvent } from "./core";
import { SummaryTracker, type SummaryBridge } from "./summary.svelte";

interface Call {
  method: string;
  params?: Record<string, unknown>;
}

function fakeBridge(
  handlers: Record<string, (p?: Record<string, unknown>) => unknown> = {},
) {
  const calls: Call[] = [];
  let eventCb: ((event: CoreEvent) => void) | null = null;
  const bridge: SummaryBridge = {
    call: async <T,>(
      method: string,
      params?: Record<string, unknown>,
    ): Promise<T> => {
      calls.push({ method, params });
      const handler = handlers[method];
      if (!handler) throw new Error(`Unknown method ${method}`);
      return handler(params) as T;
    },
    onEvent: vi.fn(async (cb: (event: CoreEvent) => void) => {
      eventCb = cb;
      return () => {
        eventCb = null;
      };
    }),
  };
  return { bridge, calls, emit: (e: CoreEvent) => eventCb?.(e) };
}

const minutesSummary = {
  content: "# 会议纪要",
  mode: "minutes",
  model: "qwen2.5:7b-instruct",
  created_at: 1760000100,
  utterance_count: 4,
};

const conciseSummary = {
  content: "极简速览正文",
  mode: "concise",
  model: "qwen2.5:7b-instruct",
  created_at: 1760000200,
  utterance_count: 4,
};

describe("SummaryTracker", () => {
  it("tracks queued -> running -> done lifecycle via events", async () => {
    const { bridge, calls, emit } = fakeBridge({
      "records.summarize": () => ({ status: "queued", mode: "minutes" }),
    });
    const done: Array<[string, unknown]> = [];
    const tracker = new SummaryTracker(bridge, (m, s) => done.push([m, s]));
    await tracker.listen();
    tracker.select("a.jsonl");

    await tracker.submit("minutes");
    expect(calls).toEqual([
      {
        method: "records.summarize",
        params: { name: "a.jsonl", mode: "minutes", force: false },
      },
    ]);
    expect(tracker.jobs["minutes"].status).toBe("queued");
    expect(tracker.isActive("minutes")).toBe(true);
    expect(tracker.anyRunning).toBe(true);
    expect(done).toHaveLength(0);

    emit({
      name: "record.summary",
      payload: { record_id: "a.jsonl", mode: "minutes", status: "running" },
    });
    expect(tracker.jobs["minutes"].status).toBe("running");

    emit({
      name: "record.summary",
      payload: {
        record_id: "a.jsonl",
        mode: "minutes",
        status: "done",
        summary: minutesSummary,
      },
    });
    expect(tracker.jobs["minutes"].status).toBe("done");
    expect(tracker.jobs["minutes"].summary).toEqual(minutesSummary);
    expect(tracker.summaryFor("minutes")).toEqual(minutesSummary);
    expect(done).toEqual([["minutes", minutesSummary]]);
  });

  it("blocks resubmit while the same record+mode is queued or running", async () => {
    const { bridge, calls } = fakeBridge({
      "records.summarize": () => ({ status: "queued", mode: "minutes" }),
    });
    const tracker = new SummaryTracker(bridge);
    await tracker.listen();
    tracker.select("a.jsonl");

    expect(await tracker.submit("minutes")).toBe(true);
    expect(await tracker.submit("minutes")).toBe(false);
    expect(calls).toHaveLength(1);
    // Different mode can run independently in parallel.
    expect(await tracker.submit("concise")).toBe(true);
    expect(calls).toHaveLength(2);
    expect(tracker.anyRunning).toBe(true);
  });

  it("cancels active generation via records.summary.cancel and handles cancelled status", async () => {
    const { bridge, calls, emit } = fakeBridge({
      "records.summarize": () => ({ status: "running", mode: "minutes" }),
      "records.summary.cancel": () => ({ ok: true }),
    });
    const tracker = new SummaryTracker(bridge);
    await tracker.listen();
    tracker.select("a.jsonl");
    await tracker.submit("minutes");
    expect(tracker.jobs["minutes"].status).toBe("running");

    const ok = await tracker.cancel("a.jsonl", "minutes");
    expect(ok).toBe(true);
    expect(calls[1]).toEqual({
      method: "records.summary.cancel",
      params: { record_id: "a.jsonl", mode: "minutes" },
    });
    expect(tracker.jobs["minutes"].status).toBe("cancelled");
    expect(tracker.anyRunning).toBe(false);

    // Late cancelled event is idempotent.
    emit({
      name: "record.summary",
      payload: { record_id: "a.jsonl", mode: "minutes", status: "cancelled" },
    });
    expect(tracker.jobs["minutes"].status).toBe("cancelled");
  });

  it("keeps per-mode summaries independent without overwriting each other", async () => {
    const { bridge, calls } = fakeBridge({
      "records.summarize": (p) => {
        if (p?.mode === "concise") {
          return {
            status: "done",
            record_id: "a.jsonl",
            mode: "concise",
            cached: true,
            summary: conciseSummary,
          };
        }
        return { status: "queued", mode: "minutes" };
      },
    });
    const tracker = new SummaryTracker(bridge);
    await tracker.listen();
    tracker.select("a.jsonl");
    tracker.seed({ minutes: minutesSummary });

    expect(tracker.summaryFor("minutes")).toEqual(minutesSummary);
    expect(tracker.summaryFor("concise")).toBeNull();

    await tracker.submit("concise", false);
    expect(calls).toHaveLength(1);
    expect(tracker.summaryFor("concise")).toEqual(conciseSummary);
    // Minutes cache remains completely intact.
    expect(tracker.summaryFor("minutes")).toEqual(minutesSummary);
  });

  it("surfaces error events with actionable text", async () => {
    const { bridge, emit } = fakeBridge({
      "records.summarize": () => ({ status: "queued", mode: "minutes" }),
    });
    const tracker = new SummaryTracker(bridge);
    await tracker.listen();
    tracker.select("a.jsonl");
    await tracker.submit("minutes");

    emit({
      name: "record.summary",
      payload: {
        record_id: "a.jsonl",
        mode: "minutes",
        status: "error",
        error: "转录超出纪要输入预算",
      },
    });
    expect(tracker.jobs["minutes"].status).toBe("error");
    expect(tracker.jobs["minutes"].error).toBe("转录超出纪要输入预算");
  });

  it("surfaces submit rejection as an error job", async () => {
    const { bridge } = fakeBridge({
      "records.summarize": () => {
        throw new Error("纪要服务不可用");
      },
    });
    const tracker = new SummaryTracker(bridge);
    await tracker.listen();
    tracker.select("a.jsonl");
    await tracker.submit("minutes");
    expect(tracker.jobs["minutes"].status).toBe("error");
    expect(tracker.jobs["minutes"].error).toBe("纪要服务不可用");
  });

  it("restores queued, running, and cancelled jobs via records.summary GET", async () => {
    let status = "queued";
    const { bridge, calls } = fakeBridge({
      "records.summary": () => ({ status, mode: "minutes" }),
    });
    const tracker = new SummaryTracker(bridge);
    tracker.select("a.jsonl");

    await tracker.refresh("minutes");
    expect(calls[0]).toEqual({
      method: "records.summary",
      params: { record_id: "a.jsonl", mode: "minutes" },
    });
    expect(tracker.jobs["minutes"].status).toBe("queued");

    status = "running";
    await tracker.refresh("minutes");
    expect(tracker.jobs["minutes"].status).toBe("running");

    status = "cancelled";
    await tracker.refresh("minutes");
    expect(tracker.jobs["minutes"].status).toBe("cancelled");

    // Stale running GET must not overwrite terminal cancelled status.
    status = "running";
    await tracker.refresh("minutes");
    expect(tracker.jobs["minutes"].status).toBe("cancelled");
  });

  it("treats unknown records.summary as idle and ignores idle", async () => {
    const { bridge } = fakeBridge({
      "records.summary": () => ({ status: "idle", mode: "minutes" }),
    });
    const tracker = new SummaryTracker(bridge);
    tracker.select("a.jsonl");
    await tracker.refresh("minutes");
    expect(tracker.jobs["minutes"]).toBeUndefined();
  });

  it("ignores events for other records and drops state on select/delete", async () => {
    const { bridge, emit } = fakeBridge({
      "records.summarize": () => ({ status: "queued", mode: "minutes" }),
    });
    const tracker = new SummaryTracker(bridge);
    await tracker.listen();
    tracker.select("a.jsonl");
    await tracker.submit("minutes");

    emit({
      name: "record.summary",
      payload: {
        record_id: "b.jsonl",
        mode: "minutes",
        status: "done",
        summary: minutesSummary,
      },
    });
    expect(tracker.jobs["minutes"].status).toBe("queued");

    tracker.select(null);
    emit({
      name: "record.summary",
      payload: {
        record_id: "a.jsonl",
        mode: "minutes",
        status: "done",
        summary: minutesSummary,
      },
    });
    expect(tracker.jobs["minutes"]).toBeUndefined();

    tracker.select("b.jsonl");
    emit({
      name: "record.summary",
      payload: {
        record_id: "a.jsonl",
        mode: "minutes",
        status: "done",
        summary: minutesSummary,
      },
    });
    expect(tracker.jobs["minutes"]).toBeUndefined();
  });

  it("infers the mode of an event when exactly one job is active", async () => {
    const { bridge, emit } = fakeBridge({
      "records.summarize": () => ({ status: "queued", mode: "minutes" }),
    });
    const tracker = new SummaryTracker(bridge);
    await tracker.listen();
    tracker.select("a.jsonl");
    await tracker.submit("minutes");

    emit({
      name: "record.summary",
      payload: { record_id: "a.jsonl", status: "error", error: "纪要被截断" },
    });
    expect(tracker.jobs["minutes"].status).toBe("error");
  });
});
