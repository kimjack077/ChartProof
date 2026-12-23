import Link from "next/link";
import { batchRun, createCase, loadDemo } from "@/lib/actions-case";
import { caseSummaries } from "@/lib/queries";
import { SelectAll, UploadBox } from "@/components/client";
import { Conclusion, Flash, NO_ABS, PageTitle, sp1 } from "@/components/ui";

export const dynamic = "force-dynamic";

export default async function Home({ searchParams }: { searchParams: Promise<Record<string, string | string[] | undefined>> }) {
  const sp = await searchParams;
  const q = (sp1(sp.q) ?? "").trim();
  const cf = sp1(sp.c) ?? "";
  const mode = sp1(sp.mode) ?? "";
  const sort = sp1(sp.sort) ?? "new";
  let rows = await caseSummaries();
  const total = rows.length;
  if (q) rows = rows.filter((r) => [r.c.caseCode, r.c.patientName, r.c.inpatientNo, r.c.bedNo].some((x) => x.includes(q)));
  if (cf) rows = rows.filter((r) => r.conclusion === cf);
  if (mode) rows = rows.filter((r) => r.profile?.deliveryMode === mode);
  if (sort === "issues") rows = [...rows].sort((a, b) => b.issueCount - a.issueCount);
  const stat = (k: string) => rows.filter((r) => r.conclusion === k).length;

  return (
    <div>
      <PageTitle title="患者组 / 病例" sub="打开即用，无需登录。导入 HIS 导出的 PDF 或照片 → 病例概况 → 校对 → 查看/打印清单 → 回 HIS 修改并标记">
        <form action={loadDemo}><button className="btn">载入演示病例（模拟数据）</button></form>
        <Link href="/print?scope=problem" className="btn">批量打印有问题的病例</Link>
      </PageTitle>
      <Flash msg={sp1(sp.msg)} />

      <div className="mb-4 grid gap-4 lg:grid-cols-3">
        <div className="lg:col-span-2"><UploadBox groupMode /></div>
        <details className="card">
          <summary className="cursor-pointer text-sm font-medium">＋ 新建患者组</summary>
          <form action={createCase} className="mt-3 grid grid-cols-2 gap-2">
            <div><label className="lbl">姓名</label><input name="patientName" className="input" /></div>
            <div><label className="lbl">住院号</label><input name="inpatientNo" className="input" /></div>
            <div><label className="lbl">科室/病区</label><input name="department" className="input" defaultValue="产房" /></div>
            <div><label className="lbl">床号</label><input name="bedNo" className="input" /></div>
            <div className="col-span-2"><label className="lbl">入院日期</label><input name="admissionDate" type="date" className="input" /></div>
            <div className="col-span-2"><label className="lbl">备注</label><input name="note" className="input" /></div>
            <div className="col-span-2 text-xs text-slate-500">患者代号自动生成，可在患者组内修改。</div>
            <button className="btn btn-primary col-span-2">创建</button>
          </form>
        </details>
      </div>

      <form className="no-print mb-3 flex flex-wrap items-end gap-2" method="get">
        <div><label className="lbl">搜索（代号/姓名/住院号/床号）</label><input name="q" defaultValue={q} className="input w-56" /></div>
        <div><label className="lbl">审核结论</label>
          <select name="c" defaultValue={cf} className="input"><option value="">全部</option>{["不合格", "待人工复核", "无法校对", "未发现已配置规则问题", "未校对"].map((x) => <option key={x}>{x}</option>)}</select></div>
        <div><label className="lbl">分娩方式</label>
          <select name="mode" defaultValue={mode} className="input"><option value="">全部</option>{["顺产", "剖宫产", "顺转剖"].map((x) => <option key={x}>{x}</option>)}</select></div>
        <div><label className="lbl">排序</label>
          <select name="sort" defaultValue={sort} className="input"><option value="new">最新导入</option><option value="issues">问题数多→少</option></select></div>
        <button className="btn">筛选</button>
        <div className="ml-auto flex gap-2 text-xs text-slate-600">
          <span>共 {total} 个患者组，当前 {rows.length} 个</span>
          <span>不合格 {stat("不合格")}</span><span>待复核 {stat("待人工复核")}</span><span>无法校对 {stat("无法校对")}</span>
        </div>
      </form>

      <form action={batchRun} className="card overflow-x-auto p-0">
        <input type="hidden" name="back" value="/" />
        <table className="tbl">
          <thead>
            <tr>
              <th><SelectAll name="ids" /></th><th>患者代号</th><th>姓名 / 住院号 / 床号</th><th>分娩方式</th><th>文书</th><th>审核结论</th>
              <th>问题（待处理/已处理）</th><th>待复核项</th><th>已在 HIS 修改</th><th>操作</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.c.id} className="hover:bg-slate-50">
                <td><input type="checkbox" name="ids" value={r.c.id} /></td>
                <td className="font-mono text-xs">{r.c.caseCode}</td>
                <td><Link href={`/cases/${r.c.id}`} className="font-medium text-blue-700 hover:underline">{r.c.patientName || "（未填姓名）"}</Link><div className="text-xs text-slate-500">{r.c.inpatientNo || "—"} / {r.c.bedNo || "—"}</div></td>
                <td>{r.profile?.deliveryMode ?? <span className="text-slate-400">未填</span>}</td>
                <td>{r.docCount}</td>
                <td><Conclusion v={r.conclusion} /></td>
                <td><b className={r.issueCount ? "text-red-700" : ""}>{r.issueCount}</b> <span className="text-xs text-slate-500">（{r.pendingIssues}/{r.doneIssues}）</span></td>
                <td>{r.pendingReviews ? <b className="text-amber-700">{r.pendingReviews}</b> : 0}</td>
                <td>{r.handledDocs}/{r.docCount}</td>
                <td className="whitespace-nowrap"><Link className="btn btn-sm" href={`/cases/${r.c.id}`}>打开</Link> <Link className="btn btn-sm" href={`/print?ids=${r.c.id}`}>打印</Link></td>
              </tr>
            ))}
            {!rows.length && <tr><td colSpan={10} className="py-10 text-center text-slate-500">暂无患者组。可在上方导入 PDF/照片，或点击右上角“载入演示病例”体验完整流程。</td></tr>}
          </tbody>
        </table>
        <div className="flex items-center gap-3 border-t border-slate-100 p-3 text-xs text-slate-500">
          <button className="btn btn-sm">对选中的患者组批量校对</button>
          <span>{NO_ABS}</span>
        </div>
      </form>
    </div>
  );
}
