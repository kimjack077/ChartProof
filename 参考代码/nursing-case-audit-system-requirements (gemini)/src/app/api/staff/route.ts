import { NextRequest } from "next/server";
import { db } from "@/db";
import { operationLogs, staffRoster } from "@/db/schema";
import { asc, eq } from "drizzle-orm";
import { DEFAULT_OPERATOR_NAME, DEFAULT_WINDOWS_USER, nowIso } from "@/lib/constants";
import { ensureSeeded } from "@/lib/seed-data";

export const dynamic = "force-dynamic";

export async function GET(req: NextRequest) {
  await ensureSeeded();
  const format = req.nextUrl.searchParams.get("format");
  const rows = await db.select().from(staffRoster).orderBy(asc(staffRoster.staffNo));

  if (format === "csv") {
    const lines = ["姓名,工号,岗位类别,状态,备注"];
    for (const s of rows) {
      lines.push(`"${s.name}","${s.staffNo}","${s.role}","${s.enabled ? "启用" : "停用"}","${s.note}"`);
    }
    return new Response("\uFEFF" + lines.join("\n"), {
      headers: {
        "Content-Type": "text/csv; charset=utf-8",
        "Content-Disposition": `attachment; filename="chartproof-staff-roster.csv"`,
      },
    });
  }

  return Response.json({ staff: rows });
}

export async function POST(req: NextRequest) {
  await ensureSeeded();
  const body = await req.json();
  const ts = nowIso();
  const operatorName = String(body.operatorName || DEFAULT_OPERATOR_NAME);

  if (body.action === "seed_sample_staff") {
    const samples = [
      { name: "李护师", staffNo: "1024", role: "护士", note: "产房助产士（示例名册）" },
      { name: "王护师", staffNo: "1025", role: "护士", note: "产房护理组（示例名册）" },
      { name: "张护师", staffNo: "1026", role: "护士", note: "产房质控员（示例名册）" },
      { name: "陈医师", staffNo: "2008", role: "医师", note: "产科值班医师（示例名册）" },
    ];
    for (const s of samples) {
      await db
        .insert(staffRoster)
        .values({ ...s, enabled: true, updatedAt: ts })
        .onConflictDoNothing({ target: staffRoster.staffNo });
    }
    await db.insert(operationLogs).values({
      operatorName,
      windowsUser: DEFAULT_WINDOWS_USER,
      operatedAt: ts,
      actionType: "导入示例人员名册",
      objectType: "人员名册",
      objectId: "SAMPLE-4",
      detailJson: { count: samples.length },
      result: "成功",
    });
    return Response.json({ ok: true });
  }

  if (body.action === "import_csv" && Array.isArray(body.rows)) {
    let count = 0;
    for (const r of body.rows as Array<{ name: string; staffNo: string; role?: string; note?: string }>) {
      if (!r.name || !r.staffNo) continue;
      await db
        .insert(staffRoster)
        .values({
          name: String(r.name),
          staffNo: String(r.staffNo),
          role: String(r.role || "护士"),
          enabled: true,
          note: String(r.note || ""),
          updatedAt: ts,
        })
        .onConflictDoNothing({ target: staffRoster.staffNo });
      count++;
    }
    return Response.json({ ok: true, count });
  }

  const [created] = await db
    .insert(staffRoster)
    .values({
      name: String(body.name),
      staffNo: String(body.staffNo),
      role: String(body.role || "护士"),
      enabled: true,
      note: String(body.note || ""),
      updatedAt: ts,
    })
    .returning();

  await db.insert(operationLogs).values({
    operatorName,
    windowsUser: DEFAULT_WINDOWS_USER,
    operatedAt: ts,
    actionType: "新增人员名册",
    objectType: "人员名册",
    objectId: `${created.staffNo}-${created.name}`,
    detailJson: created,
    result: "成功",
  });

  return Response.json({ ok: true, staff: created });
}

export async function PATCH(req: NextRequest) {
  await ensureSeeded();
  const body = await req.json();
  const ts = nowIso();
  const id = Number(body.id);
  const operatorName = String(body.operatorName || DEFAULT_OPERATOR_NAME);

  const [existing] = await db.select().from(staffRoster).where(eq(staffRoster.id, id));
  if (!existing) return Response.json({ error: "人员记录不存在" }, { status: 404 });

  const [updated] = await db
    .update(staffRoster)
    .set({
      name: body.name !== undefined ? String(body.name) : existing.name,
      staffNo: body.staffNo !== undefined ? String(body.staffNo) : existing.staffNo,
      role: body.role !== undefined ? String(body.role) : existing.role,
      enabled: body.enabled !== undefined ? Boolean(body.enabled) : existing.enabled,
      note: body.note !== undefined ? String(body.note) : existing.note,
      updatedAt: ts,
    })
    .where(eq(staffRoster.id, id))
    .returning();

  await db.insert(operationLogs).values({
    operatorName,
    windowsUser: DEFAULT_WINDOWS_USER,
    operatedAt: ts,
    actionType: "修改人员名册",
    objectType: "人员名册",
    objectId: `${updated.staffNo}-${updated.name}`,
    detailJson: updated,
    result: "成功",
  });

  return Response.json({ ok: true, staff: updated });
}
