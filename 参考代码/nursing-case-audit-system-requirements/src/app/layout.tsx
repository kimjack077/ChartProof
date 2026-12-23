import type { Metadata } from "next";
import Link from "next/link";
import type { ReactNode } from "react";
import { getActor, getLlm } from "@/lib/core";
import { maybeAutoBackup } from "@/lib/backup";
import { ensureSeed } from "@/lib/seed";
import "./globals.css";

export const metadata: Metadata = {
  title: "护理病例校对审核系统",
  description: "护理文书录入 HIS 之后的本地质量检查辅助工具",
};
export const dynamic = "force-dynamic";

const NAV: [string, string][] = [
  ["/", "患者组 / 病例"],
  ["/recycle", "回收站"],
  ["/rules", "规则台账"],
  ["/templates", "文书类型与模板"],
  ["/dictionary", "词典管理"],
  ["/staff", "人员名册"],
  ["/logs", "操作日志"],
  ["/ai-calls", "模型调用记录"],
  ["/settings", "设置与备份"],
  ["/about", "关于 / 使用说明"],
];

export default async function RootLayout({ children }: { children: ReactNode }) {
  await ensureSeed();
  void maybeAutoBackup();
  const [actor, llm] = await Promise.all([getActor(), getLlm()]);
  return (
    <html lang="zh-CN">
      <body className="bg-slate-100 text-slate-900 antialiased">
        <div className="no-print flex items-center justify-between bg-slate-900 px-4 py-2 text-sm text-white">
          <Link href="/" className="font-semibold tracking-wide">🩺 护理病例校对审核系统 <span className="ml-1 text-xs font-normal text-slate-400">ChartProof · 录入 HIS 后的文书质量检查辅助工具</span></Link>
          <div className="flex items-center gap-3 text-xs">
            <span className={`rounded px-2 py-0.5 font-medium ${llm.enabled ? "bg-amber-400 text-slate-900" : "bg-emerald-500 text-white"}`}>{llm.enabled ? "大模型辅助已开启" : "离线模式"}</span>
            <span className="text-slate-300">当前操作人：{actor.name}　Windows 用户：{actor.windowsUser || "—"}</span>
          </div>
        </div>
        <div className="flex min-h-[calc(100vh-40px)]">
          <nav className="no-print w-44 shrink-0 border-r border-slate-200 bg-white p-2 text-sm">
            {NAV.map(([h, t]) => (
              <Link key={h} href={h} className="block rounded px-3 py-2 text-slate-700 hover:bg-blue-50 hover:text-blue-700">{t}</Link>
            ))}
            <div className="mt-4 rounded bg-orange-50 p-2 text-[11px] leading-snug text-orange-800">规则参数均为默认说法，标注“待科室确认”，确认前仅供试用提示，不作为正式考核依据。</div>
          </nav>
          <main className="min-w-0 flex-1 p-4">{children}</main>
        </div>
      </body>
    </html>
  );
}
