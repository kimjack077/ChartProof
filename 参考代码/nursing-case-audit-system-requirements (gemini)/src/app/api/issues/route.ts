import { NextRequest } from "next/server";
import { db } from "@/db";
import { documents, issueActionLogs, issues, operationLogs } from "@/db/schema";
import { eq, inArray } from "drizzle-orm";
import { DEFAULT_OPERATOR_NAME, DEFAULT_WINDOWS_USER, nowIso } from "@/lib/constants";
import { ensureSeeded } from "@/lib/seed-data";

export const dynamic = "force-dynamic";

export async function POST(req: NextRequest) {
  await ensureSeeded();
  const body = await req.json();
  const ts = nowIso();
  const operatorName = String(body.operatorName || DEFAULT_OPERATOR_NAME);
  const documentId = Number(body.documentId);

  const [doc] = await db.select().from(documents).where(eq(documents.id, documentId));
  if (!doc) return Response.json({ error: "文书不存在" }, { status: 404 });

  const [created] = await db
    .insert(issues)
    .values({
      caseId: doc.caseId,
      documentId,
      pageId: body.pageId ? Number(body.pageId) : null,
      pageIndex: Number(body.pageIndex || 1),
      ruleNo: String(body.ruleNo || "MANUAL"),
      ruleVersion: "1.0",
      problemType: String(body.problemType || "人工登记问题"),
      severity: String(body.severity || "警告"),
      source: "manual",
      originalText: String(body.originalText || ""),
      description: String(body.description || "人工核查发现问题"),
      suggestion: String(body.suggestion || "请回HIS核对并修改"),
      confirmationStatus: "人工登记",
      status: "pending",
      createdAt: ts,
      remark: String(body.remark || ""),
    })
    .returning();

  await db.insert(issueActionLogs).values({
    issueId: created.id,
    documentId,
    action: "人工新增问题",
    remark: created.description,
    operatorName,
    windowsUser: DEFAULT_WINDOWS_USER,
    operatedAt: ts,
  });

  await db.insert(operationLogs).values({
    operatorName,
    windowsUser: DEFAULT_WINDOWS_USER,
    operatedAt: ts,
    actionType: "人工新增问题",
    objectType: "文书",
    objectId: doc.title,
    detailJson: { issueId: created.id, problemType: created.problemType, description: created.description },
    result: "成功",
  });

  return Response.json({ ok: true, issue: created });
}

export async function PATCH(req: NextRequest) {
  await ensureSeeded();
  const body = await req.json();
  const ts = nowIso();
  const operatorName = String(body.operatorName || DEFAULT_OPERATOR_NAME);
  const ids = (body.ids as number[]).map(Number);
  const status = String(body.status); // done / ignored / pending
  const remark = body.remark !== undefined ? String(body.remark) : undefined;

  if (!ids || ids.length === 0) {
    return Response.json({ error: "请选择至少一条问题" }, { status: 400 });
  }

  const targetIssues = await db.select().from(issues).where(inArray(issues.id, ids));
  await db
    .update(issues)
    .set({
      status,
      handledBy: status === "pending" ? "" : operatorName,
      handledAt: status === "pending" ? "" : ts,
      ...(remark !== undefined ? { remark } : {}),
    })
    .where(inArray(issues.id, ids));

  const actionLabel =
    status === "done" ? "批量标记已处理" : status === "ignored" ? "批量标记无需处理" : "批量恢复待处理";

  for (const iss of targetIssues) {
    await db.insert(issueActionLogs).values({
      issueId: iss.id,
      documentId: iss.documentId,
      action: actionLabel,
      remark: remark ?? "",
      operatorName,
      windowsUser: DEFAULT_WINDOWS_USER,
      operatedAt: ts,
    });
  }

  await db.insert(operationLogs).values({
    operatorName,
    windowsUser: DEFAULT_WINDOWS_USER,
    operatedAt: ts,
    actionType: actionLabel,
    objectType: "问题项",
    objectId: ids.join(","),
    detailJson: { count: ids.length, status, remark },
    result: "成功",
  });

  return Response.json({ ok: true, updatedCount: ids.length });
}
