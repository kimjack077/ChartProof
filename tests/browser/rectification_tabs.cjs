// 由 rectification_tabs_workflow.py 启动：验证“未导出 / 已导出 / 全部病例”选项卡、自动归类与手动标记。
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const path = require("node:path");

const [base, shotDir] = process.argv.slice(2);
const action = (name) => `[data-action="${name}"]`;
const tabBtn = (key) => `${action("rc-export-tab")}[data-tab="${key}"]`;

async function shot(page, name) {
  if (!shotDir) return;
  await fs.mkdir(shotDir, { recursive: true });
  await page.screenshot({ path: path.join(shotDir, name), fullPage: true });
}

async function tabCount(page, key) {
  return (await page.locator(`${tabBtn(key)} .rc-tab-count`).innerText()).trim();
}

(async () => {
  const browser = await chromium.launch({
    headless: true,
    executablePath: process.env.CHARTPROOF_TEST_BROWSER || undefined,
  });
  const page = await browser.newPage({ viewport: { width: 1440, height: 920 } });
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  page.setDefaultTimeout(10000);

  try {
    await page.goto(`${base}/#/rectification`);
    await page.waitForSelector(tabBtn("unexported"));

    // 1. 默认进入“未导出”选项卡：3 例未导出、0 例已导出、5 例全部，隐藏 2 例当前无可导出病例
    assert.equal(await page.getAttribute(tabBtn("unexported"), "aria-selected"), "true");
    assert.equal(await page.isChecked('[data-change="rc-unexported-only"]'), true);
    assert.equal(await tabCount(page, "unexported"), "3");
    assert.equal(await tabCount(page, "exported"), "0");
    assert.equal(await tabCount(page, "all"), "5");
    assert.equal(await page.locator(".rc-case-row").count(), 3);
    assert.match(await page.locator(action("rc-case-all")).innerText(), /全选未导出/);
    assert.match(await page.innerText(".rc-tab-row"), /另有 2 例当前无可导出问题/);

    // 切换到卡片视图截一张初始图（接近真实使用场景）
    await page.click(`${action("rc-case-view")}[data-view="card"]`);
    await page.waitForSelector(".rc-case-card");
    assert.equal(await page.locator(".rc-case-card").count(), 3);
    await shot(page, "rc-tabs-unexported.png");

    // 2. 选中病例 1（2 条问题分属张甲与李乙），先只导出张甲单份 PDF -> 变为“部分已导出 1/2”，仍留在“未导出”
    await page.locator(".rc-case-card", { hasText: "导出样例甲" }).click();
    assert.equal(await page.innerText("#rcSelectedCount"), "1");
    await page.click("#rcPreviewBtn");
    await page.waitForSelector("#rcResultCard");
    assert.equal(await page.locator(".rc-group").count(), 2);

    const zhangGroup = page.locator(".rc-group", { has: page.locator(".rc-group-signer", { hasText: "张甲" }) });
    const dl1 = page.waitForEvent("download");
    await zhangGroup.locator(action("rc-export-one")).click();
    const pdf1 = await dl1;
    assert.equal((await fs.readFile(await pdf1.path())).subarray(0, 4).toString(), "%PDF");

    await zhangGroup.locator(".badge", { hasText: "本次已导出" }).waitFor();
    assert.equal(await tabCount(page, "unexported"), "3");
    assert.equal(await tabCount(page, "exported"), "0");
    const cardA = page.locator(".rc-case-card", { hasText: "导出样例甲" });
    assert.match(await cardA.innerText(), /部分已导出 1\/2/);
    assert.match(await cardA.innerText(), /1 条未导/);
    await shot(page, "rc-tabs-partial.png");

    // 2b. 部分已导出病例再次点击预览（默认勾选“仅纳入未导出问题”）-> 自动跳过已导出的张甲，只包含李乙，不重复下发
    await page.click("#rcPreviewBtn");
    await page.waitForSelector(".rc-skip-note");
    assert.match(await page.innerText(".rc-skip-note"), /已自动跳过所选病例中 1 条此前已导出的问题/);
    assert.equal(await page.locator(".rc-group").count(), 1);
    assert.equal(await page.locator(".rc-group-signer").innerText(), "李乙");

    // 3. 导出剩余的李乙（无需重新勾选，也不会重打张甲）-> 病例 1 全部导出完成，自动移入“已导出”并取消勾选
    const liGroup = page.locator(".rc-group", { has: page.locator(".rc-group-signer", { hasText: "李乙" }) });
    const dl2 = page.waitForEvent("download");
    await liGroup.locator(action("rc-export-one")).click();
    const pdf2 = await dl2;
    assert.equal((await fs.readFile(await pdf2.path())).subarray(0, 4).toString(), "%PDF");

    await liGroup.locator(".badge", { hasText: "本次已导出" }).waitFor();
    assert.equal(await tabCount(page, "unexported"), "2");
    assert.equal(await tabCount(page, "exported"), "1");
    assert.equal(await page.innerText("#rcSelectedCount"), "0");
    assert.equal(await page.locator(".rc-case-card", { hasText: "导出样例甲" }).count(), 0);

    // 4. 在“未导出”中搜索已导出的“导出样例甲”，应给出“查看「已导出」（1）”一键跳转；切到“已导出”后自动放开“仅纳入未导出问题”以便补打
    await page.fill("#rcSearch", "导出样例甲");
    await page.locator(`.empty-hint ${action("rc-export-tab")}[data-tab="exported"]`).click();
    assert.equal(await page.getAttribute(tabBtn("exported"), "aria-selected"), "true");
    assert.equal(await page.isChecked('[data-change="rc-unexported-only"]'), false);
    assert.equal(await page.locator(".rc-case-card", { hasText: "导出样例甲" }).count(), 1);
    assert.match(await page.locator(".rc-case-card", { hasText: "导出样例甲" }).innerText(), /已导出/);
    await page.fill("#rcSearch", "");
    // 在“已导出”下重新预览可同时看到张甲、李乙两位责任人用于补打
    await page.locator(".rc-case-card", { hasText: "导出样例甲" }).click();
    await page.click("#rcPreviewBtn");
    await page.waitForSelector("#rcResultCard");
    assert.equal(await page.locator(".rc-group").count(), 2);
    await page.click(action("rc-case-none"));
    await shot(page, "rc-tabs-exported.png");

    // 5. 回到“未导出”自动恢复“仅纳入未导出问题”勾选，一键“全选未导出” -> 只选中剩余的乙、丙 2 例 -> 导出 ZIP -> 全部归类到“已导出”
    await page.click(tabBtn("unexported"));
    assert.equal(await page.isChecked('[data-change="rc-unexported-only"]'), true);
    await page.click(action("rc-case-all"));
    assert.equal(await page.innerText("#rcSelectedCount"), "2");
    await page.click("#rcPreviewBtn");
    await page.waitForSelector("#rcResultCard");
    const dlZip = page.waitForEvent("download");
    await page.click(action("rc-export-all"));
    const zip = await dlZip;
    assert.equal((await fs.readFile(await zip.path())).subarray(0, 2).toString(), "PK");

    assert.equal(await tabCount(page, "unexported"), "0");
    assert.equal(await tabCount(page, "exported"), "3");
    assert.equal(await page.innerText("#rcSelectedCount"), "0");
    assert.match(await page.innerText(".rc-case-list"), /可导出病例已全部导出/);

    // 6. 刷新页面后持久化保持；在“已导出”中选中丙并点击“移回未导出”，再切回“未导出”标为已导出
    await page.reload();
    await page.waitForSelector(tabBtn("exported"));
    assert.equal(await tabCount(page, "unexported"), "0");
    assert.equal(await tabCount(page, "exported"), "3");

    await page.click(tabBtn("exported"));
    await page.locator(".rc-case-card", { hasText: "导出样例丙" }).click();
    const resetResp = page.waitForResponse((r) => r.url().endsWith("/rectification/export-status"));
    await page.click(action("rc-mark-unexported"));
    assert.equal((await resetResp).status(), 200);
    await page.locator(`${tabBtn("unexported")} .rc-tab-count`, { hasText: "1" }).waitFor();
    assert.equal(await tabCount(page, "unexported"), "1");
    assert.equal(await tabCount(page, "exported"), "2");

    // 切到“全部病例”并在列表视图确认同时显示未导出、已导出与无可导出病例
    await page.click(tabBtn("all"));
    await page.click(`${action("rc-case-view")}[data-view="list"]`);
    assert.equal(await page.locator(".rc-case-row").count(), 5);
    await shot(page, "rc-tabs-all-list.png");

    // 7. 跨问题范围归类校验：勾选“待确认问题”导出“待确认样例戊”后取消勾选“待确认”，
    // “已导出”中不应残留不可勾选的灰卡，而在“全部病例”标注“其他范围已导出”；全不勾选范围时提示勾选范围
    await page.check('[data-change="rc-status"][data-status="pending"]');
    await page.click(tabBtn("unexported"));
    assert.equal(await tabCount(page, "unexported"), "2");
    await page.locator(".rc-case-row", { hasText: "待确认样例戊" }).click();
    await page.click("#rcPreviewBtn");
    await page.waitForSelector("#rcResultCard");
    const dlPending = page.waitForEvent("download");
    await page.click(action("rc-export-one"));
    await dlPending;
    await page.locator(`${tabBtn("exported")} .rc-tab-count`, { hasText: "3" }).waitFor();
    assert.equal(await tabCount(page, "exported"), "3");
    await page.uncheck('[data-change="rc-status"][data-status="pending"]');
    assert.equal(await tabCount(page, "exported"), "2");
    await page.click(tabBtn("exported"));
    assert.equal(await page.locator(".rc-case-row.disabled").count(), 0);
    await page.click(tabBtn("all"));
    assert.match(await page.locator(".rc-case-row", { hasText: "待确认样例戊" }).innerText(), /其他范围已导出/);
    await page.uncheck('[data-change="rc-status"][data-status="accepted"]');
    await page.click(tabBtn("unexported"));
    assert.match(await page.innerText(".rc-case-list"), /请先在上方勾选至少一种/);
    await page.check('[data-change="rc-status"][data-status="accepted"]');

    // 手动将丙重新“标为已导出”
    await page.click(tabBtn("unexported"));
    await page.click(action("rc-case-all"));
    assert.equal(await page.innerText("#rcSelectedCount"), "1");
    const markResp = page.waitForResponse((r) => r.url().endsWith("/rectification/export-status"));
    await page.click(action("rc-mark-exported"));
    assert.equal((await markResp).status(), 200);
    await page.locator(`${tabBtn("exported")} .rc-tab-count`, { hasText: "3" }).waitFor();
    assert.equal(await tabCount(page, "unexported"), "0");
    assert.equal(await tabCount(page, "exported"), "3");

    assert.deepEqual(errors, []);
    console.log("PASS: rectification export tabs, partial/full auto-classification, search jump, reload persistence and manual mark/reset");
  } catch (err) {
    console.error(errors, (await page.locator("body").innerText()).slice(-1200));
    throw err;
  } finally {
    await browser.close();
  }
})();
