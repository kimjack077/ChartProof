import { NextRequest } from "next/server";
import { db } from "@/db";
import { aiCalls, operationLogs } from "@/db/schema";
import { desc } from "drizzle-orm";
import { DEFAULT_OPERATOR_NAME, DEFAULT_WINDOWS_USER, nowIso } from "@/lib/constants";
import { ensureSeeded } from "@/lib/seed-data";

export const dynamic = "force-dynamic";

export async function GET(req: NextRequest) {
  await ensureSeeded();
  const actionFilter = req.nextUrl.searchParams.get("actionType") || "";
  const operatorFilter = req.nextUrl.searchParams.get("operator") || "";

  const logs = await db.select().from(operationLogs).orderBy(desc(operationLogs.id)).limit(300);
  const calls = await db.select().from(aiCalls).orderBy(desc(aiCalls.id)).limit(100);

  const filtered = logs.filter((l) => {
    if (actionFilter && !l.actionType.includes(actionFilter)) return false;
    if (operatorFilter && !l.operatorName.includes(operatorFilter) && !l.windowsUser.includes(operatorFilter)) return false;
    return true;
  });

  return Response.json({ logs: filtered, aiCalls: calls });
}

// Record print audit logs (FR-35) — Note: NO delete endpoint per FR-40
export async function POST(req: NextRequest) {
  await ensureSeeded();
  const body = await req.json();
  const ts = nowIso();
  const operatorName = String(body.operatorName || DEFAULT_OPERATOR_NAME);

  await db.insert(operationLogs).values({
    operatorName,
    windowsUser: DEFAULT_WINDOWS_USER,
    operatedAt: ts,
    actionType: String(body.actionType || "打印清单"),
    objectType: String(body.objectType || "清单"),
    objectId: String(body.objectId || ""),
    detailJson: (body.detailJson as Record<string, unknown>) ?? {},
    result: "成功",
  });

  return Response.json({ ok: true });
}
