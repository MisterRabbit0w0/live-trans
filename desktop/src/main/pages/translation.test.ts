import { describe, expect, it } from "vitest";

import type { LocalTranslateModelItem } from "../../lib/core";
import fixture from "../../lib/fixtures/snapshot.json";
import { CUSTOM_MODEL_VALUE, resolveLocalModelUi } from "./Translation.svelte";

const CATALOG = fixture.state.translateModels
  .catalog as LocalTranslateModelItem[];

describe("local translate models snapshot parity & UI resolution", () => {
  it("marks only directly downloadable catalog entries as downloadable", () => {
    const tm = fixture.state.translateModels;
    expect(tm.recommended).toBe("ct2-nllb-200-distilled-600m");
    const byName = Object.fromEntries(tm.catalog.map((m) => [m.name, m]));
    expect(byName["ct2-nllb-200-distilled-600m"]?.downloadable).toBe(true);
    expect(byName["ct2-opus-en-zh"]?.downloadable).toBe(false);
    expect(byName["ct2-qwen2.5-0.5b-mt"]?.downloadable).toBe(false);
  });

  it("includes non-catalog Colab-installed models as selectable entries without opening path input", () => {
    const ui = resolveLocalModelUi({
      rawValue: "colab-qwen-mt-ja",
      catalog: CATALOG,
      installedNames: ["ct2-opus-en-zh", "colab-qwen-mt-ja"],
      customModelMode: false,
    });

    expect(ui.customInstalledNames).toEqual(["colab-qwen-mt-ja"]);
    expect(ui.isCustomPath).toBe(false);
    expect(ui.showCustomModelInput).toBe(false);
    expect(ui.selectValue).toBe("colab-qwen-mt-ja");
    expect(ui.options).toContainEqual({
      label: "colab-qwen-mt-ja · 已导入",
      value: "colab-qwen-mt-ja",
    });
    expect(ui.options).toContainEqual({
      label: "Qwen2.5 0.5B 口语翻译（Colab 导入）",
      value: "ct2-qwen2.5-0.5b-mt",
    });
  });

  it("keeps empty local_model distinct from auto so validationFailed preserves custom path input", () => {
    const cleared = resolveLocalModelUi({
      rawValue: "",
      catalog: CATALOG,
      installedNames: ["ct2-opus-en-zh"],
      customModelMode: false,
    });

    expect(cleared.isEmptyLocalModel).toBe(true);
    expect(cleared.showCustomModelInput).toBe(true);
    expect(cleared.selectValue).toBe(CUSTOM_MODEL_VALUE);

    const missing = resolveLocalModelUi({
      rawValue: undefined,
      catalog: CATALOG,
      installedNames: ["ct2-opus-en-zh"],
      customModelMode: false,
    });

    expect(missing.isEmptyLocalModel).toBe(false);
    expect(missing.showCustomModelInput).toBe(false);
    expect(missing.selectValue).toBe("auto");
  });

  it("treats unknown filesystem paths as custom directory input", () => {
    const ui = resolveLocalModelUi({
      rawValue: "/opt/models/my-ct2-export",
      catalog: CATALOG,
      installedNames: ["ct2-opus-en-zh"],
      customModelMode: false,
    });

    expect(ui.isCustomPath).toBe(true);
    expect(ui.showCustomModelInput).toBe(true);
    expect(ui.selectValue).toBe(CUSTOM_MODEL_VALUE);
  });
});
