import { NextRequest } from "next/server";
import { db } from "@/db";
import { dictionaries, operationLogs } from "@/db/schema";
import { asc, eq } from "drizzle-orm";
import { DEFAULT_OPERATOR_NAME, DEFAULT_WINDOWS_USER, nowIso } from "@/lib/constants";
import { ensureSeeded } from "@/lib/seed-data";

export const dynamic = "force-dynamic";

export async function GET(req: NextRequest) {
  await ensureSeeded();
  const format = req.nextUrl.searchParams.get("format");
  const rows = await db.select().from(dictionaries).orderBy(asc(dictionaries.dictType), asc(dictionaries.sortOrder), asc(dictionaries.id));

  if (format === "csv") {
    const lines = ["类别,词条,别名,属性JSON,确认状态,启用,备注"];
    for (const r of rows) {
      lines.push(
        `"${r.dictType}","${r.term}","${(r.aliasesJson ?? []).join(";")}","${JSON.stringify(r.attrsJson ?? {}).replace(/"/g, '""')}","${r.confirmationStatus}","${r.enabled ? "启用" : "停用"}","${r.note}"`
      );
    }
    return new Response("\uFEFF" + lines.join("\n"), {
      headers: {
        "Content-Type": "text/csv; charset=utf-8",
        "Content-Disposition": `attachment; filename="chartproof-dictionaries.csv"`,
      },
    });
  }

  return Response.json({ dictionaries: rows });
}

export async function POST(req: NextRequest) {
  await ensureSeeded();
  const body = await req.json();
  const ts = nowIso();
  const operatorName = String(body.operatorName || DEFAULT_OPERATOR_NAME);

  if (body.action === "import_csv" && Array.isArray(body.rows)) {
    let count = 0;
    for (const r of body.rows as Array<{ dictType: string; term: string; aliases?: string[]; note?: string }>) {
      if (!r.term || !r.dictType) continue;
      await db.insert(dictionaries).values({
        dictType: String(r.dictType),
        term: String(r.term),
        aliasesJson: Array.isArray(r.aliases) ? r.aliases : [],
        attrsJson: {},
        enabled: true,
        confirmationStatus: "待科室确认",
        source: "CSV导入",
        note: String(r.note || ""),
        version: "v1.0",
        updatedBy: operatorName,
        updatedAt: ts,
      });
      count++;
    }
    await db.insert(operationLogs).values({
      operatorName,
      windowsUser: DEFAULT_WINDOWS_USER,
      operatedAt: ts,
      actionType: "CSV导入词典",
      objectType: "词典",
      objectId: `导入 ${count} 条`,
      detailJson: { count },
      result: "成功",
    });
    return Response.json({ ok: true, count });
  }

  const [created] = await db
    .insert(dictionaries)
    .values({
      dictType: String(body.dictType || "术语同义词"),
      term: String(body.term),
      aliasesJson: Array.isArray(body.aliasesJson)
        ? body.aliasesJson
        : String(body.aliasesText || "")
            .split(/[,，;；]/)
            .map((s) => s.trim())
            .filter(Boolean),
      attrsJson: (body.attrsJson as Record<string, unknown>) ?? {},
      enabled: true,
      sortOrder: Number(body.sortOrder || 100),
      confirmationStatus: String(body.confirmationStatus || "待科室确认"),
      source: "人工维护",
      note: String(body.note || ""),
      version: "v1.0",
      updatedBy: operatorName,
      updatedAt: ts,
    })
    .returning();

  await db.insert(operationLogs).values({
    operatorName,
    windowsUser: DEFAULT_WINDOWS_USER,
    operatedAt: ts,
    actionType: "新增词典词条",
    objectType: "词典",
    objectId: `${created.dictType}:${created.term}`,
    detailJson: created,
    result: "成功",
  });

  return Response.json({ ok: true, dictionary: created });
}

export async function PATCH(req: NextRequest) {
  await ensureSeeded();
  const body = await req.json();
  const ts = nowIso();
  const operatorName = String(body.operatorName || DEFAULT_OPERATOR_NAME);
  const id = Number(body.id);

  const [existing] = await db.select().from(dictionaries).where(eq(dictionaries.id, id));
  if (!existing) return Response.json({ error: "词条不存在" }, { status: 404 });

  const nextVerNum = Number(existing.version.replace("v", "")) + 0.1;
  const nextVersion = `v${nextVerNum.toFixed(1)}`;

  const [updated] = await db
    .update(dictionaries)
    .set({
      term: body.term !== undefined ? String(body.term) : existing.term,
      aliasesJson: body.aliasesJson !== undefined ? (body.aliasesJson as string[]) : existing.aliasesJson,
      attrsJson: body.attrsJson !== undefined ? (body.attrsJson as Record<string, unknown>) : existing.attrsJson,
      enabled: body.enabled !== undefined ? Boolean(body.enabled) : existing.enabled,
      confirmationStatus:
        body.confirmationStatus !== undefined ? String(body.confirmationStatus) : existing.confirmationStatus,
      note: body.note !== undefined ? String(body.note) : existing.note,
      version: nextVersion,
      updatedBy: operatorName,
      updatedAt: ts,
    })
    .where(eq(dictionaries.id, id))
    .returning();

  await db.insert(operationLogs).values({
    operatorName,
    windowsUser: DEFAULT_WINDOWS_USER,
    operatedAt: ts,
    actionType: "修改词典词条",
    objectType: "词典",
    objectId: `${updated.dictType}:${updated.term} (${nextVersion})`,
    detailJson: { enabled: updated.enabled, confirmationStatus: updated.confirmationStatus },
    result: "成功",
  });

  return Response.json({ ok: true, dictionary: updated });
}
