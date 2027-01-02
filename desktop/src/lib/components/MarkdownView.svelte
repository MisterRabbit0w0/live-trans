<script lang="ts">
  import { parseMarkdown, type InlineToken } from "../markdown";

  interface Props {
    content: string;
  }
  let { content }: Props = $props();

  const blocks = $derived(parseMarkdown(content));
</script>

{#snippet renderInlines(tokens: InlineToken[])}
  {#each tokens as token, idx (idx)}
    {#if token.type === "text"}
      {token.text}
    {:else if token.type === "code"}
      <code class="md-code">{token.text}</code>
    {:else if token.type === "strong"}
      <strong>{@render renderInlines(token.children)}</strong>
    {:else if token.type === "em"}
      <em>{@render renderInlines(token.children)}</em>
    {/if}
  {/each}
{/snippet}

<article class="md">
  {#each blocks as block, idx (idx)}
    {#if block.type === "heading"}
      {#if block.level === 1}
        <h1>{@render renderInlines(block.tokens)}</h1>
      {:else if block.level === 2}
        <h2>{@render renderInlines(block.tokens)}</h2>
      {:else}
        <h3>{@render renderInlines(block.tokens)}</h3>
      {/if}
    {:else if block.type === "paragraph"}
      <p>{@render renderInlines(block.tokens)}</p>
    {:else if block.type === "ul"}
      <ul
        class="md-list"
        class:task-list={block.items.every((it) => it.checked !== undefined)}
      >
        {#each block.items as item, itemIdx (itemIdx)}
          {#if item.checked !== undefined}
            <li class="task-item" class:checked={item.checked}>
              <span
                class="task-box"
                class:is-checked={item.checked}
                role="img"
                aria-label={item.checked ? "已完成" : "待办"}
              >
                {#if item.checked}
                  <svg
                    viewBox="0 0 12 12"
                    width="10"
                    height="10"
                    fill="none"
                    stroke="currentColor"
                    stroke-width="2"
                    stroke-linecap="round"
                    stroke-linejoin="round"
                    aria-hidden="true"
                  >
                    <path d="M2.5 6.2 5 8.6 9.5 3.4" />
                  </svg>
                {/if}
              </span>
              <span class="task-text">{@render renderInlines(item.tokens)}</span>
            </li>
          {:else}
            <li>{@render renderInlines(item.tokens)}</li>
          {/if}
        {/each}
      </ul>
    {:else if block.type === "ol"}
      <ol class="md-ol">
        {#each block.items as item, itemIdx (itemIdx)}
          <li>{@render renderInlines(item.tokens)}</li>
        {/each}
      </ol>
    {:else if block.type === "blockquote"}
      <blockquote>
        {#each block.lines as line, lineIdx (lineIdx)}
          <p>{@render renderInlines(line)}</p>
        {/each}
      </blockquote>
    {:else if block.type === "code"}
      <pre class="md-pre"><code>{block.text}</code></pre>
    {:else if block.type === "hr"}
      <hr />
    {/if}
  {/each}
</article>

<style>
  .md {
    max-width: 72ch;
    padding-bottom: 20px;
    font-size: 14px;
    line-height: 1.68;
    color: var(--md-sys-color-on-surface);
    font-variant-numeric: tabular-nums;
    user-select: text;
    overflow-wrap: break-word;
  }
  .md > :first-child {
    margin-top: 0;
  }
  .md > :last-child {
    margin-bottom: 0;
  }
  h1,
  h2,
  h3 {
    margin: 20px 0 8px;
    font-weight: 600;
    line-height: 1.35;
    color: var(--md-sys-color-on-surface);
  }
  h1 {
    font-size: 18px;
  }
  h2 {
    font-size: 16px;
  }
  h3 {
    font-size: 14.5px;
  }
  p {
    margin: 0 0 10px;
    text-wrap: pretty;
  }
  .md-list li,
  .md-ol li {
    text-wrap: pretty;
  }
  strong {
    font-weight: 600;
    color: var(--md-sys-color-on-surface);
  }
  em {
    font-style: italic;
  }
  .md-code {
    font-family: ui-monospace, SFMono-Regular, Consolas, "Liberation Mono", monospace;
    font-size: 12.5px;
    padding: 1px 5px;
    border-radius: var(--lt-radius-xs);
    background: var(--md-sys-color-surface-container-highest);
    border: 1px solid var(--md-sys-color-outline-variant);
    color: var(--md-sys-color-on-surface);
  }
  .md-pre {
    margin: 10px 0 12px;
    padding: 10px 12px;
    overflow-x: auto;
    border-radius: var(--lt-radius-control);
    background: var(--md-sys-color-surface-container-lowest);
    border: 1px solid var(--md-sys-color-outline-variant);
    font-family: ui-monospace, SFMono-Regular, Consolas, "Liberation Mono", monospace;
    font-size: 12.5px;
    line-height: 1.55;
  }
  .md-list,
  .md-ol {
    margin: 0 0 12px;
    padding-left: 20px;
    display: flex;
    flex-direction: column;
    gap: 5px;
  }
  .md-list.task-list {
    padding-left: 0;
    list-style: none;
  }
  .md-list:not(.task-list) .task-item {
    margin-left: -20px;
  }
  .md-list li::marker,
  .md-ol li::marker {
    color: var(--md-sys-color-outline);
  }
  .task-item {
    display: flex;
    align-items: flex-start;
    gap: 8px;
    list-style: none;
  }
  .task-box {
    flex: none;
    width: 15px;
    height: 15px;
    margin-top: 4px;
    border-radius: var(--lt-radius-xs);
    border: 1.5px solid var(--md-sys-color-outline);
    background: transparent;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    color: var(--md-sys-color-on-primary);
  }
  .task-box.is-checked {
    background: var(--md-sys-color-primary);
    border-color: var(--md-sys-color-primary);
  }
  .task-item.checked .task-text {
    color: var(--md-sys-color-on-surface-variant);
    text-decoration: line-through;
  }
  .task-item.checked .task-text .md-code {
    display: inline-block;
    text-decoration: none;
    line-height: 1.45;
  }
  .task-text {
    flex: 1;
    min-width: 0;
  }
  blockquote {
    margin: 12px 0;
    padding: 2px 0 2px 12px;
    border-left: 2px solid var(--md-sys-color-outline);
    color: var(--md-sys-color-on-surface-variant);
  }
  blockquote p:last-child {
    margin-bottom: 0;
  }
  hr {
    margin: 16px 0;
    border: none;
    border-top: 1px solid var(--md-sys-color-outline-variant);
  }
  @media (forced-colors: active) {
    .task-box {
      border-color: ButtonBorder;
    }
    .task-box.is-checked {
      background: Highlight;
      border-color: Highlight;
      color: HighlightText;
    }
  }
</style>
