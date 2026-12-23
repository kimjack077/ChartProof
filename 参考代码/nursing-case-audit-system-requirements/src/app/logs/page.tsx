import { and, desc, eq, gte, like, lte, type SQL } from "drizzle-orm";
import { db } from "@/db";
import { operationLog } from "@/db/schema";
import { sp1 } from "@/components/ui";

export const dynamic = "force-dynamic";

export default async function LogsPage({ searchParams }: { searchParams: Promise<Record<string, string | string[] | undefined>> }) {
  const sp = await searchParams;
  const from = sp1(sp.from) ?? "";
  const to = sp1(sp.to) ?? "";
  const op = (sp1(sp.op) ?? "").trim();
  const act = (sp1(sp.act) ?? "").trim();
  const conds: SQL[] = [];
  if (from) conds.push(gte(operationLog.operatedAt, from));
  if (to) conds.push(lte(operationLog.operatedAt, to + "T23:59:59"));
  if (op) conds.push(like(operationLog.operatorName, `%${op}%`));
  if (act) conds.push(eq(operationLog.actionType, act));
  const rows = await db.select().from(operationLog).where(conds.length ? and(...conds) : undefined).orderBy(desc(operationLog.id)).limit(300);
  const all = await db.selectDistinct({ a: operationLog.actionType }).from(operationLog);
  const sel = sp1(sp.id);
  return (
    <div>
      <h1 className="text-xl font-semibold">操作日志</h1>
      <p className="mb-3 text-sm text-slate-500">记录当前操作人（默认“本机操作人”）和 Windows 用户名，时间取本机时间。日志只追加，界面不提供删除功能；不记录密钥和患者标识。</p>
      <form className="mb-3 flex flex-wrap items-end gap-2">
        <div><label className="lbl">起始日期</label><input type="date" name="from" defaultValue={from} className="input" /></div>
        <div><label className="lbl">结束日期</label><input type="date" name="to" defaultValue={to} className="input" /></div>
        <div><label className="lbl">操作人</label><input name="op" defaultValue={op} className="input" /></div>
        <div><label className="lbl">操作类型</label><select name="act" defaultValue={act} className="input"><option value="">全部</option>{all.map((x) => <option key={x.a}>{x.a}</option>)}</select></div>
        <button className="btn">查询</button><span className="text-xs text-slate-500">最多显示最近 300 条</span>
      </form>
      <div className="card overflow-x-auto p-0"><table className="tbl"><thead><tr><th>时间</th><th>操作人</th><th>Windows 用户</th><th>操作类型</th><th>对象</th><th>详情</th><th>结果</th></tr></thead>
        <tbody>{rows.map((l) => (
          <tr key={l.id} className={String(l.id) === sel ? "bg-yellow-50" : ""}><td className="whitespace-nowrap text-xs">{l.operatedAt.replace("T", " ")}</td><td>{l.operatorName}</td><td>{l.windowsUser}</td><td>{l.actionType}</td><td className="text-xs">{l.objectType} {l.objectId}</td>
            <td className="max-w-xl break-all text-xs text-slate-600">{l.detail}</td><td className={l.result === "成功" ? "text-green-700" : "text-red-700"}>{l.result}</td></tr>))}
          {!rows.length && <tr><td colSpan={7} className="py-8 text-center text-slate-500">没有符合条件的日志。</td></tr>}</tbody></table></div>
    </div>
  );
}
