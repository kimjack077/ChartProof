// 由 followup_workflow.py 提供临时 HTTP 服务和测试数据。
const assert = require("node:assert/strict");
const path = require("node:path");
const { chromium } = require("playwright");
const [base, dir] = process.argv.slice(2);
const action = name => `[data-action="${name}"]`;
const nav = (page, view) => page.click(`[data-nav="${view}"]`);
const escape = page => page.keyboard.press("Escape");
const closed = page => page.locator("[data-modal-mask]").waitFor({state:"detached"});

async function testCase(page) {
  await page.goto(base + "/#/case/1");
  const matched = page.locator(".item-card").filter({hasText:"匹配样例"});
  const unmatched = page.locator(".low-trust .item-card");
  await unmatched.waitFor();
  assert.match(await page.innerText(".low-trust summary"), /高严重度 1/);
  assert(await matched.locator(".badge-muted").filter({hasText:"引文已匹配"}).isVisible());
  assert.equal(await matched.locator(".rule-version").count(), 1);
  for (const width of [1280, 1500]) {
    await page.setViewportSize({width, height:width === 1280 ? 720 : 920});
    const layout = await page.evaluate(() => ({
      overflow: [...document.querySelectorAll(".item-card,#findingsList,.nav-item")].some(x => x.scrollWidth > x.clientWidth + 1),
      font: parseFloat(getComputedStyle(document.querySelector(".item-quote")).fontSize),
      height: document.querySelector("#findingsList").clientHeight,
    }));
    assert(!layout.overflow && layout.font >= 13 && layout.height > 180, JSON.stringify(layout));
  }
  await page.click(".low-trust summary");
  await matched.locator('[data-status="accepted"]').click();
  await matched.getByText("已确认问题", {exact:true}).waitFor();
  assert(!await unmatched.isVisible());
  await page.click(".low-trust summary");
  await unmatched.locator('[data-status="dismissed"]').click();
  await unmatched.locator('[data-status="pending"]').waitFor();
  assert(await unmatched.isVisible());
  await unmatched.locator('[data-status="pending"]').click();
  await page.click(action("next-pending"));
  await page.locator(".location-hint").filter({hasText:"未找到可高亮"}).waitFor();
  await matched.locator(".item-title").press("Enter");
  await page.waitForSelector(".block-box.hit");
  assert.equal(await page.locator(".location-hint").count(), 0);
  await matched.locator(".rule-version").click();
  assert.match(await page.innerText(".modal-body"), /新版细则 <模拟>/);
  await escape(page);
  assert(await matched.locator(".rule-version").evaluate(el => el === document.activeElement));
  await page.locator(action("edit-case-info")).press("Space");
  assert(await page.locator('[role="dialog"]').evaluate(el => el.contains(document.activeElement)));
  await page.focus(".modal-close");
  await page.keyboard.press("Shift+Tab");
  assert(await page.locator(".modal-foot button:last-child").evaluate(el => document.activeElement === el));
  await escape(page);
  assert(await page.locator(action("edit-case-info")).evaluate(el => document.activeElement === el));
  await matched.locator(action("feedback-finding")).click();
  await page.fill("#fbContent", "依据复核");
  await page.click("#fbSubmit");
  await matched.getByText("已反馈 1 次").waitFor();
  await page.reload();
  await matched.locator(action("feedback-finding")).click();
  assert.match(await page.innerText(".modal-warn"), /已反馈 1 次/);
  await escape(page);
  await page.click(action("feedback-missed"));
  assert.equal(await page.inputValue("#fbType"), "漏检");
  await page.fill("#fbContent", "漏检样例");
  const req = page.waitForRequest(r => r.method() === "POST" && r.url().endsWith("/feedback"));
  await page.click("#fbSubmit");
  const payload = (await req).postDataJSON();
  assert.equal(payload.case_id, 1);
  assert.equal(payload.finding_id, null);
  await closed(page);
  await page.setInputFiles("#pdfUpload", [path.join(dir, "test1.pdf"),path.join(dir,"test2.pdf")]);
  assert.equal(await page.innerText("#uploadAuditNow"), "审核整个病例（含已有文书）");
  const audit = page.waitForResponse(r => r.url().endsWith("/cases/1/audit"));
  await page.click("#uploadAuditNow");
  const response = await audit;
  assert.equal(response.request().postDataJSON().document_id, undefined);
  assert.equal((await response.json()).result.pages_included, 3);
  await page.waitForSelector("#busy", {state:"hidden"});
  console.log("PASS: layout, fold, keyboard, evidence including no hit, version, duplicate feedback, missing finding, three-page audit");
}

async function testRules(page) {
  for (const [view, id, button, body] of [["skills", "skill-Demo", "skill-history", "#skBody"], ["kb", "KB-Demo", "kb-history", "#kbBody"]]) {
    await nav(page, view);
    if (view === "kb") { await page.fill("#kbKeyword", id); await page.click(action("kb-search")); }
    await page.click(`${action(button)}[data-id="${id}"]`);
    const restore = page.locator('[data-ver-restore="1"]');
    await restore.click();
    assert.match(await page.innerText("#confirmBody"), /v2（启用）.*v1（停用）/);
    await page.click("#cfmNo");
    assert(await restore.evaluate(el => document.activeElement === el));
    await page.fill(body, "尚未保存");
    await restore.click();
    assert.match(await page.innerText("#confirmBody"), /未保存/);
    await escape(page);
    assert.equal(await page.inputValue(body), "尚未保存");
    await restore.click();
    await page.click("#cfmYes");
    await closed(page);
    const data = await (await page.request.get(`${base}/api/${view}/${id}`)).json();
    assert.equal(data.versions[0].version, 3);
    assert.equal(data.versions[0].enabled, false);
  }
  await nav(page, "feedback");
  await page.click(".rule-version");
  assert.match(await page.innerText(".modal-body"), /新版细则 <模拟>/);
  await escape(page);
  await page.click("#modePill");
  await page.uncheck("#setLlmEnabled");
  await page.click(action("save-llm-settings"));
  await page.waitForSelector("#llmStatusBadgeWrap .badge-muted");
  await page.reload();
  await page.waitForSelector("#llmStatusBadgeWrap .badge-muted");
  console.log("PASS: both restore dialogs, current vs archived states, feedback snapshot, disabled settings on save and reload");
}

async function testRoster(page) {
  await nav(page,"rectification");
  await page.fill("#rcSearch", "签名样例");
  await page.click(action("rc-case-all"));
  await page.click("#rcPreviewBtn");
  const group = name => page.locator(".rc-group").filter({has:page.locator(".rc-group-signer").filter({hasText:name})});
  const assign = async (name, remember) => {
    const card = group(name);
    if (remember) await card.locator('.rc-remember input').check();
    const saved = page.waitForResponse(r => r.url().endsWith("/rectification/assign"));
    await card.locator('[data-change="rc-assign-select"]').selectOption({label:"王护士"});
    const res = await saved;
    assert.equal(res.status(), 200);
    assert.deepEqual(res.request().postDataJSON().add_aliases, remember ? [name] : []);
    await card.waitFor({state:"detached"});
  };
  assert(!await page.isVisible(".rc-ocr-errors pre"));
  await assign("甲乙丙",false);
  assert.match(await page.innerText(".rc-warnings"), /电子体温单无签名栏/);
  await assign("丁戊己",true);
  assert.match(await page.innerText(".rc-warnings"), /无法定位到具体记录行/);
  await page.click(".rc-ocr-errors summary");
  assert.match(await page.innerText(".rc-ocr-errors pre"), /MockError: <test>/);
  await assign("未识别签名",false);
  assert.doesNotMatch(await page.innerText(".rc-warnings"), /电子体温单无签名栏/);
  await assign("待确认责任人",false);
  assert.equal(await page.locator(".rc-warnings").count(), 0);
  await page.click(action("rc-open-roster"));
  assert.match(await page.innerText(".rc-alias"), /丁戊己.*整改分组指定/);
  await page.click(action("rc-alias-delete"));
  await page.click("#cfmYes");
  await page.locator(".rc-alias").waitFor({state:"detached"});
  assert.equal(await page.locator("#rcResultCard").count(), 0);
  assert.deepEqual((await (await page.request.get(base + "/api/nurses")).json()).nurses[0].aliases, []);
  console.log("PASS: no automatic alias, opt-in origin, per-alias removal, remaining warnings and separate OCR details");
}

(async () => {
  const browser = await chromium.launch({headless:true, executablePath:process.env.CHARTPROOF_TEST_BROWSER || undefined});
  const page = await browser.newPage();
  const errors = [];
  page.on("pageerror", err => errors.push(err.message));
  page.setDefaultTimeout(7000);
  try {
    await testCase(page);
    await testRules(page);
    await testRoster(page);
    assert.deepEqual(errors, []);
  } finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode=1; });
