import Link from "next/link";
import { notFound } from "next/navigation";
import { and, desc, eq, inArray } from "drizzle-orm";
import { db } from "@/db";
import { caseGroup, caseIdentity, caseProfile, docType, document, documentPage, expectedDocument, issue, manualCheckRecord, operationLog, problemType, reviewItem, rule, ruleRun } from "@/db/schema";
import { ConfirmButton } from "@/components/client";
import { Conclusion, Flash, NO_ABS, sp1 } from "@/components/ui";
import { runCaseAction, suggestPatientInfo, updateCase, voidCase } from "@/lib/actions-case";
import { getSettingRaw } from "@/lib/core";
import { caseConclusion } from "@/lib/queries";
import { EXPECTED_CFG } from "@/lib/seed-data";
import { ChecklistTab, DocsTab, IssuesTab, LogTab, ProfileTab, ReviewsTab, RunsTab } from "./tabs";

export const dynamic = "force-dynamic";

export default async function CasePage({ params, searchParams }: { params: Promise<{ id: string }>; searchParams: Promise<Record<string, string | string[] | undefined>> }) {
  const { id: ids } = await params;
  const id = Number(ids);
  const spRaw = await searchParams;
  const sp: Record<string, string | undefined> = Object.fromEntries(Object.entries(spRaw).map(([k, v]) => [k, sp1(v)]));
  const [cs] = await db.select().from(caseGroup).where(eq(caseGroup.id, id));
  if (!cs) notFound();
  const docs = await db.select().from(document).where(and(eq(document.caseId, id), eq(document.isVoid, false))).orderBy(document.id);
  const dids = docs.map((d) => d.id);
  const [pages, types, issues, reviews, [profile], rules, runs, pts, others, expectedRecs, cfg] = await Promise.all([
    dids.length ? db.select().from(documentPage).where(inArray(documentPage.documentId, dids)).orderBy(documentPage.pageIndex) : Promise.resolve([]),
    db.select().from(docType).orderBy(docType.sortOrder),
    db.select().from(issue).where(and(eq(issue.caseId, id), eq(issue.isVoid, false))).orderBy(issue.id),
    db.select().from(reviewItem).where(eq(reviewItem.caseId, id)).orderBy(reviewItem.id),
    db.select().from(caseProfile).where(eq(caseProfile.caseId, id)),
    db.select().from(rule),
    db.select().from(ruleRun).where(eq(ruleRun.caseId, id)).orderBy(ruleRun.id),
    db.select().from(problemType).orderBy(problemType.id),
    db.select().from(caseGroup).where(eq(caseGroup.isVoid, false)),
    db.select().from(expectedDocument).where(eq(expectedDocument.caseId, id)),
    getSettingRaw<Record<string, string[]>>("expected_docs", EXPECTED_CFG),
  ]);
  const checks = dids.length ? await db.select().from(manualCheckRecord).where(inArray(manualCheckRecord.documentId, dids)) : [];
  const issueIds = issues.map((i) => String(i.id));
  const logsAll = await db.select().from(operationLog).orderBy(desc(operationLog.id)).limit(400);
  const logs = logsAll.filter((l) => (l.objectType === "case" && l.objectId.split(",").includes(String(id))) || (l.objectType === "document" && dids.includes(Number(l.objectId))) || (l.objectType === "issue" && l.objectId.split(",").some((x) => issueIds.includes(x))) || l.objectType === "page" || l.objectType === "ocr_block").slice(0, 100);
  void caseIdentity;

  let expected: { code: string; name: string; present: boolean; status: string }[] | null = null;
  if (profile?.deliveryMode) {
    const set = new Set<string>([...(cfg["所有病例"] ?? []), ...(cfg[profile.deliveryMode] ?? [])]);
    if (profile.critical) (cfg["下病重"] ?? []).forEach((x) => set.add(x));
    const present = new Set(docs.map((d) => types.find((t) => t.id === d.docTypeId)?.code));
    expected = [...set].map((code) => ({ code, name: types.find((t) => t.code === code)?.name ?? code, present: present.has(code), status: expectedRecs.find((e) => e.docTypeCode === code)?.status ?? "missing_review" }));
  }

  const tab = sp.tab ?? "docs";
  const back = `/cases/${id}${tab !== "docs" ? `?tab=${tab}` : ""}`;
  const concl = caseConclusion(docs, issues, reviews);
  const pendingReviews = reviews.filter((r) => r.status === "pending").length;
  const ctx = { id, back, docs, pages, types, issues, reviews, profile: profile ?? null, checks, rules, runs, logs, pts, others: others.filter((o) => o.id !== id), expected, sp };
  const TABS: [string, string][] = [
    ["docs", `文书（${docs.length}）`], ["issues", `问题清单（${issues.length}）`], ["reviews", `复核清单（${pendingReviews}/${reviews.length}）`], ["checklist", "人工检查清单"],
    ["profile", "病例概况与应有文书"], ["runs", "规则执行记录"], ["log", "处理留痕"],
  ];
  const doneIssues = issues.filter((i) => i.status !== "pending").length;
  const ranAny = docs.some((d) => d.checkStateJson);

  return (
    <div>
      <div className="mb-3 flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="text-xs text-slate-500"><Link href="/" className="hover:underline">患者组</Link> / {cs.caseCode}</div>
          <h1 className="text-xl font-semibold">{cs.patientName || "（未填姓名）"} <span className="ml-2 text-sm font-normal text-slate-500">住院号 {cs.inpatientNo || "—"} · 床号 {cs.bedNo || "—"} · {cs.department || "—"} · 入院 {cs.admissionDate || "—"}</span></h1>
          <div className="mt-1 flex flex-wrap items-center gap-2 text-sm">
            <Conclusion v={concl} />
            <span>问题 <b>{issues.length}</b>（已处理/无需处理 {doneIssues}）</span>
            <span>待复核 <b className={pendingReviews ? "text-amber-700" : ""}>{pendingReviews}</b></span>
            <span>已在 HIS 修改 {docs.filter((d) => d.hisModified).length}/{docs.length}</span>
            {concl === "待人工复核" && issues.length === 0 && <span className="text-xs text-amber-700">无已启用 L1 规则命中，但存在未处理复核项</span>}
            {concl === "不合格" && pendingReviews > 0 && <span className="text-xs text-red-700">另有 {pendingReviews} 项待人工复核</span>}
          </div>
        </div>
        <div className="no-print flex flex-wrap items-center gap-2">
          <form action={runCaseAction}><input type="hidden" name="back" value={back} /><input type="hidden" name="id" value={id} /><input type="hidden" name="why" value={ranAny ? "重新校对" : "开始校对"} />
            <button className="btn btn-primary" disabled={!docs.length}>{ranAny ? "↻ 重新校对（重跑全部规则）" : "▶ 开始校对"}</button></form>
          <Link className="btn" href={`/print?ids=${id}`}>🖨 打印清单</Link>
          <details className="relative"><summary className="btn cursor-pointer list-none">导出 ▾</summary>
            <div className="absolute right-0 z-20 mt-1 w-56 space-y-1 rounded border border-slate-200 bg-white p-2 text-xs shadow">
              {["xlsx", "json", "csv"].map((f) => <div key={f} className="flex gap-1"><span className="w-10">{f.toUpperCase()}</span>
                <a className="btn btn-sm" href={`/api/export?ids=${id}&format=${f}`}>不含标识</a><a className="btn btn-sm" href={`/api/export?ids=${id}&format=${f}&withIds=1`}>含标识</a></div>)}
              <div className="text-slate-500">CSV 默认导出问题清单；导出文件不含任何接口密钥。</div></div></details>
          <form action={voidCase}><input type="hidden" name="id" value={id} /><ConfirmButton message="确认作废该患者组？可在回收站恢复。">作废</ConfirmButton></form>
        </div>
      </div>
      <Flash msg={sp.msg} />
      {concl === "未发现已配置规则问题" && <div className="mb-3 rounded border border-green-300 bg-green-50 px-3 py-2 text-sm text-green-900">{NO_ABS}</div>}
      {!profile?.deliveryMode && <div className="mb-3 rounded border border-amber-200 bg-amber-50 px-3 py-2 text-sm text-amber-900">病例概况尚未填写：应有文书检查及时点类、频次类规则将只提示/跳过。<Link className="ml-2 underline" href={`/cases/${id}?tab=profile`}>去填写</Link></div>}

      <details className="no-print card mb-3 py-2">
        <summary className="cursor-pointer text-sm font-medium">编辑患者信息</summary>
        <form action={updateCase} className="mt-3 grid grid-cols-2 gap-2 md:grid-cols-4"><input type="hidden" name="back" value={back} /><input type="hidden" name="id" value={id} />
          <div><label className="lbl">患者代号</label><input name="caseCode" defaultValue={cs.caseCode} className="input" /></div>
          <div><label className="lbl">姓名</label><input name="patientName" defaultValue={cs.patientName} className="input" /></div>
          <div><label className="lbl">住院号</label><input name="inpatientNo" defaultValue={cs.inpatientNo} className="input" /></div>
          <div><label className="lbl">床号</label><input name="bedNo" defaultValue={cs.bedNo} className="input" /></div>
          <div><label className="lbl">科室/病区</label><input name="department" defaultValue={cs.department} className="input" /></div>
          <div><label className="lbl">入院日期</label><input name="admissionDate" defaultValue={cs.admissionDate} className="input" /></div>
          <div className="col-span-2"><label className="lbl">备注</label><input name="note" defaultValue={cs.note} className="input" /></div>
          <div className="col-span-2 flex gap-2"><button className="btn btn-primary">保存</button></div>
        </form>
        <form action={suggestPatientInfo} className="mt-2"><input type="hidden" name="back" value={back} /><input type="hidden" name="id" value={id} /><button className="btn btn-sm">从文书表头识别并填入建议（需核对）</button></form>
        <p className="mt-1 text-xs text-slate-500">母婴（新生儿文书）归组方式待科室确认；数据结构已预留患者组内多身份。</p>
      </details>

      <div className="no-print mb-3 flex flex-wrap gap-1 border-b border-slate-300">
        {TABS.map(([k, t]) => <Link key={k} href={`/cases/${id}?tab=${k}`} className={`rounded-t px-3 py-2 text-sm ${tab === k ? "border border-b-0 border-slate-300 bg-white font-semibold text-blue-700" : "text-slate-600 hover:bg-white"}`}>{t}</Link>)}
      </div>
      {tab === "docs" && <DocsTab c={ctx} />}
      {tab === "issues" && <IssuesTab c={ctx} />}
      {tab === "reviews" && <ReviewsTab c={ctx} />}
      {tab === "checklist" && <ChecklistTab c={ctx} />}
      {tab === "profile" && <ProfileTab c={ctx} />}
      {tab === "runs" && <RunsTab c={ctx} />}
      {tab === "log" && <LogTab c={ctx} />}
    </div>
  );
}
