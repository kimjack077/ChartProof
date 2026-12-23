import Link from "next/link";
import {
  addManualIssue, bulkIssueStatus, confirmExpected, createTextDoc, deletePage, markHis, mergeCase, movePage, resolveReview, rotatePage, saveProfile,
  setDocType, setIssueRemark, setIssueStatus, setManualCheck, suggestProfileAction, voidDoc,
} from "@/lib/actions-case";
import { ConfirmButton, SelectAll, UploadBox } from "@/components/client";
import { Conclusion, ISSUE_STATUS, Pending, REVIEW_STATUS, RUN_LABEL, Severity, SOURCE_LABEL, Tier } from "@/components/ui";
import type { DocRow, IssueRow, ReviewRow } from "@/lib/queries";
import { docConclusion } from "@/lib/queries";
import type { caseGroup, caseProfile, docType, documentPage, manualCheckRecord, operationLog, problemType, rule, ruleRun } from "@/db/schema";

type Page = typeof documentPage.$inferSelect;
type Ctx = {
  id: number;
  back: string;
  docs: DocRow[];
  pages: Page[];
  types: (typeof docType.$inferSelect)[];
  issues: IssueRow[];
  reviews: ReviewRow[];
  profile: typeof caseProfile.$inferSelect | null;
  checks: (typeof manualCheckRecord.$inferSelect)[];
  rules: (typeof rule.$inferSelect)[];
  runs: (typeof ruleRun.$inferSelect)[];
  logs: (typeof operationLog.$inferSelect)[];
  pts: (typeof problemType.$inferSelect)[];
  others: (typeof caseGroup.$inferSelect)[];
  expected: { code: string; name: string; present: boolean; status: string }[] | null;
  sp: Record<string, string | undefined>;
};

const hid = (c: Ctx) => <input type="hidden" name="back" value={c.back} />;
const docName = (c: Ctx, id: number | null) => (id ? c.docs.find((d) => d.id === id)?.title ?? `文书#${id}` : "（患者组级）");
const pageNo = (c: Ctx, pageId: number | null) => c.pages.find((p) => p.id === pageId);
function locate(c: Ctx, docId: number | null, pageId: number | null, blockId: number | null, label = "定位原文") {
  if (!docId) return null;
  const p = pageNo(c, pageId);
  return <Link className="btn btn-sm" href={`/documents/${docId}?page=${p?.pageIndex ?? 1}${blockId ? `&focus=${blockId}` : ""}`}>{label}</Link>;
}
const pageLabel = (c: Ctx, docId: number | null, pageId: number | null) => {
  const p = pageNo(c, pageId);
  const d = c.docs.find((x) => x.id === docId);
  return p ? `第 ${p.pageIndex} ${d?.sourceType === "photo_set" ? "张照片" : "页"}` : "—";
};

export function DocsTab({ c }: { c: Ctx }) {
  return (
    <div className="space-y-4">
      <UploadBox caseId={c.id} />
      <div className="card overflow-x-auto p-0">
        <table className="tbl">
          <thead><tr><th>文书</th><th>文书类型</th><th>页数 / 解析路径</th><th>状态</th><th>审核结论</th><th>问题 / 待复核</th><th>操作</th></tr></thead>
          <tbody>
            {c.docs.map((d) => {
              const ps = c.pages.filter((p) => p.documentId === d.id);
              const direct = ps.filter((p) => p.pipeline === "text_pdf").length;
              const pend = ps.filter((p) => p.ocrStatus === "pending").length;
              const is = c.issues.filter((i) => i.documentId === d.id || i.relatedDocumentId === d.id);
              const rs = c.reviews.filter((r) => r.documentId === d.id && r.status === "pending");
              return (
                <tr key={d.id}>
                  <td><Link href={`/documents/${d.id}`} className="font-medium text-blue-700 hover:underline">{d.title}</Link><div className="text-xs text-slate-500">{d.sourceType === "pdf" ? "PDF" : d.sourceType === "photo_set" ? "照片" : "文本"} · v{d.versionNo} · {d.importTime.replace("T", " ")}</div></td>
                  <td>
                    <form action={setDocType} className="flex gap-1">{hid(c)}<input type="hidden" name="id" value={d.id} />
                      <select name="docTypeId" defaultValue={d.docTypeId ?? ""} className="input w-28"><option value="">未分类</option>{c.types.filter((t) => t.enabled).map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}</select>
                      <button className="btn btn-sm">确定</button></form>
                  </td>
                  <td className="text-xs">{ps.length} 页<br />直接提取 {direct} · 转OCR/手工 {ps.length - direct}{pend > 0 && <span className="text-red-600">（{pend} 页待识别）</span>}</td>
                  <td>{d.status}{d.hisModified && <div className="text-xs text-green-700">已在 HIS 修改 {d.hisModifiedAt.slice(5, 16).replace("T", " ")}</div>}</td>
                  <td><Conclusion v={docConclusion(d, c.issues, c.reviews)} /></td>
                  <td><b className={is.length ? "text-red-700" : ""}>{is.length}</b> / <b className={rs.length ? "text-amber-700" : ""}>{rs.length}</b></td>
                  <td className="space-y-1 whitespace-nowrap">
                    <div className="flex gap-1">
                      <Link className="btn btn-sm" href={`/documents/${d.id}`}>查看原文</Link>
                      <form action={markHis}>{hid(c)}<input type="hidden" name="id" value={d.id} /><input type="hidden" name="on" value={d.hisModified ? "0" : "1"} /><button className="btn btn-sm">{d.hisModified ? "撤销已处理" : "标记已在HIS修改"}</button></form>
                    </div>
                    <form action={voidDoc}>{hid(c)}<input type="hidden" name="id" value={d.id} /><ConfirmButton message={`确认作废《${d.title}》？作废后可在回收站恢复。`}>作废</ConfirmButton></form>
                  </td>
                </tr>
              );
            })}
            {!c.docs.length && <tr><td colSpan={7} className="py-8 text-center text-slate-500">尚无文书，请导入 PDF/照片，或在下方手工录入文本文书。</td></tr>}
          </tbody>
        </table>
      </div>
      {c.docs.length > 0 && (
        <div className="card">
          <h3 className="mb-2 text-sm font-semibold">页面管理（照片合并后调整页序 / 旋转 / 删除）</h3>
          <div className="space-y-2 text-xs">
            {c.docs.filter((d) => d.sourceType === "photo_set").map((d) => (
              <div key={d.id}><b>{d.title}</b>
                <div className="mt-1 flex flex-wrap gap-2">
                  {c.pages.filter((p) => p.documentId === d.id).map((p, k, arr) => (
                    <div key={p.id} className="flex items-center gap-1 rounded border border-slate-200 px-2 py-1">
                      <span>第{p.pageIndex}张 {p.originalName.slice(0, 14)}</span>
                      <form action={movePage}>{hid(c)}<input type="hidden" name="id" value={p.id} /><input type="hidden" name="dir" value="-1" /><button className="btn btn-sm" disabled={k === 0}>↑</button></form>
                      <form action={movePage}>{hid(c)}<input type="hidden" name="id" value={p.id} /><input type="hidden" name="dir" value="1" /><button className="btn btn-sm" disabled={k === arr.length - 1}>↓</button></form>
                      <form action={rotatePage}>{hid(c)}<input type="hidden" name="id" value={p.id} /><input type="hidden" name="deg" value="90" /><button className="btn btn-sm">⟳90°</button></form>
                      <form action={deletePage}>{hid(c)}<input type="hidden" name="id" value={p.id} /><ConfirmButton message="确认删除该页？">删</ConfirmButton></form>
                    </div>
                  ))}
                </div>
              </div>
            ))}
            {!c.docs.some((d) => d.sourceType === "photo_set") && <span className="text-slate-500">本患者组暂无照片文书。</span>}
          </div>
        </div>
      )}
      <div className="grid gap-4 lg:grid-cols-2">
        <details className="card">
          <summary className="cursor-pointer text-sm font-medium">＋ 手工录入 / 粘贴文本文书（无 PDF 时使用）</summary>
          <form action={createTextDoc} className="mt-3 space-y-2">{hid(c)}<input type="hidden" name="caseId" value={c.id} />
            <div className="grid grid-cols-2 gap-2">
              <div><label className="lbl">标题</label><input name="title" className="input" defaultValue="手工录入文书" /></div>
              <div><label className="lbl">文书类型</label><select name="docTypeId" className="input"><option value="">未分类</option>{c.types.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}</select></div>
            </div>
            <textarea name="text" rows={6} className="input font-mono" placeholder={"每行一条记录，例如：\n2026-12-01 09:40 胎心 142次/分"} />
            <button className="btn btn-primary">创建文书</button>
          </form>
        </details>
        <details className="card">
          <summary className="cursor-pointer text-sm font-medium">⇄ 合并其他患者组到本组</summary>
          <form action={mergeCase} className="mt-3 flex items-end gap-2">{hid(c)}<input type="hidden" name="target" value={c.id} />
            <div className="flex-1"><label className="lbl">选择要并入的患者组（原组将作废）</label>
              <select name="source" className="input">{c.others.map((o) => <option key={o.id} value={o.id}>{o.caseCode} {o.patientName}</option>)}</select></div>
            <ConfirmButton message="确认合并？原患者组将进入回收站。" className="btn btn-primary">合并</ConfirmButton>
          </form>
        </details>
      </div>
    </div>
  );
}

export function IssuesTab({ c }: { c: Ctx }) {
  const sev = c.sp.sev ?? "";
  const st = c.sp.st ?? "";
  const dc = c.sp.doc ?? "";
  let list = c.issues;
  if (sev) list = list.filter((i) => i.severity === sev);
  if (st) list = list.filter((i) => i.status === st);
  if (dc) list = list.filter((i) => String(i.documentId) === dc || String(i.relatedDocumentId) === dc);
  const rank: Record<string, number> = { 严重: 3, 警告: 2, 提示: 1 };
  list = [...list].sort((a, b) => (rank[b.severity] ?? 0) - (rank[a.severity] ?? 0) || a.id - b.id);
  return (
    <div className="space-y-3">
      <form method="get" className="no-print flex flex-wrap items-end gap-2">
        <input type="hidden" name="tab" value="issues" />
        <div><label className="lbl">严重程度</label><select name="sev" defaultValue={sev} className="input"><option value="">全部</option><option>严重</option><option>警告</option><option>提示</option></select></div>
        <div><label className="lbl">处理状态</label><select name="st" defaultValue={st} className="input"><option value="">全部</option><option value="pending">待处理</option><option value="done">已处理</option><option value="ignored">无需处理</option></select></div>
        <div><label className="lbl">文书</label><select name="doc" defaultValue={dc} className="input"><option value="">全部</option>{c.docs.map((d) => <option key={d.id} value={d.id}>{d.title}</option>)}</select></div>
        <button className="btn">筛选</button>
      </form>
      <form id="bulk" action={bulkIssueStatus}>{hid(c)}</form>
      <div className="card overflow-x-auto p-0">
        <table className="tbl">
          <thead><tr><th><SelectAll name="issueIds" /></th><th>序号</th><th>严重程度</th><th>规则 / 问题类型</th><th>文书 / 位置</th><th>原文摘录</th><th>问题说明 / 修改建议</th><th>来源 / 确认状态</th><th>处理状态</th><th>操作</th></tr></thead>
          <tbody>
            {list.map((i, k) => (
              <tr key={i.id} className={i.status !== "pending" ? "bg-slate-50 text-slate-500" : ""}>
                <td><input type="checkbox" name="issueIds" value={i.id} form="bulk" /></td>
                <td>{k + 1}</td>
                <td><Severity v={i.severity} /></td>
                <td><div className="font-mono text-xs">{i.ruleNo || "人工"}</div><div className="text-xs">{i.problemType}</div></td>
                <td className="text-xs">{docName(c, i.documentId)}<br />{pageLabel(c, i.documentId, i.pageId)}{i.relatedDocumentId && <div className="mt-1 text-orange-700">与《{docName(c, i.relatedDocumentId)}》不一致</div>}</td>
                <td className="max-w-48 text-xs"><code className="break-all">{i.originalText}</code>{i.relatedText && <div className="mt-1 text-slate-500">对方：<code className="break-all">{i.relatedText}</code></div>}</td>
                <td className="max-w-80"><div>{i.description}</div><div className="mt-1 text-xs text-blue-800">建议：{i.suggestion}</div>{i.remark && <div className="mt-1 text-xs text-slate-500">备注：{i.remark}</div>}</td>
                <td className="text-xs">{i.source === "rule" ? "规则" : "人工新增"}<br /><Pending v={i.confirmationStatus} /></td>
                <td className="text-xs">{ISSUE_STATUS[i.status]}{i.handledBy && <div className="text-slate-400">{i.handledBy}</div>}</td>
                <td className="whitespace-nowrap">
                  <div className="flex flex-wrap gap-1">
                    {locate(c, i.documentId, i.pageId, i.blockId)}
                    {i.relatedDocumentId && locate(c, i.relatedDocumentId, i.relatedPageId, null, "对方原文")}
                  </div>
                  <details className="mt-1"><summary className="cursor-pointer text-xs text-blue-700">处理…</summary>
                    <div className="mt-1 space-y-1 rounded border border-slate-200 bg-white p-2">
                      {(["done", "ignored", "pending"] as const).filter((x) => x !== i.status).map((x) => (
                        <form key={x} action={setIssueStatus} className="flex gap-1">{hid(c)}<input type="hidden" name="ids" value={i.id} /><input type="hidden" name="status" value={x} />
                          <input name="remark" placeholder="备注（可选）" className="input w-28" /><button className="btn btn-sm">{x === "done" ? "已处理" : x === "ignored" ? "无需处理（误报）" : "撤销"}</button></form>
                      ))}
                      <form action={setIssueRemark} className="flex gap-1">{hid(c)}<input type="hidden" name="id" value={i.id} /><input name="remark" defaultValue={i.remark} placeholder="仅更新备注" className="input w-28" /><button className="btn btn-sm">存备注</button></form>
                    </div></details>
                </td>
              </tr>
            ))}
            {!list.length && <tr><td colSpan={10} className="py-8 text-center text-slate-500">没有问题项。</td></tr>}
          </tbody>
        </table>
        <div className="no-print flex gap-2 border-t border-slate-100 p-3">
          <button className="btn btn-sm" form="bulk" name="status" value="done">批量标记已处理</button>
          <button className="btn btn-sm" form="bulk" name="status" value="ignored">批量标记无需处理</button>
        </div>
      </div>
      <details className="card">
        <summary className="cursor-pointer text-sm font-medium">＋ 手工新增问题项</summary>
        <ManualIssueForm c={c} />
      </details>
    </div>
  );
}

function ManualIssueForm({ c, docId, checkRuleNo, pt, lite }: { c: Ctx; docId?: number; checkRuleNo?: string; pt?: string; lite?: boolean }) {
  return (
    <form action={addManualIssue} className="mt-2 grid grid-cols-2 gap-2 text-sm">{hid(c)}<input type="hidden" name="caseId" value={c.id} />{checkRuleNo && <input type="hidden" name="checkRuleNo" value={checkRuleNo} />}
      {lite ? (<><input type="hidden" name="documentId" value={docId ?? ""} /><input type="hidden" name="problemType" value={pt ?? ""} /></>) : (<>
      <div><label className="lbl">文书</label><select name="documentId" defaultValue={docId ?? ""} className="input"><option value="">（患者组级）</option>{c.docs.map((d) => <option key={d.id} value={d.id}>{d.title}</option>)}</select></div>
      <div><label className="lbl">问题类型</label><select name="problemType" defaultValue={pt ?? ""} className="input"><option value="">（未指定）</option>{c.pts.map((p) => <option key={p.id} value={`#${p.id} ${p.name}`}>#{p.id} [{p.docCode}] {p.name}</option>)}</select></div></>)}
      <div><label className="lbl">严重程度</label><select name="severity" className="input"><option>警告</option><option>严重</option><option>提示</option></select></div>
      <div><label className="lbl">原文摘录</label><input name="originalText" className="input" /></div>
      <div className="col-span-2"><label className="lbl">问题说明</label><input name="description" className="input" required /></div>
      <div className="col-span-2"><label className="lbl">修改建议</label><input name="suggestion" className="input" /></div>
      <button className="btn btn-primary col-span-2">登记问题项</button>
    </form>
  );
}

export function ReviewsTab({ c }: { c: Ctx }) {
  const st = c.sp.st ?? "";
  const list = c.reviews.filter((r) => !st || r.status === st);
  return (
    <div className="space-y-3">
      <form method="get" className="no-print flex items-end gap-2"><input type="hidden" name="tab" value="reviews" />
        <div><label className="lbl">复核状态</label><select name="st" defaultValue={st} className="input"><option value="">全部</option><option value="pending">待复核</option><option value="verified">已核实</option><option value="corrected">已修正</option></select></div>
        <button className="btn">筛选</button></form>
      <div className="card overflow-x-auto p-0">
        <table className="tbl">
          <thead><tr><th>序号</th><th>来源</th><th>复核原因</th><th>文书 / 位置</th><th>原文片段</th><th>建议核对动作</th><th>状态</th><th>操作</th></tr></thead>
          <tbody>
            {list.map((r, k) => {
              const exCode = r.reasonType.startsWith("expected_doc:") ? r.reasonType.split(":")[1] : "";
              return (
                <tr key={r.id} className={r.status !== "pending" ? "bg-slate-50 text-slate-500" : ""}>
                  <td>{k + 1}</td>
                  <td><span className={`tag ${r.source === "ai" ? "bg-purple-100 text-purple-800" : "bg-amber-50 text-amber-800"}`}>{SOURCE_LABEL[r.source] ?? r.source}</span><div className="font-mono text-xs">{r.ruleNo}</div></td>
                  <td className="max-w-80">{r.description}{r.aiCallId && <div className="text-xs"><Link className="text-blue-700 underline" href={`/ai-calls?id=${r.aiCallId}`}>查看模型调用记录</Link></div>}</td>
                  <td className="text-xs">{docName(c, r.documentId)}<br />{pageLabel(c, r.documentId, r.pageId)}</td>
                  <td className="max-w-48 text-xs"><code className="break-all">{r.evidenceText}</code></td>
                  <td className="max-w-64 text-xs">{r.suggestedAction}</td>
                  <td className="text-xs">{REVIEW_STATUS[r.status]}{r.resolvedBy && <div className="text-slate-400">{r.resolvedBy}</div>}</td>
                  <td>
                    <div className="flex flex-wrap gap-1">{locate(c, r.documentId, r.pageId, r.blockId)}</div>
                    {exCode && r.status === "pending" && (
                      <div className="mt-1 flex gap-1">
                        <form action={confirmExpected}>{hid(c)}<input type="hidden" name="caseId" value={c.id} /><input type="hidden" name="code" value={exCode} /><input type="hidden" name="ruleNo" value={r.ruleNo} /><input type="hidden" name="status" value="confirmed_missing" /><button className="btn btn-sm btn-danger">确认未建立</button></form>
                        <form action={confirmExpected}>{hid(c)}<input type="hidden" name="caseId" value={c.id} /><input type="hidden" name="code" value={exCode} /><input type="hidden" name="status" value="not_applicable" /><button className="btn btn-sm">不适用</button></form>
                      </div>
                    )}
                    <details className="mt-1"><summary className="cursor-pointer text-xs text-blue-700">复核处理…</summary>
                      <div className="mt-1 space-y-1 rounded border border-slate-200 bg-white p-2">
                        {(["verified", "corrected", "pending"] as const).filter((x) => x !== r.status).map((x) => (
                          <form key={x} action={resolveReview} className="flex gap-1">{hid(c)}<input type="hidden" name="id" value={r.id} /><input type="hidden" name="status" value={x} />
                            <input name="note" placeholder="备注" className="input w-24" /><button className="btn btn-sm">{x === "verified" ? "已核实" : x === "corrected" ? "已修正" : "撤销"}</button></form>
                        ))}
                      </div></details>
                  </td>
                </tr>
              );
            })}
            {!list.length && <tr><td colSpan={8} className="py-8 text-center text-slate-500">没有复核项。</td></tr>}
          </tbody>
        </table>
      </div>
    </div>
  );
}

export function ChecklistTab({ c }: { c: Ctx }) {
  return (
    <div className="space-y-4">
      <p className="text-sm text-slate-600">L3 规则不自动判定，按文书类型列出全部人工检查项。勾选状态不影响审核结论，但计入处理进度；发现问题请点击“发现问题”登记为问题项。</p>
      {c.docs.map((d) => {
        const cks = c.checks.filter((x) => x.documentId === d.id);
        if (!cks.length) return <div key={d.id} className="card text-sm text-slate-500">《{d.title}》暂无人工检查项（请先“开始校对”生成清单）。</div>;
        const done = cks.filter((x) => x.status !== "unchecked").length;
        return (
          <div key={d.id} className="card print-page p-0">
            <div className="border-b border-slate-100 px-3 py-2 text-sm font-semibold">{d.title}　<span className="font-normal text-slate-500">已检查 {done}/{cks.length}</span></div>
            <table className="tbl">
              <thead><tr><th>检查项</th><th>适用问题类型</th><th>核对要点</th><th>状态</th><th>操作</th></tr></thead>
              <tbody>
                {cks.map((x) => {
                  const r = c.rules.find((y) => y.ruleNo === x.ruleNo);
                  const pids: number[] = r ? JSON.parse(r.problemTypesJson) : [];
                  const pt = pids.map((p) => c.pts.find((q) => q.id === p)).find(Boolean);
                  return (
                    <tr key={x.id}>
                      <td><div className="font-mono text-xs">{x.ruleNo}</div><div>{r?.name}</div>{r?.aiAssist && <span className="tag bg-purple-100 text-purple-800">可由大模型辅助</span>}</td>
                      <td className="text-xs">{pids.map((p) => `#${p}`).join("、")}</td>
                      <td className="max-w-80 text-xs">{r?.suggestionTemplate}</td>
                      <td className="text-xs">{x.status === "ok" ? "☑ 已核对无问题" : x.status === "issue_found" ? <span className="text-red-700">⚠ 发现问题</span> : "☐ 未检查"}{x.operator && <div className="text-slate-400">{x.operator} {x.checkedAt.slice(5, 16).replace("T", " ")}</div>}</td>
                      <td className="no-print">
                        <div className="flex gap-1">
                          {x.status !== "ok" && <form action={setManualCheck}>{hid(c)}<input type="hidden" name="documentId" value={d.id} /><input type="hidden" name="ruleNo" value={x.ruleNo} /><input type="hidden" name="status" value="ok" /><button className="btn btn-sm">☑ 已核对</button></form>}
                          {x.status !== "unchecked" && <form action={setManualCheck}>{hid(c)}<input type="hidden" name="documentId" value={d.id} /><input type="hidden" name="ruleNo" value={x.ruleNo} /><input type="hidden" name="status" value="unchecked" /><button className="btn btn-sm">重置</button></form>}
                        </div>
                        <details className="mt-1"><summary className="cursor-pointer text-xs text-red-700">发现问题…</summary><ManualIssueForm c={c} lite docId={d.id} checkRuleNo={x.ruleNo} pt={pt ? `#${pt.id} ${pt.name}` : ""} /></details>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        );
      })}
    </div>
  );
}

const Tri = ({ name, v }: { name: string; v: boolean | null | undefined }) => (
  <select name={name} defaultValue={v == null ? "" : v ? "yes" : "no"} className="input"><option value="">未填</option><option value="yes">是</option><option value="no">否</option></select>
);

export function ProfileTab({ c }: { c: Ctx }) {
  const p = c.profile;
  const extra = p ? (JSON.parse(p.extraJson || "{}").extra ?? "") : "";
  return (
    <div className="grid gap-4 lg:grid-cols-2">
      <div className="card">
        <h3 className="mb-1 text-sm font-semibold">病例概况</h3>
        <p className="mb-3 text-xs text-slate-500">概况是应有文书、时点类、频次类规则的触发前提；可先跳过，概况修改后自动重跑相关规则。{p && <>来源：<b>{p.source === "suggested" ? "系统建议（待确认）" : "人工填写"}</b>{p.confirmedBy && `；确认：${p.confirmedBy} ${p.confirmedAt.replace("T", " ")}`}</>}</p>
        <form action={saveProfile} className="grid grid-cols-2 gap-3">{hid(c)}<input type="hidden" name="caseId" value={c.id} />
          <div><label className="lbl">分娩方式</label><select name="deliveryMode" defaultValue={p?.deliveryMode ?? ""} className="input"><option value="">未填</option><option>顺产</option><option>剖宫产</option><option>顺转剖</option></select></div>
          <div><label className="lbl">胎数</label><input name="fetusCount" type="number" min={1} defaultValue={p?.fetusCount ?? ""} className="input" /></div>
          <div><label className="lbl">是否无痛分娩</label><Tri name="analgesia" v={p?.analgesia} /></div>
          <div><label className="lbl">是否下病重或转 ICU</label><Tri name="critical" v={p?.critical} /></div>
          <div><label className="lbl">是否有手术</label><Tri name="surgery" v={p?.surgery} /></div>
          <div><label className="lbl">新生儿是否转科</label><Tri name="newbornTransfer" v={p?.newbornTransfer} /></div>
          <div><label className="lbl">是否已出院</label><Tri name="discharged" v={p?.discharged} /></div>
          <div><label className="lbl">其他概况项（科室可增补）</label><input name="extra" defaultValue={extra} className="input" /></div>
          <button className="btn btn-primary col-span-2">确认并保存</button>
        </form>
        <form action={suggestProfileAction} className="mt-2">{hid(c)}<input type="hidden" name="caseId" value={c.id} /><button className="btn btn-sm">根据已识别文书给出概况建议</button></form>
      </div>
      <div className="card">
        <h3 className="mb-1 text-sm font-semibold">应有文书检查 <Pending v="待科室确认" /></h3>
        {!c.expected ? <p className="text-sm text-slate-500">病例概况未填写分娩方式：仅提示，不判定。请先填写左侧概况。</p> : (
          <table className="tbl"><thead><tr><th>应有文书</th><th>已导入</th><th>确认情况</th><th>操作</th></tr></thead>
            <tbody>{c.expected.map((e) => (
              <tr key={e.code}><td>{e.name}</td><td>{e.present ? "✔ 已导入" : <span className="text-red-600">✖ 未导入</span>}</td>
                <td className="text-xs">{e.present ? "—" : e.status === "confirmed_missing" ? "已确认未建立（已记为问题）" : e.status === "not_applicable" ? "已确认不适用" : "待确认"}</td>
                <td>{!e.present && <div className="flex gap-1">
                  <form action={confirmExpected}>{hid(c)}<input type="hidden" name="caseId" value={c.id} /><input type="hidden" name="code" value={e.code} /><input type="hidden" name="status" value="confirmed_missing" /><button className="btn btn-sm">确认未建立</button></form>
                  <form action={confirmExpected}>{hid(c)}<input type="hidden" name="caseId" value={c.id} /><input type="hidden" name="code" value={e.code} /><input type="hidden" name="status" value="not_applicable" /><button className="btn btn-sm">不适用</button></form>
                  {(e.status === "confirmed_missing" || e.status === "not_applicable") && <form action={confirmExpected}>{hid(c)}<input type="hidden" name="caseId" value={c.id} /><input type="hidden" name="code" value={e.code} /><input type="hidden" name="status" value="missing_review" /><button className="btn btn-sm">撤销</button></form>}
                </div>}</td></tr>))}</tbody></table>
        )}
        <p className="mt-2 text-xs text-slate-500">清单可在“规则台账 → 应有文书清单”中调整。催产单、血糖单按情形，不自动要求。</p>
      </div>
    </div>
  );
}

export function RunsTab({ c }: { c: Ctx }) {
  const f = c.sp.rs ?? "";
  const list = c.runs.filter((r) => !f || r.status === f);
  return (
    <div className="space-y-3">
      <form method="get" className="flex items-end gap-2"><input type="hidden" name="tab" value="runs" />
        <div><label className="lbl">执行状态</label><select name="rs" defaultValue={f} className="input"><option value="">全部</option>{Object.entries(RUN_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></div><button className="btn">筛选</button></form>
      <div className="card overflow-x-auto p-0"><table className="tbl"><thead><tr><th>规则编号</th><th>规则名称</th><th>层级</th><th>状态</th><th>版本</th><th>原因 / 说明</th></tr></thead>
        <tbody>{list.map((r) => { const ru = c.rules.find((x) => x.ruleNo === r.ruleNo); return (
          <tr key={r.id}><td className="font-mono text-xs"><Link className="text-blue-700 hover:underline" href={`/rules/${r.ruleNo}`}>{r.ruleNo}</Link></td><td>{ru?.name}</td><td>{ru && <Tier v={ru.tier} />}</td>
            <td><span className={`tag ${r.status === "hit" ? "bg-red-100 text-red-800" : r.status === "error" ? "bg-red-600 text-white" : r.status === "skipped" ? "bg-slate-100 text-slate-600" : r.status === "miss" ? "bg-green-50 text-green-700" : "bg-amber-100 text-amber-800"}`}>{RUN_LABEL[r.status]}</span></td>
            <td>v{r.ruleVersion}</td><td className="text-xs text-slate-600">{r.reason}</td></tr>); })}
          {!list.length && <tr><td colSpan={6} className="py-8 text-center text-slate-500">暂无规则执行记录，请先“开始校对”。</td></tr>}</tbody></table></div>
    </div>
  );
}

export function LogTab({ c }: { c: Ctx }) {
  return (
    <div className="card overflow-x-auto p-0"><table className="tbl"><thead><tr><th>时间</th><th>操作人</th><th>Windows 用户</th><th>操作</th><th>内容</th><th>结果</th></tr></thead>
      <tbody>{c.logs.map((l) => <tr key={l.id}><td className="whitespace-nowrap text-xs">{l.operatedAt.replace("T", " ")}</td><td>{l.operatorName}</td><td>{l.windowsUser}</td><td>{l.actionType}</td><td className="text-xs text-slate-600">{l.detail}</td><td>{l.result}</td></tr>)}
        {!c.logs.length && <tr><td colSpan={6} className="py-8 text-center text-slate-500">暂无处理记录。</td></tr>}</tbody></table></div>
  );
}
