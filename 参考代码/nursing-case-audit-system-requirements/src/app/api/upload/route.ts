import { NextRequest } from "next/server";
import { db } from "@/db";
import { caseGroup } from "@/db/schema";
import { eq } from "drizzle-orm";
import { getActor, logOp, nowIso } from "@/lib/core";
import { importImages, importPdf, type ImportResult } from "@/lib/ingest";
import { ensureSeed } from "@/lib/seed";

export const dynamic = "force-dynamic";
export const maxDuration = 300;

export async function POST(req: NextRequest) {
  await ensureSeed();
  const form = await req.formData();
  let caseId = Number(form.get("caseId") || 0);
  const merge = form.get("merge") === "1";
  const files = form.getAll("files").filter((f): f is File => f instanceof File);
  if (!files.length) return Response.json({ ok: false, results: [{ name: "", ok: false, message: "没有收到文件" }] }, { status: 400 });
  if (!caseId) {
    const a = await getActor();
    const now = nowIso();
    const [row] = await db
      .insert(caseGroup)
      .values({ caseCode: "TMP", patientName: String(form.get("groupName") ?? ""), createdBy: a.name, createdAt: now, updatedAt: now })
      .returning();
    const code = `P${now.slice(0, 10).replace(/-/g, "")}-${String(row.id).padStart(4, "0")}`;
    await db.update(caseGroup).set({ caseCode: code }).where(eq(caseGroup.id, row.id));
    await logOp("新建患者组", "case", row.id, `${code}（导入时自动创建）`);
    caseId = row.id;
  }
  const results: ImportResult[] = [];
  const images: { name: string; buf: Buffer }[] = [];
  for (const f of files) {
    const buf = Buffer.from(await f.arrayBuffer());
    if (/\.pdf$/i.test(f.name)) {
      try {
        results.push(await importPdf(caseId, f.name, buf));
      } catch (e) {
        results.push({ name: f.name, ok: false, message: `导入失败：${(e as Error).message}` });
      }
    } else images.push({ name: f.name, buf });
  }
  if (images.length) {
    try {
      results.push(...(await importImages(caseId, images, merge)));
    } catch (e) {
      images.forEach((i) => results.push({ name: i.name, ok: false, message: `导入失败：${(e as Error).message}` }));
    }
  }
  return Response.json({ ok: results.every((r) => r.ok), caseId, results });
}
