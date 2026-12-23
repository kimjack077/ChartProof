import { NextRequest } from "next/server";
import { db } from "@/db";
import { tasks } from "@/db/schema";
import { desc, eq } from "drizzle-orm";
import { ensureSeeded } from "@/lib/seed-data";
import { runCaseProofread } from "@/lib/rule-engine";
import { DEFAULT_OPERATOR_NAME, nowIso } from "@/lib/constants";

export const dynamic = "force-dynamic";

export async function GET() {
  await ensureSeeded();
  const list = await db.select().from(tasks).orderBy(desc(tasks.id)).limit(200);
  return Response.json({ tasks: list });
}

export async function PATCH(req: NextRequest) {
  await ensureSeeded();
  const body = await req.json();
  const id = Number(body.id);
  const action = String(body.action);
  const ts = nowIso();

  const [t] = await db.select().from(tasks).where(eq(tasks.id, id));
  if (!t) return Response.json({ error: "任务不存在" }, { status: 404 });

  if (action === "cancel") {
    await db
      .update(tasks)
      .set({ cancelRequested: true, status: t.status === "queued" ? "cancelled" : t.status, finishedAt: ts })
      .where(eq(tasks.id, id));
    return Response.json({ ok: true });
  }

  if (action === "retry" && t.caseId) {
    await runCaseProofread(t.caseId, DEFAULT_OPERATOR_NAME);
    await db
      .update(tasks)
      .set({ status: "completed", progress: 100, finishedAt: ts, errorMessage: "" })
      .where(eq(tasks.id, id));
    return Response.json({ ok: true });
  }

  return Response.json({ error: "未知操作" }, { status: 400 });
}
