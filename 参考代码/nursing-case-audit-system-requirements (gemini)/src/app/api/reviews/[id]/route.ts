import { NextRequest } from "next/server";
import { db } from "@/db";
import { issueActionLogs, operationLogs, reviewItems } from "@/db/schema";
import { eq } from "drizzle-orm";
import { DEFAULT_OPERATOR_NAME, DEFAULT_WINDOWS_USER, nowIso } from "@/lib/constants";
import { recalculateCaseConclusions } from "@/lib/rule-engine";
import { ensureSeeded } from "@/lib/seed-data";

export const dynamic = "force-dynamic";

export async function PATCH(req: NextRequest, context: { params: Promise<{ id: string }> }) {
  await ensureSeeded();
  const { id } = await context.params;
  const reviewId = Number(id);
  const body = await req.json();
  const ts = nowIso();
  const operatorName = String(body.operatorName || DEFAULT_OPERATOR_NAME);

  const [rev] = await db.select().from(reviewItems).where(eq(reviewItems.id, reviewId));
  if (!rev) return Response.json({ error: "复核项不存在" }, { status: 404 });

  const status = String(body.status || "verified"); // verified / corrected / pending
  const note = body.note !== undefined ? String(body.note) : rev.note;

  await db
    .update(reviewItems)
    .set({
      status,
      note,
      resolvedBy: status === "pending" ? "" : operatorName,
      resolvedAt: status === "pending" ? "" : ts,
    })
    .where(eq(reviewItems.id, reviewId));

  if (rev.documentId) {
    await db.insert(issueActionLogs).values({
      documentId: rev.documentId,
      action: status === "verified" ? "复核项核实通过" : status === "corrected" ? "复核项已修正" : "复核项恢复待核",
      remark: note || rev.description,
      operatorName,
      windowsUser: DEFAULT_WINDOWS_USER,
      operatedAt: ts,
    });
  }

  await db.insert(operationLogs).values({
    operatorName,
    windowsUser: DEFAULT_WINDOWS_USER,
    operatedAt: ts,
    actionType: "复核项处理",
    objectType: "复核项",
    objectId: `${rev.ruleNo}#${reviewId}`,
    detailJson: { status, note },
    result: "成功",
  });

  const conclusion = await recalculateCaseConclusions(rev.caseId);
  return Response.json({ ok: true, conclusion });
}
