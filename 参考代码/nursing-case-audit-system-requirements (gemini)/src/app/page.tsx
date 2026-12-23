"use client";

import React, { useCallback, useEffect, useState } from "react";
import {
  BookOpen,
  ClipboardCheck,
  DatabaseBackup,
  FileCode2,
  FolderCog,
  HelpCircle,
  ListChecks,
  Scale,
  Settings,
  ShieldCheck,
  Sparkles,
  WifiOff,
  X,
} from "lucide-react";
import { DEFAULT_DATA_DIR, DEFAULT_OPERATOR_NAME, DEFAULT_WINDOWS_USER } from "@/lib/constants";
import { CaseWorkbench } from "@/components/CaseWorkbench";
import { RuleLedgerView } from "@/components/RuleLedgerView";
import { TemplateManagerView } from "@/components/TemplateManagerView";
import { DictStaffView } from "@/components/DictStaffView";
import { AdminModulesView } from "@/components/AdminModulesView";

type MainTab = "workbench" | "tasks" | "rules" | "templates" | "dicts" | "backup" | "settings";

export default function HomePage() {
  const [activeTab, setActiveTab] = useState<MainTab>("workbench");
  const [operatorName, setOperatorName] = useState(DEFAULT_OPERATOR_NAME);
  const [dataDir, setDataDir] = useState(DEFAULT_DATA_DIR);
  const [aiEnabled, setAiEnabled] = useState(false);
  const [toast, setToast] = useState<{ msg: string; type: "ok" | "err" } | null>(null);
  const [showGuide, setShowGuide] = useState(false);

  const showToast = useCallback((msg: string, type: "ok" | "err" = "ok") => {
    setToast({ msg, type });
    setTimeout(() => {
      setToast((cur) => (cur?.msg === msg ? null : cur));
    }, 3500);
  }, []);

  const loadHeaderSettings = useCallback(async () => {
    try {
      const res = await fetch("/api/settings");
      if (!res.ok) return;
      const data = await res.json();
      const s = data.settings ?? {};
      if (s.operator_name) setOperatorName(String(s.operator_name));
      if (s.data_dir) setDataDir(String(s.data_dir));
      if (s.ai_config && typeof s.ai_config.enabled === "boolean") {
        setAiEnabled(Boolean(s.ai_config.enabled));
      }
    } catch {
      // keep defaults
    }
  }, []);

  useEffect(() => {
    loadHeaderSettings();
  }, [loadHeaderSettings]);

  const navItems: Array<{ id: MainTab; label: string; icon: React.ReactNode }> = [
    { id: "workbench", label: "病例校对工作台", icon: <ClipboardCheck className="h-4 w-4" /> },
    { id: "tasks", label: "任务队列", icon: <ListChecks className="h-4 w-4" /> },
    { id: "rules", label: "两层规则台账", icon: <Scale className="h-4 w-4" /> },
    { id: "templates", label: "模板与字段", icon: <FileCode2 className="h-4 w-4" /> },
    { id: "dicts", label: "词典与名册", icon: <BookOpen className="h-4 w-4" /> },
    { id: "backup", label: "备份与回收站", icon: <DatabaseBackup className="h-4 w-4" /> },
    { id: "settings", label: "日志与设置", icon: <Settings className="h-4 w-4" /> },
  ];

  return (
    <div className="flex min-h-screen flex-col bg-slate-50">
      {/* TOP NAVIGATION & STATUS BAR (No login, open-and-use immediately) */}
      <header className="no-print flex h-14 shrink-0 items-center justify-between border-b border-slate-200 bg-white px-4 shadow-2xs">
        <div className="flex items-center gap-4">
          <div className="flex items-center gap-2">
            <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-teal-700 text-white">
              <ShieldCheck className="h-5 w-5" />
            </div>
            <div>
              <div className="text-sm font-bold leading-tight text-slate-900">
                护理病例校对审核系统 <span className="text-teal-700">V7</span>
              </div>
              <div className="text-[10px] text-slate-500">HIS 录入后文书质量检查辅助工具</div>
            </div>
          </div>

          <nav className="ml-2 flex items-center gap-1">
            {navItems.map((item) => (
              <button
                key={item.id}
                onClick={() => setActiveTab(item.id)}
                className={`flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-xs font-medium transition-colors ${
                  activeTab === item.id
                    ? "bg-teal-700 text-white"
                    : "text-slate-600 hover:bg-slate-100 hover:text-slate-900"
                }`}
              >
                {item.icon}
                <span>{item.label}</span>
              </button>
            ))}
          </nav>
        </div>

        <div className="flex items-center gap-2 text-xs">
          {/* Mode Indicator (FR-51) */}
          <button
            onClick={() => setActiveTab("settings")}
            className={`flex items-center gap-1 rounded-full border px-2.5 py-1 font-medium ${
              aiEnabled
                ? "border-purple-300 bg-purple-50 text-purple-800"
                : "border-emerald-300 bg-emerald-50 text-emerald-800"
            }`}
            title={aiEnabled ? "点击管理大模型配置" : "纯离线模式：未开启大模型，软件不发起任何网络请求"}
          >
            {aiEnabled ? <Sparkles className="h-3.5 w-3.5" /> : <WifiOff className="h-3.5 w-3.5" />}
            <span>{aiEnabled ? "大模型辅助已开启" : "离线模式"}</span>
          </button>

          {/* Data Directory Badge (FR-38) */}
          <span
            title="本机数据目录（可在设置中修改迁移）"
            className="hidden xl:flex items-center gap-1 rounded-full border border-slate-200 bg-slate-50 px-2.5 py-1 font-mono text-[11px] text-slate-600"
          >
            <FolderCog className="h-3 w-3" /> {dataDir}
          </span>

          {/* Current Default Operator (FR-50 / Appendix F) */}
          <span
            title={`打开即用（无需登录）｜ 日志同步记录 Windows 用户：${DEFAULT_WINDOWS_USER}`}
            className="rounded-full border border-slate-200 bg-slate-100 px-2.5 py-1 text-[11px] font-medium text-slate-700"
          >
            操作人：{operatorName}
          </span>

          <button
            onClick={() => setShowGuide(true)}
            title="使用引导与操作说明"
            className="rounded-lg border border-slate-200 p-1.5 text-slate-600 hover:bg-slate-100"
          >
            <HelpCircle className="h-4 w-4" />
          </button>
        </div>
      </header>

      {/* ACTIVE VIEW */}
      <main className="flex-1 overflow-hidden">
        {activeTab === "workbench" && (
          <CaseWorkbench operatorName={operatorName} aiEnabled={aiEnabled} onToast={showToast} />
        )}
        {activeTab === "tasks" && (
          <AdminModulesView
            mode="tasks"
            operatorName={operatorName}
            onSettingsChanged={loadHeaderSettings}
            onToast={showToast}
          />
        )}
        {activeTab === "rules" && <RuleLedgerView operatorName={operatorName} onToast={showToast} />}
        {activeTab === "templates" && <TemplateManagerView operatorName={operatorName} onToast={showToast} />}
        {activeTab === "dicts" && <DictStaffView operatorName={operatorName} onToast={showToast} />}
        {activeTab === "backup" && (
          <AdminModulesView
            mode="backup"
            operatorName={operatorName}
            onSettingsChanged={loadHeaderSettings}
            onToast={showToast}
          />
        )}
        {activeTab === "settings" && (
          <AdminModulesView
            mode="settings"
            operatorName={operatorName}
            onSettingsChanged={loadHeaderSettings}
            onToast={showToast}
          />
        )}
      </main>

      {/* TOAST NOTIFICATION */}
      {toast && (
        <div
          className={`no-print fixed bottom-5 right-5 z-50 rounded-lg px-4 py-2.5 text-xs font-medium text-white shadow-lg ${
            toast.type === "err" ? "bg-rose-700" : "bg-slate-900"
          }`}
        >
          {toast.msg}
        </div>
      )}

      {/* QUICK START GUIDE MODAL (9.4) */}
      {showGuide && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4">
          <div className="w-full max-w-xl rounded-xl bg-white p-6 shadow-2xl text-xs">
            <div className="flex items-center justify-between border-b border-slate-200 pb-3">
              <h3 className="text-base font-bold text-slate-900">护理病例校对审核系统 V7 — 操作引导</h3>
              <button onClick={() => setShowGuide(false)} className="text-slate-400 hover:text-slate-700">
                <X className="h-4 w-4" />
              </button>
            </div>
            <ol className="mt-3 list-decimal space-y-2 pl-5 text-slate-700 leading-relaxed">
              <li>
                <strong>打开即用（无需登录）：</strong>进入软件即可直接查看、导入和校对病例；操作留痕默认署名“本机操作人”并同步记录 Windows 用户名。
              </li>
              <li>
                <strong>标准业务流（先录后查）：</strong>在 HIS 完成护理文书录入 → 通过 Microsoft Print to PDF 导出（或手机拍照）→ 在左侧新建/选择患者组并填写病例概况 → 导入文书自动完成文本层判定/OCR与规则校对。
              </li>
              <li>
                <strong>四类结论与一次校对：</strong>系统自动区分 <strong>不合格</strong>（L1可信命中）、<strong>待人工复核</strong>（低置信/L2提示/缺应有文书/AI提示）、<strong>无法校对</strong>、<strong>未发现已配置规则问题</strong>（不等同于绝对合格）。
              </li>
              <li>
                <strong>原文定位与识别校正：</strong>点击问题项或复核项自动跳转原页并高亮；点击页面上的文字块可在线修正 OCR 文字或字段并重跑本地规则（保留人工处理标记）。
              </li>
              <li>
                <strong>回 HIS 修改与打印归档：</strong>可预览/打印 A4 清单（支持隐去姓名/住院号），回 HIS 修改后点击“标记已在HIS修改（已处理）”。
              </li>
              <li>
                <strong>默认纯离线：</strong>大模型/多模态辅助默认关闭，软件不发起任何网络请求；可在“日志与设置”中经知情确认后开启，且只生成“AI 提示”进入复核清单。
              </li>
            </ol>
            <div className="mt-5 flex justify-end">
              <button onClick={() => setShowGuide(false)} className="rounded-lg bg-teal-700 px-4 py-1.5 text-white">
                我知道了
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
