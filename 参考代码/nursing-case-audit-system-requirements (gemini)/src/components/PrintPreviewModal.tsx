"use client";

import React, { useState } from "react";
import { Printer, X, Download } from "lucide-react";
import { IssueDTO, ManualCheckDTO, ReviewItemDTO, DocumentDTO, CaseSummaryDTO } from "@/lib/ui-types";
import { DEFAULT_OPERATOR_NAME, formatDateTime } from "@/lib/constants";

interface PrintPreviewModalProps {
  open: boolean;
  onClose: () => void;
  caseData: {
    caseGroup: CaseSummaryDTO;
    conclusion: string;
    documents: DocumentDTO[];
    issues: IssueDTO[];
    reviewItems: ReviewItemDTO[];
    manualChecks: ManualCheckDTO[];
  };
  operatorName: string;
}

export function PrintPreviewModal({ open, onClose, caseData, operatorName }: PrintPreviewModalProps) {
  const [showName, setShowName] = useState(true);
  const [showInpatientNo, setShowInpatientNo] = useState(true);
  const [showBedNo, setShowBedNo] = useState(true);
  const [includeIssues, setIncludeIssues] = useState(true);
  const [includeReviews, setIncludeReviews] = useState(true);
  const [includeManual, setIncludeManual] = useState(true);
  const [landscape, setLandscape] = useState(false);

  if (!open) return null;

  const { caseGroup, conclusion, documents, issues, reviewItems, manualChecks } = caseData;
  const docNameMap = new Map(documents.map((d) => [d.id, d.docTypeName]));

  const handlePrint = async () => {
    await fetch("/api/logs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        operatorName: operatorName || DEFAULT_OPERATOR_NAME,
        actionType: "打印清单",
        objectType: "患者组",
        objectId: caseGroup.caseCode,
        detailJson: {
          includeIssues,
          includeReviews,
          includeManual,
          showName,
          showInpatientNo,
          showBedNo,
          landscape,
        },
      }),
    }).catch(() => {});
    window.print();
  };

  const handleExportPdf = () => {
    const includePatientId = showName || showInpatientNo ? "true" : "false";
    window.open(`/api/export?caseId=${caseGroup.id}&format=pdf&includePatientId=${includePatientId}`, "_blank");
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/60 p-4 backdrop-blur-xs">
      <div className="flex max-h-[94vh] w-full max-w-5xl flex-col overflow-hidden rounded-xl bg-white shadow-2xl">
        {/* Control Bar (Hidden when printing) */}
        <div className="no-print flex flex-wrap items-center justify-between gap-3 border-b border-slate-200 bg-slate-50 px-5 py-3">
          <div className="flex flex-wrap items-center gap-4 text-xs">
            <span className="font-semibold text-slate-800">A4 打印预览与导出设置</span>
            <label className="flex items-center gap-1.5 text-slate-700">
              <input type="checkbox" checked={showName} onChange={(e) => setShowName(e.target.checked)} />
              显示姓名
            </label>
            <label className="flex items-center gap-1.5 text-slate-700">
              <input type="checkbox" checked={showInpatientNo} onChange={(e) => setShowInpatientNo(e.target.checked)} />
              显示住院号
            </label>
            <label className="flex items-center gap-1.5 text-slate-700">
              <input type="checkbox" checked={showBedNo} onChange={(e) => setShowBedNo(e.target.checked)} />
              显示床号
            </label>
            <span className="text-slate-300">|</span>
            <label className="flex items-center gap-1.5 text-slate-700">
              <input type="checkbox" checked={includeIssues} onChange={(e) => setIncludeIssues(e.target.checked)} />
              问题清单
            </label>
            <label className="flex items-center gap-1.5 text-slate-700">
              <input type="checkbox" checked={includeReviews} onChange={(e) => setIncludeReviews(e.target.checked)} />
              复核清单
            </label>
            <label className="flex items-center gap-1.5 text-slate-700">
              <input type="checkbox" checked={includeManual} onChange={(e) => setIncludeManual(e.target.checked)} />
              人工检查清单
            </label>
            <label className="flex items-center gap-1.5 text-slate-700">
              <input type="checkbox" checked={landscape} onChange={(e) => setLandscape(e.target.checked)} />
              横向打印
            </label>
          </div>

          <div className="flex items-center gap-2">
            <button
              onClick={handleExportPdf}
              className="flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100"
            >
              <Download className="h-3.5 w-3.5" /> 导出 A4 PDF
            </button>
            <button
              onClick={handlePrint}
              className="flex items-center gap-1.5 rounded-lg bg-teal-700 px-3.5 py-1.5 text-xs font-medium text-white hover:bg-teal-800"
            >
              <Printer className="h-3.5 w-3.5" /> 直接打印
            </button>
            <button onClick={onClose} className="rounded-lg p-1.5 text-slate-500 hover:bg-slate-200">
              <X className="h-4 w-4" />
            </button>
          </div>
        </div>

        {/* Printable A4 Sheet */}
        <div className="overflow-y-auto bg-slate-200/70 p-6">
          <div
            className={`mx-auto bg-white p-8 shadow-md print:p-0 print:shadow-none ${
              landscape ? "max-w-[1050px]" : "max-w-[794px]"
            }`}
          >
            <div className="border-b-2 border-slate-900 pb-3">
              <h1 className="text-center text-lg font-bold text-slate-900">
                产房护理文书校对审核清单（回 HIS 修改对照单）
              </h1>
              <div className="mt-2 flex flex-wrap justify-between gap-2 text-xs text-slate-700">
                <div className="flex flex-wrap gap-4">
                  <span>患者代号：{caseGroup.caseCode}</span>
                  {showName && <span>姓名：{caseGroup.patientName || "-"}</span>}
                  {showInpatientNo && <span>住院号：{caseGroup.inpatientNo || "-"}</span>}
                  {showBedNo && <span>床号：{caseGroup.bedNo || "-"}</span>}
                  <span>审核结论：<strong>{conclusion}</strong></span>
                </div>
                <div>
                  <span>操作人：{operatorName}</span>
                  <span className="ml-3">打印时间：{formatDateTime(new Date().toISOString())}</span>
                </div>
              </div>
              {conclusion === "未发现已配置规则问题" && (
                <p className="mt-1.5 rounded bg-emerald-50 px-2 py-1 text-[11px] text-emerald-800">
                  声明：“未发现已配置规则问题”仅表示本次已配置规则未发现问题，不等同于病历绝对合格，请结合临床实际核对。
                </p>
              )}
            </div>

            {/* Issues Section */}
            {includeIssues && (
              <div className="mt-4">
                <h2 className="mb-2 text-sm font-bold text-slate-900">一、问题清单（共 {issues.length} 条）</h2>
                {issues.length === 0 ? (
                  <p className="text-xs text-slate-500">本次未命中自动或人工登记问题。</p>
                ) : (
                  <table className="w-full border-collapse text-[11px]">
                    <thead>
                      <tr className="bg-slate-100 text-left">
                        <th className="border border-slate-300 px-2 py-1">序</th>
                        <th className="border border-slate-300 px-2 py-1">文书/页</th>
                        <th className="border border-slate-300 px-2 py-1">严重/规则</th>
                        <th className="border border-slate-300 px-2 py-1">原文摘录与问题说明</th>
                        <th className="border border-slate-300 px-2 py-1">修改建议</th>
                        <th className="border border-slate-300 px-2 py-1 w-16">HIS已改</th>
                      </tr>
                    </thead>
                    <tbody>
                      {issues.map((iss, i) => (
                        <tr key={iss.id}>
                          <td className="border border-slate-300 px-2 py-1 text-center">{i + 1}</td>
                          <td className="border border-slate-300 px-2 py-1">
                            {docNameMap.get(iss.documentId) || "-"} / 第{iss.pageIndex}页
                          </td>
                          <td className="border border-slate-300 px-2 py-1">
                            <span className="font-semibold">{iss.severity}</span>
                            <div className="text-[10px] text-slate-600">{iss.ruleNo}</div>
                            <div className="text-[10px] text-amber-700">{iss.confirmationStatus}</div>
                          </td>
                          <td className="border border-slate-300 px-2 py-1">
                            <div className="font-medium text-slate-900">{iss.description}</div>
                            {iss.originalText && (
                              <div className="mt-0.5 text-[10px] text-slate-600">原文：{iss.originalText}</div>
                            )}
                          </td>
                          <td className="border border-slate-300 px-2 py-1">{iss.suggestion}</td>
                          <td className="border border-slate-300 px-2 py-1 text-center">
                            {iss.status === "done" ? "☑ 已改" : iss.status === "ignored" ? "— 无需" : "☐"}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </div>
            )}

            {/* Review Section */}
            {includeReviews && (
              <div className="mt-5">
                <h2 className="mb-2 text-sm font-bold text-slate-900">二、复核清单（共 {reviewItems.length} 条）</h2>
                {reviewItems.length === 0 ? (
                  <p className="text-xs text-slate-500">无待复核事项。</p>
                ) : (
                  <table className="w-full border-collapse text-[11px]">
                    <thead>
                      <tr className="bg-slate-100 text-left">
                        <th className="border border-slate-300 px-2 py-1">序</th>
                        <th className="border border-slate-300 px-2 py-1">来源/文书</th>
                        <th className="border border-slate-300 px-2 py-1">复核原因与原文</th>
                        <th className="border border-slate-300 px-2 py-1">建议核对动作</th>
                        <th className="border border-slate-300 px-2 py-1 w-16">已核对</th>
                      </tr>
                    </thead>
                    <tbody>
                      {reviewItems.map((rev, i) => (
                        <tr key={rev.id}>
                          <td className="border border-slate-300 px-2 py-1 text-center">{i + 1}</td>
                          <td className="border border-slate-300 px-2 py-1">
                            <span className="font-semibold">
                              {rev.source === "ai" ? "AI 提示" : rev.source === "l2" ? "L2 提示" : rev.reasonType}
                            </span>
                            <div className="text-[10px] text-slate-600">
                              {rev.documentId ? `${docNameMap.get(rev.documentId) || ""} / 第${rev.pageIndex}页` : "病例级"}
                            </div>
                          </td>
                          <td className="border border-slate-300 px-2 py-1">
                            <div>{rev.description}</div>
                            {rev.evidenceText && <div className="text-[10px] text-slate-600">证据：{rev.evidenceText}</div>}
                          </td>
                          <td className="border border-slate-300 px-2 py-1">{rev.suggestedAction}</td>
                          <td className="border border-slate-300 px-2 py-1 text-center">
                            {rev.status === "pending" ? "☐" : "☑"}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </div>
            )}

            {/* Manual L3 Checklist */}
            {includeManual && (
              <div className="mt-5">
                <h2 className="mb-2 text-sm font-bold text-slate-900">三、人工检查清单（L3 临床综合核对）</h2>
                {manualChecks.length === 0 ? (
                  <p className="text-xs text-slate-500">当前文书暂无 L3 人工检查条目。</p>
                ) : (
                  <table className="w-full border-collapse text-[11px]">
                    <thead>
                      <tr className="bg-slate-100 text-left">
                        <th className="border border-slate-300 px-2 py-1">文书</th>
                        <th className="border border-slate-300 px-2 py-1">检查项</th>
                        <th className="border border-slate-300 px-2 py-1">核对结果</th>
                        <th className="border border-slate-300 px-2 py-1 w-16">勾选</th>
                      </tr>
                    </thead>
                    <tbody>
                      {manualChecks.map((mc) => (
                        <tr key={mc.id}>
                          <td className="border border-slate-300 px-2 py-1">{docNameMap.get(mc.documentId) || "-"}</td>
                          <td className="border border-slate-300 px-2 py-1">
                            {mc.ruleName}（{mc.problemType}）
                          </td>
                          <td className="border border-slate-300 px-2 py-1">
                            {mc.status === "ok" ? "正常" : mc.status === "issue_found" ? "已登记问题" : "待核查"}
                          </td>
                          <td className="border border-slate-300 px-2 py-1 text-center">
                            {mc.status === "unchecked" ? "☐" : "☑"}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </div>
            )}

            <div className="mt-6 border-t border-slate-300 pt-2 text-[10px] text-slate-500">
              免责声明：本系统仅作为 HIS 录入后的文书质量检查辅助工具，不改变原始病历法律效力；“待科室确认”规则参数用于质控提示；AI 提示仅供参考。
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
