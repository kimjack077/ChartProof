// 由 versions_workflow.py 提供临时 HTTP 服务和测试数据。
const assert = require("node:assert/strict");
const path = require("node:path");
const { chromium } = require("playwright");
const [base, shots] = process.argv.slice(2);
const action = (name) => `[data-action="${name}"]`;
const shot = (page, name) => (shots ? page.screenshot({ path: path.join(shots, name) }) : null);

(async () => {
  const browser = await chromium.launch({ headless: true, executablePath: process.env.CHARTPROOF_TEST_BROWSER || undefined });
  const page = await browser.newPage({ viewport: { width: 1500, height: 920 } });
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  const card = (text) => page.locator(".item-card").filter({ has: page.locator(".item-title", { hasText: text }) });
  const audit = async () => {
    await page.click(action("audit-case"));
    await page.locator(".audit-result-banner").waitFor();
    await page.locator("#busy").waitFor({ state: "hidden" });
  };

  await page.goto(`${base}/#/case/1`);
  await page.locator(action("audit-case")).waitFor();
  await audit();
  await card("心慌处理后无复评记录").locator('[data-status="dismissed"]').click();
  await card("心慌处理后无复评记录").getByText("已忽略（误报）", { exact: true }).waitFor();
  await card("腹痛汇报后无转归记录").locator('[data-status="accepted"]').click();
  await card("腹痛汇报后无转归记录").getByText("已确认问题", { exact: true }).waitFor();

  // 重审换了说法：两条都进入“疑似上次已处理”，逐条沿用与批量沿用
  await page.reload();
  await page.locator(action("audit-case")).waitFor();
  await audit();
  const fold = page.locator(".prior-handled");
  assert.match(await fold.locator("summary").innerText(), /疑似上次已处理 · 2 条/);
  assert(await page.locator("#findingsList details").first().evaluate((el) => el.classList.contains("prior-handled")));
  await shot(page, "prior.png");
  await card("心慌处理后缺少复评").locator(action("adopt-prior")).click();
  await card("心慌处理后缺少复评").waitFor({ state: "detached" });
  await page.click(action("adopt-prior-all"));
  assert.match(await page.innerText(".modal-body"), /腹痛汇报后缺转归记录[\s\S]*上次已确认/);
  await page.locator(".modal-foot button").last().click();
  await fold.waitFor({ state: "detached" });
  assert.equal(await page.locator("#findingsList .item-card").count(), 2);

  // 同样写法再审：不再重复出现
  await page.reload();
  await page.locator(action("audit-case")).waitFor();
  await audit();
  assert.equal(await page.locator("#findingsList .item-card").count(), 2);
  assert.equal(await page.locator(".prior-handled").count(), 0);

  // 更正后的新版替换旧版：结论保留，再审未报告时给出提示
  console.log("NEED_V2");
  await page.waitForTimeout(600);
  await page.reload();
  await page.locator(".version-hint").waitFor();
  assert.equal(await page.locator(".doc-actions " + action("supersede-doc")).count(), 1); // 较早的一份不提供替换入口
  await shot(page, "version.png");
  await page.locator(`.version-hint ${action("supersede-doc")}`).click();
  await page.click("#ssSubmit");
  await page.locator(".old-versions").waitFor();
  assert.equal(await page.locator(".doc-item").count(), 1);
  assert.equal(await page.locator("#findingsList .item-card").count(), 2);
  await audit();
  await card("腹痛汇报后无转归记录").getByText("最近审核未再报告").waitFor();
  await page.click(".old-versions summary");
  await shot(page, "superseded.png");

  // 定位不到具体行的问题：给出相关页面的签名护士
  await page.goto(`${base}/#/rectification`);
  await page.locator(action("rc-case-all")).click();
  await page.click("#rcPreviewBtn");
  await page.locator("#rcResultCard").waitFor();
  await shot(page, "signers.png");
  const suggestion = page.locator(".rc-candidates").filter({ hasText: "相关页面的签名护士" });
  await suggestion.getByRole("button", { name: "李护士" }).click();
  await page.locator(".rc-group-signer", { hasText: "李护士" }).waitFor();
  assert(await page.locator(action("rc-export-one")).isEnabled());

  assert.deepEqual(errors, []);
  await browser.close();
  console.log("versions workflow PASS");
})().catch((e) => { console.error(e); process.exit(1); });
