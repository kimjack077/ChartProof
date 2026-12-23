import Link from "next/link";
import { and, eq, inArray } from "drizzle-orm";
import { db } from "@/db";
import { caseGroup, document, documentPage, issue, manualCheckRecord, problemType, reviewItem, rule } from "@/db/schema";
import { PrintButton } from "@/components/client";
import { Conclusion, ISSUE_STATUS, NO_ABS, REVIEW_STATUS, SOURCE_LABEL, sp1 } from "@/components/ui";
import { getActor, getGeneral, nowIso } from "@/lib/core";
import { caseConclusion, caseSummaries } from "@/lib/queries";

export const dynamic = "force-dynamic";

export default async function PrintPage({ searchParams }: { searchParams: Promise<Record<string, string | string[] | undefined>> }) {
  const sp = await searchParams;
  const g = await getGeneral();
  const actor = await getActor();
  const raw = sp.ids;
  let ids = (Array.isArray(raw) ? raw : raw ? [raw] : []).flatMap((x) => x.split(",")).map(Number).filter(Boolean);
  if (sp1(sp.scope) === "problem") ids = (await caseSummaries()).filter((r) => r.issueCount > 0).map((r) => r.c.id);
  const submitted = sp1(sp.k) === "1";
  const kinds = submitted ? (Array.isArray(sp.kind) ? sp.kind : sp.kind ? [sp.kind] : []) : ["issues", "reviews", "checklist"];
  const landscape = sp1(sp.land) === "1";
  const showName = submitted ? sp1(sp.name) === "1" : g.showName;
  const showNo = submitted ? sp1(sp.no) === "1" : g.showInpatientNo;
  const showBed = submitted ? sp1(sp.bed) === "1" : g.showBedNo;

  const cases = ids.length ? await db.select().from(caseGroup).where(inArray(caseGroup.id, ids)) : [];
  const docs = ids.length ? await db.select().from(document).where(and(inArray(document.caseId, ids), eq(document.isVoid, false))).orderBy(document.id) : [];
  const pages = docs.length ? await db.select().from(documentPage).where(inArray(documentPage.documentId, docs.map((d) => d.id))) : [];
  const issues = ids.length ? await db.select().from(issue).where(and(inArray(issue.caseId, ids), eq(issue.isVoid, false))).orderBy(issue.id) : [];
  const reviews = ids.length ? await db.select().from(reviewItem).where(inArray(reviewItem.caseId, ids)).orderBy(reviewItem.id) : [];
  const checks = docs.length ? await db.select().from(manualCheckRecord).where(inArray(manualCheckRecord.documentId, docs.map((d) => d.id))) : [];
  const rules = await db.select().from(rule);
  void problemType;
  const dname = (id: number | null) => (id ? docs.find((d) => d.id === id)?.title ?? "" : "患者组级");
  const pl = (docId: number | null, pageId: number | null) => {
    const p = pages.find((x) => x.id === pageId);
    const d = docs.find((x) => x.id === docId);
    return p ? `${d?.sourceType === "photo_set" ? "第" + p.pageIndex + "张照片" : "第" + p.pageIndex + "页"}` : "";
  };
  const printedAt = nowIso().replace("T", " ");
  const sevOrder: Record<string, number> = { 严重: 3, 警告: 2, 提示: 1 };
  const q = new URLSearchParams();
  ids.forEach((i) => q.append("ids", String(i)));

  return (
    <div>
      {landscape && <style>{`@page { size: A4 landscape; margin: 10mm; }`}</style>}
      <form method="get" className="no-print card mb-4 flex flex-wrap items-end gap-4 text-sm">
        <input type="hidden" name="k" value="1" />
        {ids.map((i) => <input key={i} type="hidden" name="ids" value={i} />)}
        <div><div className="lbl">清单类型</div>{[["issues", "问题清单"], ["reviews", "复核清单"], ["checklist", "人工检查清单"]].map(([k, t]) => <label key={k} className="mr-3"><input type="checkbox" name="kind" value={k} defaultChecked={kinds.includes(k)} /> {t}</label>)}</div>
        <div><div className="lbl">患者标识（默认显示，打印前可取消）</div>
          <label className="mr-3"><input type="checkbox" name="name" value="1" defaultChecked={showName} /> 姓名</label>
          <label className="mr-3"><input type="checkbox" name="no" value="1" defaultChecked={showNo} /> 住院号</label>
          <label className="mr-3"><input type="checkbox" name="bed" value="1" defaultChecked={showBed} /> 床号</label></div>
        <label><input type="checkbox" name="land" value="1" defaultChecked={landscape} /> A4 横向</label>
        <button className="btn">更新预览</button>
        <PrintButton scope={ids.join(",")} kinds={kinds.join("/")} />
        <Link href="/" className="btn">返回</Link>
        <span className="text-xs text-slate-500">下方为打印预览；在系统打印对话框中选择打印机，或选择“另存为 PDF”导出留档。每个患者组单独分页。</span>
      </form>

      {!cases.length && <div className="card text-slate-500">没有可打印的患者组（可只打印有问题的病例，或从患者组列表选择）。</div>}
      {cases.map((c) => {
        const cd = docs.filter((d) => d.caseId === c.id);
        const ci = issues.filter((i) => i.caseId === c.id).sort((a, b) => (sevOrder[b.severity] ?? 0) - (sevOrder[a.severity] ?? 0));
        const cr = reviews.filter((r) => r.caseId === c.id);
        const concl = caseConclusion(cd, ci, cr);
        return (
          <section key={c.id} className="print-page mb-6 bg-white p-6 text-[12px] leading-snug shadow-sm print:p-0 print:shadow-none">
            <div className="mb-2 flex items-end justify-between border-b-2 border-slate-800 pb-1">
              <h2 className="text-base font-bold">护理文书校对清单</h2>
              <div className="text-right text-[11px]">打印时间：{printedAt}　操作人：{actor.name}（{actor.windowsUser}）</div>
            </div>
            <div className="mb-2 flex flex-wrap gap-x-5 gap-y-1">
              <span>患者代号：<b>{c.caseCode}</b></span>
              {showName && <span>姓名：<b>{c.patientName || "—"}</b></span>}
              {showNo && <span>住院号：<b>{c.inpatientNo || "—"}</b></span>}
              {showBed && <span>床号：<b>{c.bedNo || "—"}</b></span>}
              <span>审核结论：<Conclusion v={concl} /></span>
              <span>问题 {ci.length} 项；待复核 {cr.filter((r) => r.status === "pending").length} 项</span>
            </div>
            <p className="mb-3 rounded border border-orange-300 bg-orange-50 px-2 py-1 text-[11px]">{NO_ABS} 规则标注“待科室确认”者使用默认参数，确认前仅供试用提示，不作为正式考核依据。AI 提示仅供参考，须人工核对。</p>

            {kinds.includes("issues") && (
              <>
                <h3 className="mb-1 font-bold">一、问题清单</h3>
                <table className="mb-4 w-full border-collapse border border-slate-500">
                  <thead><tr className="bg-slate-100">{["序号", "严重程度", "规则编号", "问题类型", "文书/页", "原文摘录", "问题说明", "修改建议", "确认状态", "处理"].map((h) => <th key={h} className="border border-slate-500 px-1 py-0.5 text-left">{h}</th>)}</tr></thead>
                  <tbody>
                    {ci.map((i, k) => (
                      <tr key={i.id}>
                        <td className="border border-slate-400 px-1">{k + 1}</td><td className="border border-slate-400 px-1">{i.severity}</td><td className="border border-slate-400 px-1">{i.ruleNo || "人工"}</td>
                        <td className="border border-slate-400 px-1">{i.problemType}</td><td className="border border-slate-400 px-1">{dname(i.documentId)}<br />{pl(i.documentId, i.pageId)}{i.relatedDocumentId ? <><br />与《{dname(i.relatedDocumentId)}》不一致</> : null}</td>
                        <td className="border border-slate-400 px-1">{i.originalText}</td><td className="border border-slate-400 px-1">{i.description}</td><td className="border border-slate-400 px-1">{i.suggestion}</td>
                        <td className="border border-slate-400 px-1">{i.confirmationStatus}</td>
                        <td className="whitespace-nowrap border border-slate-400 px-1">{i.status === "pending" ? "☐ 已处理 ☐ 无需处理" : `☑ ${ISSUE_STATUS[i.status]}`}</td>
                      </tr>
                    ))}
                    {!ci.length && <tr><td colSpan={10} className="border border-slate-400 px-1 py-2 text-center">无问题项</td></tr>}
                  </tbody>
                </table>
              </>
            )}
            {kinds.includes("reviews") && (
              <>
                <h3 className="mb-1 font-bold">二、复核清单</h3>
                <table className="mb-4 w-full border-collapse border border-slate-500">
                  <thead><tr className="bg-slate-100">{["序号", "来源", "复核原因", "文书/页", "原文片段", "建议核对动作", "状态"].map((h) => <th key={h} className="border border-slate-500 px-1 py-0.5 text-left">{h}</th>)}</tr></thead>
                  <tbody>
                    {cr.map((r, k) => (
                      <tr key={r.id}><td className="border border-slate-400 px-1">{k + 1}</td><td className="border border-slate-400 px-1">{SOURCE_LABEL[r.source] ?? r.source}{r.source === "ai" ? "（AI 提示）" : ""}</td>
                        <td className="border border-slate-400 px-1">{r.description}</td><td className="border border-slate-400 px-1">{dname(r.documentId)} {pl(r.documentId, r.pageId)}</td>
                        <td className="border border-slate-400 px-1">{r.evidenceText}</td><td className="border border-slate-400 px-1">{r.suggestedAction}</td><td className="whitespace-nowrap border border-slate-400 px-1">{r.status === "pending" ? "☐ 已核实 ☐ 已修正" : `☑ ${REVIEW_STATUS[r.status]}`}</td></tr>
                    ))}
                    {!cr.length && <tr><td colSpan={7} className="border border-slate-400 px-1 py-2 text-center">无复核项</td></tr>}
                  </tbody>
                </table>
              </>
            )}
            {kinds.includes("checklist") && (
              <>
                <h3 className="mb-1 font-bold">三、人工检查清单（L3，不自动判定）</h3>
                {cd.map((d) => {
                  const cks = checks.filter((x) => x.documentId === d.id);
                  if (!cks.length) return null;
                  return (
                    <div key={d.id} className="mb-3">
                      <div className="font-semibold">《{d.title}》</div>
                      <table className="w-full border-collapse border border-slate-500"><tbody>
                        {cks.map((x) => { const r = rules.find((y) => y.ruleNo === x.ruleNo); return (
                          <tr key={x.id}><td className="w-8 border border-slate-400 px-1 text-center">{x.status === "ok" ? "☑" : x.status === "issue_found" ? "⚠" : "☐"}</td><td className="w-28 border border-slate-400 px-1">{x.ruleNo}</td>
                            <td className="border border-slate-400 px-1">{r?.name}：{r?.suggestionTemplate}</td><td className="w-24 border border-slate-400 px-1">☐ 发现问题</td></tr>); })}
                      </tbody></table>
                    </div>
                  );
                })}
              </>
            )}
            <div className="mt-6 flex justify-between text-[11px] text-slate-600"><span>责任护士签名：＿＿＿＿＿＿＿＿</span><span>质控人员：＿＿＿＿＿＿＿＿</span><span>回 HIS 修改日期：＿＿＿＿＿＿</span></div>
          </section>
        );
      })}
    </div>
  );
}
