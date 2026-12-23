"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Copy,
  Download,
  FilePlus2,
  FileText,
  FolderPlus,
  GitMerge,
  Layers,
  Play,
  Printer,
  RotateCw,
  Search,
  Sparkles,
  SplitSquareHorizontal,
  Trash2,
  Upload,
  ZoomIn,
  ZoomOut,
  Contrast,
  Plus,
  History,
  ArrowLeftRight,
} from "lucide-react";
import {
  CaseProfileDTO,
  CaseSummaryDTO,
  DocumentDTO,
  IssueDTO,
  ManualCheckDTO,
  OcrBlockDTO,
  ReviewItemDTO,
  conclusionBadgeClass,
  severityBadgeClass,
} from "@/lib/ui-types";
import { formatDateTime, INITIAL_DOC_TYPES } from "@/lib/constants";
import { PrintPreviewModal } from "./PrintPreviewModal";

interface CaseDetailResponse {
  caseGroup: CaseSummaryDTO;
  profile: CaseProfileDTO | null;
  conclusion: string;
  documents: DocumentDTO[];
  issues: IssueDTO[];
  reviewItems: ReviewItemDTO[];
  manualChecks: ManualCheckDTO[];
  expectedDocuments: Array<{
    id: number;
    docTypeName: string;
    ruleNo: string;
    status: string;
    confirmedBy: string;
    confirmedAt: string;
    note: string;
  }>;
  actionLogs: Array<{
    id: number;
    documentId: number;
    action: string;
    remark: string;
    operatorName: string;
    windowsUser: string;
    operatedAt: string;
  }>;
}

interface CaseWorkbenchProps {
  operatorName: string;
  aiEnabled: boolean;
  onToast: (msg: string, type?: "ok" | "err") => void;
}

export function CaseWorkbench({ operatorName, aiEnabled, onToast }: CaseWorkbenchProps) {
  const [cases, setCases] = useState<CaseSummaryDTO[]>([]);
  const [selectedCaseId, setSelectedCaseId] = useState<number | null>(null);
  const [detail, setDetail] = useState<CaseDetailResponse | null>(null);
  const [selectedDocId, setSelectedDocId] = useState<number | null>(null);
  const [selectedPageIdx, setSelectedPageIdx] = useState<number>(1);
  const [highlightBbox, setHighlightBbox] = useState<number[] | null>(null);
  const [selectedBlock, setSelectedBlock] = useState<OcrBlockDTO | null>(null);
  const [editBlockText, setEditBlockText] = useState("");
  const [editBlockFieldCode, setEditBlockFieldCode] = useState("");

  // Filters
  const [searchCase, setSearchCase] = useState("");
  const [filterConclusion, setFilterConclusion] = useState("全部");
  const [rightTab, setRightTab] = useState<"issues" | "reviews" | "manual" | "runs">("issues");
  const [issueSeverityFilter, setIssueSeverityFilter] = useState("全部");
  const [issueStatusFilter, setIssueStatusFilter] = useState("全部");
  const [selectedIssueIds, setSelectedIssueIds] = useState<number[]>([]);

  // Viewer controls
  const [zoom, setZoom] = useState(1);
  const [showOverlays, setShowOverlays] = useState(true);
  const [keywordQuery, setKeywordQuery] = useState("");

  // Modals
  const [showNewCaseModal, setShowNewCaseModal] = useState(false);
  const [showProfileModal, setShowProfileModal] = useState(false);
  const [showImportModal, setShowImportModal] = useState(false);
  const [showManualIssueModal, setShowManualIssueModal] = useState(false);
  const [showPrintModal, setShowPrintModal] = useState(false);
  const [showMergeModal, setShowMergeModal] = useState(false);
  const [showBatchSimModal, setShowBatchSimModal] = useState(false);
  const [manualCheckTarget, setManualCheckTarget] = useState<ManualCheckDTO | null>(null);
  const [busy, setBusy] = useState(false);

  // Forms
  const [newCaseForm, setNewCaseForm] = useState({
    patientName: "",
    inpatientNo: "",
    bedNo: "",
    admissionDate: "2026-12-18",
    deliveryMode: "顺产",
    analgesia: false,
    critical: false,
    surgery: false,
  });

  const [profileForm, setProfileForm] = useState({
    deliveryMode: "",
    analgesia: false,
    critical: false,
    surgery: false,
    newbornTransfer: false,
    discharged: false,
    fetusCount: 1,
    oxytocin: false,
    glucoseOrder: false,
  });

  const [importDocType, setImportDocType] = useState("auto");
  const [importFiles, setImportFiles] = useState<File[]>([]);
  const [mergePhotos, setMergePhotos] = useState(true);
  const [splitDouble, setSplitDouble] = useState(false);
  const [simDocType, setSimDocType] = useState("核查单");
  const [simInjectError, setSimInjectError] = useState(true);

  const [manualIssueForm, setManualIssueForm] = useState({
    problemType: "人工核查登记",
    severity: "警告",
    description: "",
    suggestion: "请回HIS核对并修改",
    originalText: "",
  });

  const [mergeSourceIds, setMergeSourceIds] = useState<number[]>([]);
  const [mergeTargetId, setMergeTargetId] = useState<number | null>(null);
  const [batchSimCount, setBatchSimCount] = useState(10);

  const loadCases = useCallback(async () => {
    const res = await fetch("/api/cases");
    const data = await res.json();
    const list: CaseSummaryDTO[] = data.cases ?? [];
    setCases(list);
    if (list.length > 0 && !selectedCaseId) {
      setSelectedCaseId(list[0].id);
    }
  }, [selectedCaseId]);

  const loadDetail = useCallback(async (caseId: number) => {
    const res = await fetch(`/api/cases/${caseId}`);
    if (!res.ok) return;
    const data: CaseDetailResponse = await res.json();
    setDetail(data);
    if (data.profile) {
      const extra = (data.profile.extraJson ?? {}) as Record<string, boolean>;
      setProfileForm({
        deliveryMode: data.profile.deliveryMode || "",
        analgesia: data.profile.analgesia,
        critical: data.profile.critical,
        surgery: data.profile.surgery,
        newbornTransfer: data.profile.newbornTransfer,
        discharged: data.profile.discharged,
        fetusCount: data.profile.fetusCount || 1,
        oxytocin: Boolean(extra.oxytocin),
        glucoseOrder: Boolean(extra.glucoseOrder),
      });
    }
    setSelectedDocId((prev) => {
      if (prev && data.documents.some((d) => d.id === prev)) return prev;
      return data.documents[0]?.id ?? null;
    });
  }, []);

  useEffect(() => {
    loadCases();
  }, [loadCases]);

  useEffect(() => {
    if (selectedCaseId) {
      loadDetail(selectedCaseId);
    }
  }, [selectedCaseId, loadDetail]);

  const refreshAll = async () => {
    await loadCases();
    if (selectedCaseId) await loadDetail(selectedCaseId);
  };

  const activeDoc = useMemo(() => {
    if (!detail) return null;
    return detail.documents.find((d) => d.id === selectedDocId) ?? detail.documents[0] ?? null;
  }, [detail, selectedDocId]);

  const activePage = useMemo(() => {
    if (!activeDoc) return null;
    return activeDoc.pages.find((p) => p.pageIndex === selectedPageIdx) ?? activeDoc.pages[0] ?? null;
  }, [activeDoc, selectedPageIdx]);

  const filteredCases = useMemo(() => {
    return cases.filter((c) => {
      if (filterConclusion !== "全部" && c.conclusion !== filterConclusion) return false;
      if (searchCase.trim()) {
        const q = searchCase.trim().toLowerCase();
        return (
          c.caseCode.toLowerCase().includes(q) ||
          c.patientName.toLowerCase().includes(q) ||
          c.inpatientNo.toLowerCase().includes(q)
        );
      }
      return true;
    });
  }, [cases, filterConclusion, searchCase]);

  const filteredIssues = useMemo(() => {
    if (!detail) return [];
    return detail.issues.filter((i) => {
      if (issueSeverityFilter !== "全部" && i.severity !== issueSeverityFilter) return false;
      if (issueStatusFilter !== "全部" && i.status !== issueStatusFilter) return false;
      return true;
    });
  }, [detail, issueSeverityFilter, issueStatusFilter]);

  const keywordMatches = useMemo(() => {
    if (!detail || !keywordQuery.trim()) return [];
    const q = keywordQuery.trim().toLowerCase();
    const hits: Array<{ docId: number; docName: string; pageIndex: number; block: OcrBlockDTO }> = [];
    for (const d of detail.documents) {
      for (const p of d.pages) {
        for (const b of p.blocks) {
          if (b.text.toLowerCase().includes(q)) {
            hits.push({ docId: d.id, docName: d.docTypeName, pageIndex: p.pageIndex, block: b });
          }
        }
      }
    }
    return hits;
  }, [detail, keywordQuery]);

  const jumpToEvidence = (docId: number | null, pageIndex: number, bbox?: number[]) => {
    if (docId) setSelectedDocId(docId);
    setSelectedPageIdx(pageIndex || 1);
    setHighlightBbox(bbox && bbox.length === 4 ? bbox : null);
  };

  const handleCreateCase = async () => {
    setBusy(true);
    try {
      const res = await fetch("/api/cases", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...newCaseForm, operatorName }),
      });
      const data = await res.json();
      if (data.ok) {
        setShowNewCaseModal(false);
        setSelectedCaseId(data.caseGroup.id);
        await loadCases();
        onToast(`已新建患者组 ${data.caseGroup.caseCode}`);
      }
    } finally {
      setBusy(false);
    }
  };

  const handleSaveProfile = async () => {
    if (!selectedCaseId) return;
    setBusy(true);
    try {
      const res = await fetch(`/api/cases/${selectedCaseId}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          action: "update_profile",
          operatorName,
          deliveryMode: profileForm.deliveryMode,
          analgesia: profileForm.analgesia,
          critical: profileForm.critical,
          surgery: profileForm.surgery,
          newbornTransfer: profileForm.newbornTransfer,
          discharged: profileForm.discharged,
          fetusCount: profileForm.fetusCount,
          extraJson: { oxytocin: profileForm.oxytocin, glucoseOrder: profileForm.glucoseOrder },
        }),
      });
      if (res.ok) {
        setShowProfileModal(false);
        await refreshAll();
        onToast("病例概况已更新并自动重跑相关规则");
      }
    } finally {
      setBusy(false);
    }
  };

  const handleConfirmExpectedDoc = async (expId: number, status: "confirmed_missing" | "not_applicable") => {
    if (!selectedCaseId) return;
    setBusy(true);
    try {
      await fetch(`/api/cases/${selectedCaseId}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: "confirm_expected_doc", expectedDocId: expId, status, operatorName }),
      });
      await refreshAll();
      onToast(status === "confirmed_missing" ? "已确认为HIS未建立，并转入问题清单" : "已标记为本病例不适用");
    } finally {
      setBusy(false);
    }
  };

  const handleUploadImport = async () => {
    if (!selectedCaseId || importFiles.length === 0) return;
    setBusy(true);
    try {
      const fd = new FormData();
      fd.append("caseId", String(selectedCaseId));
      fd.append("docTypeName", importDocType);
      fd.append("mergePhotos", String(mergePhotos));
      fd.append("splitDoublePage", String(splitDouble));
      for (const f of importFiles) fd.append("files", f);

      const res = await fetch("/api/documents/import", { method: "POST", body: fd });
      const data = await res.json();
      setImportFiles([]);
      setShowImportModal(false);
      await refreshAll();
      const okCount = (data.results ?? []).filter((r: { ok: boolean }) => r.ok).length;
      const failCount = (data.results ?? []).length - okCount;
      onToast(
        failCount > 0
          ? `导入完成：成功 ${okCount} 份，异常 ${failCount} 份（已保留失败原因提示）`
          : `成功导入 ${okCount} 份文书并完成自动校对`
      );
    } finally {
      setBusy(false);
    }
  };

  const handleSimulatedImport = async () => {
    if (!selectedCaseId) return;
    setBusy(true);
    try {
      const res = await fetch("/api/documents/import", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          caseId: selectedCaseId,
          docTypeName: simDocType,
          injectError: simInjectError,
          isTextPdf: true,
        }),
      });
      if (res.ok) {
        setShowImportModal(false);
        await refreshAll();
        onToast(`已生成并导入模拟《${simDocType}》完成自动校对`);
      }
    } finally {
      setBusy(false);
    }
  };

  const handleSaveOcrBlock = async () => {
    if (!selectedBlock) return;
    setBusy(true);
    try {
      const res = await fetch(`/api/ocr-blocks/${selectedBlock.id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          text: editBlockText,
          fieldCode: editBlockFieldCode,
          confirmAi: selectedBlock.source === "ai",
          operatorName,
        }),
      });
      if (res.ok) {
        setSelectedBlock(null);
        await refreshAll();
        onToast("识别文字/字段已修正并自动重跑本地规则");
      }
    } finally {
      setBusy(false);
    }
  };

  const handleIssueAction = async (issueId: number, status: string, remark?: string) => {
    await fetch(`/api/issues/${issueId}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ status, remark, operatorName }),
    });
    await refreshAll();
    onToast(status === "done" ? "已标记为已处理" : status === "ignored" ? "已标记为无需处理（误报）" : "已恢复待处理");
  };

  const handleBatchIssues = async (status: string) => {
    if (selectedIssueIds.length === 0) return;
    await fetch("/api/issues", {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ids: selectedIssueIds, status, operatorName }),
    });
    setSelectedIssueIds([]);
    await refreshAll();
    onToast(`已批量更新 ${selectedIssueIds.length} 条问题状态`);
  };

  const handleCreateManualIssue = async () => {
    const targetDocId = manualCheckTarget?.documentId ?? activeDoc?.id;
    if (!targetDocId || !manualIssueForm.description.trim()) return;
    setBusy(true);
    try {
      if (manualCheckTarget) {
        await fetch(`/api/manual-checks/${manualCheckTarget.id}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            status: "issue_found",
            issueDescription: manualIssueForm.description,
            severity: manualIssueForm.severity,
            originalText: manualIssueForm.originalText,
            suggestion: manualIssueForm.suggestion,
            operatorName,
          }),
        });
      } else {
        await fetch("/api/issues", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            documentId: targetDocId,
            pageIndex: selectedPageIdx,
            ...manualIssueForm,
            operatorName,
          }),
        });
      }
      setShowManualIssueModal(false);
      setManualCheckTarget(null);
      setManualIssueForm({
        problemType: "人工核查登记",
        severity: "警告",
        description: "",
        suggestion: "请回HIS核对并修改",
        originalText: "",
      });
      await refreshAll();
      onToast("已登记人工发现的问题至问题清单");
    } finally {
      setBusy(false);
    }
  };

  const handleReviewResolve = async (reviewId: number, status: "verified" | "corrected") => {
    await fetch(`/api/reviews/${reviewId}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ status, operatorName }),
    });
    await refreshAll();
    onToast(status === "verified" ? "复核项已核实解决，已重算结论" : "已标记为修正");
  };

  const handleRunProofread = async () => {
    if (!selectedCaseId) return;
    setBusy(true);
    try {
      await fetch(`/api/cases/${selectedCaseId}/proofread`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ operatorName }),
      });
      await refreshAll();
      onToast("已完成本地自动校对与跨文书核对");
    } finally {
      setBusy(false);
    }
  };

  const handleRunAiSemantic = async () => {
    if (!activeDoc) return;
    if (!aiEnabled) {
      onToast("当前处于离线模式，大模型辅助开关未开启（可在设置中开启）", "err");
      return;
    }
    setBusy(true);
    try {
      const res = await fetch("/api/ai/run", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ documentId: activeDoc.id, callType: "semantic", operatorName }),
      });
      const data = await res.json();
      await refreshAll();
      if (data.ok) {
        onToast(`大模型语义检查完成：生成 ${data.accepted} 条 AI 提示至复核清单`);
        setRightTab("reviews");
      } else {
        onToast(data.error || "大模型调用失败", "err");
      }
    } finally {
      setBusy(false);
    }
  };

  const handleDocumentPatch = async (action: string, extra: Record<string, unknown> = {}) => {
    if (!activeDoc) return;
    await fetch(`/api/documents/${activeDoc.id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action, operatorName, ...extra }),
    });
    await refreshAll();
  };

  const handleVoidCase = async () => {
    if (!selectedCaseId || !detail) return;
    if (!confirm(`确认将患者组【${detail.caseGroup.caseCode}】移入回收站？（原始文件保留，可随时恢复）`)) return;
    await fetch(`/api/cases/${selectedCaseId}?reason=人工移入回收站`, { method: "DELETE" });
    setSelectedCaseId(null);
    setDetail(null);
    await loadCases();
    onToast("患者组已移入回收站");
  };

  const handleMergeCases = async () => {
    if (!mergeTargetId || mergeSourceIds.length === 0) return;
    setBusy(true);
    try {
      const res = await fetch("/api/cases", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          action: "merge",
          targetCaseId: mergeTargetId,
          sourceCaseIds: mergeSourceIds,
          operatorName,
        }),
      });
      if (res.ok) {
        setShowMergeModal(false);
        setSelectedCaseId(mergeTargetId);
        await refreshAll();
        onToast("已合并患者组并重新执行跨文书校对");
      }
    } finally {
      setBusy(false);
    }
  };

  const handleBatchSim = async () => {
    setBusy(true);
    try {
      const res = await fetch("/api/cases", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: "batch_simulate", count: batchSimCount, operatorName }),
      });
      if (res.ok) {
        setShowBatchSimModal(false);
        await loadCases();
        onToast(`已批量导入并自动校对 ${batchSimCount} 份模拟病例`);
      }
    } finally {
      setBusy(false);
    }
  };

  const docNameMap = useMemo(() => {
    const map = new Map<number, string>();
    detail?.documents.forEach((d) => map.set(d.id, d.docTypeName));
    return map;
  }, [detail]);

  return (
    <div className="flex h-[calc(100vh-56px)] overflow-hidden bg-slate-100">
      {/* LEFT RAIL: Patient Groups & Document Tree */}
      <aside className="flex w-72 shrink-0 flex-col border-r border-slate-200 bg-white">
        <div className="border-b border-slate-200 p-3">
          <div className="flex items-center justify-between">
            <h2 className="text-xs font-bold tracking-wide text-slate-700">患者组与文书树 ({cases.length})</h2>
            <div className="flex gap-1">
              <button
                onClick={() => setShowNewCaseModal(true)}
                title="新建患者组"
                className="flex items-center gap-1 rounded bg-teal-700 px-2 py-1 text-[11px] font-medium text-white hover:bg-teal-800"
              >
                <FolderPlus className="h-3 w-3" /> 新建
              </button>
              <button
                onClick={() => setShowMergeModal(true)}
                title="合并患者组"
                className="rounded border border-slate-200 bg-white p-1 text-slate-600 hover:bg-slate-50"
              >
                <GitMerge className="h-3.5 w-3.5" />
              </button>
              <button
                onClick={() => setShowBatchSimModal(true)}
                title="批量模拟质控测试(最多150份)"
                className="rounded border border-slate-200 bg-white p-1 text-slate-600 hover:bg-slate-50"
              >
                <Layers className="h-3.5 w-3.5" />
              </button>
            </div>
          </div>

          <div className="mt-2 flex items-center gap-1.5 rounded-lg border border-slate-200 bg-slate-50 px-2 py-1">
            <Search className="h-3.5 w-3.5 text-slate-400" />
            <input
              value={searchCase}
              onChange={(e) => setSearchCase(e.target.value)}
              placeholder="搜患者代号/姓名/住院号"
              className="w-full bg-transparent text-xs outline-none"
            />
          </div>

          <div className="mt-2 flex flex-wrap gap-1">
            {["全部", "不合格", "待人工复核", "未发现已配置规则问题"].map((c) => (
              <button
                key={c}
                onClick={() => setFilterConclusion(c)}
                className={`rounded px-1.5 py-0.5 text-[10px] font-medium ${
                  filterConclusion === c
                    ? "bg-teal-700 text-white"
                    : "bg-slate-100 text-slate-600 hover:bg-slate-200"
                }`}
              >
                {c === "未发现已配置规则问题" ? "未发现问题" : c}
              </button>
            ))}
          </div>
        </div>

        <div className="flex-1 overflow-y-auto p-2 space-y-2">
          {filteredCases.map((c) => {
            const isSelected = c.id === selectedCaseId;
            return (
              <div
                key={c.id}
                className={`rounded-lg border transition-colors ${
                  isSelected ? "border-teal-600 bg-teal-50/40" : "border-slate-200 bg-white hover:border-slate-300"
                }`}
              >
                <button
                  onClick={() => setSelectedCaseId(c.id)}
                  className="w-full p-2.5 text-left"
                >
                  <div className="flex items-center justify-between gap-1">
                    <span className="font-mono text-xs font-semibold text-slate-900">{c.caseCode}</span>
                    <span className={`rounded border px-1.5 py-0.5 text-[10px] font-semibold ${conclusionBadgeClass(c.conclusion)}`}>
                      {c.conclusion === "未发现已配置规则问题" ? "未发现配置问题" : c.conclusion}
                    </span>
                  </div>
                  <div className="mt-1 flex items-center justify-between text-xs text-slate-700">
                    <span>
                      <strong>{c.patientName || "未命名"}</strong> · {c.bedNo || "-"}
                    </span>
                    <span className="text-[11px] text-slate-500">{c.profile?.deliveryMode || "概况未填"}</span>
                  </div>
                  <div className="mt-1.5 flex items-center gap-2 text-[10px] text-slate-500">
                    <span>文书 {c.docCount}</span>
                    <span className={c.issueStats.pending > 0 ? "font-semibold text-rose-700" : ""}>
                      问题 {c.issueStats.pending}/{c.issueStats.total}
                    </span>
                    <span className={c.reviewStats.pending > 0 ? "font-semibold text-amber-700" : ""}>
                      复核 {c.reviewStats.pending}
                    </span>
                    <span className="ml-auto text-emerald-700">
                      HIS已改 {c.hisModifiedDocs}/{c.docCount}
                    </span>
                  </div>
                </button>

                {/* Document tree under selected case */}
                {isSelected && detail && (
                  <div className="border-t border-teal-100 bg-white/80 px-2 py-1.5 space-y-1">
                    {detail.documents.length === 0 ? (
                      <div className="py-1 text-center text-[11px] text-slate-400">暂无文书，请点击导入</div>
                    ) : (
                      detail.documents.map((d) => {
                        const docActive = d.id === activeDoc?.id;
                        return (
                          <button
                            key={d.id}
                            onClick={() => {
                              setSelectedDocId(d.id);
                              setSelectedPageIdx(1);
                              setHighlightBbox(null);
                              setSelectedBlock(null);
                            }}
                            className={`flex w-full items-center justify-between rounded px-2 py-1 text-left text-[11px] ${
                              docActive ? "bg-teal-700 text-white" : "text-slate-700 hover:bg-slate-100"
                            }`}
                          >
                            <div className="flex items-center gap-1.5 truncate">
                              <FileText className="h-3 w-3 shrink-0" />
                              <span className="truncate font-medium">{d.docTypeName}</span>
                              <span className={`text-[10px] ${docActive ? "text-teal-100" : "text-slate-400"}`}>
                                ({d.pageCount}p)
                              </span>
                            </div>
                            <div className="flex items-center gap-1 shrink-0">
                              {d.status === "已处理" && (
                                <span className={`rounded px-1 text-[9px] ${docActive ? "bg-emerald-500 text-white" : "bg-emerald-100 text-emerald-800"}`}>
                                  HIS已改
                                </span>
                              )}
                              <span
                                className={`h-2 w-2 rounded-full ${
                                  d.conclusion === "不合格"
                                    ? "bg-rose-500"
                                    : d.conclusion === "待人工复核"
                                    ? "bg-amber-400"
                                    : d.conclusion === "无法校对"
                                    ? "bg-slate-400"
                                    : "bg-emerald-500"
                                }`}
                              />
                            </div>
                          </button>
                        );
                      })
                    )}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      </aside>

      {/* MAIN WORKBENCH */}
      {!detail ? (
        <div className="flex flex-1 items-center justify-center text-sm text-slate-500">
          请在左侧选择或新建患者组开始校对
        </div>
      ) : (
        <div className="flex flex-1 flex-col overflow-hidden">
          {/* TOP CASE BAR: Info + Case Profile + Actions */}
          <div className="border-b border-slate-200 bg-white px-4 py-2.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-2.5">
                <span className="font-mono text-sm font-bold text-slate-900">{detail.caseGroup.caseCode}</span>
                <span className="text-sm font-semibold text-slate-800">{detail.caseGroup.patientName || "未填写姓名"}</span>
                <span className="rounded bg-slate-100 px-2 py-0.5 text-xs text-slate-600">
                  住院号：{detail.caseGroup.inpatientNo || "-"}
                </span>
                <span className="rounded bg-slate-100 px-2 py-0.5 text-xs text-slate-600">
                  床号：{detail.caseGroup.bedNo || "-"}
                </span>
                <span className={`rounded border px-2 py-0.5 text-xs font-semibold ${conclusionBadgeClass(detail.conclusion)}`}>
                  病例结论：{detail.conclusion}
                </span>
                {detail.conclusion === "未发现已配置规则问题" && (
                  <span className="text-[11px] font-medium text-emerald-700">
                    （注：不等同于绝对合格）
                  </span>
                )}
              </div>

              <div className="flex flex-wrap items-center gap-1.5">
                <button
                  onClick={() => setShowImportModal(true)}
                  className="flex items-center gap-1 rounded-lg bg-teal-700 px-2.5 py-1.5 text-xs font-medium text-white hover:bg-teal-800"
                >
                  <Upload className="h-3.5 w-3.5" /> 导入 PDF/照片
                </button>
                <button
                  onClick={handleRunProofread}
                  disabled={busy}
                  className="flex items-center gap-1 rounded-lg border border-teal-700 bg-white px-2.5 py-1.5 text-xs font-medium text-teal-700 hover:bg-teal-50 disabled:opacity-50"
                >
                  <Play className="h-3.5 w-3.5" /> 自动校对
                </button>
                <button
                  onClick={handleRunAiSemantic}
                  disabled={busy}
                  title={aiEnabled ? "对当前文书运行大模型语义检查（只生成AI提示至复核清单）" : "离线模式下未启用大模型"}
                  className={`flex items-center gap-1 rounded-lg border px-2.5 py-1.5 text-xs font-medium ${
                    aiEnabled
                      ? "border-purple-300 bg-purple-50 text-purple-800 hover:bg-purple-100"
                      : "border-slate-200 bg-slate-50 text-slate-400"
                  }`}
                >
                  <Sparkles className="h-3.5 w-3.5" /> AI辅助检查
                </button>
                <button
                  onClick={() => setShowPrintModal(true)}
                  className="flex items-center gap-1 rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
                >
                  <Printer className="h-3.5 w-3.5" /> 打印预览
                </button>
                <div className="relative group">
                  <button className="flex items-center gap-1 rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50">
                    <Download className="h-3.5 w-3.5" /> 导出
                  </button>
                  <div className="absolute right-0 top-full z-20 hidden w-36 rounded-lg border border-slate-200 bg-white py-1 shadow-lg group-hover:block">
                    <a
                      href={`/api/export?caseId=${detail.caseGroup.id}&format=xlsx`}
                      className="block px-3 py-1.5 text-xs text-slate-700 hover:bg-slate-100"
                    >
                      导出 Excel (.xlsx)
                    </a>
                    <a
                      href={`/api/export?caseId=${detail.caseGroup.id}&format=pdf`}
                      className="block px-3 py-1.5 text-xs text-slate-700 hover:bg-slate-100"
                    >
                      导出 A4 PDF
                    </a>
                    <a
                      href={`/api/export?caseId=${detail.caseGroup.id}&format=json`}
                      className="block px-3 py-1.5 text-xs text-slate-700 hover:bg-slate-100"
                    >
                      导出 JSON
                    </a>
                    <a
                      href={`/api/export?caseId=${detail.caseGroup.id}&format=csv`}
                      className="block px-3 py-1.5 text-xs text-slate-700 hover:bg-slate-100"
                    >
                      导出 CSV
                    </a>
                  </div>
                </div>
                <button
                  onClick={handleVoidCase}
                  title="移入回收站"
                  className="rounded-lg border border-slate-200 p-1.5 text-slate-500 hover:bg-rose-50 hover:text-rose-700"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                </button>
              </div>
            </div>

            {/* Case Profile & Expected Documents strip */}
            <div className="mt-2 flex flex-wrap items-center justify-between gap-2 rounded-lg bg-slate-50 px-3 py-1.5 text-xs">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-semibold text-slate-700">病例概况：</span>
                <span className="rounded bg-white px-2 py-0.5 border border-slate-200">
                  分娩方式：<strong>{detail.profile?.deliveryMode || "未填写"}</strong>
                </span>
                {detail.profile?.analgesia && <span className="rounded bg-blue-50 px-2 py-0.5 text-blue-700">无痛分娩</span>}
                {detail.profile?.critical && <span className="rounded bg-rose-50 px-2 py-0.5 text-rose-700">下病重/转ICU</span>}
                {detail.profile?.surgery && <span className="rounded bg-amber-50 px-2 py-0.5 text-amber-700">有手术</span>}
                {detail.profile?.newbornTransfer && <span className="rounded bg-purple-50 px-2 py-0.5 text-purple-700">新生儿转科</span>}
                <button
                  onClick={() => setShowProfileModal(true)}
                  className="text-teal-700 underline hover:text-teal-900"
                >
                  修改概况
                </button>
              </div>

              {/* Expected Docs Inline Quick Action */}
              <div className="flex flex-wrap items-center gap-2">
                {detail.expectedDocuments
                  .filter((e) => e.status === "missing_review")
                  .map((e) => (
                    <div key={e.id} className="flex items-center gap-1.5 rounded border border-amber-300 bg-amber-50 px-2 py-0.5 text-[11px] text-amber-900">
                      <AlertTriangle className="h-3 w-3 text-amber-600" />
                      <span>缺少应有《{e.docTypeName}》</span>
                      <button
                        onClick={() => handleConfirmExpectedDoc(e.id, "confirmed_missing")}
                        className="rounded bg-rose-600 px-1.5 py-0.5 text-[10px] text-white hover:bg-rose-700"
                      >
                        确认未建立
                      </button>
                      <button
                        onClick={() => handleConfirmExpectedDoc(e.id, "not_applicable")}
                        className="rounded bg-white px-1.5 py-0.5 text-[10px] text-slate-700 border border-slate-300 hover:bg-slate-100"
                      >
                        不适用
                      </button>
                    </div>
                  ))}
              </div>
            </div>
          </div>

          {/* CENTER + RIGHT SPLIT PANE */}
          <div className="flex flex-1 overflow-hidden">
            {/* CENTER: Document Page Viewer & OCR Bounding Box Correction */}
            <div className="flex flex-1 flex-col overflow-hidden border-r border-slate-200 bg-slate-200/60">
              {!activeDoc ? (
                <div className="flex flex-1 flex-col items-center justify-center gap-2 text-sm text-slate-500">
                  <FileText className="h-8 w-8 text-slate-400" />
                  <span>当前患者组暂无文书，请点击右上角【导入 PDF/照片】</span>
                </div>
              ) : (
                <>
                  {/* Document Toolbar */}
                  <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 bg-white px-3 py-2 text-xs">
                    <div className="flex items-center gap-2">
                      <select
                        value={activeDoc.docTypeName}
                        onChange={(e) => handleDocumentPatch("assign_doc_type", { docTypeName: e.target.value })}
                        className="rounded border border-slate-300 bg-white px-2 py-1 text-xs font-medium"
                      >
                        <option value="未分类">未分类</option>
                        {INITIAL_DOC_TYPES.map((dt) => (
                          <option key={dt.code} value={dt.name}>
                            {dt.name}
                          </option>
                        ))}
                      </select>
                      <span className={`rounded border px-1.5 py-0.5 text-[11px] font-medium ${conclusionBadgeClass(activeDoc.conclusion)}`}>
                        {activeDoc.conclusion}
                      </span>
                      {activeDoc.status === "已处理" ? (
                        <button
                          onClick={() => handleDocumentPatch("reopen_pending")}
                          className="flex items-center gap-1 rounded bg-emerald-100 px-2 py-1 text-[11px] font-semibold text-emerald-800 hover:bg-emerald-200"
                        >
                          <CheckCircle2 className="h-3.5 w-3.5" /> 已在HIS修改（点击撤销）
                        </button>
                      ) : (
                        <button
                          onClick={() => handleDocumentPatch("mark_his_modified")}
                          className="flex items-center gap-1 rounded border border-emerald-600 bg-emerald-50 px-2 py-1 text-[11px] font-medium text-emerald-800 hover:bg-emerald-100"
                        >
                          <CheckCircle2 className="h-3.5 w-3.5" /> 标记已在HIS修改
                        </button>
                      )}
                    </div>

                    <div className="flex items-center gap-1.5">
                      <button
                        onClick={() => setZoom((z) => Math.max(0.6, Number((z - 0.15).toFixed(2))))}
                        className="rounded border border-slate-200 p-1 hover:bg-slate-100"
                        title="缩小"
                      >
                        <ZoomOut className="h-3.5 w-3.5" />
                      </button>
                      <span className="w-10 text-center text-[11px]">{Math.round(zoom * 100)}%</span>
                      <button
                        onClick={() => setZoom((z) => Math.min(2, Number((z + 0.15).toFixed(2))))}
                        className="rounded border border-slate-200 p-1 hover:bg-slate-100"
                        title="放大"
                      >
                        <ZoomIn className="h-3.5 w-3.5" />
                      </button>
                      {activePage && (
                        <>
                          <button
                            onClick={() => handleDocumentPatch("rotate_page", { pageId: activePage.id, delta: 90 })}
                            className="rounded border border-slate-200 p-1 hover:bg-slate-100"
                            title="顺时针旋转90°"
                          >
                            <RotateCw className="h-3.5 w-3.5" />
                          </button>
                          <button
                            onClick={() => handleDocumentPatch("toggle_contrast", { pageId: activePage.id })}
                            className={`rounded border p-1 ${activePage.contrastBoost ? "border-teal-600 bg-teal-50 text-teal-700" : "border-slate-200 hover:bg-slate-100"}`}
                            title="对比度/灰度增强"
                          >
                            <Contrast className="h-3.5 w-3.5" />
                          </button>
                          <button
                            onClick={() => handleDocumentPatch("split_double_page", { pageId: activePage.id })}
                            className="rounded border border-slate-200 p-1 hover:bg-slate-100"
                            title="双页并排拆分为两页"
                          >
                            <SplitSquareHorizontal className="h-3.5 w-3.5" />
                          </button>
                        </>
                      )}
                      <label className="ml-1 flex items-center gap-1 text-[11px] text-slate-600">
                        <input type="checkbox" checked={showOverlays} onChange={(e) => setShowOverlays(e.target.checked)} />
                        文字块框
                      </label>
                    </div>
                  </div>

                  {/* Keyword search & Page Diagnostics Strip */}
                  <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 bg-slate-50 px-3 py-1.5 text-[11px]">
                    <div className="flex items-center gap-2">
                      {activeDoc.pages.length > 1 && (
                        <div className="flex items-center gap-1">
                          {activeDoc.pages.map((p) => (
                            <button
                              key={p.id}
                              onClick={() => {
                                setSelectedPageIdx(p.pageIndex);
                                setHighlightBbox(null);
                              }}
                              className={`rounded px-1.5 py-0.5 ${
                                p.pageIndex === activePage?.pageIndex
                                  ? "bg-teal-700 text-white"
                                  : "bg-white border border-slate-200 text-slate-700"
                              }`}
                            >
                              第{p.pageIndex}页{p.sheetIndex !== "full" ? `(${p.sheetIndex === "left" ? "左" : "右"})` : ""}
                            </button>
                          ))}
                        </div>
                      )}
                      {activePage && (
                        <span className="text-slate-600">
                          解析路径：
                          <strong className={activePage.pipeline === "text_pdf" ? "text-teal-700" : "text-amber-700"}>
                            {activePage.pipeline === "text_pdf" ? "PDF文本层直提" : "图片/OCR识别"}
                          </strong>
                          （{activePage.diagnosticNote} · 平均置信度 {(activePage.meanConfidence * 100).toFixed(0)}%）
                        </span>
                      )}
                    </div>

                    <div className="flex items-center gap-1 rounded border border-slate-200 bg-white px-2 py-0.5">
                      <Search className="h-3 w-3 text-slate-400" />
                      <input
                        value={keywordQuery}
                        onChange={(e) => setKeywordQuery(e.target.value)}
                        placeholder="全病例全文检索..."
                        className="w-32 bg-transparent text-[11px] outline-none"
                      />
                      {keywordQuery && (
                        <span className="text-[10px] text-teal-700 font-semibold">{keywordMatches.length} 命中</span>
                      )}
                    </div>
                  </div>

                  {/* Keyword hits bar */}
                  {keywordMatches.length > 0 && (
                    <div className="flex flex-wrap gap-1 border-b border-slate-200 bg-amber-50/60 px-3 py-1 text-[11px]">
                      {keywordMatches.slice(0, 6).map((m, idx) => (
                        <button
                          key={idx}
                          onClick={() => jumpToEvidence(m.docId, m.pageIndex, m.block.bboxJson)}
                          className="rounded border border-amber-300 bg-white px-2 py-0.5 text-slate-800 hover:bg-amber-100"
                        >
                          [{m.docName} p{m.pageIndex}] {m.block.text.slice(0, 22)}
                        </button>
                      ))}
                    </div>
                  )}

                  {/* Failed document notice */}
                  {activeDoc.status === "校对失败" && (
                    <div className="m-4 rounded-lg border border-rose-300 bg-rose-50 p-4 text-xs text-rose-900">
                      <div className="font-bold">无法校对：{activeDoc.failureReason}</div>
                      <p className="mt-1">请核对原始PDF或重新从HIS通过 Microsoft Print to PDF 导出后重新导入。</p>
                    </div>
                  )}

                  {/* Page Image + OCR Block Overlay Canvas */}
                  {activePage && (
                    <div className="flex-1 overflow-auto p-4">
                      <div
                        className="relative mx-auto origin-top bg-white shadow-md transition-transform"
                        style={{
                          width: `${Math.round(620 * zoom)}px`,
                          transform: `rotate(${activePage.rotation}deg)`,
                          filter: activePage.contrastBoost ? "contrast(1.35) grayscale(0.9)" : undefined,
                        }}
                      >
                        {/* eslint-disable-next-line @next/next/no-img-element */}
                        <img
                          src={activePage.imageData}
                          alt={activeDoc.title}
                          className="block w-full select-none"
                        />

                        {/* Target highlight box from clicked Issue/Review */}
                        {highlightBbox && highlightBbox.length === 4 && (
                          <div
                            className="pointer-events-none absolute z-20 animate-pulse rounded border-2 border-rose-600 bg-rose-500/20"
                            style={{
                              left: `${highlightBbox[0] * 100}%`,
                              top: `${highlightBbox[1] * 100}%`,
                              width: `${(highlightBbox[2] - highlightBbox[0]) * 100}%`,
                              height: `${(highlightBbox[3] - highlightBbox[1]) * 100}%`,
                            }}
                          />
                        )}

                        {/* Interactive OCR Blocks Overlay */}
                        {showOverlays &&
                          activePage.blocks.map((blk) => {
                            const [x1, y1, x2, y2] = blk.bboxJson;
                            const isSelectedBlk = selectedBlock?.id === blk.id;
                            const isLowConf = blk.confidence < 0.85;
                            const isAi = blk.source === "ai";
                            const isManual = blk.source === "manual";
                            return (
                              <button
                                key={blk.id}
                                onClick={() => {
                                  setSelectedBlock(blk);
                                  setEditBlockText(blk.text);
                                  setEditBlockFieldCode(blk.fieldCode || "");
                                }}
                                title={`点击校正 | ${blk.text} (置信度 ${(blk.confidence * 100).toFixed(0)}%, 来源:${blk.source})`}
                                className={`absolute z-10 border transition-colors ${
                                  isSelectedBlk
                                    ? "border-2 border-blue-600 bg-blue-500/25"
                                    : isAi
                                    ? "border-purple-500 bg-purple-400/15"
                                    : isLowConf
                                    ? "border-amber-500 bg-amber-400/20"
                                    : isManual
                                    ? "border-emerald-600 bg-emerald-400/15"
                                    : "border-sky-400/50 hover:border-blue-600 hover:bg-blue-400/15"
                                }`}
                                style={{
                                  left: `${x1 * 100}%`,
                                  top: `${y1 * 100}%`,
                                  width: `${Math.max((x2 - x1) * 100, 2)}%`,
                                  height: `${Math.max((y2 - y1) * 100, 1.5)}%`,
                                }}
                              />
                            );
                          })}
                      </div>
                    </div>
                  )}

                  {/* Inline OCR / Field Manual Correction Drawer (FR-13, FR-14) */}
                  {selectedBlock && (
                    <div className="border-t-2 border-blue-600 bg-blue-50/80 px-4 py-2.5 text-xs">
                      <div className="flex items-center justify-between">
                        <div className="flex items-center gap-2">
                          <span className="font-bold text-blue-900">识别文字与字段人工校正</span>
                          <span className="rounded bg-white px-1.5 py-0.5 text-[10px] text-slate-600">
                            原始识别：{selectedBlock.originalText}
                          </span>
                          <span className="rounded bg-white px-1.5 py-0.5 text-[10px] text-slate-600">
                            置信度：{(selectedBlock.confidence * 100).toFixed(0)}% · 来源：{selectedBlock.source}
                          </span>
                        </div>
                        <button onClick={() => setSelectedBlock(null)} className="text-slate-500 hover:text-slate-800">
                          关闭
                        </button>
                      </div>
                      <div className="mt-2 flex flex-wrap items-center gap-2">
                        <input
                          value={editBlockText}
                          onChange={(e) => setEditBlockText(e.target.value)}
                          className="flex-1 rounded border border-blue-300 bg-white px-2.5 py-1 text-xs outline-none focus:border-blue-600"
                          placeholder="修正识别文字..."
                        />
                        <input
                          value={editBlockFieldCode}
                          onChange={(e) => setEditBlockFieldCode(e.target.value)}
                          className="w-40 rounded border border-blue-300 bg-white px-2 py-1 text-xs outline-none"
                          placeholder="字段归属编码(可选)"
                        />
                        <button
                          onClick={handleSaveOcrBlock}
                          disabled={busy}
                          className="rounded bg-blue-700 px-3 py-1 font-medium text-white hover:bg-blue-800 disabled:opacity-50"
                        >
                          保存并重跑本地规则
                        </button>
                      </div>
                    </div>
                  )}
                </>
              )}
            </div>

            {/* RIGHT PANE: Issues / Reviews / L3 Manual Checks / Rule Runs */}
            <div className="flex w-[440px] shrink-0 flex-col bg-white">
              {/* Sub-tabs */}
              <div className="flex border-b border-slate-200 bg-slate-50 text-xs font-medium">
                <button
                  onClick={() => setRightTab("issues")}
                  className={`flex-1 py-2.5 text-center border-b-2 ${
                    rightTab === "issues"
                      ? "border-teal-700 bg-white text-teal-800 font-semibold"
                      : "border-transparent text-slate-600 hover:text-slate-900"
                  }`}
                >
                  问题清单 ({detail.issues.length})
                </button>
                <button
                  onClick={() => setRightTab("reviews")}
                  className={`flex-1 py-2.5 text-center border-b-2 ${
                    rightTab === "reviews"
                      ? "border-teal-700 bg-white text-teal-800 font-semibold"
                      : "border-transparent text-slate-600 hover:text-slate-900"
                  }`}
                >
                  复核清单 ({detail.reviewItems.filter((r) => r.status === "pending").length})
                </button>
                <button
                  onClick={() => setRightTab("manual")}
                  className={`flex-1 py-2.5 text-center border-b-2 ${
                    rightTab === "manual"
                      ? "border-teal-700 bg-white text-teal-800 font-semibold"
                      : "border-transparent text-slate-600 hover:text-slate-900"
                  }`}
                >
                  人工检查 ({detail.manualChecks.filter((m) => m.status !== "unchecked").length}/{detail.manualChecks.length})
                </button>
                <button
                  onClick={() => setRightTab("runs")}
                  className={`flex-1 py-2.5 text-center border-b-2 ${
                    rightTab === "runs"
                      ? "border-teal-700 bg-white text-teal-800 font-semibold"
                      : "border-transparent text-slate-600 hover:text-slate-900"
                  }`}
                >
                  留痕与详情
                </button>
              </div>

              {/* TAB 1: ISSUES */}
              {rightTab === "issues" && (
                <div className="flex flex-1 flex-col overflow-hidden">
                  <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 p-2.5 text-[11px]">
                    <div className="flex items-center gap-1.5">
                      <select
                        value={issueSeverityFilter}
                        onChange={(e) => setIssueSeverityFilter(e.target.value)}
                        className="rounded border border-slate-200 px-1.5 py-1"
                      >
                        <option value="全部">全部严重度</option>
                        <option value="严重">严重</option>
                        <option value="警告">警告</option>
                        <option value="提示">提示</option>
                      </select>
                      <select
                        value={issueStatusFilter}
                        onChange={(e) => setIssueStatusFilter(e.target.value)}
                        className="rounded border border-slate-200 px-1.5 py-1"
                      >
                        <option value="全部">全部状态</option>
                        <option value="pending">待处理</option>
                        <option value="done">已处理</option>
                        <option value="ignored">无需处理</option>
                      </select>
                    </div>
                    <div className="flex items-center gap-1">
                      {selectedIssueIds.length > 0 && (
                        <>
                          <button
                            onClick={() => handleBatchIssues("done")}
                            className="rounded bg-emerald-600 px-2 py-1 text-white hover:bg-emerald-700"
                          >
                            批量已处理({selectedIssueIds.length})
                          </button>
                          <button
                            onClick={() => handleBatchIssues("ignored")}
                            className="rounded bg-slate-500 px-2 py-1 text-white hover:bg-slate-600"
                          >
                            无需处理
                          </button>
                        </>
                      )}
                      <button
                        onClick={() => {
                          setManualCheckTarget(null);
                          setShowManualIssueModal(true);
                        }}
                        className="flex items-center gap-0.5 rounded bg-teal-700 px-2 py-1 text-white hover:bg-teal-800"
                      >
                        <Plus className="h-3 w-3" /> 新增问题
                      </button>
                    </div>
                  </div>

                  <div className="flex-1 overflow-y-auto p-2.5 space-y-2">
                    {filteredIssues.length === 0 ? (
                      <div className="py-12 text-center text-xs text-slate-400">暂无符合筛选条件的问题项</div>
                    ) : (
                      filteredIssues.map((iss, idx) => {
                        const checked = selectedIssueIds.includes(iss.id);
                        return (
                          <div
                            key={iss.id}
                            onClick={() => jumpToEvidence(iss.documentId, iss.pageIndex, iss.bboxJson)}
                            className={`cursor-pointer rounded-lg border p-2.5 text-xs transition-colors ${
                              iss.status === "done"
                                ? "border-emerald-200 bg-emerald-50/40"
                                : iss.status === "ignored"
                                ? "border-slate-200 bg-slate-50 opacity-70"
                                : "border-slate-200 bg-white hover:border-teal-400"
                            }`}
                          >
                            <div className="flex items-start justify-between gap-2">
                              <div className="flex items-center gap-1.5 flex-wrap">
                                <input
                                  type="checkbox"
                                  checked={checked}
                                  onClick={(e) => e.stopPropagation()}
                                  onChange={(e) =>
                                    setSelectedIssueIds((prev) =>
                                      e.target.checked ? [...prev, iss.id] : prev.filter((x) => x !== iss.id)
                                    )
                                  }
                                />
                                <span className="font-mono text-[10px] text-slate-400">#{idx + 1}</span>
                                <span className={`rounded border px-1.5 py-0.5 text-[10px] font-bold ${severityBadgeClass(iss.severity)}`}>
                                  {iss.severity}
                                </span>
                                <span className="font-mono text-[11px] font-semibold text-teal-800">{iss.ruleNo}</span>
                                <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] text-slate-700">
                                  {docNameMap.get(iss.documentId) || "文书"} · p{iss.pageIndex}
                                </span>
                                <span className="rounded bg-amber-50 px-1 py-0.5 text-[10px] text-amber-800 border border-amber-200">
                                  {iss.confirmationStatus}
                                </span>
                              </div>
                            </div>

                            <div className="mt-1.5 font-semibold text-slate-900">{iss.description}</div>
                            {iss.problemType && (
                              <div className="mt-0.5 text-[10px] text-slate-500">问题分类：{iss.problemType}</div>
                            )}

                            {iss.originalText && (
                              <div className="mt-1.5 flex items-center justify-between rounded bg-slate-100 px-2 py-1 text-[11px] text-slate-700">
                                <span className="truncate">原文：{iss.originalText}</span>
                                <button
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    navigator.clipboard?.writeText(iss.originalText);
                                    onToast("已复制原文内容");
                                  }}
                                  title="复制原文"
                                  className="ml-1 shrink-0 text-slate-500 hover:text-slate-900"
                                >
                                  <Copy className="h-3 w-3" />
                                </button>
                              </div>
                            )}

                            <div className="mt-1 text-[11px] text-teal-800">建议：{iss.suggestion}</div>

                            <div className="mt-2 flex flex-wrap items-center justify-between gap-1 border-t border-slate-100 pt-1.5">
                              <div className="flex gap-1">
                                {iss.relatedDocumentId && (
                                  <button
                                    onClick={(e) => {
                                      e.stopPropagation();
                                      jumpToEvidence(iss.relatedDocumentId, 1, []);
                                    }}
                                    className="flex items-center gap-1 rounded bg-indigo-50 px-1.5 py-0.5 text-[10px] font-medium text-indigo-700 hover:bg-indigo-100"
                                  >
                                    <ArrowLeftRight className="h-3 w-3" /> 切至《{iss.relatedDocName}》
                                  </button>
                                )}
                              </div>
                              <div className="flex items-center gap-1" onClick={(e) => e.stopPropagation()}>
                                {iss.status !== "done" && (
                                  <button
                                    onClick={() => handleIssueAction(iss.id, "done")}
                                    className="rounded bg-emerald-600 px-2 py-0.5 text-[10px] text-white hover:bg-emerald-700"
                                  >
                                    已处理
                                  </button>
                                )}
                                {iss.status !== "ignored" && (
                                  <button
                                    onClick={() => handleIssueAction(iss.id, "ignored")}
                                    className="rounded border border-slate-300 bg-white px-2 py-0.5 text-[10px] text-slate-600 hover:bg-slate-100"
                                  >
                                    无需处理
                                  </button>
                                )}
                                {iss.status !== "pending" && (
                                  <button
                                    onClick={() => handleIssueAction(iss.id, "pending")}
                                    className="rounded border border-slate-300 bg-white px-2 py-0.5 text-[10px] text-slate-600 hover:bg-slate-100"
                                  >
                                    撤销
                                  </button>
                                )}
                              </div>
                            </div>
                          </div>
                        );
                      })
                    )}
                  </div>
                </div>
              )}

              {/* TAB 2: REVIEW ITEMS */}
              {rightTab === "reviews" && (
                <div className="flex-1 overflow-y-auto p-2.5 space-y-2">
                  {detail.reviewItems.length === 0 ? (
                    <div className="py-12 text-center text-xs text-slate-400">当前无复核事项</div>
                  ) : (
                    detail.reviewItems.map((rev) => (
                      <div
                        key={rev.id}
                        onClick={() => jumpToEvidence(rev.documentId, rev.pageIndex, rev.bboxJson)}
                        className={`cursor-pointer rounded-lg border p-2.5 text-xs ${
                          rev.status === "pending"
                            ? rev.source === "ai"
                              ? "border-purple-200 bg-purple-50/40"
                              : "border-amber-200 bg-amber-50/40"
                            : "border-slate-200 bg-slate-50 opacity-75"
                        }`}
                      >
                        <div className="flex items-center justify-between gap-1">
                          <span
                            className={`rounded px-1.5 py-0.5 text-[10px] font-semibold ${
                              rev.source === "ai"
                                ? "bg-purple-100 text-purple-800"
                                : rev.source === "l2"
                                ? "bg-amber-100 text-amber-800"
                                : "bg-sky-100 text-sky-800"
                            }`}
                          >
                            {rev.source === "ai" ? "AI 提示" : rev.reasonType}
                          </span>
                          <span className="text-[10px] text-slate-500">
                            {rev.documentId ? `${docNameMap.get(rev.documentId) || ""} p${rev.pageIndex}` : "病例级"}
                          </span>
                        </div>
                        <div className="mt-1.5 font-medium text-slate-900">{rev.description}</div>
                        {rev.evidenceText && (
                          <div className="mt-1 rounded bg-white px-2 py-1 text-[11px] text-slate-600 border border-slate-200">
                            证据：{rev.evidenceText}
                          </div>
                        )}
                        <div className="mt-1 text-[11px] text-slate-700">建议动作：{rev.suggestedAction}</div>
                        <div className="mt-2 flex items-center justify-between border-t border-slate-200/70 pt-1.5" onClick={(e) => e.stopPropagation()}>
                          <span className="text-[10px] text-slate-500">
                            {rev.status === "pending" ? "待人工复核" : `已解决 (${rev.resolvedBy})`}
                          </span>
                          {rev.status === "pending" && (
                            <div className="flex gap-1.5">
                              <button
                                onClick={() => handleReviewResolve(rev.id, "verified")}
                                className="rounded bg-teal-700 px-2 py-0.5 text-[10px] text-white hover:bg-teal-800"
                              >
                                已核实
                              </button>
                              <button
                                onClick={() => handleReviewResolve(rev.id, "corrected")}
                                className="rounded border border-teal-700 bg-white px-2 py-0.5 text-[10px] text-teal-700 hover:bg-teal-50"
                              >
                                已修正
                              </button>
                            </div>
                          )}
                        </div>
                      </div>
                    ))
                  )}
                </div>
              )}

              {/* TAB 3: MANUAL CHECKLIST (L3) */}
              {rightTab === "manual" && (
                <div className="flex-1 overflow-y-auto p-2.5 space-y-2">
                  <div className="rounded bg-slate-50 p-2 text-[11px] text-slate-600">
                    说明：L3 检查项不自动判定，由护理人员按文书逐项核对；勾选状态不影响自动结论，计入处理进度。
                  </div>
                  {detail.manualChecks.length === 0 ? (
                    <div className="py-12 text-center text-xs text-slate-400">暂无 L3 人工检查项</div>
                  ) : (
                    detail.manualChecks.map((mc) => (
                      <div key={mc.id} className="rounded-lg border border-slate-200 bg-white p-2.5 text-xs">
                        <div className="flex items-center justify-between">
                          <span className="font-semibold text-slate-800">
                            《{docNameMap.get(mc.documentId) || "文书"}》{mc.ruleName}
                          </span>
                          <span className="font-mono text-[10px] text-slate-400">{mc.ruleNo}</span>
                        </div>
                        <div className="mt-1 text-[11px] text-slate-600">核查范围：{mc.problemType}</div>
                        <div className="mt-2 flex items-center justify-between border-t border-slate-100 pt-1.5">
                          <span className="text-[10px] text-slate-500">
                            状态：{mc.status === "ok" ? "正常 ✓" : mc.status === "issue_found" ? "已登记问题" : "待核查"}
                          </span>
                          <div className="flex gap-1.5">
                            <button
                              onClick={async () => {
                                await fetch(`/api/manual-checks/${mc.id}`, {
                                  method: "PATCH",
                                  headers: { "Content-Type": "application/json" },
                                  body: JSON.stringify({ status: "ok", operatorName }),
                                });
                                await refreshAll();
                                onToast("已标记人工核对正常");
                              }}
                              className={`rounded px-2 py-0.5 text-[10px] ${
                                mc.status === "ok"
                                  ? "bg-emerald-600 text-white"
                                  : "border border-emerald-600 text-emerald-700 hover:bg-emerald-50"
                              }`}
                            >
                              核对正常 ✓
                            </button>
                            <button
                              onClick={() => {
                                setManualCheckTarget(mc);
                                setManualIssueForm({
                                  problemType: mc.problemType || mc.ruleName,
                                  severity: "警告",
                                  description: "",
                                  suggestion: "请回HIS核对并补充修正",
                                  originalText: "",
                                });
                                setShowManualIssueModal(true);
                              }}
                              className="rounded border border-rose-500 bg-rose-50 px-2 py-0.5 text-[10px] text-rose-700 hover:bg-rose-100"
                            >
                              发现问题 +
                            </button>
                          </div>
                        </div>
                      </div>
                    ))
                  )}
                </div>
              )}

              {/* TAB 4: EXPECTED DOCS, RULE RUNS & AUDIT TRAIL */}
              {rightTab === "runs" && (
                <div className="flex-1 overflow-y-auto p-3 space-y-4 text-xs">
                  <div>
                    <h3 className="font-bold text-slate-800 mb-1.5">应有文书清单核对（FR-45）</h3>
                    <div className="space-y-1">
                      {detail.expectedDocuments.map((e) => (
                        <div key={e.id} className="flex items-center justify-between rounded border border-slate-200 px-2 py-1">
                          <span>《{e.docTypeName}》</span>
                          <span
                            className={`rounded px-1.5 py-0.5 text-[10px] font-medium ${
                              e.status === "present"
                                ? "bg-emerald-50 text-emerald-700"
                                : e.status === "confirmed_missing"
                                ? "bg-rose-50 text-rose-700"
                                : e.status === "not_applicable"
                                ? "bg-slate-100 text-slate-500"
                                : "bg-amber-50 text-amber-800"
                            }`}
                          >
                            {e.status === "present"
                              ? "已导入"
                              : e.status === "confirmed_missing"
                              ? "已确认未建"
                              : e.status === "not_applicable"
                              ? "不适用"
                              : "缺失待确认"}
                          </span>
                        </div>
                      ))}
                    </div>
                  </div>

                  {activeDoc && (
                    <div>
                      <h3 className="font-bold text-slate-800 mb-1.5">当前文书规则执行记录（{activeDoc.docTypeName}）</h3>
                      <div className="space-y-1">
                        {activeDoc.ruleRuns.map((rr) => (
                          <div key={rr.id} className="flex items-center justify-between rounded border border-slate-200 px-2 py-1 text-[11px]">
                            <div>
                              <span className="font-mono font-semibold text-slate-800">{rr.ruleNo}</span>
                              <span className="ml-2 text-slate-500">{rr.reason}</span>
                            </div>
                            <span
                              className={`shrink-0 rounded px-1.5 py-0.5 text-[10px] font-medium ${
                                rr.status === "hit"
                                  ? "bg-rose-100 text-rose-800"
                                  : rr.status === "skipped"
                                  ? "bg-slate-100 text-slate-500"
                                  : rr.status === "needs_review" || rr.status === "hint"
                                  ? "bg-amber-100 text-amber-800"
                                  : rr.status === "manual_only"
                                  ? "bg-indigo-50 text-indigo-700"
                                  : "bg-emerald-50 text-emerald-700"
                              }`}
                            >
                              {rr.status === "hit"
                                ? "命中"
                                : rr.status === "miss"
                                ? "未命中"
                                : rr.status === "skipped"
                                ? "跳过"
                                : rr.status === "needs_review"
                                ? "待复核"
                                : rr.status === "hint"
                                ? "提示"
                                : rr.status === "manual_only"
                                ? "仅人工检查"
                                : "执行失败"}
                            </span>
                          </div>
                        ))}
                      </div>
                    </div>
                  )}

                  <div>
                    <h3 className="flex items-center gap-1 font-bold text-slate-800 mb-1.5">
                      <History className="h-3.5 w-3.5" /> 处理留痕（只读不可删除，FR-33）
                    </h3>
                    <div className="space-y-1.5">
                      {detail.actionLogs.map((al) => (
                        <div key={al.id} className="rounded border border-slate-200 bg-slate-50 px-2 py-1.5 text-[11px]">
                          <div className="flex justify-between font-medium text-slate-800">
                            <span>{al.action}</span>
                            <span className="text-[10px] text-slate-500">{formatDateTime(al.operatedAt)}</span>
                          </div>
                          {al.remark && <div className="text-slate-600 mt-0.5">{al.remark}</div>}
                          <div className="text-[10px] text-slate-400 mt-0.5">
                            操作人：{al.operatorName} ({al.windowsUser})
                          </div>
                        </div>
                      ))}
                    </div>
                  </div>
                </div>
              )}
            </div>
          </div>
        </div>
      )}

      {/* MODALS */}
      {/* 1. New Case Modal */}
      {showNewCaseModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4">
          <div className="w-full max-w-md rounded-xl bg-white p-5 shadow-xl">
            <h3 className="text-base font-bold text-slate-900">新建患者组（病例组）</h3>
            <div className="mt-3 space-y-3 text-xs">
              <div className="grid grid-cols-2 gap-2">
                <div>
                  <label className="text-slate-600">患者姓名</label>
                  <input
                    value={newCaseForm.patientName}
                    onChange={(e) => setNewCaseForm({ ...newCaseForm, patientName: e.target.value })}
                    className="mt-1 w-full rounded border border-slate-300 px-2.5 py-1.5"
                    placeholder="如：王测试"
                  />
                </div>
                <div>
                  <label className="text-slate-600">住院号</label>
                  <input
                    value={newCaseForm.inpatientNo}
                    onChange={(e) => setNewCaseForm({ ...newCaseForm, inpatientNo: e.target.value })}
                    className="mt-1 w-full rounded border border-slate-300 px-2.5 py-1.5"
                    placeholder="如：ZY20261209"
                  />
                </div>
              </div>
              <div className="grid grid-cols-2 gap-2">
                <div>
                  <label className="text-slate-600">床号</label>
                  <input
                    value={newCaseForm.bedNo}
                    onChange={(e) => setNewCaseForm({ ...newCaseForm, bedNo: e.target.value })}
                    className="mt-1 w-full rounded border border-slate-300 px-2.5 py-1.5"
                    placeholder="产03床"
                  />
                </div>
                <div>
                  <label className="text-slate-600">分娩方式（病例概况）</label>
                  <select
                    value={newCaseForm.deliveryMode}
                    onChange={(e) => setNewCaseForm({ ...newCaseForm, deliveryMode: e.target.value })}
                    className="mt-1 w-full rounded border border-slate-300 px-2.5 py-1.5"
                  >
                    <option value="">暂不填写（跳过）</option>
                    <option value="顺产">顺产</option>
                    <option value="剖宫产">剖宫产</option>
                    <option value="顺转剖">顺转剖</option>
                  </select>
                </div>
              </div>
              <div className="flex flex-wrap gap-4 pt-1">
                <label className="flex items-center gap-1.5">
                  <input type="checkbox" checked={newCaseForm.analgesia} onChange={(e) => setNewCaseForm({ ...newCaseForm, analgesia: e.target.checked })} />
                  无痛分娩
                </label>
                <label className="flex items-center gap-1.5">
                  <input type="checkbox" checked={newCaseForm.critical} onChange={(e) => setNewCaseForm({ ...newCaseForm, critical: e.target.checked })} />
                  下病重/转ICU
                </label>
                <label className="flex items-center gap-1.5">
                  <input type="checkbox" checked={newCaseForm.surgery} onChange={(e) => setNewCaseForm({ ...newCaseForm, surgery: e.target.checked })} />
                  有手术
                </label>
              </div>
            </div>
            <div className="mt-5 flex justify-end gap-2 text-xs">
              <button onClick={() => setShowNewCaseModal(false)} className="rounded-lg border border-slate-300 px-3 py-1.5">
                取消
              </button>
              <button onClick={handleCreateCase} disabled={busy} className="rounded-lg bg-teal-700 px-4 py-1.5 font-medium text-white">
                创建患者组
              </button>
            </div>
          </div>
        </div>
      )}

      {/* 2. Profile Edit Modal */}
      {showProfileModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4">
          <div className="w-full max-w-md rounded-xl bg-white p-5 shadow-xl">
            <h3 className="text-base font-bold text-slate-900">编辑病例概况（保存后自动重跑依赖规则）</h3>
            <div className="mt-3 space-y-3 text-xs">
              <div className="grid grid-cols-2 gap-2">
                <div>
                  <label className="text-slate-600">分娩方式</label>
                  <select
                    value={profileForm.deliveryMode}
                    onChange={(e) => setProfileForm({ ...profileForm, deliveryMode: e.target.value })}
                    className="mt-1 w-full rounded border border-slate-300 px-2.5 py-1.5"
                  >
                    <option value="">暂未填写</option>
                    <option value="顺产">顺产</option>
                    <option value="剖宫产">剖宫产</option>
                    <option value="顺转剖">顺转剖</option>
                  </select>
                </div>
                <div>
                  <label className="text-slate-600">胎数</label>
                  <input
                    type="number"
                    min={1}
                    max={4}
                    value={profileForm.fetusCount}
                    onChange={(e) => setProfileForm({ ...profileForm, fetusCount: Number(e.target.value) })}
                    className="mt-1 w-full rounded border border-slate-300 px-2.5 py-1.5"
                  />
                </div>
              </div>
              <div className="grid grid-cols-2 gap-2 pt-1">
                <label className="flex items-center gap-1.5">
                  <input type="checkbox" checked={profileForm.analgesia} onChange={(e) => setProfileForm({ ...profileForm, analgesia: e.target.checked })} />
                  无痛分娩
                </label>
                <label className="flex items-center gap-1.5">
                  <input type="checkbox" checked={profileForm.critical} onChange={(e) => setProfileForm({ ...profileForm, critical: e.target.checked })} />
                  下病重 / 转ICU
                </label>
                <label className="flex items-center gap-1.5">
                  <input type="checkbox" checked={profileForm.surgery} onChange={(e) => setProfileForm({ ...profileForm, surgery: e.target.checked })} />
                  是否有手术
                </label>
                <label className="flex items-center gap-1.5">
                  <input type="checkbox" checked={profileForm.newbornTransfer} onChange={(e) => setProfileForm({ ...profileForm, newbornTransfer: e.target.checked })} />
                  新生儿是否转科
                </label>
                <label className="flex items-center gap-1.5">
                  <input type="checkbox" checked={profileForm.discharged} onChange={(e) => setProfileForm({ ...profileForm, discharged: e.target.checked })} />
                  是否已出院
                </label>
                <label className="flex items-center gap-1.5">
                  <input type="checkbox" checked={profileForm.oxytocin} onChange={(e) => setProfileForm({ ...profileForm, oxytocin: e.target.checked })} />
                  有缩宫素催产医嘱
                </label>
                <label className="flex items-center gap-1.5">
                  <input type="checkbox" checked={profileForm.glucoseOrder} onChange={(e) => setProfileForm({ ...profileForm, glucoseOrder: e.target.checked })} />
                  有血糖监测医嘱
                </label>
              </div>
            </div>
            <div className="mt-5 flex justify-end gap-2 text-xs">
              <button onClick={() => setShowProfileModal(false)} className="rounded-lg border border-slate-300 px-3 py-1.5">
                取消
              </button>
              <button onClick={handleSaveProfile} disabled={busy} className="rounded-lg bg-teal-700 px-4 py-1.5 font-medium text-white">
                确认并重跑规则
              </button>
            </div>
          </div>
        </div>
      )}

      {/* 3. Import PDF / Photos & Simulated Generator Modal */}
      {showImportModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4">
          <div className="w-full max-w-lg rounded-xl bg-white p-5 shadow-xl">
            <h3 className="text-base font-bold text-slate-900">导入文书 PDF / 照片（FR-01 ~ FR-06）</h3>
            <div className="mt-3 space-y-4 text-xs">
              <div className="rounded-lg border border-dashed border-teal-400 bg-teal-50/40 p-4">
                <div className="font-semibold text-teal-900">方式一：上传本地 PDF（Microsoft Print to PDF）或照片（JPG/PNG/HEIC）</div>
                <input
                  type="file"
                  multiple
                  accept=".pdf,.jpg,.jpeg,.png,.heic,.bmp,.tiff,.webp"
                  onChange={(e) => setImportFiles(Array.from(e.target.files ?? []))}
                  className="mt-2 block w-full text-xs"
                />
                <div className="mt-2.5 grid grid-cols-2 gap-2">
                  <div>
                    <label className="text-slate-600">指定文书类型</label>
                    <select
                      value={importDocType}
                      onChange={(e) => setImportDocType(e.target.value)}
                      className="mt-1 w-full rounded border border-slate-300 bg-white px-2 py-1"
                    >
                      <option value="auto">自动按文件名建议</option>
                      {INITIAL_DOC_TYPES.map((dt) => (
                        <option key={dt.code} value={dt.name}>{dt.name}</option>
                      ))}
                    </select>
                  </div>
                  <div className="flex flex-col justify-end gap-1">
                    <label className="flex items-center gap-1.5">
                      <input type="checkbox" checked={mergePhotos} onChange={(e) => setMergePhotos(e.target.checked)} />
                      多张照片合并为同一份文书
                    </label>
                    <label className="flex items-center gap-1.5">
                      <input type="checkbox" checked={splitDouble} onChange={(e) => setSplitDouble(e.target.checked)} />
                      双页并排照片自动拆分为两页
                    </label>
                  </div>
                </div>
                <button
                  onClick={handleUploadImport}
                  disabled={busy || importFiles.length === 0}
                  className="mt-3 w-full rounded-lg bg-teal-700 py-2 font-medium text-white hover:bg-teal-800 disabled:opacity-50"
                >
                  导入所选文件 ({importFiles.length}) 并执行识别与校对
                </button>
              </div>

              <div className="rounded-lg border border-slate-200 bg-slate-50 p-3.5">
                <div className="font-semibold text-slate-800">方式二：快速生成开发模拟文书样本（用于规则回归演示）</div>
                <div className="mt-2 flex flex-wrap items-center gap-2">
                  <select
                    value={simDocType}
                    onChange={(e) => setSimDocType(e.target.value)}
                    className="rounded border border-slate-300 bg-white px-2 py-1"
                  >
                    {INITIAL_DOC_TYPES.map((dt) => (
                      <option key={dt.code} value={dt.name}>{dt.name}</option>
                    ))}
                  </select>
                  <label className="flex items-center gap-1.5">
                    <input type="checkbox" checked={simInjectError} onChange={(e) => setSimInjectError(e.target.checked)} />
                    注入典型错误（如操作者与清点者同人/漏测）
                  </label>
                  <button
                    onClick={handleSimulatedImport}
                    disabled={busy}
                    className="ml-auto flex items-center gap-1 rounded bg-slate-800 px-3 py-1.5 text-white hover:bg-slate-900"
                  >
                    <FilePlus2 className="h-3.5 w-3.5" /> 生成并校对
                  </button>
                </div>
              </div>
            </div>
            <div className="mt-4 flex justify-end">
              <button onClick={() => setShowImportModal(false)} className="rounded-lg border border-slate-300 px-3 py-1.5 text-xs">
                关闭
              </button>
            </div>
          </div>
        </div>
      )}

      {/* 4. Manual Issue Creation Modal */}
      {showManualIssueModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4">
          <div className="w-full max-w-md rounded-xl bg-white p-5 shadow-xl">
            <h3 className="text-base font-bold text-slate-900">
              {manualCheckTarget ? `人工检查登记问题：${manualCheckTarget.ruleName}` : "人工新增问题项（FR-32）"}
            </h3>
            <div className="mt-3 space-y-2.5 text-xs">
              <div className="grid grid-cols-2 gap-2">
                <div>
                  <label className="text-slate-600">问题类型</label>
                  <input
                    value={manualIssueForm.problemType}
                    onChange={(e) => setManualIssueForm({ ...manualIssueForm, problemType: e.target.value })}
                    className="mt-1 w-full rounded border border-slate-300 px-2 py-1.5"
                  />
                </div>
                <div>
                  <label className="text-slate-600">严重程度</label>
                  <select
                    value={manualIssueForm.severity}
                    onChange={(e) => setManualIssueForm({ ...manualIssueForm, severity: e.target.value })}
                    className="mt-1 w-full rounded border border-slate-300 px-2 py-1.5"
                  >
                    <option value="严重">严重</option>
                    <option value="警告">警告</option>
                    <option value="提示">提示</option>
                  </select>
                </div>
              </div>
              <div>
                <label className="text-slate-600">问题说明（必填）</label>
                <textarea
                  rows={2}
                  value={manualIssueForm.description}
                  onChange={(e) => setManualIssueForm({ ...manualIssueForm, description: e.target.value })}
                  className="mt-1 w-full rounded border border-slate-300 px-2 py-1.5"
                  placeholder="请描述发现的具体文书问题..."
                />
              </div>
              <div>
                <label className="text-slate-600">原文摘录（可选）</label>
                <input
                  value={manualIssueForm.originalText}
                  onChange={(e) => setManualIssueForm({ ...manualIssueForm, originalText: e.target.value })}
                  className="mt-1 w-full rounded border border-slate-300 px-2 py-1.5"
                />
              </div>
              <div>
                <label className="text-slate-600">修改建议</label>
                <input
                  value={manualIssueForm.suggestion}
                  onChange={(e) => setManualIssueForm({ ...manualIssueForm, suggestion: e.target.value })}
                  className="mt-1 w-full rounded border border-slate-300 px-2 py-1.5"
                />
              </div>
            </div>
            <div className="mt-4 flex justify-end gap-2 text-xs">
              <button
                onClick={() => {
                  setShowManualIssueModal(false);
                  setManualCheckTarget(null);
                }}
                className="rounded-lg border border-slate-300 px-3 py-1.5"
              >
                取消
              </button>
              <button onClick={handleCreateManualIssue} disabled={busy} className="rounded-lg bg-rose-600 px-4 py-1.5 font-medium text-white">
                登记到问题清单
              </button>
            </div>
          </div>
        </div>
      )}

      {/* 5. Merge Cases Modal */}
      {showMergeModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4">
          <div className="w-full max-w-md rounded-xl bg-white p-5 shadow-xl text-xs">
            <h3 className="text-base font-bold text-slate-900">合并患者组（FR-02）</h3>
            <p className="mt-1 text-slate-500">选择要保留的目标患者组与要合并并作废的源患者组：</p>
            <div className="mt-3 space-y-2">
              <label className="font-semibold">保留目标患者组：</label>
              <select
                value={mergeTargetId ?? ""}
                onChange={(e) => setMergeTargetId(Number(e.target.value))}
                className="w-full rounded border border-slate-300 px-2 py-1.5"
              >
                <option value="">请选择目标组</option>
                {cases.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.caseCode} - {c.patientName} ({c.docCount}份)
                  </option>
                ))}
              </select>
              <label className="block font-semibold pt-2">并入目标组的源患者组：</label>
              <div className="max-h-40 overflow-y-auto rounded border border-slate-200 p-2 space-y-1">
                {cases
                  .filter((c) => c.id !== mergeTargetId)
                  .map((c) => (
                    <label key={c.id} className="flex items-center gap-2">
                      <input
                        type="checkbox"
                        checked={mergeSourceIds.includes(c.id)}
                        onChange={(e) =>
                          setMergeSourceIds((prev) =>
                            e.target.checked ? [...prev, c.id] : prev.filter((x) => x !== c.id)
                          )
                        }
                      />
                      {c.caseCode} - {c.patientName} ({c.docCount}份)
                    </label>
                  ))}
              </div>
            </div>
            <div className="mt-4 flex justify-end gap-2">
              <button onClick={() => setShowMergeModal(false)} className="rounded border border-slate-300 px-3 py-1.5">
                取消
              </button>
              <button onClick={handleMergeCases} disabled={busy} className="rounded bg-teal-700 px-4 py-1.5 text-white">
                确认合并
              </button>
            </div>
          </div>
        </div>
      )}

      {/* 6. Batch Simulate Modal */}
      {showBatchSimModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4">
          <div className="w-full max-w-sm rounded-xl bg-white p-5 shadow-xl text-xs">
            <h3 className="text-base font-bold text-slate-900">批量质控导入测试（FR-01 / 10.3）</h3>
            <p className="mt-1 text-slate-500">支持单批最多 150 份模拟病例连续导入与排队校对：</p>
            <div className="mt-3">
              <label className="font-semibold">生成数量（1 - 150 份）：</label>
              <input
                type="number"
                min={1}
                max={150}
                value={batchSimCount}
                onChange={(e) => setBatchSimCount(Number(e.target.value))}
                className="mt-1 w-full rounded border border-slate-300 px-2.5 py-1.5"
              />
            </div>
            <div className="mt-4 flex justify-end gap-2">
              <button onClick={() => setShowBatchSimModal(false)} className="rounded border border-slate-300 px-3 py-1.5">
                取消
              </button>
              <button onClick={handleBatchSim} disabled={busy} className="rounded bg-teal-700 px-4 py-1.5 text-white">
                {busy ? "批量生成中..." : "开始批量导入与校对"}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* 7. Print Preview Modal */}
      {detail && (
        <PrintPreviewModal
          open={showPrintModal}
          onClose={() => setShowPrintModal(false)}
          caseData={detail}
          operatorName={operatorName}
        />
      )}
    </div>
  );
}
