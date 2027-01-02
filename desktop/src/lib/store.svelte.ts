/** Shared reactive core state for one webview (Svelte 5 runes). */
import {
  onEvent,
  onExited,
  onState,
  onSubtitles,
  snapshot,
  type AudioLevel,
  type CoreState,
  type SubtitleRow,
} from "./core";

export function silentAudioLevel(): AudioLevel {
  return { rms_db: -60, vad_prob: 0, in_speech: false };
}

export const core = $state<{
  state: CoreState | null;
  subtitles: SubtitleRow[];
  exited: number | null;
  audioLevel: AudioLevel;
}>({
  state: null,
  subtitles: [],
  exited: null,
  audioLevel: silentAudioLevel(),
});

let started = false;

/**
 * Subscribe first, then take the snapshot: an event that arrives between
 * subscribe and snapshot resolution is newer and must not be overwritten.
 * State and subtitle channels are tracked independently so an early subtitle
 * push never suppresses the initial state snapshot.
 */
export async function initStore(): Promise<void> {
  if (started) return;
  started = true;
  let stateApplied = false;
  let subtitlesApplied = false;

  await onState((state) => {
    stateApplied = true;
    core.state = state;
    if (state.app.state !== "running") {
      core.audioLevel = silentAudioLevel();
    }
  });
  await onSubtitles((entries) => {
    subtitlesApplied = true;
    core.subtitles = entries;
  });
  await onEvent((event) => {
    if (event.name !== "audioLevel") return;
    if (core.state?.app.state !== "running") return;
    const payload = event.payload ?? {};
    const rms_db =
      typeof payload.rms_db === "number" && Number.isFinite(payload.rms_db)
        ? Math.max(-60, Math.min(0, payload.rms_db))
        : -60;
    const vad_prob =
      typeof payload.vad_prob === "number" && Number.isFinite(payload.vad_prob)
        ? Math.max(0, Math.min(1, payload.vad_prob))
        : 0;
    core.audioLevel = {
      rms_db,
      vad_prob,
      in_speech: Boolean(payload.in_speech),
    };
  });
  await onExited((code) => {
    core.exited = code;
    core.audioLevel = silentAudioLevel();
  });

  try {
    const result = await snapshot();
    if (!stateApplied) {
      core.state = result.state;
      if (result.state.app.state !== "running") {
        core.audioLevel = silentAudioLevel();
      }
    }
    if (!subtitlesApplied) {
      core.subtitles = result.subtitles;
    }
  } catch {
    // The core is not (re)started yet; the exited event will surface it.
  }
}

/** Re-pull the snapshot after a core restart. */
export async function resync(): Promise<void> {
  const result = await snapshot();
  core.state = result.state;
  core.subtitles = result.subtitles;
  if (result.state.app.state !== "running") {
    core.audioLevel = silentAudioLevel();
  }
}
