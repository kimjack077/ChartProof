import { NextRequest } from "next/server";
import { db } from "@/db";
import { caseGroups, documents, operationLogs } from "@/db/schema";
import { desc, eq } from "drizzle-orm";
import { DEFAULT_OPERATOR_NAME, DEFAULT_WINDOWS_USER, nowIso } from "@/lib/constants";
import { ensureSeeded } from "@/lib/seed-data";

export const dynamic = "force-dynamic";

export async function GET() {
  await ensureSeeded();
  const voidCases = await db
    .select()
    .from(caseGroups)
    .where(eq(caseGroups.isVoid, true))
    .orderBy(desc(caseGroups.id));
  const voidDocs = await db
    .select()
    .from(documents)
    .where(eq(documents.isVoid, true))
    .orderBy(desc(documents.id));
  return Response.json({ voidCases, voidDocs });
}

export async function POST(req: NextRequest) {
  await ensureSeeded();
  const body = await req.json();
  const ts = nowIso();
  const operatorName = String(body.operatorName || DEFAULT_OPERATOR_NAME);

  if (body.action === "restore_case") {
    const id = Number(body.id);
    await db.update(caseGroups).set({ isVoid: false, voidReason: "", updatedAt: ts }).where(eq(caseGroups.id, id));
    await db.insert(operationLogs).values({
      operatorName,
      windowsUser: DEFAULT_WINDOWS_USER,
      operatedAt: ts,
      actionType: "恢复患者组",
      objectType: "患者组",
      objectId: String(id),
      detailJson: {},
      result: "成功",
    });
    return Response.json({ ok: true });
  }

  if (body.action === "restore_doc") {
    const id = Number(body.id);
    await db
      .update(documents)
      .set({ isVoid: false, voidReason: "", status: "待处理", updatedAt: ts })
      .where(eq(documents.id, id));
    await db.insert(operationLogs).values({
      operatorName,
      windowsUser: DEFAULT_WINDOWS_USER,
      operatedAt: ts,
      actionType: "恢复文书",
      objectType: "文书",
      objectId: String(id),
      detailJson: {},
      result: "成功",
    });
    return Response.json({ ok: true });
  }

  if (body.action === "purge_case") {
    const id = Number(body.id);
    await db.delete(caseGroups).where(eq(caseGroups.id, id));
    await db.insert(operationLogs).values({
      operatorName,
      windowsUser: DEFAULT_WINDOWS_USER,
      operatedAt: ts,
      actionType: "物理清理患者组",
      objectType: "患者组",
      objectId: String(id),
      detailJson: { note: "二次确认后物理删除" },
      result: "成功",
    });
    return Response.json({ ok: true });
  }

  if (body.action === "purge_doc") {
    const id = Number(body.id);
    await db.delete(documents).where(eq(documents.id, id));
    await db.insert(operationLogs).values({
      operatorName,
      windowsUser: DEFAULT_WINDOWS_USER,
      operatedAt: ts,
      actionType: "物理清理文书",
      objectType: "文书",
      objectId: String(id),
      detailJson: {},
      result: "成功",
    });
    return Response.json({ ok: true });
  }

  return Response.json({ error: "未知操作" }, { status: 400 });
}
