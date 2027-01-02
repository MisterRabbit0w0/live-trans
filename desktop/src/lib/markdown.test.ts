import { describe, expect, it } from "vitest";

import { parseInline, parseMarkdown } from "./markdown";

describe("parseInline", () => {
  it("parses bold, italic, and inline code cleanly", () => {
    const tokens = parseInline("支持 **加粗**、*斜体* 与 `qwen2.5:7b` 代码。");
    expect(tokens).toEqual([
      { type: "text", text: "支持 " },
      { type: "strong", children: [{ type: "text", text: "加粗" }] },
      { type: "text", text: "、" },
      { type: "em", children: [{ type: "text", text: "斜体" }] },
      { type: "text", text: " 与 " },
      { type: "code", text: "qwen2.5:7b" },
      { type: "text", text: " 代码。" },
    ]);
  });

  it("keeps raw HTML and script tags as plain text (XSS-safe)", () => {
    const payload = '<script>alert("xss")</script> <img src=x onerror=alert(1)>';
    const tokens = parseInline(payload);
    expect(tokens).toEqual([{ type: "text", text: payload }]);
  });

  it("preserves arithmetic asterisks as plain text", () => {
    const tokens = parseInline("2 * 3 * 4 = 24");
    expect(tokens).toEqual([{ type: "text", text: "2 * 3 * 4 = 24" }]);
  });
});

describe("parseMarkdown", () => {
  it("parses headings, lists, task checkboxes, blockquotes, hr, and paragraphs", () => {
    const md = [
      "# 主标题",
      "## 二级标题",
      "### 三级标题",
      "",
      "第一段包含 **重点** 和 `code`。",
      "",
      "- 议题一",
      "- 议题二",
      "",
      "1. 第一步",
      "2. 第二步",
      "",
      "- [ ] 待办任务",
      "- [x] 已完成任务",
      "",
      "> 引用提示：*今晚 20:00* 截止",
      "",
      "---",
    ].join("\n");

    const blocks = parseMarkdown(md);
    expect(blocks.map((b) => b.type)).toEqual([
      "heading",
      "heading",
      "heading",
      "paragraph",
      "ul",
      "ol",
      "ul",
      "blockquote",
      "hr",
    ]);

    expect(blocks[0]).toMatchObject({ type: "heading", level: 1 });
    expect(blocks[1]).toMatchObject({ type: "heading", level: 2 });
    expect(blocks[2]).toMatchObject({ type: "heading", level: 3 });

    const taskList = blocks[6];
    expect(taskList.type).toBe("ul");
    if (taskList.type === "ul") {
      expect(taskList.items[0].checked).toBe(false);
      expect(taskList.items[1].checked).toBe(true);
    }

    const quote = blocks[7];
    expect(quote.type).toBe("blockquote");
    if (quote.type === "blockquote") {
      expect(quote.lines).toHaveLength(1);
    }
  });

  it("never strips or interprets dangerous HTML blocks", () => {
    const md = `<script>window.__pwned = true</script>\n\n- <img src=x onerror=alert(1)>`;
    const blocks = parseMarkdown(md);
    expect(blocks).toEqual([
      {
        type: "paragraph",
        tokens: [{ type: "text", text: "<script>window.__pwned = true</script>" }],
      },
      {
        type: "ul",
        items: [
          {
            tokens: [{ type: "text", text: "<img src=x onerror=alert(1)>" }],
          },
        ],
      },
    ]);
  });
});
