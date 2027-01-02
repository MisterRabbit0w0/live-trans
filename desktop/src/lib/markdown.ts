/**
 * Zero-dependency, XSS-safe Markdown block & inline AST parser.
 *
 * All text stays in plain strings for safe template text interpolation
 * (never concatenated into raw HTML or rendered via {@html}).
 */

export type InlineToken =
  | { type: "text"; text: string }
  | { type: "code"; text: string }
  | { type: "strong"; children: InlineToken[] }
  | { type: "em"; children: InlineToken[] };

export interface ListItem {
  tokens: InlineToken[];
  checked?: boolean;
}

export type MarkdownBlock =
  | { type: "heading"; level: 1 | 2 | 3; tokens: InlineToken[] }
  | { type: "paragraph"; tokens: InlineToken[] }
  | { type: "ul"; items: ListItem[] }
  | { type: "ol"; items: ListItem[] }
  | { type: "blockquote"; lines: InlineToken[][] }
  | { type: "code"; lang: string; text: string }
  | { type: "hr" };

/** Parse inline code, bold (**...**), italic (*...*), and plain text safely. */
export function parseInline(source: string): InlineToken[] {
  const tokens: InlineToken[] = [];
  let i = 0;
  let plain = "";

  const flushPlain = () => {
    if (plain.length > 0) {
      tokens.push({ type: "text", text: plain });
      plain = "";
    }
  };

  while (i < source.length) {
    const ch = source[i];

    // Inline code: `...`
    if (ch === "`") {
      const end = source.indexOf("`", i + 1);
      if (end > i + 1) {
        flushPlain();
        tokens.push({ type: "code", text: source.slice(i + 1, end) });
        i = end + 1;
        continue;
      }
    }

    // Bold: **...**
    if (ch === "*" && source[i + 1] === "*") {
      const end = findClosingDelimiter(source, "**", i + 2);
      if (end > i + 2) {
        const inner = source.slice(i + 2, end);
        if (inner.trim().length > 0) {
          flushPlain();
          tokens.push({ type: "strong", children: parseInline(inner) });
          i = end + 2;
          continue;
        }
      }
    }

    // Italic: *...* (must not begin/end with whitespace so `2 * 3` stays plain)
    if (ch === "*" && source[i + 1] !== "*") {
      const end = findClosingSingleStar(source, i + 1);
      if (end > i + 1) {
        const inner = source.slice(i + 1, end);
        if (
          inner.length > 0 &&
          !/^\s/.test(inner) &&
          !/\s$/.test(inner)
        ) {
          flushPlain();
          tokens.push({ type: "em", children: parseInline(inner) });
          i = end + 1;
          continue;
        }
      }
    }

    plain += ch;
    i += 1;
  }

  flushPlain();
  return tokens;
}

function findClosingDelimiter(
  source: string,
  delim: string,
  from: number,
): number {
  let i = from;
  while (i < source.length) {
    if (source[i] === "`") {
      const closeCode = source.indexOf("`", i + 1);
      if (closeCode !== -1) {
        i = closeCode + 1;
        continue;
      }
    }
    if (source.startsWith(delim, i)) return i;
    i += 1;
  }
  return -1;
}

function findClosingSingleStar(source: string, from: number): number {
  let i = from;
  while (i < source.length) {
    if (source[i] === "`") {
      const closeCode = source.indexOf("`", i + 1);
      if (closeCode !== -1) {
        i = closeCode + 1;
        continue;
      }
    }
    if (source[i] === "*") {
      if (source[i + 1] === "*") {
        // Skip past ** pairs inside italic or let outer handle it.
        i += 2;
        continue;
      }
      return i;
    }
    i += 1;
  }
  return -1;
}

const HEADING_RE = /^(#{1,6})\s+(.*)$/;
const HR_RE = /^\s*(?:[-*_]\s*){3,}$/;
const TASK_RE = /^\s*[-*+]\s+\[([ xX])\]\s+(.*)$/;
const UL_RE = /^\s*[-*+]\s+(.*)$/;
const OL_RE = /^\s*\d+[.)]\s+(.*)$/;
const QUOTE_RE = /^\s*>\s?(.*)$/;
const FENCE_RE = /^\s*```(\S*)\s*$/;

function isBlockStarter(line: string): boolean {
  return (
    HEADING_RE.test(line) ||
    HR_RE.test(line) ||
    TASK_RE.test(line) ||
    UL_RE.test(line) ||
    OL_RE.test(line) ||
    QUOTE_RE.test(line) ||
    FENCE_RE.test(line)
  );
}

/** Parse a Markdown document string into structured, XSS-safe AST blocks. */
export function parseMarkdown(source: string): MarkdownBlock[] {
  if (!source) return [];
  const rawLines = source.replace(/\r\n?/g, "\n").split("\n");
  const blocks: MarkdownBlock[] = [];
  let i = 0;

  while (i < rawLines.length) {
    const line = rawLines[i];

    // Skip blank lines
    if (line.trim() === "") {
      i += 1;
      continue;
    }

    // Fenced code block
    const fenceMatch = FENCE_RE.exec(line);
    if (fenceMatch) {
      const lang = fenceMatch[1] ?? "";
      const codeLines: string[] = [];
      i += 1;
      while (i < rawLines.length && !FENCE_RE.test(rawLines[i])) {
        codeLines.push(rawLines[i]);
        i += 1;
      }
      if (i < rawLines.length) i += 1; // consume closing ```
      blocks.push({ type: "code", lang, text: codeLines.join("\n") });
      continue;
    }

    // Heading (# / ## / ### / deeper clamped to h3)
    const headingMatch = HEADING_RE.exec(line.trim());
    if (headingMatch) {
      const rawLevel = headingMatch[1].length;
      const level = (rawLevel <= 1 ? 1 : rawLevel === 2 ? 2 : 3) as 1 | 2 | 3;
      const text = headingMatch[2].replace(/\s+#+\s*$/, "").trim();
      blocks.push({ type: "heading", level, tokens: parseInline(text) });
      i += 1;
      continue;
    }

    // Horizontal rule
    if (HR_RE.test(line)) {
      blocks.push({ type: "hr" });
      i += 1;
      continue;
    }

    // Blockquote
    if (QUOTE_RE.test(line)) {
      const quoteLines: InlineToken[][] = [];
      while (i < rawLines.length) {
        const m = QUOTE_RE.exec(rawLines[i]);
        if (!m) break;
        const text = m[1].trim();
        if (text.length > 0) quoteLines.push(parseInline(text));
        i += 1;
      }
      if (quoteLines.length > 0) {
        blocks.push({ type: "blockquote", lines: quoteLines });
      }
      continue;
    }

    // Unordered or task list
    if (TASK_RE.test(line) || UL_RE.test(line)) {
      const items: ListItem[] = [];
      while (i < rawLines.length) {
        const taskMatch = TASK_RE.exec(rawLines[i]);
        if (taskMatch) {
          items.push({
            checked: taskMatch[1].toLowerCase() === "x",
            tokens: parseInline(taskMatch[2].trim()),
          });
          i += 1;
          continue;
        }
        const ulMatch = UL_RE.exec(rawLines[i]);
        if (ulMatch) {
          items.push({ tokens: parseInline(ulMatch[1].trim()) });
          i += 1;
          continue;
        }
        break;
      }
      blocks.push({ type: "ul", items });
      continue;
    }

    // Ordered list
    if (OL_RE.test(line)) {
      const items: ListItem[] = [];
      while (i < rawLines.length) {
        const olMatch = OL_RE.exec(rawLines[i]);
        if (!olMatch) break;
        items.push({ tokens: parseInline(olMatch[1].trim()) });
        i += 1;
      }
      blocks.push({ type: "ol", items });
      continue;
    }

    // Paragraph (join consecutive non-blank non-block lines)
    const paraLines: string[] = [line.trim()];
    i += 1;
    while (
      i < rawLines.length &&
      rawLines[i].trim() !== "" &&
      !isBlockStarter(rawLines[i])
    ) {
      paraLines.push(rawLines[i].trim());
      i += 1;
    }
    blocks.push({
      type: "paragraph",
      tokens: parseInline(paraLines.join(" ")),
    });
  }

  return blocks;
}
