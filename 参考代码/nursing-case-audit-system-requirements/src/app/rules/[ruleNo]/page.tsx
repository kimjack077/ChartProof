import Link from "next/link";
import { eq } from "drizzle-orm";
import { db } from "@/db";
import { docType, problemType, rule, ruleTestCase, ruleVersion } from "@/db/schema";
import { Flash, Pending, sp1 } from "@/components/ui";
import { addTestCase, runRuleTests, saveRule } from "@/lib/actions-admin";
import { CONDITION_TYPES } from "@/lib/engine";
import { j } from "@/lib/runner";

export const dynamic = "force-dynamic";

export default async function RuleEdit({ params, searchParams }: { params: Promise<{ ruleNo: string }>; searchParams: Promise<Record<string, string | string[] | undefined>> }) {
  const { ruleNo: rn } = await params;
  const sp = await searchParams;
  const ruleNo = decodeURIComponent(rn);
  const isNew = ruleNo === "new";
  const [r] = isNew ? [undefined] : await db.select().from(rule).where(eq(rule.ruleNo, ruleNo));
  if (!isNew && !r) return <div className="card">规则不存在。<Link href="/rules" className="text-blue-700 underline">返回台账</Link></div>;
  const types = await db.select().from(docType);
  const pts = await db.select().from(problemType).orderBy(problemType.id);
  const vers = r ? await db.select().from(ruleVersion).where(eq(ruleVersion.ruleNo, ruleNo)).orderBy(ruleVersion.version) : [];
  const tests = r ? await db.select().from(ruleTestCase).where(eq(ruleTestCase.ruleNo, ruleNo)) : [];
  const back = `/rules/${ruleNo}`;
  const cond = r ? JSON.stringify(j(r.conditionJson, {}), null, 2) : JSON.stringify({ type: "keyword_hint", pattern: "关键词" }, null, 2);
  return (
    <div className="max-w-5xl">
      <div className="mb-3 text-xs text-slate-500"><Link href="/rules" className="hover:underline">规则台账</Link> / {isNew ? "新增规则" : r!.ruleNo}</div>
      <h1 className="mb-1 text-xl font-semibold">{isNew ? "新增规则" : `${r!.ruleNo} ${r!.name}`} {r && <span className="text-sm font-normal text-slate-500">v{r.version}</span>} {r && <Pending v={r.confirmationStatus} />}</h1>
      <Flash msg={sp1(sp.msg)} />
      <form action={saveRule} className="card grid grid-cols-2 gap-3 md:grid-cols-4">
        <input type="hidden" name="back" value={isNew ? "/rules/new" : back} />{r && <input type="hidden" name="id" value={r.id} />}
        <div><label className="lbl">规则编号</label><input name="ruleNo" defaultValue={r?.ruleNo} readOnly={!!r} className="input" placeholder="R-DC-09" /></div>
        <div className="col-span-1 md:col-span-2"><label className="lbl">规则名称</label><input name="name" defaultValue={r?.name} className="input" required /></div>
        <div><label className="lbl">规则族</label><select name="ruleFamily" defaultValue={r?.ruleFamily ?? "单文书"} className="input">{["单文书", "跨文书", "应有文书", "医嘱频次", "全文检索"].map((x) => <option key={x}>{x}</option>)}</select></div>
        <div><label className="lbl">自动化层级</label><select name="tier" defaultValue={r?.tier ?? "L1"} className="input"><option value="L1">L1 可自动判定（输出问题项）</option><option value="L2">L2 辅助提示（输出复核项）</option><option value="L3">L3 暂不自动判定（人工检查清单）</option></select></div>
        <div><label className="lbl">严重程度</label><select name="severity" defaultValue={r?.severity ?? "警告"} className="input"><option>严重</option><option>警告</option><option>提示</option></select></div>
        <div><label className="lbl">确认状态</label><select name="confirmationStatus" defaultValue={r?.confirmationStatus ?? "待科室确认"} className="input"><option>待科室确认</option><option>已确认</option></select></div>
        <div className="flex items-end gap-3 pb-1 text-sm"><label><input type="checkbox" name="enabled" defaultChecked={r?.enabled ?? false} /> 启用</label><label><input type="checkbox" name="aiAssist" defaultChecked={r?.aiAssist} /> 大模型可辅助</label></div>
        <div className="col-span-2"><label className="lbl">适用文书编码（逗号分隔，* 表示全部）：{types.map((t) => t.code).join(" ")}</label><input name="docTypes" defaultValue={r ? j<string[]>(r.docTypesJson, []).join(",") : ""} className="input" /></div>
        <div className="col-span-2"><label className="lbl">对应问题类型序号（逗号分隔，附录 A）</label><input name="problemTypes" defaultValue={r ? j<number[]>(r.problemTypesJson, []).join(",") : ""} className="input" list="pts" />
          <datalist id="pts">{pts.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}</datalist></div>
        <div className="col-span-2"><label className="lbl">触发前提</label><input name="premise" defaultValue={r?.premise} className="input" /></div>
        <div className="col-span-2"><label className="lbl">依赖的病例概况项（逗号分隔，如 deliveryMode,analgesia）</label><input name="requiresProfile" defaultValue={r ? j<string[]>(r.requiresProfileJson, []).join(",") : ""} className="input" /></div>
        <div className="col-span-2"><label className="lbl">所需字段</label><input name="requiredFields" defaultValue={r?.requiredFields} className="input" /></div>
        <div className="col-span-2"><label className="lbl">原文定位方式</label><input name="locator" defaultValue={r?.locator} className="input" /></div>
        <div className="col-span-4"><label className="lbl">比较条件 / 时间窗 / 参数（JSON，type 可选：{CONDITION_TYPES.join("、")}）</label><textarea name="conditionJson" rows={9} defaultValue={cond} className="input font-mono text-xs" /></div>
        <div className="col-span-2"><label className="lbl">提示语模板（可用 {"{prev} {next} {th}"} 等变量，留空用默认）</label><input name="messageTemplate" defaultValue={r?.messageTemplate} className="input" /></div>
        <div className="col-span-2"><label className="lbl">修改建议</label><input name="suggestionTemplate" defaultValue={r?.suggestionTemplate} className="input" /></div>
        <div className="col-span-2"><label className="lbl">关键字段识别质量要求</label><input name="qualityRequirement" defaultValue={r?.qualityRequirement ?? "关键字段置信度低于门槛时转人工复核"} className="input" /></div>
        <div className="col-span-2"><label className="lbl">例外条件（每行一个正则，命中的发现不报问题）</label><textarea name="exceptions" rows={2} defaultValue={r ? j<string[]>(r.exceptionJson, []).join("\n") : ""} className="input font-mono text-xs" /></div>
        <div className="col-span-2"><label className="lbl">大模型检查指令（仅 L2/L3 可辅助）</label><input name="aiInstruction" defaultValue={r?.aiInstruction} className="input" /></div>
        <div><label className="lbl">依据来源</label><input name="basis" defaultValue={r?.basis} className="input" /></div>
        <div><label className="lbl">负责人</label><input name="owner" defaultValue={r?.owner ?? "待定"} className="input" /></div>
        <div className="col-span-2"><label className="lbl">修改说明（写入版本记录）</label><input name="changeNote" className="input" placeholder="例如：阈值由 240 分钟调整为 180 分钟" /></div>
        <div className="col-span-4 flex gap-2"><button className="btn btn-primary">保存（版本号 +1）</button><Link href="/rules" className="btn">返回</Link></div>
      </form>

      {r && (
        <div className="mt-4 grid gap-4 lg:grid-cols-2">
          <div className="card">
            <h3 className="mb-2 text-sm font-semibold">版本记录</h3>
            <table className="tbl"><thead><tr><th>版本</th><th>修改人</th><th>时间</th><th>说明</th></tr></thead><tbody>{[...vers].reverse().map((v) => <tr key={v.id}><td>v{v.version}</td><td>{v.changedBy}</td><td className="text-xs">{v.changedAt.replace("T", " ")}</td><td className="text-xs">{v.changeNote}</td></tr>)}</tbody></table>
          </div>
          <div className="card">
            <div className="mb-2 flex items-center justify-between"><h3 className="text-sm font-semibold">测试用例（{tests.length}）</h3>
              <form action={runRuleTests}><input type="hidden" name="back" value={back} /><input type="hidden" name="ruleNo" value={r.ruleNo} /><button className="btn btn-sm btn-primary">运行本规则用例</button></form></div>
            <table className="tbl"><thead><tr><th>编号</th><th>类型</th><th>输入</th><th>期望</th><th>实际</th></tr></thead>
              <tbody>{tests.map((t) => <tr key={t.id}><td className="font-mono text-[11px]">{t.caseNo}</td><td>{t.caseType}</td><td className="max-w-40 whitespace-pre-wrap font-mono text-[11px]">{t.inputText.slice(0, 100)}</td><td>{t.expectedResult}</td><td className={t.note === "通过" ? "text-green-700" : t.note ? "text-red-700" : ""}>{t.actualResult || "—"}</td></tr>)}</tbody></table>
            <details className="mt-2"><summary className="cursor-pointer text-xs text-blue-700">＋ 新增测试用例</summary>
              <form action={addTestCase} className="mt-2 grid grid-cols-2 gap-2"><input type="hidden" name="back" value={back} /><input type="hidden" name="ruleNo" value={r.ruleNo} />
                <select name="caseType" className="input"><option value="hit">应命中</option><option value="miss">不应命中</option><option value="boundary">边界/例外</option><option value="normal">正常样本</option></select>
                <select name="expectedResult" className="input"><option value="hit">hit</option><option value="miss">miss</option><option value="needs_review">needs_review</option><option value="skipped">skipped</option></select>
                <input name="docCode" className="input" placeholder="文书编码，如 DC" defaultValue={j<string[]>(r.docTypesJson, [])[0] === "*" ? "TW" : j<string[]>(r.docTypesJson, [])[0]} /><input name="profileJson" className="input" placeholder='概况 JSON，如 {"analgesia":true}' />
                <textarea name="inputText" rows={4} className="input col-span-2 font-mono text-xs" placeholder={"每行一条；多文书用 @@CC 分隔"} /><button className="btn btn-primary col-span-2">添加</button></form></details>
          </div>
        </div>
      )}
    </div>
  );
}
