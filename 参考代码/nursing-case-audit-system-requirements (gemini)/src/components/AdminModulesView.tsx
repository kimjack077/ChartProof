"use client";

import React, { useCallback, useEffect, useState } from "react";
import {
  ArchiveRestore,
  DatabaseBackup,
  HardDrive,
  Info,
  RefreshCw,
  ScrollText,
  ShieldAlert,
  Sparkles,
  Trash2,
  Wifi,
  WifiOff,
} from "lucide-react";
import { formatDateTime } from "@/lib/constants";

interface TaskRow {
  id: number;
  taskName: string;
  taskType: string;
  status: string;
  progress: number;
  totalPages: number;
  processedPages: number;
  startedAt: string;
  finishedAt: string;
  errorMessage: string;
}

interface BackupRow {
  id: number;
  backupType: string;
  backupPath: string;
  startedAt: string;
  finishedAt: string;
  sizeBytes: number;
  itemCount: number;
  status: string;
}

interface VoidItem {
  id: number;
  caseCode?: string;
  patientName?: string;
  title?: string;
  docTypeName?: string;
  voidReason: string;
  updatedAt: string;
}

interface OpLogRow {
  id: number;
  operatorName: string;
  windowsUser: string;
  operatedAt: string;
  actionType: string;
  objectType: string;
  objectId: string;
  result: string;
  detailJson: Record<string, unknown>;
}

interface AiCallRow {
  id: number;
  operator: string;
  caseCode: string;
  docTitle: string;
  callType: string;
  model: string;
  masked: boolean;
  durationMs: number;
  status: string;
  errorMessage: string;
  startedAt: string;
}

export function AdminModulesView({
  mode,
  operatorName,
  onSettingsChanged,
  onToast,
}: {
  mode: "tasks" | "backup" | "settings";
  operatorName: string;
  onSettingsChanged: () => void;
  onToast: (msg: string, type?: "ok" | "err") => void;
}) {
  const [tasks, setTasks] = useState<TaskRow[]>([]);
  const [backups, setBackups] = useState<BackupRow[]>([]);
  const [voidCases, setVoidCases] = useState<VoidItem[]>([]);
  const [voidDocs, setVoidDocs] = useState<VoidItem[]>([]);
  const [logs, setLogs] = useState<OpLogRow[]>([]);
  const [aiCalls, setAiCalls] = useState<AiCallRow[]>([]);

  const [subTab, setSubTab] = useState<string>("main");
  const [logFilter, setLogFilter] = useState("");
  const [cleanupMonths, setCleanupMonths] = useState(6);

  const [dataDir, setDataDir] = useState("D:\\ChartProof");
  const [opNameSetting, setOpNameSetting] = useState("本机操作人");
  const [backupPolicy, setBackupPolicy] = useState({
    frequency: "daily_first_start",
    keepCount: 7,
    backupDir: "D:\\ChartProof\\backup",
  });
  const [qualityThresholds, setQualityThresholds] = useState({
    minConfidence: 0.85,
    minResolutionShortEdge: 800,
    maxFileSizeMb: 200,
    concurrency: 1,
  });
  const [aiConfig, setAiConfig] = useState({
    enabled: false,
    consentConfirmed: false,
    consentBy: "",
    consentAt: "",
    baseUrl: "",
    apiKey: "",
    apiKeyMasked: "",
    textModel: "",
    multimodalModel: "",
    timeoutSec: 60,
    concurrency: 1,
    maskingEnabled: true,
    autoMultimodalOnImport: false,
  });
  const [versionInfo, setVersionInfo] = useState<{
    appVersion?: string;
    ocrModelVersion?: string;
    dictVersion?: string;
    rulesVersion?: string;
    schemaVersion?: string;
    components?: Array<{ name: string; version: string; license: string; status: string }>;
  }>({});

  const [showConsentModal, setShowConsentModal] = useState(false);
  const [testResult, setTestResult] = useState<string>("");

  const loadData = useCallback(async () => {
    if (mode === "tasks") {
      const res = await fetch("/api/tasks");
      const d = await res.json();
      setTasks(d.tasks ?? []);
    } else if (mode === "backup") {
      const [bRes, rRes] = await Promise.all([fetch("/api/backups"), fetch("/api/recycle-bin")]);
      const bData = await bRes.json();
      const rData = await rRes.json();
      setBackups(bData.backups ?? []);
      setVoidCases(rData.voidCases ?? []);
      setVoidDocs(rData.voidDocs ?? []);
    } else if (mode === "settings") {
      const [lRes, sRes] = await Promise.all([fetch("/api/logs"), fetch("/api/settings")]);
      const lData = await lRes.json();
      const sData = await sRes.json();
      setLogs(lData.logs ?? []);
      setAiCalls(lData.aiCalls ?? []);
      const s = sData.settings ?? {};
      if (s.data_dir) setDataDir(String(s.data_dir));
      if (s.operator_name) setOpNameSetting(String(s.operator_name));
      if (s.backup_policy) setBackupPolicy(s.backup_policy);
      if (s.quality_thresholds) setQualityThresholds(s.quality_thresholds);
      if (s.ai_config) {
        setAiConfig((prev) => ({
          ...prev,
          ...s.ai_config,
          apiKey: s.ai_config.apiKeyMasked || "",
        }));
      }
      setVersionInfo(sData.versionInfo ?? {});
    }
  }, [mode]);

  useEffect(() => {
    setSubTab("main");
    loadData();
  }, [loadData, mode]);

  if (mode === "tasks") {
    return (
      <div className="flex h-[calc(100vh-56px)] flex-col overflow-hidden bg-slate-50 p-4">
        <div className="flex items-center justify-between rounded-xl border border-slate-200 bg-white p-4">
          <div>
            <h2 className="text-base font-bold text-slate-900">识别与校对任务队列（FR-09）</h2>
            <p className="text-xs text-slate-500">默认并发=1顺序执行；单页失败不阻塞其他文书；中断后重新打开可续跑或重试。</p>
          </div>
          <button
            onClick={loadData}
            className="flex items-center gap-1 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs hover:bg-slate-50"
          >
            <RefreshCw className="h-3.5 w-3.5" /> 刷新队列
          </button>
        </div>

        <div className="mt-3 flex-1 overflow-auto rounded-xl border border-slate-200 bg-white">
          <table className="w-full border-collapse text-left text-xs">
            <thead className="sticky top-0 bg-slate-100 text-slate-700">
              <tr>
                <th className="border-b border-slate-200 px-3 py-2">任务编号</th>
                <th className="border-b border-slate-200 px-3 py-2">任务名称</th>
                <th className="border-b border-slate-200 px-3 py-2">类型</th>
                <th className="border-b border-slate-200 px-3 py-2">进度</th>
                <th className="border-b border-slate-200 px-3 py-2">状态</th>
                <th className="border-b border-slate-200 px-3 py-2">失败原因 / 时间</th>
                <th className="border-b border-slate-200 px-3 py-2">操作</th>
              </tr>
            </thead>
            <tbody>
              {tasks.length === 0 ? (
                <tr>
                  <td colSpan={7} className="py-12 text-center text-slate-400">
                    暂无历史任务记录（导入文书时将自动生成任务）
                  </td>
                </tr>
              ) : (
                tasks.map((t) => (
                  <tr key={t.id} className="border-b border-slate-100">
                    <td className="px-3 py-2 font-mono">#{t.id}</td>
                    <td className="px-3 py-2 font-medium">{t.taskName}</td>
                    <td className="px-3 py-2">{t.taskType}</td>
                    <td className="px-3 py-2">
                      {t.processedPages}/{t.totalPages} 页 ({t.progress}%)
                    </td>
                    <td className="px-3 py-2">
                      <span
                        className={`rounded px-1.5 py-0.5 text-[10px] font-semibold ${
                          t.status === "completed"
                            ? "bg-emerald-50 text-emerald-700"
                            : t.status === "failed"
                            ? "bg-rose-50 text-rose-700"
                            : "bg-amber-50 text-amber-800"
                        }`}
                      >
                        {t.status === "completed" ? "已完成" : t.status === "failed" ? "失败" : t.status}
                      </span>
                    </td>
                    <td className="px-3 py-2 text-[11px] text-slate-600">
                      {t.errorMessage ? <span className="text-rose-700">{t.errorMessage}</span> : formatDateTime(t.finishedAt || t.startedAt)}
                    </td>
                    <td className="px-3 py-2">
                      {t.status === "failed" && (
                        <button
                          onClick={async () => {
                            await fetch("/api/tasks", {
                              method: "PATCH",
                              headers: { "Content-Type": "application/json" },
                              body: JSON.stringify({ id: t.id, action: "retry" }),
                            });
                            await loadData();
                            onToast("已重试任务");
                          }}
                          className="rounded bg-teal-700 px-2 py-0.5 text-[10px] text-white"
                        >
                          重试
                        </button>
                      )}
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>
    );
  }

  if (mode === "backup") {
    return (
      <div className="flex h-[calc(100vh-56px)] flex-col overflow-hidden bg-slate-50 p-4">
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-200 bg-white p-4">
          <div className="flex gap-2 text-xs font-medium">
            <button
              onClick={() => setSubTab("main")}
              className={`rounded-lg px-3 py-1.5 ${subTab === "main" ? "bg-teal-700 text-white" : "bg-slate-100 text-slate-700"}`}
            >
              备份与恢复 ({backups.length})
            </button>
            <button
              onClick={() => setSubTab("recycle")}
              className={`rounded-lg px-3 py-1.5 ${subTab === "recycle" ? "bg-teal-700 text-white" : "bg-slate-100 text-slate-700"}`}
            >
              回收站 ({voidCases.length + voidDocs.length})
            </button>
          </div>

          <div className="flex items-center gap-2 text-xs">
            <button
              onClick={async () => {
                const res = await fetch("/api/backups", {
                  method: "POST",
                  headers: { "Content-Type": "application/json" },
                  body: JSON.stringify({ action: "create_backup", backupType: "manual", operatorName }),
                });
                if (res.ok) {
                  await loadData();
                  onToast("已完成完整本地备份（不含模型接口密钥）");
                }
              }}
              className="flex items-center gap-1 rounded-lg bg-teal-700 px-3 py-1.5 font-medium text-white hover:bg-teal-800"
            >
              <DatabaseBackup className="h-3.5 w-3.5" /> 立即手动备份
            </button>
          </div>
        </div>

        {subTab === "main" ? (
          <div className="mt-3 flex flex-1 flex-col gap-3 overflow-auto">
            <div className="rounded-xl border border-slate-200 bg-white p-4 text-xs">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <span className="font-bold text-slate-800">数据保留与手动清理（FR-43）：</span>
                  <span className="text-slate-600">数据默认永久保留；自动清理默认关闭。可手动清理“已处理且超过指定月数”的文书：</span>
                </div>
                <div className="flex items-center gap-2">
                  <input
                    type="number"
                    min={1}
                    max={60}
                    value={cleanupMonths}
                    onChange={(e) => setCleanupMonths(Number(e.target.value))}
                    className="w-16 rounded border border-slate-300 px-2 py-1"
                  />
                  <span>个月</span>
                  <button
                    onClick={async () => {
                      if (!confirm(`确认手动清理“已处理且超过 ${cleanupMonths} 个月”的文书至回收站？`)) return;
                      const res = await fetch("/api/backups", {
                        method: "POST",
                        headers: { "Content-Type": "application/json" },
                        body: JSON.stringify({ action: "cleanup_old_handled", months: cleanupMonths, operatorName }),
                      });
                      const data = await res.json();
                      await loadData();
                      onToast(`手动清理完成，影响 ${data.cleanedCount} 份文书`);
                    }}
                    className="rounded border border-amber-600 bg-amber-50 px-3 py-1 text-amber-800 hover:bg-amber-100"
                  >
                    执行手动清理
                  </button>
                </div>
              </div>
            </div>

            <div className="flex-1 overflow-auto rounded-xl border border-slate-200 bg-white">
              <table className="w-full border-collapse text-left text-xs">
                <thead className="sticky top-0 bg-slate-100 text-slate-700">
                  <tr>
                    <th className="border-b border-slate-200 px-3 py-2">备份时间</th>
                    <th className="border-b border-slate-200 px-3 py-2">类型</th>
                    <th className="border-b border-slate-200 px-3 py-2">备份位置（不含接口密钥）</th>
                    <th className="border-b border-slate-200 px-3 py-2">条目数 / 大小</th>
                    <th className="border-b border-slate-200 px-3 py-2">状态</th>
                    <th className="border-b border-slate-200 px-3 py-2">操作</th>
                  </tr>
                </thead>
                <tbody>
                  {backups.length === 0 ? (
                    <tr>
                      <td colSpan={6} className="py-12 text-center text-slate-400">
                        暂无备份集，点击右上角【立即手动备份】生成完整备份集
                      </td>
                    </tr>
                  ) : (
                    backups.map((b) => (
                      <tr key={b.id} className="border-b border-slate-100">
                        <td className="px-3 py-2">{formatDateTime(b.finishedAt)}</td>
                        <td className="px-3 py-2">{b.backupType === "auto" ? "自动备份" : "手动备份"}</td>
                        <td className="px-3 py-2 font-mono text-[11px]">{b.backupPath}</td>
                        <td className="px-3 py-2">
                          {b.itemCount} 项 ({(b.sizeBytes / 1024).toFixed(1)} KB)
                        </td>
                        <td className="px-3 py-2">
                          <span className="rounded bg-emerald-50 px-1.5 py-0.5 text-[10px] text-emerald-700">
                            {b.status === "restored" ? "已执行恢复" : "校验完整"}
                          </span>
                        </td>
                        <td className="px-3 py-2">
                          <button
                            onClick={async () => {
                              if (!confirm("恢复前将自动备份当前数据，确认从该备份集恢复？")) return;
                              const res = await fetch("/api/backups", {
                                method: "POST",
                                headers: { "Content-Type": "application/json" },
                                body: JSON.stringify({ action: "restore_backup", backupId: b.id, operatorName }),
                              });
                              const data = await res.json();
                              await loadData();
                              onToast(data.message || "已完成恢复");
                            }}
                            className="flex items-center gap-1 rounded border border-teal-700 px-2 py-0.5 text-[11px] text-teal-700 hover:bg-teal-50"
                          >
                            <ArchiveRestore className="h-3 w-3" /> 恢复
                          </button>
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          </div>
        ) : (
          <div className="mt-3 flex-1 overflow-auto rounded-xl border border-slate-200 bg-white p-4 space-y-4 text-xs">
            <div>
              <h3 className="font-bold text-slate-800 mb-2">已作废患者组（{voidCases.length}）</h3>
              {voidCases.length === 0 ? (
                <p className="text-slate-400">回收站暂无患者组</p>
              ) : (
                <div className="space-y-1.5">
                  {voidCases.map((vc) => (
                    <div key={vc.id} className="flex items-center justify-between rounded border border-slate-200 p-2">
                      <div>
                        <span className="font-mono font-semibold">{vc.caseCode}</span> · {vc.patientName} ·{" "}
                        <span className="text-slate-500">原因：{vc.voidReason}</span>
                      </div>
                      <div className="flex gap-2">
                        <button
                          onClick={async () => {
                            await fetch("/api/recycle-bin", {
                              method: "POST",
                              headers: { "Content-Type": "application/json" },
                              body: JSON.stringify({ action: "restore_case", id: vc.id, operatorName }),
                            });
                            await loadData();
                            onToast("已恢复患者组");
                          }}
                          className="rounded bg-teal-700 px-2 py-1 text-white"
                        >
                          恢复
                        </button>
                        <button
                          onClick={async () => {
                            if (!confirm(`二次确认：永久物理清理患者组 ${vc.caseCode}？不可撤回！`)) return;
                            await fetch("/api/recycle-bin", {
                              method: "POST",
                              headers: { "Content-Type": "application/json" },
                              body: JSON.stringify({ action: "purge_case", id: vc.id, operatorName }),
                            });
                            await loadData();
                            onToast("已物理清理患者组");
                          }}
                          className="rounded border border-rose-500 px-2 py-1 text-rose-700"
                        >
                          物理清理
                        </button>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>

            <div>
              <h3 className="font-bold text-slate-800 mb-2">已作废文书（{voidDocs.length}）</h3>
              {voidDocs.length === 0 ? (
                <p className="text-slate-400">回收站暂无文书</p>
              ) : (
                <div className="space-y-1.5">
                  {voidDocs.map((vd) => (
                    <div key={vd.id} className="flex items-center justify-between rounded border border-slate-200 p-2">
                      <div>
                        <span className="font-semibold">{vd.title}</span> ({vd.docTypeName}) ·{" "}
                        <span className="text-slate-500">原因：{vd.voidReason}</span>
                      </div>
                      <div className="flex gap-2">
                        <button
                          onClick={async () => {
                            await fetch("/api/recycle-bin", {
                              method: "POST",
                              headers: { "Content-Type": "application/json" },
                              body: JSON.stringify({ action: "restore_doc", id: vd.id, operatorName }),
                            });
                            await loadData();
                            onToast("已恢复文书");
                          }}
                          className="rounded bg-teal-700 px-2 py-1 text-white"
                        >
                          恢复
                        </button>
                        <button
                          onClick={async () => {
                            if (!confirm(`二次确认：永久物理清理文书 ${vd.title}？`)) return;
                            await fetch("/api/recycle-bin", {
                              method: "POST",
                              headers: { "Content-Type": "application/json" },
                              body: JSON.stringify({ action: "purge_doc", id: vd.id, operatorName }),
                            });
                            await loadData();
                            onToast("已物理清理文书");
                          }}
                          className="rounded border border-rose-500 px-2 py-1 text-rose-700"
                        >
                          物理清理
                        </button>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        )}
      </div>
    );
  }

  // SETTINGS, LOGS, AI ASSIST, ABOUT
  const filteredLogs = logs.filter(
    (l) =>
      !logFilter.trim() ||
      l.actionType.includes(logFilter) ||
      l.objectId.includes(logFilter) ||
      l.operatorName.includes(logFilter)
  );

  return (
    <div className="flex h-[calc(100vh-56px)] flex-col overflow-hidden bg-slate-50 p-4">
      <div className="flex flex-wrap items-center gap-2 rounded-xl border border-slate-200 bg-white p-3 text-xs font-medium">
        <button
          onClick={() => setSubTab("main")}
          className={`flex items-center gap-1 rounded-lg px-3 py-1.5 ${subTab === "main" ? "bg-teal-700 text-white" : "bg-slate-100 text-slate-700"}`}
        >
          <HardDrive className="h-3.5 w-3.5" /> 基础与目录设置
        </button>
        <button
          onClick={() => setSubTab("ai")}
          className={`flex items-center gap-1 rounded-lg px-3 py-1.5 ${subTab === "ai" ? "bg-purple-700 text-white" : "bg-slate-100 text-slate-700"}`}
        >
          <Sparkles className="h-3.5 w-3.5" /> 大模型/多模态辅助（可选）
        </button>
        <button
          onClick={() => setSubTab("logs")}
          className={`flex items-center gap-1 rounded-lg px-3 py-1.5 ${subTab === "logs" ? "bg-teal-700 text-white" : "bg-slate-100 text-slate-700"}`}
        >
          <ScrollText className="h-3.5 w-3.5" /> 操作日志 ({logs.length})
        </button>
        <button
          onClick={() => setSubTab("ai_logs")}
          className={`flex items-center gap-1 rounded-lg px-3 py-1.5 ${subTab === "ai_logs" ? "bg-teal-700 text-white" : "bg-slate-100 text-slate-700"}`}
        >
          模型调用记录 ({aiCalls.length})
        </button>
        <button
          onClick={() => setSubTab("about")}
          className={`flex items-center gap-1 rounded-lg px-3 py-1.5 ${subTab === "about" ? "bg-teal-700 text-white" : "bg-slate-100 text-slate-700"}`}
        >
          <Info className="h-3.5 w-3.5" /> 关于与版本清单
        </button>
      </div>

      {/* BASIC SETTINGS */}
      {subTab === "main" && (
        <div className="mt-3 flex-1 overflow-auto rounded-xl border border-slate-200 bg-white p-5 text-xs space-y-5">
          <div className="max-w-2xl space-y-4">
            <div>
              <h3 className="text-sm font-bold text-slate-900">打开即用与当前操作人（FR-50 / 附录F）</h3>
              <p className="mt-0.5 text-slate-500">
                软件打开即用，不设登录框和启动操作人选择框；全科共用 Windows 账号，日志同时记录当前操作人姓名快照与 Windows 用户名。
              </p>
              <div className="mt-2 flex items-center gap-2">
                <input
                  value={opNameSetting}
                  onChange={(e) => setOpNameSetting(e.target.value)}
                  className="w-60 rounded border border-slate-300 px-2.5 py-1.5"
                />
                <button
                  onClick={async () => {
                    await fetch("/api/settings", {
                      method: "PATCH",
                      headers: { "Content-Type": "application/json" },
                      body: JSON.stringify({ operatorNameSetting: opNameSetting }),
                    });
                    onSettingsChanged();
                    onToast("已更新本机操作人署名");
                  }}
                  className="rounded bg-teal-700 px-3 py-1.5 text-white"
                >
                  保存署名
                </button>
              </div>
            </div>

            <div className="border-t border-slate-200 pt-4">
              <h3 className="text-sm font-bold text-slate-900">本机数据目录（FR-38）</h3>
              <p className="mt-0.5 text-slate-500">
                首次启动自动使用 D:\ChartProof（无D盘则 C:\ChartProof），无需弹窗；修改后自动迁移数据并校验完整性。
              </p>
              <div className="mt-2 flex items-center gap-2">
                <input
                  value={dataDir}
                  onChange={(e) => setDataDir(e.target.value)}
                  className="w-80 rounded border border-slate-300 px-2.5 py-1.5 font-mono"
                />
                <button
                  onClick={async () => {
                    await fetch("/api/settings", {
                      method: "PATCH",
                      headers: { "Content-Type": "application/json" },
                      body: JSON.stringify({ dataDir, operatorName }),
                    });
                    onSettingsChanged();
                    onToast(`数据目录已更新为 ${dataDir} 并校验完整性`);
                  }}
                  className="rounded bg-teal-700 px-3 py-1.5 text-white"
                >
                  修改并校验迁移
                </button>
              </div>
            </div>

            <div className="border-t border-slate-200 pt-4">
              <h3 className="text-sm font-bold text-slate-900">备份策略与位置（FR-39）</h3>
              <div className="mt-2 grid grid-cols-3 gap-3">
                <div>
                  <label className="text-slate-600">自动备份频率</label>
                  <select
                    value={backupPolicy.frequency}
                    onChange={(e) => setBackupPolicy({ ...backupPolicy, frequency: e.target.value })}
                    className="mt-1 w-full rounded border border-slate-300 px-2 py-1.5"
                  >
                    <option value="daily_first_start">每天首次启动备份一次</option>
                    <option value="on_exit">每次退出时备份</option>
                    <option value="off">关闭自动备份</option>
                  </select>
                </div>
                <div>
                  <label className="text-slate-600">保留份数</label>
                  <input
                    type="number"
                    min={1}
                    max={30}
                    value={backupPolicy.keepCount}
                    onChange={(e) => setBackupPolicy({ ...backupPolicy, keepCount: Number(e.target.value) })}
                    className="mt-1 w-full rounded border border-slate-300 px-2 py-1.5"
                  />
                </div>
                <div>
                  <label className="text-slate-600">备份目标路径</label>
                  <input
                    value={backupPolicy.backupDir}
                    onChange={(e) => setBackupPolicy({ ...backupPolicy, backupDir: e.target.value })}
                    className="mt-1 w-full rounded border border-slate-300 px-2 py-1.5 font-mono"
                  />
                </div>
              </div>
              <button
                onClick={async () => {
                  await fetch("/api/settings", {
                    method: "PATCH",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ backupPolicy, operatorName }),
                  });
                  onToast("已保存备份策略");
                }}
                className="mt-2 rounded bg-teal-700 px-3 py-1.5 text-white"
              >
                保存备份策略
              </button>
            </div>

            <div className="border-t border-slate-200 pt-4">
              <h3 className="text-sm font-bold text-slate-900">
                识别质量门槛与任务并发（FR-09 / FR-10，真实样本到位前标注“临时值”）
              </h3>
              <div className="mt-2 grid grid-cols-4 gap-3">
                <div>
                  <label className="text-slate-600">最低置信度 (临时值)</label>
                  <input
                    type="number"
                    step="0.05"
                    value={qualityThresholds.minConfidence}
                    onChange={(e) => setQualityThresholds({ ...qualityThresholds, minConfidence: Number(e.target.value) })}
                    className="mt-1 w-full rounded border border-slate-300 px-2 py-1.5"
                  />
                </div>
                <div>
                  <label className="text-slate-600">图片最小短边(px)</label>
                  <input
                    type="number"
                    value={qualityThresholds.minResolutionShortEdge}
                    onChange={(e) => setQualityThresholds({ ...qualityThresholds, minResolutionShortEdge: Number(e.target.value) })}
                    className="mt-1 w-full rounded border border-slate-300 px-2 py-1.5"
                  />
                </div>
                <div>
                  <label className="text-slate-600">单文件上限(MB)</label>
                  <input
                    type="number"
                    value={qualityThresholds.maxFileSizeMb}
                    onChange={(e) => setQualityThresholds({ ...qualityThresholds, maxFileSizeMb: Number(e.target.value) })}
                    className="mt-1 w-full rounded border border-slate-300 px-2 py-1.5"
                  />
                </div>
                <div>
                  <label className="text-slate-600">识别并发数</label>
                  <input
                    type="number"
                    min={1}
                    max={4}
                    value={qualityThresholds.concurrency}
                    onChange={(e) => setQualityThresholds({ ...qualityThresholds, concurrency: Number(e.target.value) })}
                    className="mt-1 w-full rounded border border-slate-300 px-2 py-1.5"
                  />
                </div>
              </div>
              <button
                onClick={async () => {
                  await fetch("/api/settings", {
                    method: "PATCH",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ qualityThresholds, operatorName }),
                  });
                  onToast("已保存质量门槛与并发配置");
                }}
                className="mt-2 rounded bg-teal-700 px-3 py-1.5 text-white"
              >
                保存门槛配置
              </button>
            </div>
          </div>
        </div>
      )}

      {/* OPTIONAL LLM / MULTIMODAL ASSIST */}
      {subTab === "ai" && (
        <div className="mt-3 flex-1 overflow-auto rounded-xl border border-slate-200 bg-white p-5 text-xs">
          <div className="max-w-2xl space-y-4">
            <div className="flex items-center justify-between rounded-xl border p-4 bg-slate-50">
              <div className="flex items-center gap-3">
                {aiConfig.enabled ? (
                  <Wifi className="h-6 w-6 text-purple-700" />
                ) : (
                  <WifiOff className="h-6 w-6 text-emerald-700" />
                )}
                <div>
                  <div className="text-sm font-bold text-slate-900">
                    当前状态：{aiConfig.enabled ? "大模型辅助已开启" : "纯离线模式（默认关闭，不发起任何网络请求）"}
                  </div>
                  <div className="text-slate-500">
                    开启后仅生成“AI 提示”进入复核清单，绝不单独判定不合格；发送前默认进行患者标识遮蔽（FR-51~54）。
                  </div>
                </div>
              </div>
              <button
                onClick={() => {
                  if (!aiConfig.enabled) {
                    setShowConsentModal(true);
                  } else {
                    const nextCfg = { ...aiConfig, enabled: false };
                    setAiConfig(nextCfg);
                    fetch("/api/settings", {
                      method: "PATCH",
                      headers: { "Content-Type": "application/json" },
                      body: JSON.stringify({ aiConfig: nextCfg, operatorName }),
                    }).then(() => {
                      onSettingsChanged();
                      onToast("已关闭大模型辅助，恢复纯离线零网络模式");
                    });
                  }
                }}
                className={`rounded-lg px-4 py-2 font-semibold text-white ${
                  aiConfig.enabled ? "bg-slate-700 hover:bg-slate-800" : "bg-purple-700 hover:bg-purple-800"
                }`}
              >
                {aiConfig.enabled ? "关闭辅助（恢复离线）" : "启用大模型辅助"}
              </button>
            </div>

            <div className="grid grid-cols-2 gap-3">
              <div className="col-span-2">
                <label className="text-slate-600">OpenAI 兼容接口地址 (Base URL，可填院内或公网地址)</label>
                <input
                  value={aiConfig.baseUrl}
                  onChange={(e) => setAiConfig({ ...aiConfig, baseUrl: e.target.value })}
                  placeholder="如：http://192.168.10.20:8000/v1"
                  className="mt-1 w-full rounded border border-slate-300 px-2.5 py-1.5 font-mono"
                />
              </div>
              <div className="col-span-2">
                <label className="text-slate-600">API Key（掩码保存，不写入操作日志、备份与导出文件）</label>
                <input
                  type="password"
                  value={aiConfig.apiKey}
                  onChange={(e) => setAiConfig({ ...aiConfig, apiKey: e.target.value })}
                  placeholder="sk-..."
                  className="mt-1 w-full rounded border border-slate-300 px-2.5 py-1.5 font-mono"
                />
              </div>
              <div>
                <label className="text-slate-600">文本模型名称</label>
                <input
                  value={aiConfig.textModel}
                  onChange={(e) => setAiConfig({ ...aiConfig, textModel: e.target.value })}
                  placeholder="如：qwen2.5-14b-instruct"
                  className="mt-1 w-full rounded border border-slate-300 px-2.5 py-1.5 font-mono"
                />
              </div>
              <div>
                <label className="text-slate-600">多模态模型名称（可选）</label>
                <input
                  value={aiConfig.multimodalModel}
                  onChange={(e) => setAiConfig({ ...aiConfig, multimodalModel: e.target.value })}
                  placeholder="如：qwen2.5-vl-7b"
                  className="mt-1 w-full rounded border border-slate-300 px-2.5 py-1.5 font-mono"
                />
              </div>
              <div>
                <label className="text-slate-600">单次超时（秒，默认60）</label>
                <input
                  type="number"
                  value={aiConfig.timeoutSec}
                  onChange={(e) => setAiConfig({ ...aiConfig, timeoutSec: Number(e.target.value) })}
                  className="mt-1 w-full rounded border border-slate-300 px-2.5 py-1.5"
                />
              </div>
              <div className="flex items-end pb-1.5">
                <label className="flex items-center gap-2 font-medium text-slate-800">
                  <input
                    type="checkbox"
                    checked={aiConfig.maskingEnabled}
                    onChange={(e) => setAiConfig({ ...aiConfig, maskingEnabled: e.target.checked })}
                  />
                  发送前自动遮蔽患者姓名/住院号/床号（默认开启，FR-54）
                </label>
              </div>
            </div>

            <div className="flex items-center gap-2 pt-2">
              <button
                onClick={async () => {
                  await fetch("/api/settings", {
                    method: "PATCH",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ aiConfig, operatorName }),
                  });
                  onSettingsChanged();
                  onToast("已保存模型接口配置");
                }}
                className="rounded-lg bg-teal-700 px-4 py-2 font-medium text-white hover:bg-teal-800"
              >
                保存接口配置
              </button>
              <button
                onClick={async () => {
                  setTestResult("正在测试连接...");
                  const res = await fetch("/api/ai/test", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify(aiConfig),
                  });
                  const d = await res.json();
                  setTestResult(
                    d.ok
                      ? `连接成功（耗时 ${d.durationMs}ms）：${d.reply}`
                      : `连接失败（耗时 ${d.durationMs ?? 0}ms）：${d.error || "不可达"}`
                  );
                }}
                className="rounded-lg border border-purple-600 bg-purple-50 px-4 py-2 font-medium text-purple-800 hover:bg-purple-100"
              >
                测试连接（发送无患者数据测试消息）
              </button>
            </div>
            {testResult && (
              <div className="rounded border border-slate-200 bg-slate-50 p-3 font-mono text-[11px] text-slate-700">
                {testResult}
              </div>
            )}
          </div>
        </div>
      )}

      {/* OPERATION LOGS (NO DELETE) */}
      {subTab === "logs" && (
        <div className="mt-3 flex flex-1 flex-col overflow-hidden rounded-xl border border-slate-200 bg-white">
          <div className="flex items-center justify-between border-b border-slate-200 p-3 text-xs">
            <input
              value={logFilter}
              onChange={(e) => setLogFilter(e.target.value)}
              placeholder="按操作类型/对象/操作人筛选..."
              className="w-64 rounded border border-slate-300 px-2.5 py-1"
            />
            <span className="text-slate-500">注：操作日志不可删除，同时记录当前操作人与 Windows 用户名（FR-40）</span>
          </div>
          <div className="flex-1 overflow-auto">
            <table className="w-full border-collapse text-left text-xs">
              <thead className="sticky top-0 bg-slate-100 text-slate-700">
                <tr>
                  <th className="border-b border-slate-200 px-3 py-2">时间</th>
                  <th className="border-b border-slate-200 px-3 py-2">当前操作人 / Windows用户</th>
                  <th className="border-b border-slate-200 px-3 py-2">操作类型</th>
                  <th className="border-b border-slate-200 px-3 py-2">操作对象</th>
                  <th className="border-b border-slate-200 px-3 py-2">结果</th>
                </tr>
              </thead>
              <tbody>
                {filteredLogs.map((l) => (
                  <tr key={l.id} className="border-b border-slate-100">
                    <td className="px-3 py-2 font-mono text-[11px]">{formatDateTime(l.operatedAt)}</td>
                    <td className="px-3 py-2">
                      {l.operatorName} <span className="text-slate-400">({l.windowsUser})</span>
                    </td>
                    <td className="px-3 py-2 font-medium">{l.actionType}</td>
                    <td className="px-3 py-2">
                      {l.objectType}：{l.objectId}
                    </td>
                    <td className="px-3 py-2 text-emerald-700">{l.result}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* AI CALL LOGS */}
      {subTab === "ai_logs" && (
        <div className="mt-3 flex-1 overflow-auto rounded-xl border border-slate-200 bg-white">
          <table className="w-full border-collapse text-left text-xs">
            <thead className="sticky top-0 bg-slate-100 text-slate-700">
              <tr>
                <th className="border-b border-slate-200 px-3 py-2">时间</th>
                <th className="border-b border-slate-200 px-3 py-2">调用类型 / 模型</th>
                <th className="border-b border-slate-200 px-3 py-2">患者代号 / 文书</th>
                <th className="border-b border-slate-200 px-3 py-2">标识遮蔽</th>
                <th className="border-b border-slate-200 px-3 py-2">耗时</th>
                <th className="border-b border-slate-200 px-3 py-2">状态</th>
              </tr>
            </thead>
            <tbody>
              {aiCalls.length === 0 ? (
                <tr>
                  <td colSpan={6} className="py-12 text-center text-slate-400">
                    暂无模型调用记录（默认离线模式不发起任何外部请求）
                  </td>
                </tr>
              ) : (
                aiCalls.map((c) => (
                  <tr key={c.id} className="border-b border-slate-100">
                    <td className="px-3 py-2 font-mono text-[11px]">{formatDateTime(c.startedAt)}</td>
                    <td className="px-3 py-2">
                      {c.callType} · <span className="font-mono">{c.model}</span>
                    </td>
                    <td className="px-3 py-2">
                      {c.caseCode || "-"} {c.docTitle}
                    </td>
                    <td className="px-3 py-2">{c.masked ? "已遮蔽" : "未遮蔽"}</td>
                    <td className="px-3 py-2">{c.durationMs} ms</td>
                    <td className="px-3 py-2">
                      {c.status === "success" ? (
                        <span className="text-emerald-700">成功</span>
                      ) : (
                        <span className="text-rose-700">{c.errorMessage || "失败"}</span>
                      )}
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      )}

      {/* ABOUT / VERSION INFO */}
      {subTab === "about" && (
        <div className="mt-3 flex-1 overflow-auto rounded-xl border border-slate-200 bg-white p-5 text-xs space-y-4">
          <div className="rounded-lg border border-slate-200 bg-slate-50 p-4 space-y-1.5">
            <h3 className="text-sm font-bold text-slate-900">护理病例校对审核系统（V7 基线版）</h3>
            <p>产品定位：HIS 录入后的文书质量检查辅助工具（单机本地离线运行，打开即用，无需登录）。</p>
            <p>软件版本：{versionInfo.appVersion} | 数据库结构：{versionInfo.schemaVersion}</p>
            <p>识别模型：{versionInfo.ocrModelVersion} | 规则台账：{versionInfo.rulesVersion}</p>
          </div>
          <div>
            <h4 className="font-bold text-slate-800 mb-2">随包组件版本与开源许可证清单（8.3 节）</h4>
            <table className="w-full border-collapse text-left">
              <thead className="bg-slate-100">
                <tr>
                  <th className="border border-slate-200 px-3 py-1.5">组件名称</th>
                  <th className="border border-slate-200 px-3 py-1.5">版本</th>
                  <th className="border border-slate-200 px-3 py-1.5">许可证</th>
                  <th className="border border-slate-200 px-3 py-1.5">状态</th>
                </tr>
              </thead>
              <tbody>
                {(versionInfo.components ?? []).map((comp, i) => (
                  <tr key={i}>
                    <td className="border border-slate-200 px-3 py-1.5 font-medium">{comp.name}</td>
                    <td className="border border-slate-200 px-3 py-1.5 font-mono">{comp.version}</td>
                    <td className="border border-slate-200 px-3 py-1.5">{comp.license}</td>
                    <td className="border border-slate-200 px-3 py-1.5 text-emerald-700">{comp.status}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* INFORMED CONSENT MODAL FOR AI ASSIST (FR-51) */}
      {showConsentModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4">
          <div className="w-full max-w-md rounded-xl bg-white p-5 shadow-xl text-xs">
            <div className="flex items-center gap-2 text-purple-800 font-bold text-sm">
              <ShieldAlert className="h-5 w-5" /> 开启大模型辅助知情确认（FR-51）
            </div>
            <p className="mt-2 text-slate-700 leading-relaxed">
              开启后，当您主动点击“AI辅助检查”时，相关文书内容将发送至您配置的模型接口地址（{aiConfig.baseUrl || "待配置"}）。
            </p>
            <ul className="mt-2 list-disc pl-5 text-slate-600 space-y-1">
              <li>系统默认开启发送前患者标识遮蔽（姓名、住院号替换为患者代号）。</li>
              <li>模型输出仅作为“AI 提示”进入复核清单，不会自动判定病例不合格。</li>
              <li>本次知情确认操作将记入本地操作日志。</li>
            </ul>
            <div className="mt-4 flex justify-end gap-2">
              <button onClick={() => setShowConsentModal(false)} className="rounded border border-slate-300 px-3 py-1.5">
                取消（保持纯离线）
              </button>
              <button
                onClick={async () => {
                  const nextCfg = {
                    ...aiConfig,
                    enabled: true,
                    consentConfirmed: true,
                    consentBy: operatorName,
                    consentAt: new Date().toISOString(),
                  };
                  setAiConfig(nextCfg);
                  await fetch("/api/settings", {
                    method: "PATCH",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ aiConfig: nextCfg, operatorName }),
                  });
                  setShowConsentModal(false);
                  onSettingsChanged();
                  onToast("已确认开启大模型辅助模式");
                }}
                className="rounded bg-purple-700 px-4 py-1.5 font-medium text-white hover:bg-purple-800"
              >
                我已知情并确认开启
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
