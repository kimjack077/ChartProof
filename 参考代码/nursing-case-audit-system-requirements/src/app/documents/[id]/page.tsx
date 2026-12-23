import Link from "next/link";
import { notFound } from "next/navigation";
import { and, asc, eq } from "drizzle-orm";
import { db } from "@/db";
import { caseGroup, docType, document, documentPage, fieldValue, issue, ocrBlock, reviewItem } from "@/db/schema";
import { PageViewer } from "@/components/client";
import { Flash, Severity, sp1 } from "@/components/ui";
import { aiMultimodalAction, aiSemanticAction } from "@/lib/actions-admin";
import { confirmAiBlocks, saveBlock, saveFieldValue, savePageText } from "@/lib/actions-case";
import { getLlm } from "@/lib/core";
import { bbox } from "@/lib/queries";

export const dynamic = "force-dynamic";

export default async function DocPage({ params, searchParams }: { params: Promise<{ id: string }>; searchParams: Promise<Record<string, string | string[] | undefined>> }) {
  const { id: ids } = await params;
  const sp = await searchParams;
  const id = Number(ids);
  const [doc] = await db.select().from(document).where(eq(document.id, id));
  if (!doc) notFound();
  const [cs] = await db.select().from(caseGroup).where(eq(caseGroup.id, doc.caseId));
  const siblings = await db.select().from(document).where(and(eq(document.caseId, doc.caseId), eq(document.isVoid, false))).orderBy(document.id);
  const pages = await db.select().from(documentPage).where(eq(documentPage.documentId, id)).orderBy(asc(documentPage.pageIndex));
  const pageNo = Number(sp1(sp.page) ?? 1) || 1;
  const page = pages.find((p) => p.pageIndex === pageNo) ?? pages[0];
  const allBlocks = await db.select().from(ocrBlock).where(eq(ocrBlock.documentId, id)).orderBy(ocrBlock.pageId, ocrBlock.blockIndex);
  const blocks = page ? allBlocks.filter((b) => b.pageId === page.id) : [];
  const [dt] = doc.docTypeId ? await db.select().from(docType).where(eq(docType.id, doc.docTypeId)) : [];
  const fields = await db.select().from(fieldValue).where(eq(fieldValue.documentId, id));
  const issues = (await db.select().from(issue).where(and(eq(issue.caseId, doc.caseId), eq(issue.isVoid, false)))).filter((i) => i.documentId === id || i.relatedDocumentId === id);
  const reviews = (await db.select().from(reviewItem).where(and(eq(reviewItem.documentId, id), eq(reviewItem.status, "pending"))));
  const llm = await getLlm();
  const focus = Number(sp1(sp.focus) ?? 0) || null;
  const q = (sp1(sp.q) ?? "").trim();
  const hits = q ? allBlocks.filter((b) => b.text.includes(q)) : [];
  const back = `/documents/${id}?page=${page?.pageIndex ?? 1}`;
  const isImage = !!page?.imagePath;
  const pageIdx = new Map(pages.map((p) => [p.id, p.pageIndex]));
  const loc = (pId: number | null, bId: number | null) => `/documents/${id}?page=${pageIdx.get(pId ?? -1) ?? 1}${bId ? `&focus=${bId}` : ""}`;
  const hasAi = blocks.some((b) => b.source === "ai" && !b.confirmedBy);

  return (
    <div>
      <div className="mb-3 text-xs text-slate-500"><Link href="/" className="hover:underline">患者组</Link> / <Link href={`/cases/${doc.caseId}`} className="hover:underline">{cs.caseCode} {cs.patientName}</Link> / {doc.title}</div>
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <h1 className="text-lg font-semibold">{doc.title} <span className="ml-2 text-sm font-normal text-slate-500">{dt?.name ?? "未分类"} · 共 {pages.length} {doc.sourceType === "photo_set" ? "张照片" : "页"}</span></h1>
        <div className="flex gap-2 text-sm">
          {doc.sourceType === "pdf" && <a className="btn" target="_blank" href={`/api/files/${id}/1?pdf=1#page=${page?.pageIndex ?? 1}`}>打开原始 PDF</a>}
          {llm.enabled && <form action={aiSemanticAction}><input type="hidden" name="back" value={back} /><input type="hidden" name="documentId" value={id} /><button className="btn">AI 语义检查</button></form>}
          <Link className="btn" href={`/cases/${doc.caseId}`}>返回患者组</Link>
        </div>
      </div>
      <Flash msg={sp1(sp.msg)} />
      <div className="grid gap-4 xl:grid-cols-[180px_minmax(0,1fr)_420px]">
        <aside className="card h-fit p-2 text-sm">
          <div className="mb-1 text-xs font-semibold text-slate-500">患者组 — 文书 — 页</div>
          {siblings.map((d) => (
            <div key={d.id} className="mb-1">
              <Link href={`/documents/${d.id}`} className={`block truncate rounded px-2 py-1 ${d.id === id ? "bg-blue-50 font-medium text-blue-800" : "hover:bg-slate-50"}`}>{d.title}</Link>
              {d.id === id && <div className="ml-3 flex flex-wrap gap-1 py-1">{pages.map((p) => <Link key={p.id} href={`/documents/${id}?page=${p.pageIndex}`} className={`rounded border px-1.5 text-xs ${p.id === page?.id ? "border-blue-500 bg-blue-500 text-white" : "border-slate-300"}`}>{p.pageIndex}</Link>)}</div>}
            </div>
          ))}
          <form method="get" className="mt-3 border-t border-slate-100 pt-2"><input type="hidden" name="page" value={page?.pageIndex ?? 1} />
            <label className="lbl">在本文书中搜索文字</label><input name="q" defaultValue={q} className="input" /><button className="btn btn-sm mt-1">搜索</button></form>
          {q && <div className="mt-2 text-xs">{hits.length ? hits.map((h) => <Link key={h.id} className="block truncate text-blue-700 hover:underline" href={loc(h.pageId, h.id)}>第{pageIdx.get(h.pageId)}页：{h.text}</Link>) : "无命中"}</div>}
        </aside>

        <section className="min-w-0">
          {page ? (
            <>
              <div className="mb-2 rounded border border-slate-200 bg-white px-3 py-2 text-xs text-slate-600">
                解析路径：<b>{page.pipeline === "text_pdf" ? "直接提取文本层" : page.pipeline === "manual" ? "手工录入" : "图片 OCR 路径"}</b>　文本层：{page.textLayerStatus}　OCR 状态：{page.ocrStatus}　{page.diagnosis}
                {page.qualityFlags && <span className="text-orange-700">　⚠ {page.qualityFlags}</span>}
              </div>
              <PageViewer imageUrl={isImage ? `/api/files/${id}/${page.pageIndex}` : null} rotation={page.rotation} aspect={page.width && page.height ? page.width / page.height : 0.707}
                focusId={focus} blocks={blocks.map((b) => ({ id: b.id, text: b.text, conf: b.confidence, bbox: bbox(b.bboxJson), source: b.source }))} />
              {pages.length > 1 && <div className="mt-2 flex gap-2 text-sm">
                {page.pageIndex > 1 && <Link className="btn btn-sm" href={`/documents/${id}?page=${page.pageIndex - 1}`}>← 上一页</Link>}
                {page.pageIndex < pages.length && <Link className="btn btn-sm" href={`/documents/${id}?page=${page.pageIndex + 1}`}>下一页 →</Link>}
              </div>}
            </>
          ) : <div className="card text-slate-500">该文书没有页面。</div>}
        </section>

        <aside className="space-y-3 text-sm">
          {(issues.length > 0 || reviews.length > 0) && (
            <div className="card">
              <h3 className="mb-2 text-sm font-semibold">本文书的问题与待复核项（点击定位）</h3>
              <ul className="space-y-1.5">
                {issues.map((i) => (
                  <li key={i.id} className="rounded border border-slate-200 p-1.5 text-xs">
                    <div className="flex items-center gap-1"><Severity v={i.severity} /><span className="font-mono">{i.ruleNo}</span></div>
                    <Link className="mt-1 block text-blue-700 hover:underline" href={i.documentId === id ? loc(i.pageId, i.blockId) : `/documents/${i.documentId}?page=1&focus=${i.blockId ?? ""}`}>{i.description}</Link>
                    {i.relatedDocumentId && i.relatedDocumentId !== id && <Link className="text-orange-700 underline" href={`/documents/${i.relatedDocumentId}?focus=`}>切换到对方文书位置</Link>}
                    <div className="text-blue-900">建议：{i.suggestion}</div>
                  </li>
                ))}
                {reviews.map((r) => <li key={r.id} className="rounded border border-amber-200 bg-amber-50 p-1.5 text-xs"><b>复核</b> {r.ruleNo}：<Link className="text-blue-700 hover:underline" href={loc(r.pageId, r.blockId)}>{r.description}</Link></li>)}
              </ul>
            </div>
          )}

          {page && (
            <div className="card">
              <h3 className="mb-2 text-sm font-semibold">第 {page.pageIndex} {doc.sourceType === "photo_set" ? "张照片" : "页"}文字块（可校正，保存后自动重跑规则）</h3>
              {hasAi && <form action={confirmAiBlocks} className="mb-2"><input type="hidden" name="back" value={back} /><input type="hidden" name="pageId" value={page.id} /><button className="btn btn-sm">核对无误，确认 AI 识别结果</button></form>}
              <div className="max-h-96 space-y-1 overflow-auto pr-1">
                {blocks.map((b) => (
                  <form key={b.id} action={saveBlock} className={`flex items-center gap-1 rounded p-0.5 ${b.id === focus ? "bg-orange-100" : ""}`}>
                    <input type="hidden" name="back" value={`${back}&focus=${b.id}`} /><input type="hidden" name="id" value={b.id} />
                    <Link href={`/documents/${id}?page=${page.pageIndex}&focus=${b.id}`} className="w-6 text-center text-xs text-slate-400">{b.blockIndex + 1}</Link>
                    <input name="text" defaultValue={b.text} className={`input py-1 text-xs ${b.confidence != null && b.confidence < 0.85 ? "border-red-400" : ""}`} />
                    <span className="w-14 text-center text-[10px] text-slate-500">{b.confidence == null ? b.source === "ai" ? "AI" : "—" : `${(b.confidence * 100).toFixed(0)}%`}{b.correctedBy ? " ✎" : ""}</span>
                    <button className="btn btn-sm">存</button>
                  </form>
                ))}
                {!blocks.length && <div className="text-xs text-slate-500">本页暂无文字。</div>}
              </div>
              <details className="mt-3" open={!blocks.length}>
                <summary className="cursor-pointer text-xs font-medium text-blue-700">{page.pipeline === "ocr" || !blocks.length ? "手工录入/整页重录文字（OCR 不可用时的替代）" : "整页重录文字"}</summary>
                <form action={savePageText} className="mt-2"><input type="hidden" name="back" value={back} /><input type="hidden" name="pageId" value={page.id} />
                  <textarea name="text" rows={8} defaultValue={blocks.map((b) => b.text).join("\n")} className="input font-mono text-xs" placeholder="每行一条记录" />
                  <button className="btn btn-primary btn-sm mt-1">保存并重跑规则</button></form>
              </details>
              {isImage && llm.enabled && (
                <form action={aiMultimodalAction} className="mt-2"><input type="hidden" name="back" value={back} /><input type="hidden" name="pageId" value={page.id} /><input type="hidden" name="documentId" value={id} />
                  <button className="btn btn-sm">多模态辅助识别本页（AI 来源，需人工确认）</button></form>
              )}
            </div>
          )}

          <div className="card">
            <h3 className="mb-2 text-sm font-semibold">模板字段值</h3>
            {fields.length ? (
              <div className="space-y-1">
                {fields.map((f) => (
                  <form key={f.id} action={saveFieldValue} className="flex items-center gap-1 text-xs"><input type="hidden" name="back" value={back} /><input type="hidden" name="id" value={f.id} />
                    <span className="w-20 shrink-0 text-slate-600">{f.fieldName}</span><input name="value" defaultValue={f.rawText} className={`input py-1 text-xs ${!f.qualityOk ? "border-amber-400" : ""}`} placeholder="未提取到" />
                    <span className="w-8 text-slate-400">{f.source === "manual" ? "手工" : "自动"}</span><button className="btn btn-sm">改</button></form>
                ))}
              </div>
            ) : <p className="text-xs text-slate-500">尚无字段值（需先指定文书类型并校对，且该类型有启用的模板）。</p>}
          </div>
        </aside>
      </div>
    </div>
  );
}
