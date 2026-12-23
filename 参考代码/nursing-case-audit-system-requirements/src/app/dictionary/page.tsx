import { db } from "@/db";
import { dictionary } from "@/db/schema";
import { Flash, Pending, sp1 } from "@/components/ui";
import { importDictCsv, saveDict, toggleDict } from "@/lib/actions-admin";
import { j } from "@/lib/runner";

export const dynamic = "force-dynamic";
const TYPES: Record<string, string> = { drug: "药名（别名/允许途径/剂量单位）", exam: "检查/会诊/治疗项目", frequency: "频次代码", synonym: "术语与同义词/缩写", unit: "单位", diagnosis: "诊断与手术名称关键词", exception: "例外情形用词" };

export default async function DictPage({ searchParams }: { searchParams: Promise<Record<string, string | string[] | undefined>> }) {
  const sp = await searchParams;
  const t = sp1(sp.t) ?? "";
  const q = (sp1(sp.q) ?? "").trim();
  let rows = await db.select().from(dictionary).orderBy(dictionary.dictType, dictionary.id);
  const counts = (k: string) => rows.filter((r) => r.dictType === k).length;
  if (t) rows = rows.filter((r) => r.dictType === t);
  if (q) rows = rows.filter((r) => r.term.includes(q) || r.aliasesJson.includes(q));
  const back = `/dictionary${t ? `?t=${t}` : ""}`;
  return (
    <div>
      <div className="mb-3 flex flex-wrap items-end justify-between gap-2">
        <div><h1 className="text-xl font-semibold">词典管理</h1><p className="text-sm text-slate-500">预置词只包含历年汇总和勾选表中出现的词，标“待科室确认”；其余由维护人员逐步添加。词典为空时依赖词典的规则自动跳过并说明原因。修改保留版本、修改人和时间并记入日志。</p></div>
        <div className="flex gap-2"><a className="btn" href="/api/export?kind=dict">导出 CSV</a></div>
      </div>
      <Flash msg={sp1(sp.msg)} />
      <div className="mb-3 flex flex-wrap gap-1 text-sm">
        <a href="/dictionary" className={`btn btn-sm ${!t ? "btn-primary" : ""}`}>全部</a>
        {Object.entries(TYPES).map(([k, v]) => <a key={k} href={`/dictionary?t=${k}`} className={`btn btn-sm ${t === k ? "btn-primary" : ""}`}>{v.split("（")[0]} ({counts(k)})</a>)}
        <form className="ml-auto flex gap-1"><input type="hidden" name="t" value={t} /><input name="q" defaultValue={q} placeholder="检索术语/别名" className="input w-44" /><button className="btn btn-sm">检索</button></form>
      </div>
      <div className="grid gap-4 lg:grid-cols-[1fr_340px]">
        <div className="card overflow-x-auto p-0"><table className="tbl"><thead><tr><th>类别</th><th>术语</th><th>别名</th><th>属性</th><th>状态</th><th>版本</th><th>操作</th></tr></thead>
          <tbody>{rows.map((r) => (
            <tr key={r.id} className={r.enabled ? "" : "text-slate-400"}><td className="text-xs">{TYPES[r.dictType]?.split("（")[0] ?? r.dictType}</td><td className="font-medium">{r.term}</td>
              <td className="text-xs">{j<string[]>(r.aliasesJson, []).join("、")}</td><td className="max-w-56 break-all font-mono text-[11px]">{r.attrsJson === "{}" ? "" : r.attrsJson}</td>
              <td><Pending v={r.confirmationStatus} /> {!r.enabled && <span className="tag bg-slate-200">停用</span>}</td><td>v{r.version}<div className="text-[10px] text-slate-400">{r.updatedBy} {r.updatedAt.slice(5, 16).replace("T", " ")}</div></td>
              <td><form action={toggleDict}><input type="hidden" name="back" value={back} /><input type="hidden" name="id" value={r.id} /><input type="hidden" name="enabled" value={r.enabled ? "0" : "1"} /><button className="btn btn-sm">{r.enabled ? "停用" : "启用"}</button></form></td></tr>))}</tbody></table></div>
        <div className="space-y-4">
          <div className="card"><h3 className="mb-2 text-sm font-semibold">新增 / 修改词条</h3>
            <form action={saveDict} className="space-y-2"><input type="hidden" name="back" value={back} />
              <select name="dictType" defaultValue={t || "drug"} className="input">{Object.entries(TYPES).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select>
              <input name="term" placeholder="术语" className="input" required /><input name="aliases" placeholder="别名（逗号分隔）" className="input" />
              <textarea name="attrs" rows={3} placeholder={'属性 JSON，如 {"routes":["肌注"]} 或 {"minutes":120}'} className="input font-mono text-xs" />
              <select name="confirmationStatus" className="input"><option>待科室确认</option><option>已确认</option></select><input name="note" placeholder="备注" className="input" />
              <label className="text-sm"><input type="checkbox" name="enabled" defaultChecked /> 启用</label><button className="btn btn-primary w-full">保存</button></form>
            <p className="mt-2 text-xs text-slate-500">同名词条再次保存会新增一条；要修改已有词条请停用后新增，或用 CSV 批量维护。</p></div>
          <div className="card"><h3 className="mb-2 text-sm font-semibold">CSV 导入</h3>
            <form action={importDictCsv} className="space-y-2"><input type="hidden" name="back" value={back} /><input type="file" name="file" accept=".csv" className="text-xs" />
              <p className="text-xs text-slate-500">列：类别,术语,别名(用 | 分隔),属性JSON。类别取值：drug / exam / frequency / synonym / unit / diagnosis / exception。</p><button className="btn w-full">导入</button></form></div>
        </div>
      </div>
    </div>
  );
}
