import { NextRequest } from "next/server";
import { db } from "@/db";
import {
  documents,
  issueActionLogs,
  issues,
  manualCheckRecords,
  operationLogs,
} from "@/db/schema";
import { eq } from "drizzle-orm";
import { DEFAULT_OPERATOR_NAME, DEFAULT_WINDOWS_USER, nowIso } from "@/lib/constants";
import { ensureSeeded } from "@/lib/seed-data";

export const dynamic = "force-dynamic";

export async function PATCH(req: NextRequest, context: { params: Promise<{ id: string }> }) {
  await ensureSeeded();
  const { id } = await context.params;
  const checkId = Number(id);
  const body = await req.json();
  const ts = nowIso();
  const operatorName = String(body.operatorName || DEFAULT_OPERATOR_NAME);

  const [rec] = await db.select().from(manualCheckRecords).where(eq(manualCheckRecords.id, checkId));
  if (!rec) return Response.json({ error: "人工检查项不存在" }, { status: 404 });

  const status = String(body.status || "ok"); // unchecked / ok / issue_found
  const note = body.note !== undefined ? String(body.note) : rec.note;
  let linkedIssueId = rec.issueId;

  if (status === "issue_found" && body.issueDescription) {
    const [doc] = await db.select().from(documents).where(eq(documents.id, rec.documentId));
    const [createdIssue] = await db
      .insert(issues)
      .values({
        caseId: rec.caseId,
        documentId: rec.documentId,
        pageIndex: 1,
        ruleNo: rec.ruleNo,
        ruleVersion: "1.0",
        problemType: rec.problemType || rec.ruleName,
        severity: String(body.severity || "警告"),
        source: "manual",
        originalText: String(body.originalText || ""),
        description: String(body.issueDescription),
        suggestion: String(body.suggestion || "请回HIS核对并补充修正"),
        confirmationStatus: "人工检查登记",
        status: "pending",
        createdAt: ts,
        remark: note,
      })
      .returning();
    linkedIssueId = createdIssue.id;

    await db.insert(issueActionLogs).values({
      issueId: createdIssue.id,
      documentId: rec.documentId,
      action: "人工检查清单登记问题",
      remark: `${doc?.docTypeName ?? ""} - ${createdIssue.description}`,
      operatorName,
      windowsUser: DEFAULT_WINDOWS_USER,
      operatedAt: ts,
    });
  }

  await db
    .update(manualCheckRecords)
    .set({
      status,
      issueId: linkedIssueId,
      operator: status === "unchecked" ? "" : operatorName,
      checkedAt: status === "unchecked" ? "" : ts,
      note,
    })
    .where(eq(manualCheckRecords.id, checkId));

  await db.insert(operationLogs).values({
    operatorName,
    windowsUser: DEFAULT_WINDOWS_USER,
    operatedAt: ts,
    actionType: "人工检查登记",
    objectType: "人工检查项",
    objectId: `${rec.ruleNo}#${checkId}`,
    detailJson: { status, note, linkedIssueId },
    result: "成功",
  });

  return Response.json({ ok: true, issueId: linkedIssueId });
}
