// Visual QA capture: drives the browser-mock frontend through every page,
// theme, material mode, viewport, and state, saving screenshots to QA_OUT.
// Fails with non-zero exit if any pageerror or console.error occurs.
// Usage: QA_OUT=<dir> QA_BASE=http://localhost:5173 node scripts/visual-qa.mjs
import { existsSync } from "node:fs";
import { mkdir } from "node:fs/promises";
import { join } from "node:path";
import { chromium } from "playwright";

const OUT =
  process.env.QA_OUT ?? join(process.env.TEMP ?? ".", "livetrans-ui", "b2");
const BASE = process.env.QA_BASE ?? "http://localhost:5173";
const SETTLE = Number(process.env.QA_SETTLE ?? 450);

function resolveChromiumPath() {
  if (process.env.QA_CHROME) return process.env.QA_CHROME;
  try {
    const bundled = chromium.executablePath();
    if (bundled && existsSync(bundled)) return undefined;
  } catch {
    // Fall through to system Chromium detection.
  }
  for (const candidate of [
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
    "/usr/bin/google-chrome",
  ]) {
    if (existsSync(candidate)) return candidate;
  }
  return undefined;
}

await mkdir(OUT, { recursive: true });

const errors = [];
function attachErrorGuards(targetPage, label) {
  targetPage.on("pageerror", (err) => {
    const msg = `[${label}] PAGEERROR: ${err.message}`;
    console.error(msg);
    errors.push(msg);
  });
  targetPage.on("console", (msg) => {
    if (msg.type() === "error") {
      const text = `[${label}] CONSOLE.ERROR: ${msg.text()}`;
      console.error(text);
      errors.push(text);
    }
  });
}

const executablePath = resolveChromiumPath();
const browser = await chromium.launch(
  executablePath ? { executablePath } : {},
);

try {
  const context = await browser.newContext({
    viewport: { width: 1040, height: 720 },
    deviceScaleFactor: 1.5,
  });
  await context.route("**/favicon.ico", (route) =>
    route.fulfill({ status: 204, body: "" }),
  );
  const page = await context.newPage();
  attachErrorGuards(page, "main-1040x720");

  async function shot(name, url, wait = SETTLE) {
    await page.goto(`${BASE}/${url}`, { waitUntil: "load" });
    await page.waitForTimeout(wait);
    await page.screenshot({ path: join(OUT, `${name}.png`) });
    console.log("saved", name);
  }

  const PAGES = [
    "overview",
    "audio",
    "asr",
    "translate",
    "subtitle",
    "records",
    "general",
  ];

  for (const theme of ["light", "dark"]) {
    for (let i = 0; i < PAGES.length; i++) {
      await shot(
        `p${i}-${PAGES[i]}-${theme}`,
        `index.html?page=${i}&theme=${theme}&material=css`,
      );
    }
  }

  await shot(
    "overview-live",
    "index.html?page=0&theme=light&material=css&running=1&subs=6&notice=1&dirty=1",
  );

  // Records workbench with rendered Markdown minutes in light & dark themes.
  await shot(
    "records-minutes-light",
    "index.html?page=5&theme=light&material=css",
  );
  await shot(
    "records-minutes-dark",
    "index.html?page=5&theme=dark&material=css",
  );

  // Records workbench switched to 逐句记录 tab showing live search input + utterances.
  await page.goto(`${BASE}/index.html?page=5&theme=light&material=css`, {
    waitUntil: "load",
  });
  await page.waitForTimeout(SETTLE);
  await page.getByRole("tab", { name: /逐句记录/ }).click();
  await page.waitForTimeout(250);
  await page.screenshot({ path: join(OUT, "records-transcript-search.png") });
  console.log("saved records-transcript-search");

  // Translation page with provider presets, connection test result & fetched models.
  await page.goto(`${BASE}/index.html?page=3&theme=light&material=css`, {
    waitUntil: "load",
  });
  await page.waitForTimeout(SETTLE);
  await page.getByRole("button", { name: "测试连接" }).click();
  await page.waitForTimeout(350);
  await page.getByRole("button", { name: "获取模型" }).click();
  await page.waitForTimeout(300);
  await page.screenshot({ path: join(OUT, "translate-presets-light.png") });
  console.log("saved translate-presets-light");

  // Translation page in hybrid (light) and local (dark) modes.
  await shot(
    "translate-hybrid-light",
    "index.html?page=3&tbackend=hybrid&theme=light&material=css",
  );
  await shot(
    "translate-local-dark",
    "index.html?page=3&tbackend=local&theme=dark&material=css",
  );

  // Translation page in hybrid mode scrolled to show the full Local Translate Models list + External LLM section.
  await page.goto(
    `${BASE}/index.html?page=3&tbackend=hybrid&theme=light&material=css`,
    { waitUntil: "load" },
  );
  await page.waitForTimeout(SETTLE);
  await page.locator(".scroll").evaluate((el) => {
    const panels = el.querySelectorAll(".lt-panel");
    const target = panels[1];
    if (target instanceof HTMLElement) {
      const top =
        target.getBoundingClientRect().top -
        el.getBoundingClientRect().top +
        el.scrollTop -
        8;
      el.scrollTop = Math.max(0, Math.round(top));
    } else {
      el.scrollTop = Math.round(el.scrollHeight * 0.45);
    }
  });
  await page.waitForTimeout(250);
  await page.screenshot({
    path: join(OUT, "translate-local-models-scrolled.png"),
  });
  console.log("saved translate-local-models-scrolled");

  // Overview with live bilingual draft row.
  await shot(
    "overview-bilingual-draft",
    "index.html?page=0&theme=light&material=css&running=1&subs=2&bilingualDraft=1",
  );

  // Translation page scrolled down to show 翻译风格 / 术语表 textarea.
  await page.goto(`${BASE}/index.html?page=3&theme=light&material=css`, {
    waitUntil: "load",
  });
  await page.waitForTimeout(SETTLE);
  await page
    .locator(".scroll")
    .evaluate((el) => (el.scrollTop = el.scrollHeight));
  await page.waitForTimeout(250);
  await page.screenshot({ path: join(OUT, "translate-glossary.png") });
  console.log("saved translate-glossary");

  // Subtitle appearance page previewing 0% opacity over bright page backdrop.
  await page.goto(
    `${BASE}/index.html?page=4&theme=light&material=css&opacity=0`,
    { waitUntil: "load" },
  );
  await page.waitForTimeout(SETTLE);
  await page.getByRole("radio", { name: "浅色页面" }).click();
  await page.waitForTimeout(250);
  await page.screenshot({ path: join(OUT, "subtitle-preview-bright.png") });
  console.log("saved subtitle-preview-bright");

  // ASR page with advanced section open + VAD presets + field error.
  await page.goto(
    `${BASE}/index.html?page=2&adv=1&err=vad_silence_ms&theme=light&material=css`,
    { waitUntil: "load" },
  );
  await page.waitForTimeout(SETTLE);
  await page
    .locator(".scroll")
    .evaluate((el) => (el.scrollTop = el.scrollHeight));
  await page.waitForTimeout(250);
  await page.screenshot({ path: join(OUT, "asr-advanced-error.png") });
  console.log("saved asr-advanced-error");

  // Select popup open on the ASR page (源语言 combobox).
  await page.goto(`${BASE}/index.html?page=2&theme=light&material=css`, {
    waitUntil: "load",
  });
  await page.waitForTimeout(SETTLE);
  await page.locator('[data-path="asr.language"]').click();
  await page.waitForTimeout(250);
  await page.screenshot({ path: join(OUT, "select-popup.png") });
  console.log("saved select-popup");

  // Quit dialog via Ctrl+Q with a dirty draft (danger confirm button).
  await page.goto(`${BASE}/index.html?dirty=1&theme=light&material=css`, {
    waitUntil: "load",
  });
  await page.waitForTimeout(SETTLE);
  await page.keyboard.press("Control+q");
  await page.waitForTimeout(300);
  await page.screenshot({ path: join(OUT, "quit-dialog.png") });
  console.log("saved quit-dialog");

  await shot(
    "general-dark-accent",
    "index.html?page=6&theme=dark&accent=%23c0265e&material=css",
  );
  await shot(
    "overview-solid",
    "index.html?page=0&theme=light&material=solid",
  );
  await shot(
    "subtitle-page-solid",
    "index.html?page=4&theme=dark&material=solid",
  );

  // Forced colors (Windows high-contrast) emulation.
  const hc = await browser.newContext({
    viewport: { width: 1040, height: 720 },
    deviceScaleFactor: 1.5,
    forcedColors: "active",
  });
  await hc.route("**/favicon.ico", (route) =>
    route.fulfill({ status: 204, body: "" }),
  );
  const hcPage = await hc.newPage();
  attachErrorGuards(hcPage, "forced-colors");
  await hcPage.goto(`${BASE}/index.html?page=0&theme=light&running=1&subs=3`, {
    waitUntil: "load",
  });
  await hcPage.waitForTimeout(SETTLE);
  await hcPage.screenshot({ path: join(OUT, "overview-forced.png") });
  console.log("saved overview-forced");
  await hc.close();

  // Narrow desktop window (720x540): Records workbench + Overview sanity.
  const narrow = await browser.newContext({
    viewport: { width: 720, height: 540 },
    deviceScaleFactor: 1.5,
  });
  await narrow.route("**/favicon.ico", (route) =>
    route.fulfill({ status: 204, body: "" }),
  );
  const narrowPage = await narrow.newPage();
  attachErrorGuards(narrowPage, "narrow-720x540");
  await narrowPage.goto(`${BASE}/index.html?page=5&theme=light&material=css`, {
    waitUntil: "load",
  });
  await narrowPage.waitForTimeout(SETTLE);
  await narrowPage.screenshot({ path: join(OUT, "narrow-720x540.png") });
  console.log("saved narrow-720x540");
  await narrow.close();

  async function captureOverlay(name, url, backdropCss, hoverBox = false) {
    await page.goto(`${BASE}/${url}`, { waitUntil: "load" });
    await page.evaluate((bg) => {
      document.body.style.paddingTop = "24px";
      const behind = document.createElement("div");
      behind.style.cssText = `position:fixed;inset:0;z-index:-1;background:${bg}`;
      document.body.appendChild(behind);
    }, backdropCss);
    await page.waitForTimeout(SETTLE);
    if (hoverBox) {
      await page.locator(".box").hover();
      await page.waitForTimeout(250);
    }
    const check = await page.evaluate(() => {
      const box = document.querySelector(".box");
      if (!box) return { boxBottom: 340, leaked: ["missing .box"] };
      const boxRect = box.getBoundingClientRect();
      const boxStyle = getComputedStyle(box);
      const leaked = [];
      if (boxStyle.overflow !== "hidden") {
        leaked.push(`.box overflow=${boxStyle.overflow}`);
      }
      const walker = document.createTreeWalker(
        document.body,
        NodeFilter.SHOW_TEXT,
      );
      let node;
      while ((node = walker.nextNode())) {
        if (!node.textContent || !node.textContent.trim()) continue;
        const parent = node.parentElement;
        if (!parent || box.contains(parent)) continue;
        const cs = getComputedStyle(parent);
        if (
          cs.visibility === "hidden" ||
          cs.display === "none" ||
          Number(cs.opacity) === 0
        ) {
          continue;
        }
        const range = document.createRange();
        range.selectNodeContents(node);
        const r = range.getBoundingClientRect();
        if (r.width === 0 || r.height === 0) continue;
        leaked.push(
          `${node.textContent.trim().slice(0, 24)}@${Math.round(r.top)}..${Math.round(r.bottom)}`,
        );
      }
      return { boxBottom: Math.ceil(boxRect.bottom), leaked };
    });
    if (check.leaked.length > 0) {
      errors.push(`[${name}] Leaked text outside .box: ${check.leaked.join(", ")}`);
    }
    const clipHeight = Math.min(720, Math.max(320, check.boxBottom + 56));
    await page.screenshot({
      path: join(OUT, `${name}.png`),
      clip: { x: 0, y: 0, width: 1040, height: clipHeight },
    });
    console.log("saved", name);
  }

  const BUSY_BACKDROP =
    "radial-gradient(60% 80% at 20% 20%, #d9480f 0%, transparent 60%)," +
    "radial-gradient(50% 70% at 80% 30%, #1c7ed6 0%, transparent 65%)," +
    "radial-gradient(70% 60% at 50% 90%, #2f9e44 0%, transparent 60%)," +
    "linear-gradient(135deg,#868e96,#343a40)";
  const BRIGHT_BACKDROP =
    "linear-gradient(180deg,#ffffff 0%,#e9ecef 50%,#dee2e6 100%)";

  // Subtitle overlay on a busy backdrop (translucent mode).
  await captureOverlay(
    "overlay-busy",
    "subtitle.html?running=1&subs=6",
    BUSY_BACKDROP,
    true,
  );

  // Subtitle overlay with live bilingual draft over busy backdrop.
  await captureOverlay(
    "overlay-bilingual-draft",
    "subtitle.html?running=1&subs=2&bilingualDraft=1",
    BUSY_BACKDROP,
    false,
  );

  // Subtitle overlay in transparent mode (opacity=0) over bright backdrop + hover pill.
  await captureOverlay(
    "overlay-transparent",
    "subtitle.html?running=1&subs=6&opacity=0",
    BRIGHT_BACKDROP,
    true,
  );

  await context.close();
} finally {
  await browser.close();
}

if (errors.length > 0) {
  console.error(`\nVisual QA failed with ${errors.length} runtime error(s):`);
  for (const err of errors) console.error(" -", err);
  process.exit(1);
}

console.log("done ->", OUT);
