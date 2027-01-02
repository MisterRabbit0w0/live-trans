import { beforeEach, describe, expect, it, vi } from "vitest";

import type { CoreEvent, CoreState, Snapshot, SubtitleRow } from "./core";

let stateCb: ((state: CoreState) => void) | null = null;
let subtitlesCb: ((entries: SubtitleRow[]) => void) | null = null;
let eventCb: ((event: CoreEvent) => void) | null = null;
let exitedCb: ((code: number | null) => void) | null = null;
let resolveSnapshot: ((snapshot: Snapshot) => void) | null = null;

vi.mock("./core", () => ({
  onState: (cb: (state: CoreState) => void) => {
    stateCb = cb;
    return Promise.resolve(() => {});
  },
  onSubtitles: (cb: (entries: SubtitleRow[]) => void) => {
    subtitlesCb = cb;
    return Promise.resolve(() => {});
  },
  onEvent: (cb: (event: CoreEvent) => void) => {
    eventCb = cb;
    return Promise.resolve(() => {});
  },
  onExited: (cb: (code: number | null) => void) => {
    exitedCb = cb;
    return Promise.resolve(() => {});
  },
  snapshot: () =>
    new Promise<Snapshot>((resolve) => {
      resolveSnapshot = resolve;
    }),
}));

function fakeState(
  title: string,
  runtimeState: CoreState["app"]["state"] = "idle",
): CoreState {
  return {
    app: { state: runtimeState, statusTitle: title },
    settings: {},
    models: {},
  } as unknown as CoreState;
}

describe("initStore ordering & audioLevel", () => {
  beforeEach(() => {
    vi.resetModules();
    stateCb = null;
    subtitlesCb = null;
    eventCb = null;
    exitedCb = null;
    resolveSnapshot = null;
  });

  it("an event arriving before the snapshot resolves wins", async () => {
    const { core, initStore } = await import("./store.svelte");
    const pending = initStore();

    await vi.waitFor(() => expect(stateCb).not.toBeNull());
    await vi.waitFor(() => expect(resolveSnapshot).not.toBeNull());

    const fresh = fakeState("event-wins");
    stateCb!(fresh);
    resolveSnapshot!({ state: fakeState("stale"), subtitles: [] });

    await pending;
    expect(core.state).toBe(fresh);
    expect(core.state?.app.statusTitle).toBe("event-wins");
  });

  it("subtitles arriving before snapshot resolves NEVER leaves core.state null", async () => {
    const { core, initStore } = await import("./store.svelte");
    const pending = initStore();

    await vi.waitFor(() => expect(subtitlesCb).not.toBeNull());
    await vi.waitFor(() => expect(resolveSnapshot).not.toBeNull());

    const earlyRows: SubtitleRow[] = [
      { id: 1, original: "Hello", translation: "你好", language: "en" },
    ];
    subtitlesCb!(earlyRows);

    const snapState = fakeState("from-snapshot", "running");
    resolveSnapshot!({
      state: snapState,
      subtitles: [{ id: 0, original: "Old", translation: "旧", language: "en" }],
    });

    await pending;
    expect(core.state).toBe(snapState);
    expect(core.state?.app.statusTitle).toBe("from-snapshot");
    expect(core.subtitles).toEqual(earlyRows);
  });

  it("tracks audioLevel while running and resets to silent when paused or exited", async () => {
    const { core, initStore } = await import("./store.svelte");
    const pending = initStore();

    await vi.waitFor(() => expect(eventCb).not.toBeNull());
    await vi.waitFor(() => expect(resolveSnapshot).not.toBeNull());

    resolveSnapshot!({
      state: fakeState("running", "running"),
      subtitles: [],
    });
    await pending;

    eventCb!({
      name: "audioLevel",
      payload: { rms_db: -22.5, vad_prob: 0.84, in_speech: true },
    });
    expect(core.audioLevel).toEqual({
      rms_db: -22.5,
      vad_prob: 0.84,
      in_speech: true,
    });

    // Leaving running state immediately resets audioLevel to silent.
    stateCb!(fakeState("paused", "paused"));
    expect(core.audioLevel).toEqual({
      rms_db: -60,
      vad_prob: 0,
      in_speech: false,
    });

    // Audio events while not running are ignored.
    eventCb!({
      name: "audioLevel",
      payload: { rms_db: -18, vad_prob: 0.9, in_speech: true },
    });
    expect(core.audioLevel.in_speech).toBe(false);

    // Core exit also resets audioLevel.
    stateCb!(fakeState("running", "running"));
    eventCb!({
      name: "audioLevel",
      payload: { rms_db: -25, vad_prob: 0.7, in_speech: true },
    });
    expect(core.audioLevel.in_speech).toBe(true);
    exitedCb!(1);
    expect(core.exited).toBe(1);
    expect(core.audioLevel).toEqual({
      rms_db: -60,
      vad_prob: 0,
      in_speech: false,
    });
  });
});
