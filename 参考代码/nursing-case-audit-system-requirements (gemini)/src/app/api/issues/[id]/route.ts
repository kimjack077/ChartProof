import { NextRequest } from "next/server";
import { db } from "@/db";
import { issueActionLogs, issues, operationLogs } from "@/db/schema";
import { eq } from "drizzle-orm";
import { DEFAULT_OPERATOR_NAME, DEFAULT_WINDOWS_USER, nowIso } from "@/lib/constants";
import { ensureSeeded } from "@/lib/seed-data";

export const dynamic = "force-dynamic";

export async function PATCH(req: NextRequest, context: { params: Promise<{ id: string }> }) {
  await ensureSeeded();
  const { id } = await context.params;
  const issueId = Number(id);
  const body = await req.json();
  const ts = nowIso();
  const operatorName = String(body.operatorName || DEFAULT_OPERATOR_NAME);

  const [iss] = await db.select().from(issues).where(eq(issues.id, issueId));
  if (!iss) return Response.json({ error: "问题项不存在" }, { status: 404 });

  const status = body.status !== undefined ? String(body.status) : iss.status;
  const remark = body.remark !== undefined ? String(body.remark) : iss.remark;

  await db
    .update(issues)
    .set({
      status,
      remark,
      handledBy: status === "pending" ? "" : operatorName,
      handledAt: status === "pending" ? "" : ts,
    })
    .where(eq(issues.id, issueId));

  const actionLabel =
    status === "done"
      ? "标记已处理"
      : status === "ignored"
      ? "标记无需处理（误报）"
      : "更新备注/恢复待处理";

  await db.insert(issueActionLogs).values({
    issueId,
    documentId: iss.documentId,
    action: actionLabel,
    remark,
    operatorName,
    windowsUser: DEFAULT_WINDOWS_USER,
    operatedAt: ts,
  });

  await db.insert(operationLogs).values({
    operatorName,
    windowsUser: DEFAULT_WINDOWS_USER,
    operatedAt: ts,
    actionType: actionLabel,
    objectType: "问题项",
    objectId: `${iss.ruleNo}#${issueId}`,
    detailJson: { status, remark },
    result: "成功",
  });

  return Response.json({ ok: true });
}
