// 由 run_workflow.py 启动，和真实的本地 V8 HTTP 服务交互。
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const path = require("node:path");
const fs = require("node:fs/promises");
const [base, dir, fid] = process.argv.slice(2);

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
    await page.setInputFiles("#homePdfUpload", [0, 1, 2].map(i => path.join(dir, `case${i}.pdf`)));
    for (let index = 1; index <= 2; index++) {
      await page.locator("#busyText").filter({ hasText: `${index}/3` }).waitFor();
      const cancelled = page.waitForResponse(res => res.url().endsWith("/audit") && res.request().postDataJSON().batch_index === index);
      await page.click("#busyCancel");
      assert.equal((await (await cancelled).json()).cancelled, true);
    }
    await page.getByRole("button", { name: "知道了" }).click();
    assert.deepEqual(audits, [1, 2, 3]);
    const cases = (await (await page.request.get(`${base}/api/cases`)).json()).cases;
    assert.deepEqual(cases.filter(c => c.patient_name.startsWith("模拟患者")).map(c => c.last_audit_status).sort(), ["cancelled", "cancelled", "ok"]);
    console.log("PASS: partial coverage; three PDF uploads; skip twice, finish third");

    await page.click('[data-nav="rectification"]');
    await page.click('[data-action="rc-case-all"]');
    await page.click("#rcPreviewBtn");
    const all = page.locator('[data-action="rc-export-all"]');
    assert(await all.isDisabled());
    assert(await page.locator('[data-action="rc-export-one"]').isDisabled());
    await page.locator('[data-change="rc-assign-select"]').selectOption({ label: "张甲" });
    await page.locator('[data-change="rc-assign-finding"]').first().selectOption({ label: "李乙" });
    assert.equal(await page.locator(".rc-group-signer").count(), 2);
    assert(await all.isEnabled());
    const downloadEvent = page.waitForEvent("download");
    await all.click();
    const zip = await downloadEvent;
    assert.equal((await fs.readFile(await zip.path())).subarray(0, 2).toString(), "PK");
    console.log("PASS: unassigned export blocked; assign group, split finding, export ZIP");

    await page.click('[data-nav="cases"]');
    await page.waitForSelector("#homePdfUpload", {state: "attached"});
    await page.click('[data-nav="rectification"]');
    await page.waitForSelector("#rcPreviewBtn");
    assert.equal(await all.count(), 0);
    await page.click("#rcPreviewBtn");
    await page.locator('[data-change="rc-assign-select"]').selectOption({ label: "张甲" });
    const status = await page.request.patch(`${base}/api/findings/${fid}`, { data: { status: "dismissed" } });
    assert.equal(status.status(), 200);
    const invalidated = page.waitForResponse(res => res.url().endsWith("/rectification/pdf"));
    await all.click();
    assert.equal((await invalidated).status(), 400);
    await all.waitFor({ state: "detached" });
    assert.deepEqual(errors, []);
    console.log("PASS: navigation clears preview; status change rejects stale export");
  } catch (err) {
    console.error(errors, (await page.locator("body").innerText()).slice(-1200));
    throw err;
  } finally {
    await browser.close();
  }
}

test().catch(err => { console.error(err); process.exitCode = 1; });
