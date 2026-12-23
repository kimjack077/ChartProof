import fs from "node:fs";
import path from "node:path";
import { NextRequest } from "next/server";
import { and, eq } from "drizzle-orm";
import { db } from "@/db";
import { document, documentPage } from "@/db/schema";
import { dataDir } from "@/lib/core";

export const dynamic = "force-dynamic";

// 原始文件只读：图片页返回图片；?pdf=1 返回原始 PDF
export async function GET(req: NextRequest, ctx: { params: Promise<{ docId: string; page: string }> }) {
  const { docId, page } = await ctx.params;
  const [doc] = await db.select().from(document).where(eq(document.id, Number(docId)));
  if (!doc) return new Response("not found", { status: 404 });
  let rel = "";
  if (req.nextUrl.searchParams.get("pdf") === "1") rel = doc.sourceType === "pdf" ? doc.sourcePath : "";
  else {
    const [p] = await db.select().from(documentPage).where(and(eq(documentPage.documentId, doc.id), eq(documentPage.pageIndex, Number(page))));
    rel = p?.imagePath ?? "";
  }
  if (!rel) return new Response("no file", { status: 404 });
  const full = path.resolve(dataDir(), rel);
  if (!full.startsWith(path.resolve(dataDir())) || !fs.existsSync(full)) return new Response("missing", { status: 404 });
  const ext = path.extname(full).toLowerCase();
  const type = ext === ".pdf" ? "application/pdf" : ext === ".png" ? "image/png" : "image/jpeg";
  return new Response(new Uint8Array(fs.readFileSync(full)), { headers: { "Content-Type": type, "Cache-Control": "private, max-age=60" } });
}
