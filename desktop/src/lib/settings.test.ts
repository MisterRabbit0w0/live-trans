import { describe, expect, it } from "vitest";

import { dirtyPages, needsAdvanced, pageForPath } from "./settings";

describe("pageForPath", () => {
  it("maps paths to their owning page", () => {
    expect(pageForPath("audio_source_mode")).toBe(1);
    expect(pageForPath("audio_device")).toBe(1);
    expect(pageForPath("asr.backend")).toBe(2);
    expect(pageForPath("asr.language")).toBe(2);
    expect(pageForPath("vad_silence_ms")).toBe(2);
    expect(pageForPath("vad_threshold")).toBe(2);
    expect(pageForPath("audio_gain_enabled")).toBe(2);
    expect(pageForPath("translate.backend")).toBe(3);
    expect(pageForPath("translate.base_url")).toBe(3);
    expect(pageForPath("translate.model")).toBe(3);
    expect(pageForPath("translate.local_model")).toBe(3);
    expect(pageForPath("translate.local_device")).toBe(3);
    expect(pageForPath("translate.draft_translate")).toBe(3);
    expect(pageForPath("translate.style")).toBe(3);
    expect(pageForPath("translate.glossary")).toBe(3);
    expect(pageForPath("subtitle.font_size")).toBe(4);
    expect(pageForPath("record.enabled")).toBe(6);
    expect(pageForPath("record.summary_max_chars")).toBe(6);
    expect(pageForPath("ui.theme")).toBe(6);
    expect(pageForPath("anything.else")).toBe(6);
  });
});

describe("needsAdvanced", () => {
  it("detects fields inside the ASR advanced section", () => {
    expect(needsAdvanced("vad_silence_ms")).toBe(true);
    expect(needsAdvanced("vad_max_segment_s")).toBe(true);
    expect(needsAdvanced("vad_min_speech_ms")).toBe(true);
    expect(needsAdvanced("vad_threshold")).toBe(true);
    expect(needsAdvanced("audio_gain_enabled")).toBe(true);
    expect(needsAdvanced("asr.device")).toBe(true);
    expect(needsAdvanced("asr.runtime")).toBe(true);
    expect(needsAdvanced("asr.live_draft")).toBe(true);
    expect(needsAdvanced("asr.hotwords")).toBe(true);
    expect(needsAdvanced("asr.backend")).toBe(false);
    expect(needsAdvanced("asr.language")).toBe(false);
    expect(needsAdvanced("translate.backend")).toBe(false);
    expect(needsAdvanced("translate.local_model")).toBe(false);
    expect(needsAdvanced("translate.draft_translate")).toBe(false);
    expect(needsAdvanced("translate.style")).toBe(false);
    expect(needsAdvanced("translate.glossary")).toBe(false);
  });
});

describe("dirtyPages", () => {
  const committed = {
    audio_source_mode: "system",
    vad_threshold: 0.35,
    audio_gain_enabled: true,
    asr: { backend: "local", model: "auto" },
    translate: {
      enabled: true,
      backend: "openai",
      base_url: "http://localhost:11434/v1",
      model: "qwen2.5:7b-instruct",
      local_model: "auto",
      local_device: "auto",
      draft_translate: true,
      style: "live",
      glossary: "",
    },
    subtitle: { font_size: 22, opacity: 0.75 },
    record: { enabled: false, summary_max_chars: 120000 },
    ui: { theme: "system" },
  };

  it("ignores draft-only secret keys when otherwise clean", () => {
    const draft = {
      ...committed,
      asr: { ...committed.asr, cloud_api_key: "" },
      translate: { ...committed.translate, api_key: "ollama" },
    };
    expect([...dirtyPages(draft, committed)]).toEqual([]);
  });

  it("returns exact sidebar pages that have unsaved edits", () => {
    const draft = {
      ...committed,
      vad_threshold: 0.5,
      translate: {
        ...committed.translate,
        api_key: "ollama",
        style: "meeting",
        glossary: "ComfyUI",
      },
      subtitle: { ...committed.subtitle, font_size: 26 },
      record: { ...committed.record, enabled: true },
    };
    const dirty = dirtyPages(draft, committed);
    expect([...dirty].sort()).toEqual([2, 3, 4, 6]);
  });

  it("tracks local/hybrid translation settings on page 3", () => {
    for (const patch of [
      { backend: "local" },
      { backend: "hybrid" },
      { local_model: "ct2-qwen2.5-0.5b-mt" },
      { local_device: "cuda" },
      { draft_translate: false },
    ]) {
      const draft = {
        ...committed,
        translate: {
          ...committed.translate,
          api_key: "ollama",
          ...patch,
        },
      };
      expect([...dirtyPages(draft, committed)]).toEqual([3]);
    }
  });
});
