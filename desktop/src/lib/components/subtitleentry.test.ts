import { describe, expect, it } from "vitest";

import { splitDraftOriginal } from "./SubtitleEntry.svelte";

describe("splitDraftOriginal", () => {
  it("returns original untouched when unstable is empty", () => {
    expect(splitDraftOriginal("Hello world", "")).toEqual({
      stable: "Hello world",
      unstable: "",
    });
  });

  it("splits an exact trailing unstable span", () => {
    expect(
      splitDraftOriginal(
        "We are switching to local engine for low latency",
        "for low latency",
      ),
    ).toEqual({
      stable: "We are switching to local engine ",
      unstable: "for low latency",
    });
  });

  it("handles trailing whitespace gracefully", () => {
    expect(splitDraftOriginal("Hello world today ", "today")).toEqual({
      stable: "Hello world ",
      unstable: "today ",
    });
  });

  it("does not drop text when unstable is not a suffix", () => {
    expect(splitDraftOriginal("Hello world", "mismatch")).toEqual({
      stable: "Hello world",
      unstable: "",
    });
  });

  it("handles entire original being unstable", () => {
    expect(splitDraftOriginal("Speaking now", "Speaking now")).toEqual({
      stable: "",
      unstable: "Speaking now",
    });
  });
});
