import Link from "next/link";
import { db } from "@/db";
import { docType, problemType, rule, ruleTestCase } from "@/db/schema";
import { Flash, Pending, Severity, Tier, sp1 } from "@/components/ui";
import { runRuleTests, saveExpectedCfg, saveProblemTypeNote, toggleRule } from "@/lib/actions-admin";
import { getSettingRaw } from "@/lib/core";
import { j } from "@/lib/runner";
import { EXPECTED_CFG } from "@/lib/seed-data";

export const dynamic = "force-dynamic";

export default async function RulesPage({ searchParams }: { searchParams: Promise<Record<string, string | string[] | undefined>> }) {
  const sp = await searchParams;
  const view = sp1(sp.view) ?? "types";
  const fdoc = sp1(sp.doc) ?? "";
  const ftier = sp1(sp.tier) ?? "";
  const fq = (sp1(sp.q) ?? "").trim();
  const fst = sp1(sp.st) ?? "";
  const [pts, rules, types, tests] = await Promise.all([
    db.select().from(problemType).orderBy(problemType.id), db.select().from(rule).orderBy(rule.ruleNo), db.select().from(docType).orderBy(docType.sortOrder), db.select().from(ruleTestCase).orderBy(ruleTestCase.caseNo),
  ]);
  const cfg = await getSettingRaw<Record<string, string[]>>("expected_docs", EXPECTED_CFG);
  const ptRules = (id: number) => rules.filter((r) => j<number[]>(r.problemTypesJson, []).includes(id));
  const cnt = (t: string) => pts.filter((p) => p.tier === t).length;
  const back = `/rules?view=${view}`;

  let fp = pts;
  if (fdoc) fp = fp.filter((p) => p.docCode === fdoc);
  if (ftier) fp = fp.filter((p) => p.tier === ftier);
  if (fq) fp = fp.filter((p) => p.name.includes(fq) || ptRules(p.id).some((r) => r.ruleNo.includes(fq) || r.name.includes(fq)));
  let fr = rules;
  if (fdoc) fr = fr.filter((r) => j<string[]>(r.docTypesJson, []).includes(fdoc) || j<string[]>(r.docTypesJson, []).includes("*"));
  if (ftier) fr = fr.filter((r) => r.tier === ftier);
  if (fq) fr = fr.filter((r) => r.ruleNo.includes(fq) || r.name.includes(fq));
  if (fst === "pending") fr = fr.filter((r) => r.confirmationStatus !== "已确认");
  if (fst === "disabled") fr = fr.filter((r) => !r.enabled);

  return (
    <div>
      <div className="mb-4 flex flex-wrap items-end justify-between gap-2">
        <div>
          <h1 className="text-xl font-semibold">规则台账</h1>
          <p className="text-sm text-slate-500">两层结构：第一层为历年汇总的 94 种问题类型，第二层为具体规则（多对多）。清楚区分“可自动查 / 仅辅助提示 / 仍需人工查”。</p>
        </div>
        <div className="flex flex-wrap gap-2 text-sm">
          <Link href="/rules/new" className="btn btn-primary">＋ 新增规则</Link>
          <a className="btn" href="/api/export?kind=ledger&format=xlsx">导出 Excel</a><a className="btn" href="/api/export?kind=ledger&format=json">导出 JSON</a><a className="btn" href="/api/export?kind=ledger&format=csv&sheet=规则">导出 CSV</a>
        </div>
      </div>
      <Flash msg={sp1(sp.msg)} />
      <div className="mb-3 grid grid-cols-2 gap-2 text-sm md:grid-cols-5">
        <div className="card py-2"><div className="text-xs text-slate-500">问题类型</div><b className="text-lg">{pts.length}</b></div>
        <div className="card border-emerald-300 py-2"><div className="text-xs text-slate-500">L1 可自动判定</div><b className="text-lg text-emerald-700">{cnt("L1")}</b></div>
        <div className="card border-yellow-300 py-2"><div className="text-xs text-slate-500">L2 仅辅助提示</div><b className="text-lg text-yellow-700">{cnt("L2")}</b></div>
        <div className="card py-2"><div className="text-xs text-slate-500">L3 仍需人工查</div><b className="text-lg">{cnt("L3")}</b></div>
        <div className="card py-2"><div className="text-xs text-slate-500">规则总数 / 待科室确认</div><b className="text-lg">{rules.length} / {rules.filter((r) => r.confirmationStatus !== "已确认").length}</b></div>
      </div>
      <div className="mb-3 flex gap-1 border-b border-slate-300">
        {[["types", "按问题类型（第一层）"], ["rules", "按规则（第二层）"], ["expected", "应有文书清单"], ["tests", `规则测试用例（${tests.length}）`]].map(([k, t]) => (
          <Link key={k} href={`/rules?view=${k}`} className={`rounded-t px-3 py-2 text-sm ${view === k ? "border border-b-0 border-slate-300 bg-white font-semibold text-blue-700" : "text-slate-600 hover:bg-white"}`}>{t}</Link>))}
      </div>

      {(view === "types" || view === "rules") && (
        <form method="get" className="mb-3 flex flex-wrap items-end gap-2"><input type="hidden" name="view" value={view} />
          <div><label className="lbl">文书</label><select name="doc" defaultValue={fdoc} className="input"><option value="">全部</option>{types.map((t) => <option key={t.code} value={t.code}>{t.name}</option>)}</select></div>
          <div><label className="lbl">层级</label><select name="tier" defaultValue={ftier} className="input"><option value="">全部</option><option>L1</option><option>L2</option><option>L3</option></select></div>
          {view === "rules" && <div><label className="lbl">状态</label><select name="st" defaultValue={fst} className="input"><option value="">全部</option><option value="pending">待科室确认</option><option value="disabled">已停用</option></select></div>}
          <div><label className="lbl">关键词</label><input name="q" defaultValue={fq} className="input" /></div><button className="btn">筛选</button></form>
      )}

      {view === "types" && (
        <div className="card overflow-x-auto p-0"><table className="tbl">
          <thead><tr><th>#</th><th>文书</th><th>问题类型</th><th>历年条数</th><th>自动化层级</th><th>对应规则</th><th>确认状态</th><th>说明</th></tr></thead>
          <tbody>{fp.map((p) => (
            <tr key={p.id}><td>{p.id}</td><td>{types.find((t) => t.code === p.docCode)?.name}</td><td>{p.name}</td><td>{p.count}</td><td><Tier v={p.tier} /></td>
              <td className="text-xs">{ptRules(p.id).map((r) => <div key={r.id}><Link href={`/rules/${r.ruleNo}`} className="text-blue-700 hover:underline">{r.ruleNo}</Link> {r.name} <Tier v={r.tier} /></div>)}{!ptRules(p.id).length && <span className="text-slate-400">暂无可执行规则</span>}</td>
              <td><form action={saveProblemTypeNote} className="flex flex-col gap-1"><input type="hidden" name="back" value={back} /><input type="hidden" name="id" value={p.id} />
                <select name="confirmationStatus" defaultValue={p.confirmationStatus} className="input w-28 py-0.5 text-xs"><option>待科室确认</option><option>已确认</option></select>
                <input name="note" defaultValue={p.note} placeholder="说明" className="input py-0.5 text-xs" /><button className="btn btn-sm">存</button></form></td>
              <td className="text-xs text-slate-500">{p.note}</td></tr>))}</tbody></table></div>
      )}

      {view === "rules" && (
        <div className="card overflow-x-auto p-0"><table className="tbl">
          <thead><tr><th>规则编号</th><th>名称</th><th>规则族</th><th>适用文书</th><th>层级</th><th>严重程度</th><th>问题类型</th><th>确认状态</th><th>版本</th><th>启用</th><th>操作</th></tr></thead>
          <tbody>{fr.map((r) => (
            <tr key={r.id} className={r.enabled ? "" : "bg-slate-50 text-slate-400"}>
              <td className="font-mono text-xs"><Link href={`/rules/${r.ruleNo}`} className="text-blue-700 hover:underline">{r.ruleNo}</Link></td><td>{r.name}{r.aiAssist && <span className="ml-1 tag bg-purple-100 text-purple-800">AI可辅助</span>}</td>
              <td className="text-xs">{r.ruleFamily}</td><td className="text-xs">{j<string[]>(r.docTypesJson, []).join(" ")}</td><td><Tier v={r.tier} /></td><td><Severity v={r.severity} /></td>
              <td className="text-xs">{j<number[]>(r.problemTypesJson, []).map((x) => `#${x}`).join(" ")}</td><td><Pending v={r.confirmationStatus} /></td><td>v{r.version}</td><td>{r.enabled ? "是" : "否"}</td>
              <td><form action={toggleRule}><input type="hidden" name="back" value={back} /><input type="hidden" name="ruleNo" value={r.ruleNo} /><input type="hidden" name="enabled" value={r.enabled ? "0" : "1"} /><button className="btn btn-sm">{r.enabled ? "停用" : "启用"}</button></form></td></tr>))}</tbody></table></div>
      )}

      {view === "expected" && (
        <div className="card max-w-2xl">
          <h3 className="mb-1 font-semibold">应有文书清单（分娩方式/情形 → 文书编码）<Pending v="待科室确认" /></h3>
          <p className="mb-2 text-xs text-slate-500">初稿依据历年 19 个批次 4179 份病例的“有/无”统计（顺产/剖宫产出现率见需求 6.9），只反映历年实际情况，不是科室标准。每行格式：<code>情形：编码,编码</code>。编码：{types.map((t) => `${t.code}=${t.name}`).join("、")}。</p>
          <form action={saveExpectedCfg}><input type="hidden" name="back" value={back} />
            <textarea name="cfg" rows={7} defaultValue={Object.entries(cfg).map(([k, v]) => `${k}：${v.join(",")}`).join("\n")} className="input font-mono" />
            <p className="mt-1 text-xs text-slate-500">“所有病例”对每个患者组都适用；“下病重”仅在病例概况勾选下病重/转 ICU 时适用。催产单、血糖单按情形，不自动要求；护理单适用条件、顺转剖及剖宫产手术相关护理文书待科室确认。</p>
            <button className="btn btn-primary mt-2">保存</button></form>
        </div>
      )}

      {view === "tests" && (
        <div>
          <form action={runRuleTests} className="mb-3"><input type="hidden" name="back" value={back} /><input type="hidden" name="ruleNo" value="" /><button className="btn btn-primary">运行全部测试用例</button>
            <span className="ml-2 text-xs text-slate-500">用结构化文本直接驱动规则引擎（不经识别），对比期望与实际结果。用例均为自造数据。</span></form>
          <div className="card overflow-x-auto p-0"><table className="tbl"><thead><tr><th>用例编号</th><th>规则</th><th>类型</th><th>输入摘录</th><th>期望</th><th>实际</th><th>结论</th></tr></thead>
            <tbody>{tests.map((t) => (
              <tr key={t.id}><td className="font-mono text-xs">{t.caseNo}</td><td className="font-mono text-xs"><Link className="text-blue-700" href={`/rules/${t.ruleNo}`}>{t.ruleNo}</Link></td><td>{{ hit: "应命中", miss: "不应命中", boundary: "边界/例外", normal: "正常样本" }[t.caseType] ?? t.caseType}</td>
                <td className="max-w-md whitespace-pre-wrap font-mono text-[11px]">{t.inputText.slice(0, 160)}</td><td>{t.expectedResult}</td><td>{t.actualResult || "—"}</td>
                <td className={t.note === "通过" ? "text-green-700" : "text-red-700"}>{t.note || "未运行"}</td></tr>))}</tbody></table></div>
        </div>
      )}
    </div>
  );
}
