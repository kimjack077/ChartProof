// 由 recheck.py 启动，仅连接该脚本生成的临时本机服务。
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const base = process.argv[2];
assert.match(base, /^http:\/\/127\.0\.0\.1:\d+$/);

async function main() {
  const browser = await chromium.launch({ headless: true, executablePath: process.env.CHARTPROOF_TEST_BROWSER || undefined });
  try {
    const page = await browser.newPage({ viewport: { width: 1280, height: 720 } });
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    page.setDefaultTimeout(8000);
    await page.goto(base + "/#/cases");
    const card = page.locator(".case-entry").filter({ hasText: "模拟历史高风险" });
    const risk = await card.locator(".risk-tag").innerText();
    await card.locator(".case-open").click();
    await page.waitForSelector(".low-trust summary");
    const summary = await page.innerText(".low-trust summary");
    const row = page.locator(".low-trust .item-card").filter({ hasText: "历史严重待确认" });
    const visible = await row.isVisible();
    const style = await row.getAttribute("class");
    const high = /高风险 1 条/.test(risk) && /高严重度 1/.test(summary) && visible && style.includes("sev-high");

    await page.click('[data-nav="feedback"]');
    await page.click('[data-action="process-feedback"][data-id="1"]');
    await page.selectOption("#draftTarget", "knowledge");
    assert.equal(await page.locator('#targetIdList option[value="QS-51"]').count(), 1);
    const fields = {
      draftTitle: "手写标题", draftDocTypes: "HL", draftCategory: "手写分类",
      draftTags: "标签甲", draftSummary: "摘要甲", draftContent: "手写正文",
    };
    for (const [id, value] of Object.entries(fields)) await page.fill("#" + id, value);
    await page.fill("#draftTargetId", "QS-51");
    await page.locator("#draftTargetId").blur();
    if (await page.isVisible("#cfmNo")) await page.click("#cfmNo");
    const overwritten = [];
    for (const [id, value] of Object.entries(fields)) {
      if ((await page.inputValue("#" + id)) !== value) overwritten.push(id);
    }
    await page.fill("#draftTargetId", "");
    const remaining = [];
    for (const [id, value] of Object.entries(fields)) {
      if ((await page.inputValue("#" + id)) !== value) remaining.push(id);
    }
    assert.deepEqual(errors, []);
    console.log(JSON.stringify([
      ["05 旧严重度", high, { 工作台: risk, 折叠摘要: summary, 默认可见: visible, 样式: style }],
      ["03 草稿字段", !overwritten.length && !remaining.length, { 选中条目后变化: overwritten, 清空后仍未恢复: remaining }],
    ]));
  } finally {
    await browser.close();
  }
}
main().catch(error => { console.error(error); process.exitCode = 2; });
