// 第三轮复审的真实浏览器回归（由 round3_workflow.py 启动）。
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const path = require("node:path");

const [base, dir, idsJson] = process.argv.slice(2);
const ids = JSON.parse(idsJson);

async function waitText(locator, pattern, timeout = 12000) {
  await locator.filter({ hasText: pattern }).first().waitFor({ state: "visible", timeout });
}

async function test() {
  const browser = await chromium.launch({ headless: true, executablePath: process.env.CHARTPROOF_TEST_BROWSER || undefined });
  const context = await browser.newContext({ acceptDownloads: true, viewport: { width: 1500, height: 950 } });
  const page = await context.newPage();
  page.setDefaultTimeout(12000);
  const errors = [];
  page.on("pageerror", (err) => errors.push(err.message));
  try {
    // 1. 移入从未审核病例的高风险问题：卡片必须是红色高风险，且高风险筛选能找到。
    await page.goto(base);
    await page.waitForSelector(".case-entry");
    const target = page.locator(".case-entry").filter({ hasText: "高风险移入目标" });
    await target.waitFor();
    assert.match(await target.getAttribute("class"), /risk-high/);
    const targetText = await target.innerText();
    assert.match(targetText, /高风险 1 条/);
    assert.match(targetText, /未审核/);
    await page.click(".metric-high");
    assert.equal(await page.locator(".case-entry").filter({ hasText: "高风险移入目标" }).count(), 1);
    await page.click(".metric-all");
    console.log("PASS: moved high pending finding shows as high-risk unreviewed card and appears in high filter");

    // 2. 快速切换病例：延迟病例甲的详情响应，确认它返回时不会覆盖已经打开的病例乙。
    let releaseA;
    const gateA = new Promise((resolve) => { releaseA = resolve; });
    let interceptedA = 0;
    await page.route(new RegExp(`/api/cases/${ids.fastA}$`), async (route) => {
      if (route.request().method() === "GET") {
        interceptedA += 1;
        await gateA;
      }
      await route.continue();
    });
    const requestA = page.waitForRequest((req) => req.method() === "GET" && new RegExp(`/api/cases/${ids.fastA}$`).test(req.url()));
    await page.evaluate((id) => { location.hash = `#/case/${id}`; }, ids.fastA);
    await requestA;
    await page.evaluate((id) => { location.hash = `#/case/${id}`; }, ids.fastB);
    const heading = page.locator(".case-head h1");
    await heading.filter({ hasText: "快速切换乙" }).waitFor();
    assert.doesNotMatch(await heading.innerText(), /快速切换甲/);
    assert.ok(interceptedA >= 1);
    releaseA();
    await page.waitForTimeout(700);
    assert.match(await heading.innerText(), /快速切换乙/);
    assert.doesNotMatch(await heading.innerText(), /快速切换甲/);
    await page.unroute(new RegExp(`/api/cases/${ids.fastA}$`));
    console.log("PASS: delayed detail response from previous case does not overwrite current case");

    // 3. 两个窗口审核不同病例：乙显示排队/取消排队，乙取消只取消自己，不取消正在运行的甲。
    const page1 = await context.newPage();
    const page2 = await context.newPage();
    page1.setDefaultTimeout(12000);
    page2.setDefaultTimeout(12000);
    page1.on("pageerror", (err) => errors.push(err.message));
    page2.on("pageerror", (err) => errors.push(err.message));
    await page1.goto(`${base}/#/case/${ids.queueA}`);
    await page2.goto(`${base}/#/case/${ids.queueB}`);
    await waitText(page1.locator(".case-head h1"), /队列甲患者/);
    await waitText(page2.locator(".case-head h1"), /队列乙患者/);

    const respA = page1.waitForResponse((res) => res.url().endsWith(`/api/cases/${ids.queueA}/audit`) && res.request().method() === "POST");
    await page1.click('[data-action="audit-case"]');
    await waitText(page1.locator("#busyText"), /正在智能审核/);
    await page1.locator("#busyCancel").waitFor({ state: "visible" });
    assert.equal(await page1.locator("#busyCancel").innerText(), "取消审核");

    const respB = page2.waitForResponse((res) => res.url().endsWith(`/api/cases/${ids.queueB}/audit`) && res.request().method() === "POST");
    await page2.click('[data-action="audit-case"]');
    await waitText(page2.locator("#busyText"), /已进入审核队列/);
    await page2.locator("#busyCancel").waitFor({ state: "visible" });
    assert.equal(await page2.locator("#busyCancel").innerText(), "取消排队");

    await page2.click("#busyCancel");
    const resultB = await respB;
    assert.equal(resultB.status(), 200);
    assert.equal((await resultB.json()).cancelled, true);
    await page2.locator("#busy").waitFor({ state: "hidden" });
    await waitText(page2.locator("#toast"), /已取消本次审核/);

    // 此时甲仍在运行，不能被乙的取消影响。
    assert.equal(await page1.locator("#busy").isVisible(), true);
    assert.match(await page1.locator("#busyText").innerText(), /正在智能审核/);
    assert.equal(await page1.locator("#busyCancel").innerText(), "取消审核");
    assert.doesNotMatch(await page1.locator("#toast").innerText(), /已取消/);

    const resultA = await respA;
    assert.equal(resultA.status(), 200);
    const bodyA = await resultA.json();
    assert.ok(bodyA.result, "甲窗口审核应正常完成");
    assert.notEqual(bodyA.cancelled, true);
    await page1.locator("#busy").waitFor({ state: "hidden" });
    await page1.close();
    await page2.close();
    console.log("PASS: queued window shows waiting state; cancelling queue cancels only its own task");

    // 4. 导入第 2 份 PDF 仍在解析时显示 1/2、50% 而非 100%；跳过第一例后显示成功 0、跳过 1、已处理 1/2。
    await page.goto(base);
    await page.waitForSelector("#uploadZone");
    const importResp = page.waitForResponse((res) => res.url().endsWith("/api/import") && res.request().method() === "POST");
    const [chooser] = await Promise.all([page.waitForEvent("filechooser"), page.click("#uploadZone")]);
    await chooser.setFiles([path.join(dir, "import1.pdf"), path.join(dir, "import2.pdf")]);
    await waitText(page.locator("#busyProgressText"), /正在处理第 2\/2 份 PDF（已解析 1\/2，50%）/, 8000);
    const parsingText = await page.locator("#busyProgressText").innerText();
    assert.match(parsingText, /已解析 1\/2，50%/);
    assert.doesNotMatch(parsingText, /100%/);
    assert.equal((await importResp).status(), 200);

    await waitText(page.locator("#busyText"), /正在智能审核第 1\/2 个新病例/);
    await page.locator("#busyCancel").waitFor({ state: "visible" });
    assert.equal(await page.locator("#busyCancel").innerText(), "跳过当前病例");
    await page.click("#busyCancel");
    await waitText(page.locator("#busyProgressText"), /审核队列：第 2\/2 个病例（成功 0，跳过 1，已处理 1\/2，50%）/, 8000);
    const batchText = await page.locator("#busyProgressText").innerText();
    assert.match(batchText, /成功 0/);
    assert.match(batchText, /跳过 1/);
    assert.match(batchText, /已处理 1\/2/);
    await page.locator("#busy").waitFor({ state: "hidden" });
    await page.waitForFunction(() => (document.getElementById("toast")?.textContent || "").includes("新病例审核：审核成功 1 个、跳过 1 个"));
    const imported = (await (await page.request.get(`${base}/api/cases`)).json()).cases;
    assert.ok(imported.some((c) => c.patient_name === "导入进度甲"));
    assert.ok(imported.some((c) => c.patient_name === "导入进度乙"));
    console.log("PASS: parsing progress stays 50% during second PDF; skipped audit counted separately");
    // 切回工作台，确认没有遗留页面错误。
    assert.deepEqual(errors, []);
  } catch (err) {
    console.error(errors, (await page.locator("body").innerText()).slice(-1500));
    throw err;
  } finally {
    await browser.close();
  }
}

test().catch((err) => { console.error(err); process.exitCode = 1; });
