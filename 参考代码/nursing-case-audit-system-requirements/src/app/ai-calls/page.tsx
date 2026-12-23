import { desc } from "drizzle-orm";
import { db } from "@/db";
import { aiCall } from "@/db/schema";
import { getLlm } from "@/lib/core";
import { sp1 } from "@/components/ui";

export const dynamic = "force-dynamic";

export default async function AiCalls({ searchParams }: { searchParams: Promise<Record<string, string | string[] | undefined>> }) {
  const sp = await searchParams;
  const rows = await db.select().from(aiCall).orderBy(desc(aiCall.id)).limit(200);
  const llm = await getLlm();
  const sel = rows.find((r) => String(r.id) === sp1(sp.id));
  return (
    <div>
      <h1 className="text-xl font-semibold">模型调用记录</h1>
      <p className="mb-3 text-sm text-slate-500">仅在开启“大模型辅助”后才会产生记录。当前：{llm.enabled ? "已开启" : "未开启（软件不发起任何网络请求）"}。请求与响应正文保存在本机，AI 输出只生成复核项，不生成问题项。</p>
      {sel && (
        <div className="card mb-4"><h3 className="mb-2 font-semibold">调用 #{sel.id} 详情（{sel.callType}）</h3>
          <div className="mb-2 text-xs text-slate-600">状态：{sel.status}　模型：{sel.model}　遮蔽：{sel.masked ? "是" : "否"}　耗时：{sel.durationMs}ms　用量：{sel.usageJson || "—"} {sel.errorMessage && <span className="text-red-700">错误：{sel.errorMessage}</span>}</div>
          <div className="grid gap-3 md:grid-cols-2"><div><div className="lbl">请求</div><pre className="max-h-72 overflow-auto whitespace-pre-wrap rounded bg-slate-50 p-2 text-xs">{sel.requestText}</pre></div>
            <div><div className="lbl">响应</div><pre className="max-h-72 overflow-auto whitespace-pre-wrap rounded bg-slate-50 p-2 text-xs">{sel.responseJson}</pre></div></div></div>
      )}
      <div className="card overflow-x-auto p-0"><table className="tbl"><thead><tr><th>时间</th><th>操作人</th><th>患者代号</th><th>类型</th><th>规则</th><th>模型</th><th>已遮蔽</th><th>耗时</th><th>结果</th><th></th></tr></thead>
        <tbody>{rows.map((r) => <tr key={r.id}><td className="whitespace-nowrap text-xs">{r.startedAt.replace("T", " ")}</td><td>{r.operator}</td><td className="font-mono text-xs">{r.caseCode}</td><td>{r.callType}</td><td className="font-mono text-xs">{r.ruleNo}</td><td className="text-xs">{r.model}</td><td>{r.masked ? "是" : "否"}</td><td>{r.durationMs}ms</td>
          <td className={r.status === "成功" ? "text-green-700" : "text-red-700"}>{r.status}<div className="text-xs">{r.errorMessage.slice(0, 40)}</div></td><td><a className="btn btn-sm" href={`/ai-calls?id=${r.id}`}>详情</a></td></tr>)}
          {!rows.length && <tr><td colSpan={10} className="py-8 text-center text-slate-500">暂无调用记录。</td></tr>}</tbody></table></div>
    </div>
  );
}
