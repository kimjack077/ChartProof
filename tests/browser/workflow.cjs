async function riskVisuals(page, name) {
  return page.locator(".case-entry").filter({ hasText: name }).evaluate((el) => {
    const cs = getComputedStyle(el);
    const tag = el.querySelector(".risk-tag");
    return { cls: el.className, bar: cs.boxShadow, bg: cs.backgroundImage, tagBg: getComputedStyle(tag).backgroundColor };
  });
}

// 卡片颜色必须同时体现在左侧色条（inset 阴影）、浅色底和实心标签上，不能只靠细边框。
function assertRiskColored(v, risk, barRgb, tagRgb) {
  assert.match(v.cls, new RegExp(`risk-${risk}`));
  assert.notEqual(v.bg, "none");
  assert.match(v.bar, new RegExp(`inset`));
  assert.match(v.bar, new RegExp(barRgb));
  assert.equal(v.tagBg, tagRgb);
}

// 由 run_workflow.py 启动，和真实的本地 V8 HTTP 服务交互。
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const path = require("node:path");
const fs = require("node:fs/promises");
const [base, dir, fid] = process.argv.slice(2);

async function checkWorkbench(page) {
  const values = () => page.locator('.metric-value strong').allTextContents();
  const entries = page.locator('.case-entry');
  const search = page.locator('#caseSearch');
  const filter = page.locator('#caseFilter');
  const metrics = ['27', '26', '1', '4', '1'];
  await page.locator('.workbench').waitFor();
  assert.doesNotMatch(await page.locator('.workbench').innerText(), /tokens?/i);
  assert.deepEqual(await values(), metrics);
  assert.match(await page.locator('.metric-all').innerText(), /文书 6 份/);
  assert.match(await page.locator('.metric-incomplete').innerText(), /已全审 1 例（3\.7%）/);
  assert.match(await page.locator('.metric-pending').innerText(), /涉及 2 个病例/);
  assert.match(await page.locator('.metric-high').innerText(), /2 条/);
  assert.equal(await page.locator('.pcase').count(), 24);
  assert.match(await page.locator('.case-legend').innerText(), /高风险待确认[\s\S]*有待确认问题[\s\S]*已确认\/忽略[\s\S]*未审核或待全审/);
  const highCard = await riskVisuals(page, '优先复核');
  const lowCard = await riskVisuals(page, '已全审');
  const grayCard = await riskVisuals(page, '后来变更');
  assertRiskColored(highCard, 'high', 'rgb\\(220, 47, 36\\)', 'rgb(217, 45, 32)');
  assertRiskColored(lowCard, 'low', 'rgb\\(217, 119, 6\\)', 'rgb(180, 83, 9)');
  assertRiskColored(grayCard, 'unreviewed', 'rgb\\(154, 168, 184\\)', 'rgb(237, 242, 247)');
  assert.equal(new Set([highCard.tagBg, lowCard.tagBg, grayCard.tagBg]).size, 3);
  assert(await page.locator('.metric-icon svg').evaluateAll(icons => icons.every(icon => icon.getBBox().width > 0)));
  await page.click('.metric-incomplete');
  assert.equal(await filter.inputValue(), 'incomplete');
  assert.equal(await entries.filter({ hasText: '已全审' }).count(), 0);
  await page.getByRole('button', { name: '下一页' }).click();
  assert.equal(await entries.count(), 2);
  await page.click('.metric-high');
  assert.equal(await entries.count(), 1);
  assert.match(await entries.innerText(), /高风险 2 条/);
  assert.match(await entries.innerText(), /部分审核/);
  await page.click('.metric-pending');
  assert.equal(await entries.count(), 2);
  await search.fill('已全审');
  await search.press('Enter');
  assert.equal(await entries.count(), 1);
  assert.match(await entries.innerText(), /待确认 1 条/);
  assert.doesNotMatch(await entries.innerText(), /高风险/);
  assert.deepEqual(await values(), metrics);
  await page.click('[data-view="list"]');
  assert.equal(await page.locator('.case-card').count(), 1);
  await search.fill('不存在的测试病例');
  await page.click('[data-action="case-search"]');
  assert.match(await page.locator('.case-empty').innerText(), /没有符合条件/);
  await page.click('[data-action="case-search-reset"]');
  assert.equal(await entries.count(), 15);
  await filter.selectOption('full');
  assert.equal(await entries.count(), 1);
  assert.match(await entries.innerText(), /已全审/);
  await filter.selectOption('changed');
  assert.equal(await entries.count(), 1);
  assert.match(await entries.innerText(), /变更待审/);
  await filter.selectOption('partial');
  assert.equal(await entries.count(), 2);
  await filter.selectOption('none');
  await search.fill('test00');
  await search.press('Enter');
  assert.equal(await entries.count(), 1);
  await page.click('.case-delete');
  await page.click('#cfmNo');
  await page.click('.case-open');
  await page.click('[data-action="back-cases"]');
  await search.waitFor();
  assert.equal(await search.inputValue(), 'test00');
  assert.equal(await filter.inputValue(), 'none');
  await page.click('.metric-all');
  assert.equal(await search.inputValue(), '');
  assert.equal(await entries.count(), 15);
  await page.click('.metric-feedback');
  await page.locator('.feedback-card').first().waitFor();
  assert.equal(await page.locator('.feedback-card').count(), 1);
  assert.match(await page.locator('.feedback-card').innerText(), /等待处理的模拟反馈/);
  assert.equal(await page.locator('#navFeedback').innerText(), '1');
  await page.click('[data-action="dismiss-feedback"]');
  await page.locator('#navFeedback').waitFor({ state: 'hidden' });
  assert.equal(await page.locator('.feedback-card').count(), 0);
  await page.click('[data-action="feedback-filter"][data-filter="dismissed"]');
  await page.click('[data-action="reopen-feedback"]');
  await page.locator('#navFeedback').waitFor();
  assert.equal(await page.locator('#navFeedback').innerText(), '1');
  await page.click('[data-nav="llm"]');
  await page.locator('.stat-label').filter({ hasText: /累计消耗 tokens/ }).waitFor();
  await page.click('[data-nav="cases"]');
  await page.waitForSelector('.case-card');
  await page.reload();
  await page.waitForSelector('.case-card');
  // 覆盖常见电脑浏览器的可用空间，以及 1888 × 910 在 125% 缩放下的等效视口。
  for (const view of ['list', 'card']) {
    await page.click(`[data-view="${view}"]`);
    for (const [width, height, cols] of [[1280, 720, 4], [1366, 680, 4], [1440, 820, 4], [1510, 728, 4], [1888, 910, 5]]) {
      await page.setViewportSize({ width, height });
      const layout = await page.evaluate(() => {
        const grid = document.querySelector('.case-grid, .case-list');
        const rows = [...grid.children];
        const fields = document.querySelectorAll('.case-entry, .case-name, .case-code, .case-meta, .case-counts, .case-foot');
        return {
          overflow: document.documentElement.scrollWidth > innerWidth || [...fields].some(el => el.scrollWidth > el.clientWidth + 1),
          columns: rows.filter(row => row.offsetTop === rows[0].offsetTop).length,
          visible: rows.filter(row => row.getBoundingClientRect().bottom <= innerHeight).length,
        };
      });
      const label = `${view} ${width}x${height}`;
      assert.equal(layout.overflow, false, `Overflow: ${label}`);
      assert.equal(layout.columns, view === 'card' ? cols : 1, `Columns: ${label}`);
      if (view === 'card') assert(layout.visible >= cols * 2, `Expected two complete rows: ${label}`);
    }
  }
  // 病例详情三栏等高、预览区浅色背景；病例页头不再堆叠重复的审核/上传/编辑按钮
  await page.setViewportSize({ width: 1500, height: 950 });
  await page.click('.metric-all');
  const partialCard = page.locator('.pcase, .case-card').filter({ hasText: '部分审核样例' });
  await partialCard.locator('.case-open').click();
  await page.waitForSelector('.detail-grid .preview-stage');
  const detailLayout = await page.evaluate(() => {
    const panels = [...document.querySelectorAll('.detail-grid > .panel')];
    const stage = document.querySelector('.detail-grid .preview-stage');
    return {
      heights: panels.map((el) => Math.round(el.getBoundingClientRect().height)),
      bg: stage ? getComputedStyle(stage).backgroundColor : '',
      headerActions: [...document.querySelectorAll('.case-head [data-action]')].map((el) => el.dataset.action),
    };
  });
  assert.equal(detailLayout.heights.length, 3);
  assert(Math.max(...detailLayout.heights) - Math.min(...detailLayout.heights) <= 1, `detail panels unequal: ${detailLayout.heights}`);
  assert.equal(detailLayout.bg, 'rgb(233, 238, 243)');
  assert.deepEqual(detailLayout.headerActions, ['back-cases', 'edit-case-info', 'audit-case']);
  await page.click('[data-action="back-cases"]');
  await page.waitForSelector('#uploadZone');
  await page.click('.metric-high'); // 批量上传成功应解除当前筛选
  console.log('PASS: whole-ward statistics, overlapping risk/coverage, search, pagination, feedback, token visibility, desktop views, equal-height case detail');
}

async function test() {
  const browser = await chromium.launch({ headless: true, executablePath: process.env.CHARTPROOF_TEST_BROWSER || undefined });
  const page = await browser.newPage({ acceptDownloads: true, viewport: { width: 1500, height: 950 } });
  page.setDefaultTimeout(12000);
  const errors = [], audits = [];
  page.on("pageerror", (err) => errors.push(err.message));
  page.on("request", (req) => {
    if (req.url().endsWith("/audit")) audits.push(req.postDataJSON().batch_index);
  });
  try {
    await page.goto(base);
    const card = page.locator(".pcase, .case-card").filter({ hasText: "部分审核样例" });
    await card.waitFor();
    assert.match(await card.innerText(), /部分审核(?!样例)/);
    assert.doesNotMatch(await card.innerText(), /低风险/);
    await checkWorkbench(page);
    const [chooser] = await Promise.all([page.waitForEvent("filechooser"), page.click("#uploadZone")]);
    assert(chooser.isMultiple());
    await chooser.setFiles([0, 1, 2].map(i => path.join(dir, `case${i}.pdf`)));
    for (let index = 1; index <= 2; index++) {
      await page.locator("#busyText").filter({ hasText: `${index}/3` }).waitFor();
      await page.locator("#busyProgressText").filter({ hasText: `第 ${index}/3 个病例` }).waitFor();
      assert.equal(await page.locator("#busyProgress").isVisible(), true);
      const cancelled = page.waitForResponse(res => res.url().endsWith("/audit") && res.request().postDataJSON().batch_index === index);
      await page.click("#busyCancel");
      assert.equal((await (await cancelled).json()).cancelled, true);
    }
    await page.getByRole("button", { name: "知道了" }).click();
    assert.deepEqual(audits, [1, 2, 3]);
    assert.equal(await page.locator("#caseFilter").inputValue(), "all");
    assert.equal(await page.locator(".metric-all strong").innerText(), "30");
    const cases = (await (await page.request.get(`${base}/api/cases`)).json()).cases;
    assert.deepEqual(cases.filter(c => c.patient_name.startsWith("模拟患者")).map(c => c.last_audit_status).sort(), ["cancelled", "cancelled", "ok"]);
    const doneCards = page.locator(".case-entry.risk-done");
    assert.ok(await doneCards.count() >= 1, "全量审核未发现问题的病例应显示为绿色已处理卡片");
    const doneCard = await doneCards.first().evaluate((el) => {
      const cs = getComputedStyle(el);
      return { cls: el.className, bar: cs.boxShadow, bg: cs.backgroundImage, tagBg: getComputedStyle(el.querySelector(".risk-tag")).backgroundColor };
    });
    assertRiskColored(doneCard, 'done', 'rgb\\(5, 150, 105\\)', 'rgb(4, 120, 87)');
    console.log("PASS: partial coverage; three PDF uploads; skip twice, finish third");

    await page.click('[data-nav="rectification"]');
    await page.waitForSelector("#rcSearch");
    // 默认进入“未导出”选项卡（仅 1 例可导出）；切到“全部病例”验证搜索不丢焦点且可搜到 3 例无问题模拟患者
    assert.equal(await page.locator(".rc-case-row").count(), 1);
    await page.click('[data-action="rc-export-tab"][data-tab="all"]');
    const allRcRows = await page.locator(".rc-case-row").count();
    await page.fill("#rcSearch", "模拟患者");
    assert.equal(await page.evaluate(() => document.activeElement && document.activeElement.id), "rcSearch");
    assert.equal(await page.locator(".rc-case-row").count(), 3);
    await page.fill("#rcSearch", "");
    assert.equal(await page.locator(".rc-case-row").count(), allRcRows);
    await page.click('[data-action="rc-export-tab"][data-tab="unexported"]');
    await page.click('[data-action="rc-case-all"]');
    await page.click("#rcPreviewBtn");
    const all = page.locator('[data-action="rc-export-all"]');
    assert(await all.isDisabled());
    assert(await page.locator('[data-action="rc-export-one"]').isDisabled());
    const assignGroupResp = page.waitForResponse(res => res.url().endsWith("/rectification/assign"));
    await page.locator('[data-change="rc-assign-select"]').selectOption({ label: "张甲" });
    assert.equal((await assignGroupResp).status(), 200);
    const assignFindingResp = page.waitForResponse(res => res.url().endsWith("/rectification/assign"));
    await page.locator('[data-change="rc-assign-finding"]').first().selectOption({ label: "李乙" });
    assert.equal((await assignFindingResp).status(), 200);
    assert.equal(await page.locator(".rc-group-signer").count(), 2);
    assert(await all.isEnabled());
    const downloadEvent = page.waitForEvent("download");
    await all.click();
    const zip = await downloadEvent;
    assert.equal((await fs.readFile(await zip.path())).subarray(0, 2).toString(), "PK");
    await page.locator('[data-action="rc-export-tab"][data-tab="exported"] .rc-tab-count', { hasText: "1" }).waitFor();
    console.log("PASS: unassigned export blocked; assign group, split finding, export ZIP");

    await page.click('[data-nav="cases"]');
    await page.waitForSelector("#homePdfUpload", {state: "attached"});
    await page.click('[data-nav="rectification"]');
    await page.waitForSelector("#rcPreviewBtn");
    assert.equal(await all.count(), 0);
    // 导出完成后病例已自动归类到“已导出”，切到“已导出”重选后验证人工责任人沿用与过期拦截
    await page.click('[data-action="rc-export-tab"][data-tab="exported"]');
    await page.click('[data-action="rc-case-all"]');
    await page.click("#rcPreviewBtn");
    await page.waitForSelector(".rc-group-signer");
    assert.equal(await page.locator(".rc-group-signer").count(), 2);
    assert(await all.isEnabled());
    const status = await page.request.patch(`${base}/api/findings/${fid}`, { data: { status: "dismissed" } });
    assert.equal(status.status(), 200);
    const invalidated = page.waitForResponse(res => res.url().endsWith("/rectification/pdf"));
    await all.click();
    assert.equal((await invalidated).status(), 400);
    await all.waitFor({ state: "detached" });
    assert.deepEqual(errors, []);
    console.log("PASS: navigation clears preview; manual assignments persist; status change rejects stale export");
  } catch (err) {
    console.error(errors, (await page.locator("body").innerText()).slice(-1200));
    throw err;
  } finally {
    await browser.close();
  }
}

test().catch(err => { console.error(err); process.exitCode = 1; });
