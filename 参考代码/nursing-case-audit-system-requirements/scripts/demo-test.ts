import "dotenv/config";
import { db } from "../src/db";
import { caseGroup, caseProfile, docType, issue, reviewItem, ruleRun } from "../src/db/schema";
import { eq } from "drizzle-orm";
import { createTextDocument } from "../src/lib/ingest";
import { runCase } from "../src/lib/runner";
import { DEMO_DOCS, DEMO_PROFILE } from "../src/lib/seed-data";
import { nowIso } from "../src/lib/core";
(async () => {
  const now = nowIso();
  const fmtD = (d: Date) => d.toISOString().slice(0, 10);
  const base = new Date(Date.now() - 86400000);
  const d1 = fmtD(base), d2 = fmtD(new Date(base.getTime() + 86400000)), edd = fmtD(new Date(base.getTime() + 9 * 86400000)), edd2 = fmtD(new Date(base.getTime() + 11 * 86400000));
  const [row] = await db.insert(caseGroup).values({ caseCode: "SCRIPT-TEST", patientName: "张小红", inpatientNo: "ZY20261201", bedNo: "12", createdAt: now, updatedAt: now }).returning();
  await db.insert(caseProfile).values({ caseId: row.id, ...DEMO_PROFILE, updatedAt: now });
  const types = await db.select().from(docType);
  for (const d of DEMO_DOCS) {
    const text = d.text.replaceAll("{D1}", d1).replaceAll("{D2}", d2).replaceAll("{EDD2}", edd2).replaceAll("{EDD}", edd);
    await createTextDocument(row.id, d.title, text, types.find((t) => t.code === d.code)!.id);
  }
  await runCase(row.id);
  const is = await db.select().from(issue).where(eq(issue.caseId, row.id));
  console.log("ISSUES", is.length);
  for (const i of is) console.log(" -", i.ruleNo, i.severity, i.description.slice(0, 90));
  const rs = await db.select().from(reviewItem).where(eq(reviewItem.caseId, row.id));
  console.log("REVIEWS", rs.length);
  for (const r of rs) console.log(" -", r.source, r.ruleNo, r.description.slice(0, 90));
  const runs = await db.select().from(ruleRun).where(eq(ruleRun.caseId, row.id));
  console.log("ERRORS", runs.filter((r) => r.status === "error").map((r) => r.ruleNo + ":" + r.reason));
  console.log("RUN STATUS", Object.entries(runs.reduce((a: any, r) => ((a[r.status] = (a[r.status] ?? 0) + 1), a), {})));
  console.log("CASE", row.id);
  process.exit(0);
})();
