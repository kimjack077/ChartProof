import type { ReactNode } from "react";

export const CONCL_STYLE: Record<string, string> = {
  不合格: "bg-red-100 text-red-800 border border-red-300",
  待人工复核: "bg-amber-100 text-amber-800 border border-amber-300",
  无法校对: "bg-purple-100 text-purple-800 border border-purple-300",
  未发现已配置规则问题: "bg-green-100 text-green-800 border border-green-300",
  未校对: "bg-slate-100 text-slate-600 border border-slate-300",
};
export function Conclusion({ v }: { v: string }) {
  return <span className={`tag ${CONCL_STYLE[v] ?? CONCL_STYLE["未校对"]}`}>{v}</span>;
}
const SEV: Record<string, string> = { 严重: "bg-red-600 text-white", 警告: "bg-amber-500 text-white", 提示: "bg-sky-100 text-sky-800 border border-sky-300" };
export function Severity({ v }: { v: string }) {
  return <span className={`tag ${SEV[v] ?? "bg-slate-200"}`}>{v === "严重" ? "● 严重" : v === "警告" ? "▲ 警告" : "ℹ 提示"}</span>;
}
export function Tier({ v }: { v: string }) {
  const m: Record<string, [string, string]> = { L1: ["L1 可自动判定", "bg-emerald-100 text-emerald-800"], L2: ["L2 辅助提示", "bg-yellow-100 text-yellow-800"], L3: ["L3 人工检查", "bg-slate-200 text-slate-700"] };
  const [t, c] = m[v] ?? [v, "bg-slate-100"];
  return <span className={`tag ${c}`}>{t}</span>;
}
export function Pending({ v }: { v?: string }) {
  if (!v || v === "已确认") return v ? <span className="tag bg-green-100 text-green-800">已确认</span> : null;
  return <span className="tag border border-orange-300 bg-orange-50 text-orange-700">{v}</span>;
}
export function Flash({ msg }: { msg?: string }) {
  if (!msg) return null;
  return <div className="no-print mb-3 rounded-md border border-blue-200 bg-blue-50 px-3 py-2 text-sm text-blue-900">{msg}</div>;
}
export function PageTitle({ title, children, sub }: { title: string; sub?: string; children?: ReactNode }) {
  return (
    <div className="mb-4 flex flex-wrap items-end justify-between gap-2">
      <div>
        <h1 className="text-xl font-semibold text-slate-900">{title}</h1>
        {sub && <p className="mt-0.5 text-sm text-slate-500">{sub}</p>}
      </div>
      <div className="flex flex-wrap items-center gap-2">{children}</div>
    </div>
  );
}
export const NO_ABS = "“未发现已配置规则问题”仅表示本次已配置规则未发现问题，不等同于绝对合格；规则参数待科室确认前仅供试用提示。";
export const SOURCE_LABEL: Record<string, string> = { quality: "识别质量", rule: "规则待复核", l2: "L2 提示", expected_doc: "应有文书待确认", ai: "AI 提示" };
export const RUN_LABEL: Record<string, string> = { hit: "命中", miss: "未命中", skipped: "跳过", needs_review: "待复核", hint: "提示", manual_only: "仅人工检查", error: "执行失败" };
export const ISSUE_STATUS: Record<string, string> = { pending: "待处理", done: "已处理", ignored: "无需处理" };
export const REVIEW_STATUS: Record<string, string> = { pending: "待复核", verified: "已核实", corrected: "已修正" };
export const sp1 = (v: string | string[] | undefined) => (Array.isArray(v) ? v[0] : v);
