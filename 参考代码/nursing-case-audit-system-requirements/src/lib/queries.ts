import { db } from "@/db";
import { caseGroup, document, docType, issue, reviewItem, caseProfile } from "@/db/schema";
import { and, desc, eq, inArray } from "drizzle-orm";
import { conclude, worst, type CheckState } from "./engine";
import { j } from "./runner";

export type CaseRow = typeof caseGroup.$inferSelect;
export type DocRow = typeof document.$inferSelect;
export type IssueRow = typeof issue.$inferSelect;
export type ReviewRow = typeof reviewItem.$inferSelect;

export function docIssues(d: DocRow, issues: IssueRow[]) {
  return issues.filter((i) => i.documentId === d.id || i.relatedDocumentId === d.id);
}
export function docConclusion(d: DocRow, issues: IssueRow[], reviews: ReviewRow[]) {
  const st = j<CheckState | null>(d.checkStateJson, null);
  const ruleIssues = docIssues(d, issues).filter((i) => i.source === "rule").length;
  const pending = reviews.filter((r) => r.documentId === d.id && r.status === "pending").length;
  return conclude(st, ruleIssues, pending);
}

export async function caseSummaries(opts: { void?: boolean } = {}) {
  const cases = await db.select().from(caseGroup).where(eq(caseGroup.isVoid, !!opts.void)).orderBy(desc(caseGroup.id));
  if (!cases.length) return [];
  const ids = cases.map((c) => c.id);
  const docs = await db.select().from(document).where(and(inArray(document.caseId, ids), eq(document.isVoid, false)));
  const issues = await db.select().from(issue).where(and(inArray(issue.caseId, ids), eq(issue.isVoid, false)));
  const reviews = await db.select().from(reviewItem).where(inArray(reviewItem.caseId, ids));
  const profiles = await db.select().from(caseProfile).where(inArray(caseProfile.caseId, ids));
  return cases.map((c) => {
    const ds = docs.filter((d) => d.caseId === c.id);
    const is = issues.filter((i) => i.caseId === c.id);
    const rs = reviews.filter((r) => r.caseId === c.id);
    const concl = caseConclusion(ds, is, rs);
    return {
      c,
      docCount: ds.length,
      conclusion: concl,
      issueCount: is.length,
      pendingIssues: is.filter((i) => i.status === "pending").length,
      doneIssues: is.filter((i) => i.status !== "pending").length,
      pendingReviews: rs.filter((r) => r.status === "pending").length,
      handledDocs: ds.filter((d) => d.hisModified).length,
      profile: profiles.find((p) => p.caseId === c.id) ?? null,
    };
  });
}

export function caseConclusion(ds: DocRow[], is: IssueRow[], rs: ReviewRow[]) {
  const list = ds.map((d) => docConclusion(d, is, rs));
  const caseIssues = is.filter((i) => i.documentId == null && i.source === "rule").length;
  const caseReviews = rs.filter((r) => r.documentId == null && r.status === "pending").length;
  const ran = list.some((x) => x !== "未校对");
  if (ran) {
    if (caseIssues) list.push("不合格");
    else if (caseReviews) list.push("待人工复核");
  }
  return worst(list);
}

export async function allDocTypes() {
  return db.select().from(docType).orderBy(docType.sortOrder);
}

export const SEV_RANK: Record<string, number> = { 严重: 3, 警告: 2, 提示: 1 };
export const bbox = (s: string) => j<number[] | null>(s, null);
