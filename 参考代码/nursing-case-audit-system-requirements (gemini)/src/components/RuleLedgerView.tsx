"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import { CheckCircle2, Download, Edit3, FlaskConical, Plus, Search, ShieldCheck } from "lucide-react";
import { INITIAL_DOC_TYPES, formatDateTime } from "@/lib/constants";
import { severityBadgeClass, tierBadgeClass } from "@/lib/ui-types";

interface ProblemTypeRow {
  id: number;
  seqNo: number;
  docTypeName: string;
  name: string;
  historicalCount: number;
  batchPct: string;
  batchCount: number;
  typicalExamples: string;
  automationTier: string;
  notes: string;
}

interface RuleRow {
  id: number;
  ruleNo: string;
  name: string;
  problemTypesJson: number[];
  ruleFamily: string;
  docTypesJson: string[];
  tier: string;
  outputKind: string;
  severity: string;
  premise: string;
  paramsJson: Record<string, unknown>;
  exceptionJson: string[];
  messageTemplate: string;
  suggestionTemplate: string;
  aiAssist: boolean;
  aiInstruction: string;
  confirmationStatus: string;
  basis: string;
  owner: string;
  enabled: boolean;
  status: string;
  version: string;
  updatedAt: string;
}

interface RuleTestCaseRow {
  id: number;
  ruleNo: string;
  caseCode: string;
  caseType: string;
  inputJson: Record<string, unknown>;
  expectedResult: string;
  actualResult: string;
  passed: boolean;
  note: string;
}

interface RuleVersionRow {
  id: number;
  ruleId: number;
  version: string;
  changeNote: string;
  changedBy: string;
  changedAt: string;
}

interface ExpectedConfigRow {
  id: number;
  conditionKey: string;
  conditionLabel: string;
  docTypeName: string;
  requiredLevel: string;
  confirmationStatus: string;
  enabled: boolean;
  note: string;
}

export function RuleLedgerView({
  operatorName,
  onToast,
}: {
  operatorName: string;
  onToast: (msg: string, type?: "ok" | "err") => void;
}) {
  const [subTab, setSubTab] = useState<"layer1" | "layer2" | "tests" | "expected">("layer1");
  const [problemTypes, setProblemTypes] = useState<ProblemTypeRow[]>([]);
  const [rules, setRules] = useState<RuleRow[]>([]);
  const [testCases, setTestCases] = useState<RuleTestCaseRow[]>([]);
  const [versions, setVersions] = useState<RuleVersionRow[]>([]);
  const [expectedConfigs, setExpectedConfigs] = useState<ExpectedConfigRow[]>([]);

  const [docFilter, setDocFilter] = useState("全部");
  const [tierFilter, setTierFilter] = useState("全部");
  const [query, setQuery] = useState("");

  // Rule Form Modal
  const [editingRule, setEditingRule] = useState<RuleRow | null>(null);
  const [showNewRuleModal, setShowNewRuleModal] = useState(false);
  const [ruleForm, setRuleForm] = useState({
    ruleNo: "",
    name: "",
    ruleFamily: "单文书",
    docTypes: "体温单",
    problemTypes: "1",
    tier: "L1",
    severity: "警告",
    premise: "",
    paramsText: "{}",
    exceptionsText: "",
    messageTemplate: "",
    suggestionTemplate: "",
    confirmationStatus: "待科室确认",
    status: "启用",
    aiAssist: false,
    aiInstruction: "",
    changeNote: "",
  });

  const [newExpForm, setNewExpForm] = useState({
    conditionKey: "顺产",
    conditionLabel: "分娩方式=顺产",
    docTypeName: "核查单",
    requiredLevel: "应有",
    note: "",
  });

  const loadData = useCallback(async () => {
    const res = await fetch("/api/rules");
    const data = await res.json();
    setProblemTypes(data.problemTypes ?? []);
    setRules(data.rules ?? []);
    setTestCases(data.testCases ?? []);
    setVersions(data.versions ?? []);
    setExpectedConfigs(data.expectedDocConfigs ?? []);
  }, []);

  useEffect(() => {
    loadData();
  }, [loadData]);

  const tierStats = useMemo(() => {
    const l1 = problemTypes.filter((p) => p.automationTier === "L1").length;
    const l2 = problemTypes.filter((p) => p.automationTier === "L2").length;
    const l3 = problemTypes.filter((p) => p.automationTier === "L3").length;
    return { l1, l2, l3, total: problemTypes.length };
  }, [problemTypes]);

  const filteredPts = useMemo(() => {
    return problemTypes.filter((p) => {
      if (docFilter !== "全部" && p.docTypeName !== docFilter) return false;
      if (tierFilter !== "全部" && p.automationTier !== tierFilter) return false;
      if (query.trim()) {
        const q = query.trim().toLowerCase();
        return (
          p.name.toLowerCase().includes(q) ||
          p.typicalExamples.toLowerCase().includes(q) ||
          String(p.seqNo) === q
        );
      }
      return true;
    });
  }, [problemTypes, docFilter, tierFilter, query]);

  const openEditRule = (r: RuleRow) => {
    setEditingRule(r);
    setRuleForm({
      ruleNo: r.ruleNo,
      name: r.name,
      ruleFamily: r.ruleFamily,
      docTypes: r.docTypesJson.join(","),
      problemTypes: r.problemTypesJson.join(","),
      tier: r.tier,
      severity: r.severity,
      premise: r.premise,
      paramsText: JSON.stringify(r.paramsJson ?? {}, null, 2),
      exceptionsText: (r.exceptionJson ?? []).join("\n"),
      messageTemplate: r.messageTemplate,
      suggestionTemplate: r.suggestionTemplate,
      confirmationStatus: r.confirmationStatus,
      status: r.status,
      aiAssist: r.aiAssist,
      aiInstruction: r.aiInstruction,
      changeNote: "",
    });
    setShowNewRuleModal(true);
  };

  const openCreateRule = () => {
    setEditingRule(null);
    setRuleForm({
      ruleNo: `R-CUSTOM-${String(rules.length + 1).padStart(2, "0")}`,
      name: "",
      ruleFamily: "单文书",
      docTypes: "体温单",
      problemTypes: "1",
      tier: "L1",
      severity: "警告",
      premise: "",
      paramsText: "{}",
      exceptionsText: "",
      messageTemplate: "发现记录异常：{evidence}",
      suggestionTemplate: "请回HIS核对并修改",
      confirmationStatus: "待科室确认",
      status: "草稿",
      aiAssist: false,
      aiInstruction: "",
      changeNote: "台账新增",
    });
    setShowNewRuleModal(true);
  };

  const handleSaveRule = async () => {
    let parsedParams: Record<string, unknown> = {};
    try {
      parsedParams = JSON.parse(ruleForm.paramsText || "{}");
    } catch {
      onToast("参数 JSON 格式不正确，请检查", "err");
      return;
    }

    const exceptions = ruleForm.exceptionsText
      .split("\n")
      .map((s) => s.trim())
      .filter(Boolean);

    if (editingRule) {
      await fetch(`/api/rules/${editingRule.id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: ruleForm.name,
          tier: ruleForm.tier,
          severity: ruleForm.severity,
          premise: ruleForm.premise,
          paramsJson: parsedParams,
          exceptionJson: exceptions,
          messageTemplate: ruleForm.messageTemplate,
          suggestionTemplate: ruleForm.suggestionTemplate,
          confirmationStatus: ruleForm.confirmationStatus,
          status: ruleForm.status,
          enabled: ruleForm.status === "启用",
          aiAssist: ruleForm.aiAssist,
          aiInstruction: ruleForm.aiInstruction,
          changeNote: ruleForm.changeNote || "表单修改规则",
          operatorName,
        }),
      });
      onToast(`规则 ${editingRule.ruleNo} 已保存新版本`);
    } else {
      await fetch("/api/rules", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          ruleNo: ruleForm.ruleNo,
          name: ruleForm.name,
          ruleFamily: ruleForm.ruleFamily,
          docTypesJson: ruleForm.docTypes.split(/[,，]/).map((s) => s.trim()).filter(Boolean),
          problemTypesJson: ruleForm.problemTypes.split(/[,，]/).map((s) => Number(s.trim())).filter(Boolean),
          tier: ruleForm.tier,
          severity: ruleForm.severity,
          premise: ruleForm.premise,
          paramsJson: parsedParams,
          exceptionJson: exceptions,
          messageTemplate: ruleForm.messageTemplate,
          suggestionTemplate: ruleForm.suggestionTemplate,
          confirmationStatus: ruleForm.confirmationStatus,
          status: ruleForm.status,
          aiAssist: ruleForm.aiAssist,
          aiInstruction: ruleForm.aiInstruction,
          operatorName,
        }),
      });
      onToast(`已新增规则 ${ruleForm.ruleNo}`);
    }
    setShowNewRuleModal(false);
    await loadData();
  };

  const handleRunTests = async () => {
    const res = await fetch("/api/rules", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: "run_tests" }),
    });
    const data = await res.json();
    await loadData();
    onToast(`已完成 ${data.count} 条规则测试用例回归校验`);
  };

  return (
    <div className="flex h-[calc(100vh-56px)] flex-col overflow-hidden bg-slate-50 p-4">
      {/* Header + 94-Type Breakdown KPI */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-200 bg-white p-4">
        <div>
          <h2 className="text-base font-bold text-slate-900">
            两层规则台账（94类问题类型 → 具体规则与映射表）
          </h2>
          <p className="mt-0.5 text-xs text-slate-500">
            所有使用默认说法的规则标为 <span className="font-semibold text-amber-700">待科室确认</span> 并默认启用；明确区分“可自动查(L1) / 仅辅助提示(L2) / 仍需人工查(L3)”。
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2 text-xs">
          <div className="rounded-lg border border-teal-200 bg-teal-50 px-3 py-1.5 text-teal-900">
            L1 可自动判定：<strong>{tierStats.l1}</strong> 类
          </div>
          <div className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-1.5 text-amber-900">
            L2 辅助提示：<strong>{tierStats.l2}</strong> 类
          </div>
          <div className="rounded-lg border border-slate-200 bg-slate-100 px-3 py-1.5 text-slate-800">
            L3 人工检查：<strong>{tierStats.l3}</strong> 类
          </div>
          <a
            href="/api/rules/export?format=xlsx"
            className="flex items-center gap-1 rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 font-medium text-slate-700 hover:bg-slate-50"
          >
            <Download className="h-3.5 w-3.5" /> 导出 Excel
          </a>
          <a
            href="/api/rules/export?format=csv"
            className="flex items-center gap-1 rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 font-medium text-slate-700 hover:bg-slate-50"
          >
            导出 CSV
          </a>
          <a
            href="/api/rules/export?format=json"
            className="flex items-center gap-1 rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 font-medium text-slate-700 hover:bg-slate-50"
          >
            导出 JSON
          </a>
        </div>
      </div>

      {/* Sub-navigation */}
      <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
        <div className="flex gap-1 rounded-lg border border-slate-200 bg-white p-1 text-xs font-medium">
          <button
            onClick={() => setSubTab("layer1")}
            className={`rounded-md px-3 py-1.5 ${subTab === "layer1" ? "bg-teal-700 text-white" : "text-slate-600 hover:bg-slate-100"}`}
          >
            第一层：94类问题映射台账 ({problemTypes.length})
          </button>
          <button
            onClick={() => setSubTab("layer2")}
            className={`rounded-md px-3 py-1.5 ${subTab === "layer2" ? "bg-teal-700 text-white" : "text-slate-600 hover:bg-slate-100"}`}
          >
            第二层：具体规则配置与版本 ({rules.length})
          </button>
          <button
            onClick={() => setSubTab("tests")}
            className={`rounded-md px-3 py-1.5 ${subTab === "tests" ? "bg-teal-700 text-white" : "text-slate-600 hover:bg-slate-100"}`}
          >
            规则测试用例 ({testCases.length})
          </button>
          <button
            onClick={() => setSubTab("expected")}
            className={`rounded-md px-3 py-1.5 ${subTab === "expected" ? "bg-teal-700 text-white" : "text-slate-600 hover:bg-slate-100"}`}
          >
            应有文书清单配置 ({expectedConfigs.length})
          </button>
        </div>

        <div className="flex items-center gap-2 text-xs">
          {subTab === "layer2" && (
            <button
              onClick={openCreateRule}
              className="flex items-center gap-1 rounded-lg bg-teal-700 px-3 py-1.5 font-medium text-white hover:bg-teal-800"
            >
              <Plus className="h-3.5 w-3.5" /> 表单新增规则
            </button>
          )}
          {subTab === "tests" && (
            <button
              onClick={handleRunTests}
              className="flex items-center gap-1 rounded-lg bg-teal-700 px-3 py-1.5 font-medium text-white hover:bg-teal-800"
            >
              <FlaskConical className="h-3.5 w-3.5" /> 运行全部规则用例
            </button>
          )}
        </div>
      </div>

      {/* LAYER 1: 94 PROBLEM TYPES */}
      {subTab === "layer1" && (
        <div className="mt-3 flex flex-1 flex-col overflow-hidden rounded-xl border border-slate-200 bg-white">
          <div className="flex flex-wrap items-center gap-2 border-b border-slate-200 p-3 text-xs">
            <div className="flex items-center gap-1 rounded border border-slate-300 bg-slate-50 px-2 py-1">
              <Search className="h-3.5 w-3.5 text-slate-400" />
              <input
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="搜序号/问题名称/历年原文..."
                className="w-52 bg-transparent outline-none"
              />
            </div>
            <select
              value={docFilter}
              onChange={(e) => setDocFilter(e.target.value)}
              className="rounded border border-slate-300 px-2 py-1"
            >
              <option value="全部">全部12类文书</option>
              {INITIAL_DOC_TYPES.map((d) => (
                <option key={d.code} value={d.name}>{d.name}</option>
              ))}
            </select>
            <select
              value={tierFilter}
              onChange={(e) => setTierFilter(e.target.value)}
              className="rounded border border-slate-300 px-2 py-1"
            >
              <option value="全部">全部自动化层级</option>
              <option value="L1">L1 可自动判定</option>
              <option value="L2">L2 辅助提示</option>
              <option value="L3">L3 仍需人工检查</option>
            </select>
            <span className="ml-auto text-slate-500">共显示 {filteredPts.length} / 94 类问题</span>
          </div>

          <div className="flex-1 overflow-auto">
            <table className="w-full border-collapse text-left text-xs">
              <thead className="sticky top-0 bg-slate-100 text-slate-700">
                <tr>
                  <th className="border-b border-slate-200 px-3 py-2 w-14">序号</th>
                  <th className="border-b border-slate-200 px-3 py-2 w-24">文书</th>
                  <th className="border-b border-slate-200 px-3 py-2 w-56">问题类型（附录A）</th>
                  <th className="border-b border-slate-200 px-3 py-2 w-24">历年频次</th>
                  <th className="border-b border-slate-200 px-3 py-2 w-24">自动化层级</th>
                  <th className="border-b border-slate-200 px-3 py-2 w-48">对应第二层规则</th>
                  <th className="border-b border-slate-200 px-3 py-2">典型原文表述与备注</th>
                </tr>
              </thead>
              <tbody>
                {filteredPts.map((pt) => {
                  const mappedRules = rules.filter((r) => r.problemTypesJson.includes(pt.seqNo));
                  return (
                    <tr key={pt.id} className="border-b border-slate-100 hover:bg-slate-50">
                      <td className="px-3 py-2 font-mono text-slate-500">#{pt.seqNo}</td>
                      <td className="px-3 py-2 font-medium text-slate-800">{pt.docTypeName}</td>
                      <td className="px-3 py-2 font-semibold text-slate-900">{pt.name}</td>
                      <td className="px-3 py-2 text-slate-600">
                        {pt.historicalCount}条 ({pt.batchPct})
                      </td>
                      <td className="px-3 py-2">
                        <span className={`rounded border px-1.5 py-0.5 text-[10px] font-semibold ${tierBadgeClass(pt.automationTier)}`}>
                          {pt.automationTier === "L1" ? "L1 自动查" : pt.automationTier === "L2" ? "L2 提示" : "L3 人工查"}
                        </span>
                      </td>
                      <td className="px-3 py-2">
                        {mappedRules.length > 0 ? (
                          <div className="flex flex-wrap gap-1">
                            {mappedRules.map((mr) => (
                              <button
                                key={mr.id}
                                onClick={() => openEditRule(mr)}
                                className="rounded bg-teal-50 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-teal-800 border border-teal-200 hover:bg-teal-100"
                              >
                                {mr.ruleNo}
                              </button>
                            ))}
                          </div>
                        ) : (
                          <span className="text-[11px] text-slate-400">暂无可执行规则（L3人工）</span>
                        )}
                      </td>
                      <td className="px-3 py-2 text-[11px] text-slate-600">
                        <div>{pt.typicalExamples}</div>
                        {pt.notes && <div className="text-slate-400 mt-0.5">{pt.notes}</div>}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* LAYER 2: CONCRETE RULES */}
      {subTab === "layer2" && (
        <div className="mt-3 flex flex-1 flex-col overflow-hidden rounded-xl border border-slate-200 bg-white">
          <div className="flex-1 overflow-auto">
            <table className="w-full border-collapse text-left text-xs">
              <thead className="sticky top-0 bg-slate-100 text-slate-700">
                <tr>
                  <th className="border-b border-slate-200 px-3 py-2">规则编号</th>
                  <th className="border-b border-slate-200 px-3 py-2">规则名称</th>
                  <th className="border-b border-slate-200 px-3 py-2">规则族</th>
                  <th className="border-b border-slate-200 px-3 py-2">适用文书</th>
                  <th className="border-b border-slate-200 px-3 py-2">层级 / 严重度</th>
                  <th className="border-b border-slate-200 px-3 py-2">确认状态</th>
                  <th className="border-b border-slate-200 px-3 py-2">版本 / 状态</th>
                  <th className="border-b border-slate-200 px-3 py-2">操作</th>
                </tr>
              </thead>
              <tbody>
                {rules.map((r) => (
                  <tr key={r.id} className="border-b border-slate-100 hover:bg-slate-50">
                    <td className="px-3 py-2 font-mono font-semibold text-teal-800">{r.ruleNo}</td>
                    <td className="px-3 py-2">
                      <div className="font-semibold text-slate-900">{r.name}</div>
                      <div className="text-[10px] text-slate-500">{r.premise}</div>
                    </td>
                    <td className="px-3 py-2">{r.ruleFamily}</td>
                    <td className="px-3 py-2">{r.docTypesJson.join("、")}</td>
                    <td className="px-3 py-2">
                      <span className={`rounded border px-1.5 py-0.5 text-[10px] font-semibold ${tierBadgeClass(r.tier)}`}>
                        {r.tier}
                      </span>
                      <span className={`ml-1 rounded border px-1.5 py-0.5 text-[10px] font-semibold ${severityBadgeClass(r.severity)}`}>
                        {r.severity}
                      </span>
                      {r.aiAssist && (
                        <span className="ml-1 rounded bg-purple-100 px-1.5 py-0.5 text-[10px] text-purple-800">AI可辅助</span>
                      )}
                    </td>
                    <td className="px-3 py-2">
                      <span
                        className={`rounded px-1.5 py-0.5 text-[10px] font-medium ${
                          r.confirmationStatus === "已确认"
                            ? "bg-emerald-50 text-emerald-700 border border-emerald-200"
                            : "bg-amber-50 text-amber-800 border border-amber-200"
                        }`}
                      >
                        {r.confirmationStatus}
                      </span>
                    </td>
                    <td className="px-3 py-2">
                      <span className="font-mono text-slate-600">v{r.version}</span> ·{" "}
                      <span className={r.enabled ? "text-emerald-700 font-medium" : "text-slate-400"}>{r.status}</span>
                    </td>
                    <td className="px-3 py-2">
                      <div className="flex items-center gap-1">
                        <button
                          onClick={() => openEditRule(r)}
                          className="flex items-center gap-1 rounded border border-slate-300 bg-white px-2 py-1 text-[11px] hover:bg-slate-100"
                        >
                          <Edit3 className="h-3 w-3" /> 维护
                        </button>
                        {r.confirmationStatus === "待科室确认" && (
                          <button
                            onClick={async () => {
                              await fetch(`/api/rules/${r.id}`, {
                                method: "PATCH",
                                headers: { "Content-Type": "application/json" },
                                body: JSON.stringify({
                                  confirmationStatus: "已确认",
                                  changeNote: "科室书面确认规则参数",
                                  operatorName,
                                }),
                              });
                              await loadData();
                              onToast(`规则 ${r.ruleNo} 已标记为“已确认”`);
                            }}
                            title="标记科室已确认"
                            className="rounded border border-emerald-600 bg-emerald-50 px-2 py-1 text-[11px] text-emerald-700 hover:bg-emerald-100"
                          >
                            <ShieldCheck className="h-3 w-3" />
                          </button>
                        )}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {versions.length > 0 && (
            <div className="border-t border-slate-200 bg-slate-50 px-4 py-2 text-[11px] text-slate-600">
              最近版本变更：{versions.slice(0, 3).map((v) => `v${v.version}(${v.changeNote} · ${formatDateTime(v.changedAt)})`).join(" | ")}
            </div>
          )}
        </div>
      )}

      {/* TEST CASES */}
      {subTab === "tests" && (
        <div className="mt-3 flex-1 overflow-auto rounded-xl border border-slate-200 bg-white">
          <table className="w-full border-collapse text-left text-xs">
            <thead className="sticky top-0 bg-slate-100 text-slate-700">
              <tr>
                <th className="border-b border-slate-200 px-3 py-2">用例编号</th>
                <th className="border-b border-slate-200 px-3 py-2">关联规则</th>
                <th className="border-b border-slate-200 px-3 py-2">用例类型</th>
                <th className="border-b border-slate-200 px-3 py-2">输入场景摘录</th>
                <th className="border-b border-slate-200 px-3 py-2">期望结果</th>
                <th className="border-b border-slate-200 px-3 py-2">实际结果</th>
                <th className="border-b border-slate-200 px-3 py-2">通过状态</th>
              </tr>
            </thead>
            <tbody>
              {testCases.map((tc) => (
                <tr key={tc.id} className="border-b border-slate-100 hover:bg-slate-50">
                  <td className="px-3 py-2 font-mono text-slate-700">{tc.caseCode}</td>
                  <td className="px-3 py-2 font-mono font-semibold text-teal-800">{tc.ruleNo}</td>
                  <td className="px-3 py-2">
                    <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px]">
                      {tc.caseType === "hit"
                        ? "应命中"
                        : tc.caseType === "miss"
                        ? "不应命中"
                        : tc.caseType === "boundary"
                        ? "边界/例外"
                        : "正常样本"}
                    </span>
                  </td>
                  <td className="px-3 py-2 text-slate-700">{String(tc.inputJson?.scenario || tc.note)}</td>
                  <td className="px-3 py-2 font-medium">{tc.expectedResult}</td>
                  <td className="px-3 py-2 font-medium">{tc.actualResult}</td>
                  <td className="px-3 py-2">
                    {tc.passed ? (
                      <span className="inline-flex items-center gap-1 text-emerald-700 font-semibold">
                        <CheckCircle2 className="h-3.5 w-3.5" /> 通过
                      </span>
                    ) : (
                      <span className="text-rose-700 font-semibold">差异待查</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {/* EXPECTED DOCUMENT MATRIX (6.9) */}
      {subTab === "expected" && (
        <div className="mt-3 flex flex-1 flex-col gap-3 overflow-auto rounded-xl border border-slate-200 bg-white p-4">
          <div className="flex flex-wrap items-center gap-2 rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs">
            <span className="font-semibold text-slate-800">新增应有文书条件：</span>
            <select
              value={newExpForm.conditionKey}
              onChange={(e) =>
                setNewExpForm({
                  ...newExpForm,
                  conditionKey: e.target.value,
                  conditionLabel: e.target.options[e.target.selectedIndex].text,
                })
              }
              className="rounded border border-slate-300 bg-white px-2 py-1"
            >
              <option value="all">所有病例</option>
              <option value="顺产">分娩方式=顺产</option>
              <option value="剖宫产">分娩方式=剖宫产</option>
              <option value="顺转剖">分娩方式=顺转剖</option>
              <option value="critical">下病重或转ICU</option>
              <option value="oxytocin">有催产医嘱</option>
              <option value="glucose">有血糖监测医嘱</option>
            </select>
            <select
              value={newExpForm.docTypeName}
              onChange={(e) => setNewExpForm({ ...newExpForm, docTypeName: e.target.value })}
              className="rounded border border-slate-300 bg-white px-2 py-1"
            >
              {INITIAL_DOC_TYPES.map((dt) => (
                <option key={dt.code} value={dt.name}>{dt.name}</option>
              ))}
            </select>
            <input
              value={newExpForm.note}
              onChange={(e) => setNewExpForm({ ...newExpForm, note: e.target.value })}
              placeholder="备注说明..."
              className="flex-1 rounded border border-slate-300 bg-white px-2 py-1"
            />
            <button
              onClick={async () => {
                await fetch("/api/rules", {
                  method: "POST",
                  headers: { "Content-Type": "application/json" },
                  body: JSON.stringify({ action: "upsert_expected_config", ...newExpForm, operatorName }),
                });
                await loadData();
                onToast("已添加应有文书配置规则");
              }}
              className="rounded bg-teal-700 px-3 py-1 font-medium text-white hover:bg-teal-800"
            >
              添加配置
            </button>
          </div>

          <table className="w-full border-collapse text-left text-xs">
            <thead className="bg-slate-100 text-slate-700">
              <tr>
                <th className="border-b border-slate-200 px-3 py-2">触发情形</th>
                <th className="border-b border-slate-200 px-3 py-2">应有文书类型</th>
                <th className="border-b border-slate-200 px-3 py-2">要求级别</th>
                <th className="border-b border-slate-200 px-3 py-2">确认状态</th>
                <th className="border-b border-slate-200 px-3 py-2">历年出现率依据/备注</th>
                <th className="border-b border-slate-200 px-3 py-2">启用</th>
              </tr>
            </thead>
            <tbody>
              {expectedConfigs.map((cfg) => (
                <tr key={cfg.id} className="border-b border-slate-100">
                  <td className="px-3 py-2 font-medium">{cfg.conditionLabel}</td>
                  <td className="px-3 py-2 font-semibold text-teal-800">《{cfg.docTypeName}》</td>
                  <td className="px-3 py-2">{cfg.requiredLevel}</td>
                  <td className="px-3 py-2">
                    <span className="rounded bg-amber-50 px-1.5 py-0.5 text-[10px] text-amber-800 border border-amber-200">
                      {cfg.confirmationStatus}
                    </span>
                  </td>
                  <td className="px-3 py-2 text-slate-600">{cfg.note}</td>
                  <td className="px-3 py-2">
                    <input
                      type="checkbox"
                      checked={cfg.enabled}
                      onChange={async (e) => {
                        await fetch("/api/rules", {
                          method: "POST",
                          headers: { "Content-Type": "application/json" },
                          body: JSON.stringify({
                            action: "upsert_expected_config",
                            ...cfg,
                            enabled: e.target.checked,
                            operatorName,
                          }),
                        });
                        await loadData();
                      }}
                    />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {/* FORM-BASED RULE EDITOR MODAL */}
      {showNewRuleModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4">
          <div className="max-h-[90vh] w-full max-w-2xl overflow-y-auto rounded-xl bg-white p-5 shadow-xl text-xs">
            <h3 className="text-base font-bold text-slate-900">
              {editingRule ? `表单维护规则：${editingRule.ruleNo} (当前 v${editingRule.version})` : "台账表单新增规则"}
            </h3>
            <div className="mt-3 grid grid-cols-2 gap-3">
              <div>
                <label className="text-slate-600">规则编号</label>
                <input
                  value={ruleForm.ruleNo}
                  disabled={Boolean(editingRule)}
                  onChange={(e) => setRuleForm({ ...ruleForm, ruleNo: e.target.value })}
                  className="mt-1 w-full rounded border border-slate-300 px-2.5 py-1.5 font-mono disabled:bg-slate-100"
                />
              </div>
              <div>
                <label className="text-slate-600">规则名称</label>
                <input
                  value={ruleForm.name}
                  onChange={(e) => setRuleForm({ ...ruleForm, name: e.target.value })}
                  className="mt-1 w-full rounded border border-slate-300 px-2.5 py-1.5"
                />
              </div>
              <div>
                <label className="text-slate-600">自动化层级</label>
                <select
                  value={ruleForm.tier}
                  onChange={(e) => setRuleForm({ ...ruleForm, tier: e.target.value })}
                  className="mt-1 w-full rounded border border-slate-300 px-2.5 py-1.5"
                >
                  <option value="L1">L1 可自动判定（输出问题项）</option>
                  <option value="L2">L2 辅助提示（输出复核项）</option>
                  <option value="L3">L3 暂不自动判定（人工检查清单）</option>
                </select>
              </div>
              <div>
                <label className="text-slate-600">严重程度</label>
                <select
                  value={ruleForm.severity}
                  onChange={(e) => setRuleForm({ ...ruleForm, severity: e.target.value })}
                  className="mt-1 w-full rounded border border-slate-300 px-2.5 py-1.5"
                >
                  <option value="严重">严重</option>
                  <option value="警告">警告</option>
                  <option value="提示">提示</option>
                </select>
              </div>
              <div>
                <label className="text-slate-600">确认状态</label>
                <select
                  value={ruleForm.confirmationStatus}
                  onChange={(e) => setRuleForm({ ...ruleForm, confirmationStatus: e.target.value })}
                  className="mt-1 w-full rounded border border-slate-300 px-2.5 py-1.5"
                >
                  <option value="待科室确认">待科室确认</option>
                  <option value="已确认">已确认</option>
                </select>
              </div>
              <div>
                <label className="text-slate-600">启用状态</label>
                <select
                  value={ruleForm.status}
                  onChange={(e) => setRuleForm({ ...ruleForm, status: e.target.value })}
                  className="mt-1 w-full rounded border border-slate-300 px-2.5 py-1.5"
                >
                  <option value="启用">启用</option>
                  <option value="草稿">草稿</option>
                  <option value="停用">停用</option>
                </select>
              </div>
            </div>

            <div className="mt-3 space-y-2.5">
              <div>
                <label className="text-slate-600">触发前提</label>
                <input
                  value={ruleForm.premise}
                  onChange={(e) => setRuleForm({ ...ruleForm, premise: e.target.value })}
                  className="mt-1 w-full rounded border border-slate-300 px-2.5 py-1.5"
                />
              </div>
              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label className="text-slate-600">参数/阈值配置 (JSON)</label>
                  <textarea
                    rows={3}
                    value={ruleForm.paramsText}
                    onChange={(e) => setRuleForm({ ...ruleForm, paramsText: e.target.value })}
                    className="mt-1 w-full rounded border border-slate-300 px-2.5 py-1.5 font-mono"
                  />
                </div>
                <div>
                  <label className="text-slate-600">例外清单（每行一条）</label>
                  <textarea
                    rows={3}
                    value={ruleForm.exceptionsText}
                    onChange={(e) => setRuleForm({ ...ruleForm, exceptionsText: e.target.value })}
                    className="mt-1 w-full rounded border border-slate-300 px-2.5 py-1.5"
                  />
                </div>
              </div>
              <div>
                <label className="text-slate-600">提示语模板</label>
                <input
                  value={ruleForm.messageTemplate}
                  onChange={(e) => setRuleForm({ ...ruleForm, messageTemplate: e.target.value })}
                  className="mt-1 w-full rounded border border-slate-300 px-2.5 py-1.5"
                />
              </div>
              <div>
                <label className="text-slate-600">修改建议模板</label>
                <input
                  value={ruleForm.suggestionTemplate}
                  onChange={(e) => setRuleForm({ ...ruleForm, suggestionTemplate: e.target.value })}
                  className="mt-1 w-full rounded border border-slate-300 px-2.5 py-1.5"
                />
              </div>
              <div className="rounded border border-purple-200 bg-purple-50/50 p-2.5">
                <label className="flex items-center gap-2 font-semibold text-purple-900">
                  <input
                    type="checkbox"
                    checked={ruleForm.aiAssist}
                    onChange={(e) => setRuleForm({ ...ruleForm, aiAssist: e.target.checked })}
                  />
                  允许大模型语义检查辅助（开启大模型开关时生效，只生成 AI 提示，L1 不使用）
                </label>
                {ruleForm.aiAssist && (
                  <textarea
                    rows={2}
                    value={ruleForm.aiInstruction}
                    onChange={(e) => setRuleForm({ ...ruleForm, aiInstruction: e.target.value })}
                    placeholder="填写面向模型的检查指令..."
                    className="mt-2 w-full rounded border border-purple-200 bg-white px-2 py-1"
                  />
                )}
              </div>
              {editingRule && (
                <div>
                  <label className="text-slate-600">版本变更说明（保存将自动递增版本并留存快照）</label>
                  <input
                    value={ruleForm.changeNote}
                    onChange={(e) => setRuleForm({ ...ruleForm, changeNote: e.target.value })}
                    placeholder="如：调整胎心间隔阈值 / 科室确认生效"
                    className="mt-1 w-full rounded border border-slate-300 px-2.5 py-1.5"
                  />
                </div>
              )}
            </div>

            <div className="mt-4 flex justify-end gap-2">
              <button onClick={() => setShowNewRuleModal(false)} className="rounded-lg border border-slate-300 px-3 py-1.5">
                取消
              </button>
              <button onClick={handleSaveRule} className="rounded-lg bg-teal-700 px-4 py-1.5 font-medium text-white hover:bg-teal-800">
                保存并留存版本
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
