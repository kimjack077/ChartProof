import { NextRequest } from "next/server";
import { db } from "@/db";
import { docTemplates, operationLogs } from "@/db/schema";
import { eq } from "drizzle-orm";
import { DEFAULT_OPERATOR_NAME, DEFAULT_WINDOWS_USER, nowIso } from "@/lib/constants";
import { ensureSeeded } from "@/lib/seed-data";

export const dynamic = "force-dynamic";

export async function PATCH(req: NextRequest, context: { params: Promise<{ id: string }> }) {
  await ensureSeeded();
  const { id } = await context.params;
  const tplId = Number(id);
  const body = await req.json();
  const ts = nowIso();
  const operatorName = String(body.operatorName || DEFAULT_OPERATOR_NAME);

  const [tpl] = await db.select().from(docTemplates).where(eq(docTemplates.id, tplId));
  if (!tpl) return Response.json({ error: "模板不存在" }, { status: 404 });

  const nextStatus = String(body.status || tpl.status); // draft / enabled / retired
  if (nextStatus === "enabled") {
    // Only one enabled version per docType (FR-17)
    await db
      .update(docTemplates)
      .set({ status: "retired" })
      .where(eq(docTemplates.docTypeId, tpl.docTypeId));
  }

  const [updated] = await db
    .update(docTemplates)
    .set({
      status: nextStatus,
      name: body.name !== undefined ? String(body.name) : tpl.name,
      layout: body.layout !== undefined ? String(body.layout) : tpl.layout,
      note: body.note !== undefined ? String(body.note) : tpl.note,
    })
    .where(eq(docTemplates.id, tplId))
    .returning();

  await db.insert(operationLogs).values({
    operatorName,
    windowsUser: DEFAULT_WINDOWS_USER,
    operatedAt: ts,
    actionType: "更新模板状态",
    objectType: "文书模板",
    objectId: `${updated.name} (${updated.version})`,
    detailJson: { status: nextStatus },
    result: "成功",
  });

  return Response.json({ ok: true, template: updated });
}
