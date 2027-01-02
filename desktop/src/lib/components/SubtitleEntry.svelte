<script lang="ts" module>
  /** Splits a draft source sentence into its locked prefix and trailing unstable span. */
  export function splitDraftOriginal(
    original: string,
    unstable = "",
  ): { stable: string; unstable: string } {
    if (!original || !unstable) return { stable: original, unstable: "" };
    if (original.endsWith(unstable)) {
      return {
        stable: original.slice(0, original.length - unstable.length),
        unstable,
      };
    }
    const trimmedOrig = original.trimEnd();
    const trimmedUnstable = unstable.trim();
    if (trimmedUnstable && trimmedOrig.endsWith(trimmedUnstable)) {
      const splitAt = trimmedOrig.length - trimmedUnstable.length;
      return {
        stable: original.slice(0, splitAt),
        unstable: original.slice(splitAt),
      };
    }
    return { stable: original, unstable: "" };
  }
</script>

<script lang="ts">
  interface Props {
    original: string;
    translation: string;
    unstable?: string;
    showOriginal?: boolean;
    textSize?: number;
    onDark?: boolean;
    transparentBg?: boolean;
    draft?: boolean;
    streaming?: boolean;
  }
  let {
    original,
    translation,
    unstable = "",
    showOriginal = true,
    textSize = 22,
    onDark = false,
    transparentBg = false,
    draft = false,
    streaming = false,
  }: Props = $props();

  const hasTranslation = $derived(
    translation !== "" && translation !== original,
  );
  const isBilingualDraft = $derived(draft && hasTranslation);
  const isDraftSourceOnly = $derived(draft && !hasTranslation);
  const showSource = $derived(
    showOriginal && original !== "" && hasTranslation,
  );
  const draftParts = $derived(
    draft
      ? splitDraftOriginal(original, unstable)
      : { stable: original, unstable: "" },
  );
  const mainText = $derived(translation || original || "…");
  const showCaret = $derived(streaming || isBilingualDraft);
</script>

<div
  class="entry"
  class:on-dark={onDark}
  class:transparent-bg={transparentBg}
  class:draft
  class:bilingual-draft={isBilingualDraft}
  class:draft-only={isDraftSourceOnly}
  class:streaming
>
  {#if showSource}
    <p class="original" style:font-size="{Math.max(11, textSize * 0.72)}px">
      {draftParts.stable}{#if draftParts.unstable}<span class="unstable">{draftParts.unstable}</span>{/if}
    </p>
  {/if}
  {#if isDraftSourceOnly}
    <p
      class="translation"
      style:font-size="{Math.max(13, textSize * 0.86)}px"
    >
      {#if original}
        {draftParts.stable}{#if draftParts.unstable}<span class="unstable">{draftParts.unstable}</span>{/if}
      {:else}
        …
      {/if}
    </p>
  {:else}
    <p class="translation" style:font-size="{textSize}px">
      {mainText}{#if showCaret}<span class="caret" aria-hidden="true"></span>{/if}
    </p>
  {/if}
</div>

<style>
  .entry {
    display: flex;
    flex-direction: column;
    gap: 5px;
  }
  .entry p {
    margin: 0;
    overflow-wrap: break-word;
    line-height: 1.38;
  }
  .original {
    color: var(--md-sys-color-on-surface-variant);
  }
  .entry.draft .original {
    color: color-mix(in srgb, var(--md-sys-color-on-surface) 88%, transparent);
  }
  .unstable {
    color: color-mix(in srgb, var(--md-sys-color-on-surface) 66%, transparent);
    opacity: 1;
  }
  .translation {
    font-weight: 600;
    color: var(--md-sys-color-on-surface);
  }
  .entry.on-dark .original {
    color: rgba(255, 255, 255, 0.84);
    text-shadow: 0 1px 2px rgb(0 0 0 / 0.55);
  }
  .entry.on-dark.draft .original {
    color: rgba(255, 255, 255, 0.94);
  }
  .entry.on-dark .unstable {
    color: rgba(255, 255, 255, 0.72);
    opacity: 1;
  }
  .entry.on-dark .translation {
    color: #ffffff;
    text-shadow: 0 1px 2px rgb(0 0 0 / 0.6);
  }
  /* Razor-sharp outer stroke keeps transparent-mode text crisp and legible
     over pure white webpages, bright slides, and high-contrast video scenes. */
  .entry.on-dark.transparent-bg .original {
    color: #f4f7fc;
    -webkit-text-stroke: 2px rgba(0, 0, 0, 0.88);
    paint-order: stroke fill;
    text-shadow: 0 1px 2px rgba(0, 0, 0, 0.9);
  }
  .entry.on-dark.transparent-bg .unstable {
    color: rgba(255, 255, 255, 0.82);
    opacity: 1;
  }
  .entry.on-dark.transparent-bg .translation {
    color: #ffffff;
    -webkit-text-stroke: 2.6px rgba(0, 0, 0, 0.88);
    paint-order: stroke fill;
    text-shadow: 0 1px 2px rgba(0, 0, 0, 0.9);
  }

  /* Source-only draft (before live translation arrives or translation disabled) */
  .entry.draft-only .translation {
    font-weight: 400;
    font-style: italic;
    color: color-mix(in srgb, var(--md-sys-color-on-surface) 84%, transparent);
    opacity: 1;
  }
  .entry.on-dark.draft-only .translation {
    color: rgba(255, 255, 255, 0.92);
    opacity: 1;
  }
  .entry.on-dark.transparent-bg.draft-only .translation {
    color: #eef3fa;
    opacity: 0.96;
    -webkit-text-stroke: 2px rgba(0, 0, 0, 0.88);
    paint-order: stroke fill;
    text-shadow: 0 1px 2px rgba(0, 0, 0, 0.9);
  }

  /* Live bilingual draft: crisp upright translation at same size to prevent jump */
  .entry.bilingual-draft .translation {
    font-weight: 500;
    color: color-mix(in srgb, var(--md-sys-color-on-surface) 92%, transparent);
    opacity: 1;
  }
  .entry.on-dark.bilingual-draft .translation {
    color: rgba(255, 255, 255, 0.94);
    opacity: 1;
  }
  .entry.on-dark.transparent-bg.bilingual-draft .translation {
    color: #f4f8ff;
    opacity: 0.96;
    -webkit-text-stroke: 2.4px rgba(0, 0, 0, 0.88);
    paint-order: stroke fill;
    text-shadow: 0 1px 2px rgba(0, 0, 0, 0.9);
  }

  @media (forced-colors: active) {
    .entry.on-dark.transparent-bg .original,
    .entry.on-dark.transparent-bg .translation,
    .entry.on-dark.transparent-bg.draft-only .translation,
    .entry.on-dark.transparent-bg.bilingual-draft .translation {
      -webkit-text-stroke: 0;
    }
    .unstable,
    .entry.on-dark .unstable {
      color: GrayText;
      opacity: 1;
    }
    .caret,
    .entry.on-dark .caret {
      color: Highlight;
      background: Highlight;
      outline: none;
    }
  }
  .caret {
    display: inline-block;
    width: 2px;
    height: 0.88em;
    margin-left: 3px;
    vertical-align: -0.1em;
    border-radius: 1px;
    font-weight: 600;
    color: var(--md-sys-color-primary);
    background: currentColor;
    opacity: 1;
    animation: lt-caret-pulse 1.15s ease-in-out infinite;
  }
  .entry.on-dark .caret {
    color: rgba(255, 255, 255, 0.85);
    margin-left: 3px;
  }
  .entry.on-dark.transparent-bg .caret {
    outline: 1px solid rgba(0, 0, 0, 0.78);
  }
  @keyframes lt-caret-pulse {
    0%,
    100% {
      opacity: 1;
    }
    50% {
      opacity: 0.52;
    }
  }
  :global(html[data-motion="reduce"]) .caret {
    animation: none;
    opacity: 0.88;
  }
  @media (prefers-reduced-motion: reduce) {
    .caret {
      animation: none;
      opacity: 0.88;
    }
  }
</style>
