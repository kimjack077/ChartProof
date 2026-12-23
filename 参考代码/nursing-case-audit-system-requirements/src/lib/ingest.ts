import fs from "node:fs";
import path from "node:path";
import { imageSize } from "image-size";
import { getDocumentProxy } from "unpdf";
import { db } from "@/db";
import { document, documentPage, documentSourceHistory, docType, ocrBlock } from "@/db/schema";
import { eq } from "drizzle-orm";
import { dataDir, ensureDir, getActor, getGeneral, logOp, nowIso } from "./core";
import { judgeTextLayer, suggestDocType } from "./engine";

export type ImportResult = { name: string; ok: boolean; message: string; docId?: number };
type Line = { text: string; bbox: number[] | null; conf: number | null };

const safe = (n: string) => n.replace(/[\\/:*?"<>|]/g, "_");
const IMG_EXT = [".jpg", ".jpeg", ".png"];

async function pdfPages(buf: Buffer): Promise<{ width: number; height: number; lines: Line[] }[]> {
  const pdf = await getDocumentProxy(new Uint8Array(buf));
  const out: { width: number; height: number; lines: Line[] }[] = [];
  for (let p = 1; p <= pdf.numPages; p++) {
    const page = await pdf.getPage(p);
    const vp = page.getViewport({ scale: 1 });
    const tc = await page.getTextContent();
    const items = (tc.items as any[])
      .filter((i) => typeof i.str === "string" && i.str.trim() !== "")
      .map((i) => ({ s: i.str as string, x: i.transform[4] as number, y: i.transform[5] as number, w: (i.width as number) || 0, h: Math.abs((i.height as number) || i.transform[3] || 10) }));
    items.sort((a, b) => b.y - a.y || a.x - b.x);
    const rows: (typeof items)[] = [];
    for (const it of items) {
      const row = rows.find((r) => Math.abs(r[0].y - it.y) <= Math.max(2, it.h * 0.5));
      if (row) row.push(it);
      else rows.push([it]);
    }
    const lines: Line[] = rows.map((r) => {
      r.sort((a, b) => a.x - b.x);
      let text = "";
      let prevEnd = r[0].x;
      for (const it of r) {
        if (text && it.x - prevEnd > it.h * 0.4) text += " ";
        text += it.s;
        prevEnd = it.x + it.w;
      }
      const x1 = Math.min(...r.map((i) => i.x));
      const x2 = Math.max(...r.map((i) => i.x + i.w));
      const y1 = Math.max(...r.map((i) => i.y + i.h));
      const y2 = Math.min(...r.map((i) => i.y));
      const cl = (v: number) => Math.max(0, Math.min(1, v));
      return { text: text.trim(), bbox: [cl(x1 / vp.width), cl(1 - y1 / vp.height), cl(x2 / vp.width), cl(1 - y2 / vp.height)], conf: null };
    });
    lines.sort((a, b) => a.bbox![1] - b.bbox![1]);
    out.push({ width: vp.width, height: vp.height, lines });
  }
  return out;
}

async function addBlocks(pageId: number, docId: number, lines: Line[], source: string) {
  if (!lines.length) return;
  await db.insert(ocrBlock).values(
    lines.map((l, i) => ({ pageId, documentId: docId, blockIndex: i, text: l.text, originalText: l.text, confidence: l.conf, bboxJson: l.bbox ? JSON.stringify(l.bbox) : "", source })),
  );
}

export function syntheticBboxes(lines: string[]): (number[] | null)[] {
  const n = Math.max(lines.length, 1);
  return lines.map((_, i) => [0.05, 0.04 + (i / n) * 0.92, 0.95, 0.04 + ((i + 0.85) / n) * 0.92]);
}

async function suggestTypeId(name: string, head: string) {
  const types = await db.select().from(docType);
  const code = suggestDocType(name, head, types.map((t) => ({ code: t.code, name: t.name })));
  return code ? types.find((t) => t.code === code)!.id : null;
}

export async function importPdf(caseId: number, name: string, buf: Buffer, docTypeId?: number | null): Promise<ImportResult> {
  const g = await getGeneral();
  const actor = await getActor();
  if (buf.length === 0) return { name, ok: false, message: "文件为空，请重新导出" };
  if (buf.length > g.maxFileMb * 1024 * 1024) return { name, ok: false, message: `文件超过 ${g.maxFileMb} MB 上限，请拆分后导入` };
  let pages;
  try {
    pages = await pdfPages(buf);
  } catch (e) {
    const m = String((e as Error).message ?? e);
    return { name, ok: false, message: /password|encrypt/i.test(m) ? "PDF 已加密，请解除加密后重新导出" : `PDF 损坏或无法解析（${m.slice(0, 60)}），请重新导出` };
  }
  if (!pages.length) return { name, ok: false, message: "PDF 没有页面" };
  const now = nowIso();
  const head = pages[0].lines.slice(0, 6).map((l) => l.text).join(" ");
  const typeId = docTypeId ?? (await suggestTypeId(name, head));
  const [doc] = await db
    .insert(document)
    .values({ caseId, docTypeId: typeId, title: name.replace(/\.pdf$/i, ""), sourceType: "pdf", pageCount: pages.length, importUser: actor.name, importTime: now, updatedAt: now })
    .returning();
  const rel = path.join("originals", String(caseId), String(doc.id), safe(name));
  ensureDir(path.join(dataDir(), path.dirname(rel)));
  fs.writeFileSync(path.join(dataDir(), rel), buf, { mode: 0o444 });
  await db.update(document).set({ sourcePath: rel }).where(eq(document.id, doc.id));
  await db.insert(documentSourceHistory).values({ documentId: doc.id, versionNo: 1, sourcePath: rel, importUser: actor.name, importTime: now, note: "首次导入" });
  const diag: string[] = [];
  for (const [i, p] of pages.entries()) {
    const text = p.lines.map((l) => l.text).join("");
    const j = judgeTextLayer(text);
    const direct = j.status === "ok";
    const [pg] = await db
      .insert(documentPage)
      .values({
        documentId: doc.id, pageIndex: i + 1, originalName: name, originalPageNo: i + 1, width: p.width, height: p.height,
        isTextPdf: direct, textLayerStatus: j.status, pipeline: direct ? "text_pdf" : "ocr", ocrStatus: direct ? "done" : "pending",
        diagnosis: direct ? `直接提取文本层：${j.reason}` : `${j.reason}；需转图片识别（本构建未内置离线 OCR，请手工录入或使用多模态辅助）`,
      })
      .returning();
    if (direct) await addBlocks(pg.id, doc.id, p.lines, "text_pdf");
    diag.push(`第${i + 1}页：${direct ? "直接提取" : "转OCR（" + j.reason + "）"}`);
  }
  await db.update(document).set({ diagnosisNote: diag.join("；") }).where(eq(document.id, doc.id));
  await logOp("导入", "document", doc.id, `${name}，${pages.length} 页，${typeId ? "已建议文书类型" : "未分类"}`);
  return { name, ok: true, message: `${pages.length} 页：${diag.filter((d) => d.includes("直接")).length} 页直接提取，${diag.filter((d) => d.includes("OCR")).length} 页待识别`, docId: doc.id };
}

function imageCheck(name: string, buf: Buffer): { ok: true; w: number; h: number; warn: string } | { ok: false; message: string } {
  const ext = path.extname(name).toLowerCase();
  if (ext === ".heic" || ext === ".heif") return { ok: false, message: "HEIC 解码组件未随本构建提供，请先转为 JPG/PNG 后导入" };
  if (!IMG_EXT.includes(ext)) return { ok: false, message: `不支持 ${ext || "该"} 格式，请转换为 PDF/JPG/PNG 后导入` };
  if (buf.length === 0) return { ok: false, message: "文件为空" };
  try {
    const s = imageSize(buf);
    const w = s.width ?? 0;
    const h = s.height ?? 0;
    if (!w || !h) throw new Error("size");
    return { ok: true, w, h, warn: Math.min(w, h) < 800 ? "分辨率偏低（短边小于 800 像素），识别质量可能受影响" : "" };
  } catch {
    return { ok: false, message: "图片无法解码，请转为 JPG/PNG 后重新导入" };
  }
}

export async function importImages(caseId: number, files: { name: string; buf: Buffer }[], merge: boolean, docTypeId?: number | null): Promise<ImportResult[]> {
  const g = await getGeneral();
  const actor = await getActor();
  const results: ImportResult[] = [];
  const good: { name: string; buf: Buffer; w: number; h: number; warn: string }[] = [];
  for (const f of files) {
    if (f.buf.length > g.maxFileMb * 1024 * 1024) {
      results.push({ name: f.name, ok: false, message: `文件超过 ${g.maxFileMb} MB 上限` });
      continue;
    }
    const c = imageCheck(f.name, f.buf);
    if (!c.ok) results.push({ name: f.name, ok: false, message: c.message });
    else good.push({ ...f, w: c.w, h: c.h, warn: c.warn });
  }
  if (!good.length) return results;
  good.sort((a, b) => a.name.localeCompare(b.name, "zh"));
  const groups = merge ? [good] : good.map((x) => [x]);
  for (const grp of groups) {
    const now = nowIso();
    const title = grp.length > 1 ? `${grp[0].name.replace(/\.\w+$/, "")} 等${grp.length}张照片` : grp[0].name.replace(/\.\w+$/, "");
    const typeId = docTypeId ?? (await suggestTypeId(grp[0].name, ""));
    const [doc] = await db
      .insert(document)
      .values({ caseId, docTypeId: typeId, title, sourceType: "photo_set", pageCount: grp.length, importUser: actor.name, importTime: now, updatedAt: now })
      .returning();
    const dirRel = path.join("originals", String(caseId), String(doc.id));
    ensureDir(path.join(dataDir(), dirRel));
    for (const [i, f] of grp.entries()) {
      const rel = path.join(dirRel, `${String(i + 1).padStart(2, "0")}_${safe(f.name)}`);
      fs.writeFileSync(path.join(dataDir(), rel), f.buf, { mode: 0o444 });
      await db.insert(documentPage).values({
        documentId: doc.id, pageIndex: i + 1, imagePath: rel, originalName: f.name, width: f.w, height: f.h, pipeline: "ocr", ocrStatus: "pending", textLayerStatus: "none",
        qualityFlags: f.warn, diagnosis: `照片/图片页，需 OCR。${f.warn ? f.warn + "。" : ""}本构建未内置离线 OCR，请手工录入文字或使用多模态辅助`,
      });
      results.push({ name: f.name, ok: true, message: f.warn || "导入成功", docId: doc.id });
    }
    await db.update(document).set({ sourcePath: dirRel }).where(eq(document.id, doc.id));
    await logOp("导入", "document", doc.id, `${grp.length} 张照片 → ${title}`);
  }
  return results;
}

export async function createTextDocument(caseId: number, title: string, text: string, docTypeId: number | null, opts: { source?: string } = {}) {
  const actor = await getActor();
  const now = nowIso();
  const lines = text.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
  const boxes = syntheticBboxes(lines);
  const [doc] = await db
    .insert(document)
    .values({ caseId, docTypeId, title, sourceType: "text", pageCount: 1, importUser: actor.name, importTime: now, updatedAt: now, diagnosisNote: "手工录入/粘贴文本文书" })
    .returning();
  const [pg] = await db
    .insert(documentPage)
    .values({ documentId: doc.id, pageIndex: 1, pipeline: "manual", textLayerStatus: "manual", ocrStatus: "done", diagnosis: "手工录入/粘贴文本", width: 595, height: 842 })
    .returning();
  await addBlocks(pg.id, doc.id, lines.map((t, i) => ({ text: t, bbox: boxes[i], conf: null })), opts.source ?? "manual");
  await logOp("导入", "document", doc.id, `文本文书：${title}`);
  return doc;
}

// 手工转录/重新录入某页文字（替换该页全部文字块）
export async function replacePageText(pageId: number, text: string) {
  const [pg] = await db.select().from(documentPage).where(eq(documentPage.id, pageId));
  if (!pg) throw new Error("页面不存在");
  const actor = await getActor();
  const lines = text.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
  const boxes = syntheticBboxes(lines);
  await db.delete(ocrBlock).where(eq(ocrBlock.pageId, pageId));
  if (lines.length)
    await db.insert(ocrBlock).values(
      lines.map((t, i) => ({ pageId, documentId: pg.documentId, blockIndex: i, text: t, originalText: t, confidence: null, bboxJson: JSON.stringify(boxes[i]), source: "manual", correctedBy: actor.name, correctedAt: nowIso() })),
    );
  await db.update(documentPage).set({ pipeline: pg.isTextPdf ? pg.pipeline : "manual", ocrStatus: lines.length ? "done" : "pending", textLayerStatus: pg.isTextPdf ? pg.textLayerStatus : "manual", diagnosis: "已手工录入文字" }).where(eq(documentPage.id, pageId));
  await logOp("识别校正", "page", pageId, `手工录入 ${lines.length} 行文字`);
}
