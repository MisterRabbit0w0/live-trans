<script lang="ts">
  interface Props {
    original: string;
    translation: string;
    showOriginal?: boolean;
    textSize?: number;
    onDark?: boolean;
    draft?: boolean;
    streaming?: boolean;
  }
  let {
    original,
    translation,
    showOriginal = true,
    textSize = 22,
    onDark = false,
    draft = false,
    streaming = false,
  }: Props = $props();

  const hasTranslation = $derived(
    translation !== "" && translation !== original,
  );
  const showSource = $derived(
    !draft && showOriginal && original !== "" && hasTranslation,
  );
  const mainText = $derived(translation || original || "…");
</script>

<div class="entry" class:on-dark={onDark} class:draft class:streaming>
  {#if showSource}
    <p class="original" style:font-size="{Math.max(11, textSize * 0.72)}px">
      {original}
    </p>
  {/if}
  <p class="translation" style:font-size="{draft ? Math.max(13, textSize * 0.86) : textSize}px">
    {mainText}{#if streaming}<span class="caret" aria-hidden="true"></span>{/if}
  </p>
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
  }
  .original {
    color: var(--md-sys-color-on-surface-variant);
  }
  .translation {
    font-weight: 600;
    color: var(--md-sys-color-on-surface);
  }
  .entry.on-dark .original {
    color: #c5cedb;
  }
  .entry.on-dark .translation {
    color: #ffffff;
    text-shadow: 0 1px 2px rgb(0 0 0 / 0.6);
  }
  .entry.draft .translation {
    font-weight: 400;
    font-style: italic;
    opacity: 0.76;
  }
  .entry.on-dark.draft .translation {
    color: #cfd9e8;
  }
  .caret {
    display: inline-block;
    width: 2px;
    height: 0.85em;
    margin-left: 4px;
    vertical-align: -0.1em;
    background: currentColor;
    opacity: 0.72;
  }
  :global(html[data-motion="reduced"]) .caret {
    display: none;
  }
  @media (prefers-reduced-motion: reduce) {
    .caret {
      display: none;
    }
  }
</style>
