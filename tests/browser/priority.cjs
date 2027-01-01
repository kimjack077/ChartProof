// 由 priority_workflow.py 启动。验证实际发出的请求，而不只检查按钮文案。
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const path = require("node:path");
const [base, dir] = process.argv.slice(2);
const action = name => `[data-action="${name}"]`;
const feedback = id => `${action("process-feedback")}[data-id="${id}"]`;
const nav = (page, view) => page.click(`[data-nav="${view}"]`);
const escape = page => page.keyboard.press("Escape");
const confirm = page => page.click("#cfmYes");
const close = page => page.click(".modal-head [data-action=close-modal]");
const waitClosed = page => page.locator("[data-modal-mask]").waitFor({ state: "detached" });

async function checkMask(page) {
  await nav(page, "llm");
  await page.uncheck("#setLlmMask");
  assert(await page.isDisabled("#setLlmShift"));
  await page.click(action("save-llm-settings"));
  assert.match(await page.innerText("[data-confirm-mask]"), /模型服务.*本地调用日志/);
  await escape(page);
  assert(await page.isChecked("#setLlmMask"));
  assert(await page.isEnabled("#setLlmShift"));
  const settings = async () => (await (await page.request.get(base + "/api/settings")).json()).settings;
  assert.equal((await settings()).mask, true);
  await page.uncheck("#setLlmMask");
  await page.click(action("save-llm-settings"));
  const saved = page.waitForResponse(r => r.url().endsWith("/api/settings") && r.request().method() === "PATCH");
  await confirm(page);
  assert.equal((await saved).status(), 200);
  assert.equal((await settings()).mask, false);
  const draft = () => page.request.post(base + "/api/feedback/1/draft", { data: {} });
  assert.equal((await draft()).status(), 200);
  await page.check("#setLlmMask");
  const enabled = page.waitForResponse(r => r.url().endsWith("/api/settings") && r.request().method() === "PATCH");
  await page.click(action("save-llm-settings"));
  assert.equal((await enabled).status(), 200);
  assert.equal((await draft()).status(), 200);
  await page.click(action("llm-reload"));
  await page.waitForSelector(`${action("llm-call-detail")}[data-id="3"]`);
  for (const [id, label] of [[1, "脱敏状态未知"], [2, "未开启脱敏"], [3, "已开启脱敏"]]) {
    const btn = page.locator(`${action("llm-call-detail")}[data-id="${id}"]`);
    assert((await btn.locator("xpath=ancestor::tr").innerText()).includes(label));
    await btn.click();
    const detail = await page.innerText("[data-modal-mask]");
    assert(detail.includes(label));
    assert.equal(detail.includes("整改示例甲"), id === 2);
    await close(page);
  }
  console.log("PASS: disable confirmation/cancel; masked, unmasked and legacy log details");
}

async function checkSelection(page) {
  const previews = [];
  page.on("request", r => { if (r.url().endsWith("/rectification/preview")) previews.push(r.postDataJSON().case_ids); });
  await nav(page, "rectification");
  await page.fill("#rcSearch", "示例甲");
  await page.click(action("rc-case-all"));
  assert.equal(await page.innerText("#rcSelectedCount"), "1");
  await page.click("#rcPreviewBtn");
  await page.waitForSelector("#rcResultCard");
  assert.deepEqual(previews, [[1]]);
  await page.click(action("rc-case-all-library"));
  assert.equal(await page.innerText("#rcSelectedCount"), "2");
  assert.match(await page.innerText("#rcHiddenCount"), /1 个不在/);
  await page.click("#rcPreviewBtn");
  await page.click("#cfmNo");
  assert.equal(previews.length, 1);
  await page.click("#rcPreviewBtn");
  await confirm(page);
  await page.waitForSelector("#rcResultCard");
  assert.deepEqual(previews[1].sort(), [1, 2]);
  await page.fill("#rcSearch", "示例乙");
  await page.click(action("rc-case-all"));
  assert.equal(await page.innerText("#rcHiddenCount"), "");
  await page.fill("#rcSearch", "无符合条件病例");
  assert(await page.isDisabled(action("rc-case-all")));
  assert.match(await page.innerText("#rcHiddenCount"), /1 个不在/);
  await page.fill("#rcSearch", "");
  assert.equal(await page.innerText("#rcHiddenCount"), "");
  await page.uncheck('[data-change="rc-status"][data-status="accepted"]');
  assert(await page.isDisabled("#rcPreviewBtn"));
  await page.check('[data-change="rc-status"][data-status="accepted"]');
  await page.click(action("rc-open-roster"));
  await page.fill("#rosterNewNames", "示例甲");
  await page.click("#rosterAddBtn");
  await page.waitForSelector(".rc-roster-input");
  await page.fill("#rosterNewNames", "待添加乙");
  await page.fill(".rc-roster-input", "示例丙");
  await page.locator(".rc-roster-input").blur();
  await page.locator(".rc-roster-aliases").filter({ hasText: "示例甲" }).waitFor();
  assert.equal(await page.inputValue("#rosterNewNames"), "待添加乙");
  await close(page);
  await confirm(page);
  await waitClosed(page);
  console.log("PASS: filtered selection, explicit whole library, hidden counts and preview payloads");
}

async function checkEditors(page) {
  await nav(page, "skills");
  await page.click(action("new-skill"));
  await page.fill("#skBody", "保留修改");
  for (const attempt of [() => escape(page), () => page.mouse.click(5, 5), () => close(page)]) {
    await attempt();
    await page.waitForSelector("#cfmYes");
    await escape(page);
    assert.equal(await page.inputValue("#skBody"), "保留修改");
  }
  await page.fill("#skBody", "");
  await close(page);
  await waitClosed(page);
  await nav(page, "kb");
  await page.click(action("new-kb"));
  await page.uncheck("#kbEnabled");
  await close(page);
  await confirm(page);
  await waitClosed(page);
  await nav(page, "feedback");
  await page.click(feedback(2));
  await page.fill("#draftTargetId", "skill-BZ");
  assert.equal(await page.inputValue("#draftDocTypes"), "BZ");
  assert(await page.inputValue("#draftTitle"));
  await page.fill("#draftTitle", "手写标题");
  await page.fill("#draftTargetId", "skill-HL");
  assert.equal(await page.inputValue("#draftTitle"), "手写标题");
  assert.equal(await page.inputValue("#draftDocTypes"), "HL");
  await page.selectOption("#draftTarget", "knowledge");
  assert.equal(await page.inputValue("#draftDocTypes"), "*");
  const manual = {
    draftTitle: "手写标题", draftDocTypes: "HL", draftCategory: "手写分类", draftTags: "标签甲",
    draftSummary: "摘要甲", draftContent: "手写正文",
  };
  for (const [field, value] of Object.entries(manual)) await page.fill(`#${field}`, value);
  await page.fill("#draftTargetId", "QS-51");
  for (const [field, value] of Object.entries(manual)) assert.equal(await page.inputValue(`#${field}`), value);
  await close(page);
  await confirm(page);
  await page.click(feedback(2));
  await page.fill("#draftTargetId", "");
  for (const [field, value] of Object.entries(manual)) assert.equal(await page.inputValue(`#${field}`), value);
  await page.click("#fbDiscardBtn");
  await confirm(page);
  await waitClosed(page);
  console.log("PASS: switching skill / knowledge IDs preserves manual fields, including after restoring a draft");
  await page.click(feedback(1));
  await page.fill("#draftTitle", "手写标题");
  await page.fill("#draftContent", "手写正文\n第二行");
  await page.click("#fbDraftBtn");
  assert.match(await page.innerText(".draft-preview"), /核对 <测试> 记录/);
  await page.click("#cfmNo");
  assert.equal(await page.inputValue("#draftTitle"), "手写标题");
  assert.equal(await page.inputValue("#draftContent"), "手写正文\n第二行");
  await page.click("#fbDraftBtn");
  await confirm(page);
  assert.equal(await page.inputValue("#draftTarget"), "knowledge");
  await close(page);
  await confirm(page);
  await page.click(feedback(2));
  assert.equal(await page.inputValue("#draftContent"), "");
  await close(page);
  await page.click(feedback(1));
  assert.equal(await page.inputValue("#draftTags"), "质控");
  await close(page); // 只查看暂存稿，不需要再次暂存
  await waitClosed(page);
  await page.click(feedback(1));
  assert.equal(await page.inputValue("#draftContent"), "## 建议\n核对 <测试> 记录");
  await page.fill("#draftTargetId", "QS-1");
  assert.equal(await page.inputValue("#draftTitle"), "模拟草稿");
  assert.equal(await page.inputValue("#draftTags"), "质控");
  await page.click("#fbApplyBtn");
  await page.click("#cfmNo");
  assert.equal(await page.inputValue("#draftContent"), "## 建议\n核对 <测试> 记录");
  await page.fill("#draftTargetId", "");
  await page.click("#fbApplyBtn");
  await waitClosed(page);
  await page.locator(feedback(1)).filter({ hasText: "再次处理" }).waitFor();
  await page.click(feedback(1));
  assert.equal(await page.inputValue("#draftContent"), "");
  await close(page);
  console.log("PASS: dirty close, undo, AI preview, cancel/replace, draft isolation and cleanup after save");
}

async function checkBatch(page) {
  const audits = [], cancels = [], drafts = [];
  page.on("request", r => {
    if (r.url().endsWith("/audit")) audits.push(r.postDataJSON());
    if (r.url().endsWith("/audit/cancel")) cancels.push(r.postDataJSON().task_id);
    if (r.url().endsWith("/draft")) drafts.push(r.url());
  });
  await nav(page, "cases");
  await page.setInputFiles("#homePdfUpload", [0, 1, 2].map(i => path.join(dir, `case${i}.pdf`)));
  await page.waitForSelector("#busyCancel");
  assert(await page.isDisabled("#homePdfUpload"));
  await page.locator(".case-entry").filter({ hasText: "整改示例甲" }).locator(".case-open").click();
  await page.waitForSelector(action("audit-case"));
  for (const key of ["audit-case", "audit-doc", "upload-pdf"]) assert(await page.isDisabled(action(key)));
  // 即使事件绕过原生 disabled，任务入口也不能覆盖正在运行的 task_id。
  await page.dispatchEvent(action("audit-case"), "click");
  await nav(page, "llm");
  assert(await page.isDisabled(action("test-llm")));
  await nav(page, "rectification");
  await page.click(action("rc-case-all"));
  assert(await page.isDisabled("#rcPreviewBtn"));
  await nav(page, "feedback");
  await page.click(feedback(2));
  assert(await page.isDisabled("#fbDraftBtn"));
  await page.dispatchEvent("#fbDraftBtn", "click");
  await page.fill("#draftContent", "批审时的手写内容");
  await page.click("#busyCancel");
  await page.locator("#busyProgressText").filter({ hasText: "第 2/3 个病例" }).waitFor();
  assert(await page.isVisible("#busyCancelAll"));
  await page.click("#busyCancelAll");
  await page.locator("#busy").waitFor({ state: "hidden" });
  assert(await page.isEnabled("#fbDraftBtn"));
  assert.equal(await page.inputValue("#draftContent"), "批审时的手写内容");
  await page.click("#fbDiscardBtn");
  await confirm(page);
  await page.getByRole("button", { name: "知道了" }).click();
  assert.deepEqual(audits.map(r => r.batch_index), [1, 2]);
  assert.deepEqual(cancels, audits.map(r => r.task_id));
  assert.deepEqual(drafts, []);
  console.log("PASS: batch retains controls across pages, skip then stop, no third request or editor loss");
}

async function run() {
  const browser = await chromium.launch({ headless: true, executablePath: process.env.CHARTPROOF_TEST_BROWSER || undefined });
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  page.setDefaultTimeout(10000);
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  try {
    await page.goto(base);
    await checkMask(page);
    await checkSelection(page);
    await checkEditors(page);
    await checkBatch(page);
    assert.deepEqual(errors, []);
  } catch (error) {
    console.error(errors, (await page.locator("body").innerText()).slice(-600));
    throw error;
  } finally {
    await browser.close();
  }
}
run().catch(error => { console.error(error); process.exitCode = 1; });
