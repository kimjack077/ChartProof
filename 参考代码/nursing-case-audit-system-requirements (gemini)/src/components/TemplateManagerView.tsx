"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import { CheckCircle2, Copy, FlaskConical, Plus } from "lucide-react";

interface DocTypeRow {
  id: number;
  code: string;
  abbreviation: string;
  name: string;
  description: string;
  enabled: boolean;
}

interface TemplateFieldRow {
  id: number;
  templateId: number;
  fieldCode: string;
  name: string;
  dataType: string;
  regionType: string;
  unit: string;
  required: boolean;
  pageIndex: number;
  bboxJson: number[];
  semanticRole: string;
}

interface DocTemplateRow {
  id: number;
  docTypeId: number;
  name: string;
  version: string;
  status: string;
  pageCountHint: number;
  layout: string;
  isPreset: boolean;
  note: string;
  fields: TemplateFieldRow[];
}

export function TemplateManagerView({
  operatorName,
  onToast,
}: {
  operatorName: string;
  onToast: (msg: string, type?: "ok" | "err") => void;
}) {
  const [docTypes, setDocTypes] = useState<DocTypeRow[]>([]);
  const [templates, setTemplates] = useState<DocTemplateRow[]>([]);
  const [selectedDocTypeId, setSelectedDocTypeId] = useState<number | null>(null);
  const [selectedTemplateId, setSelectedTemplateId] = useState<number | null>(null);
  const [selectedFieldId, setSelectedFieldId] = useState<number | null>(null);

  const [sampleImage, setSampleImage] = useState<string>("");
  const [extractedPreview, setExtractedPreview] = useState<
    Array<{ fieldCode: string; name: string; regionType: string; extractedValue: string; confidence: number }>
  >([]);

  const [showNewTypeModal, setShowNewTypeModal] = useState(false);
  const [newTypeForm, setNewTypeForm] = useState({ name: "", abbreviation: "", description: "" });

  const [fieldForm, setFieldForm] = useState({
    fieldCode: "",
    name: "",
    dataType: "text",
    regionType: "text",
    required: false,
    semanticRole: "",
    x1: 0.31,
    y1: 0.2,
    x2: 0.94,
    y2: 0.25,
  });

  const loadData = useCallback(async () => {
    const res = await fetch("/api/templates");
    const data = await res.json();
    const types: DocTypeRow[] = data.docTypes ?? [];
    const tpls: DocTemplateRow[] = data.templates ?? [];
    setDocTypes(types);
    setTemplates(tpls);
    if (types.length > 0 && !selectedDocTypeId) {
      setSelectedDocTypeId(types[0].id);
      const firstTpl = tpls.find((t) => t.docTypeId === types[0].id);
      if (firstTpl) setSelectedTemplateId(firstTpl.id);
    }
  }, [selectedDocTypeId]);

  useEffect(() => {
    loadData();
  }, [loadData]);

  const typeTemplates = useMemo(
    () => templates.filter((t) => t.docTypeId === selectedDocTypeId),
    [templates, selectedDocTypeId]
  );

  const activeTemplate = useMemo(
    () => typeTemplates.find((t) => t.id === selectedTemplateId) ?? typeTemplates[0] ?? null,
    [typeTemplates, selectedTemplateId]
  );

  useEffect(() => {
    if (activeTemplate) {
      fetch("/api/templates", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: "test_extract", templateId: activeTemplate.id }),
      })
        .then((r) => r.json())
        .then((d) => {
          if (d.sampleImage) setSampleImage(d.sampleImage);
          setExtractedPreview(d.extracted ?? []);
        })
        .catch(() => {});
    }
  }, [activeTemplate]);

  const handleAddDocType = async () => {
    if (!newTypeForm.name.trim()) return;
    await fetch("/api/templates", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: "create_doc_type", ...newTypeForm, operatorName }),
    });
    setShowNewTypeModal(false);
    setNewTypeForm({ name: "", abbreviation: "", description: "" });
    await loadData();
    onToast("已新增文书类型");
  };

  const handleCloneOrCreateTemplate = async (cloneFromId?: number) => {
    if (!selectedDocTypeId) return;
    const res = await fetch("/api/templates", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        action: "create_template",
        docTypeId: selectedDocTypeId,
        cloneFromId,
        operatorName,
      }),
    });
    const data = await res.json();
    await loadData();
    if (data.template) setSelectedTemplateId(data.template.id);
    onToast("已创建新模板草稿版本");
  };

  const handleSetTemplateStatus = async (tplId: number, status: string) => {
    await fetch(`/api/templates/${tplId}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ status, operatorName }),
    });
    await loadData();
    onToast(status === "enabled" ? "已启用该模板（同类型旧启用版本已自动设为已停用）" : `模板状态已改为 ${status}`);
  };

  const handleSaveField = async () => {
    if (!activeTemplate || !fieldForm.fieldCode.trim() || !fieldForm.name.trim()) return;
    await fetch("/api/templates", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        action: "upsert_field",
        id: selectedFieldId,
        templateId: activeTemplate.id,
        fieldCode: fieldForm.fieldCode,
        name: fieldForm.name,
        dataType: fieldForm.dataType,
        regionType: fieldForm.regionType,
        required: fieldForm.required,
        semanticRole: fieldForm.semanticRole,
        bboxJson: [fieldForm.x1, fieldForm.y1, fieldForm.x2, fieldForm.y2],
        operatorName,
      }),
    });
    setSelectedFieldId(null);
    await loadData();
    onToast("字段定义与区域坐标已保存");
  };

  return (
    <div className="flex h-[calc(100vh-56px)] overflow-hidden bg-slate-100">
      {/* LEFT: Doc Types + Versions */}
      <aside className="flex w-72 shrink-0 flex-col border-r border-slate-200 bg-white">
        <div className="flex items-center justify-between border-b border-slate-200 p-3">
          <h2 className="text-xs font-bold text-slate-800">文书类型（可扩展）</h2>
          <button
            onClick={() => setShowNewTypeModal(true)}
            className="flex items-center gap-1 rounded bg-teal-700 px-2 py-1 text-[11px] font-medium text-white hover:bg-teal-800"
          >
            <Plus className="h-3 w-3" /> 新增类型
          </button>
        </div>
        <div className="flex-1 overflow-y-auto p-2 space-y-1">
          {docTypes.map((dt) => (
            <button
              key={dt.id}
              onClick={() => {
                setSelectedDocTypeId(dt.id);
                const t = templates.find((x) => x.docTypeId === dt.id);
                setSelectedTemplateId(t?.id ?? null);
                setSelectedFieldId(null);
              }}
              className={`flex w-full items-center justify-between rounded-lg px-2.5 py-2 text-left text-xs ${
                selectedDocTypeId === dt.id ? "bg-teal-700 text-white" : "hover:bg-slate-100 text-slate-800"
              }`}
            >
              <div>
                <span className="font-semibold">{dt.name}</span>
                <span className={`ml-1.5 font-mono text-[10px] ${selectedDocTypeId === dt.id ? "text-teal-200" : "text-slate-400"}`}>
                  [{dt.abbreviation}]
                </span>
              </div>
              <span className={`text-[10px] ${selectedDocTypeId === dt.id ? "text-teal-100" : "text-slate-500"}`}>
                {templates.filter((t) => t.docTypeId === dt.id).length} 模板
              </span>
            </button>
          ))}
        </div>
      </aside>

      {/* CENTER: Template Versions & Visual BBox Preview */}
      <div className="flex flex-1 flex-col overflow-hidden border-r border-slate-200 bg-slate-50">
        <div className="border-b border-slate-200 bg-white p-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2 text-xs">
              <span className="font-bold text-slate-800">模板版本：</span>
              {typeTemplates.map((t) => (
                <button
                  key={t.id}
                  onClick={() => {
                    setSelectedTemplateId(t.id);
                    setSelectedFieldId(null);
                  }}
                  className={`rounded-lg border px-2.5 py-1 text-xs ${
                    activeTemplate?.id === t.id
                      ? "border-teal-700 bg-teal-50 text-teal-900 font-semibold"
                      : "border-slate-200 bg-white text-slate-700"
                  }`}
                >
                  {t.name} ({t.version}) ·{" "}
                  <span className={t.status === "enabled" ? "text-emerald-700" : t.status === "draft" ? "text-amber-700" : "text-slate-400"}>
                    {t.status === "enabled" ? "启用" : t.status === "draft" ? "草稿" : "已停用"}
                  </span>
                </button>
              ))}
            </div>

            <div className="flex items-center gap-1.5 text-xs">
              {activeTemplate && (
                <>
                  <button
                    onClick={() => handleCloneOrCreateTemplate(activeTemplate.id)}
                    className="flex items-center gap-1 rounded border border-slate-300 bg-white px-2.5 py-1 hover:bg-slate-50"
                  >
                    <Copy className="h-3.5 w-3.5" /> 复制为新版本
                  </button>
                  {activeTemplate.status !== "enabled" && (
                    <button
                      onClick={() => handleSetTemplateStatus(activeTemplate.id, "enabled")}
                      className="flex items-center gap-1 rounded bg-emerald-600 px-2.5 py-1 text-white hover:bg-emerald-700"
                    >
                      <CheckCircle2 className="h-3.5 w-3.5" /> 启用此版本
                    </button>
                  )}
                </>
              )}
              {!activeTemplate && (
                <button
                  onClick={() => handleCloneOrCreateTemplate(undefined)}
                  className="rounded bg-teal-700 px-3 py-1 text-white"
                >
                  + 新建空白模板
                </button>
              )}
            </div>
          </div>
        </div>

        <div className="flex-1 overflow-auto p-4">
          {sampleImage ? (
            <div className="relative mx-auto w-[540px] bg-white shadow">
              {/* eslint-disable-next-line @next/next/no-img-element */}
              <img src={sampleImage} alt="模板样本页" className="block w-full" />
              {activeTemplate?.fields.map((f) => {
                const [x1, y1, x2, y2] = f.bboxJson;
                const isSel = selectedFieldId === f.id;
                return (
                  <button
                    key={f.id}
                    onClick={() => {
                      setSelectedFieldId(f.id);
                      setFieldForm({
                        fieldCode: f.fieldCode,
                        name: f.name,
                        dataType: f.dataType,
                        regionType: f.regionType,
                        required: f.required,
                        semanticRole: f.semanticRole,
                        x1: f.bboxJson[0] ?? 0.3,
                        y1: f.bboxJson[1] ?? 0.2,
                        x2: f.bboxJson[2] ?? 0.9,
                        y2: f.bboxJson[3] ?? 0.25,
                      });
                    }}
                    className={`absolute border-2 transition-colors ${
                      isSel
                        ? "border-rose-600 bg-rose-500/20"
                        : f.regionType === "curve"
                        ? "border-amber-500 bg-amber-400/15"
                        : f.regionType === "signature"
                        ? "border-purple-500 bg-purple-400/15"
                        : "border-teal-600 bg-teal-500/10"
                    }`}
                    style={{
                      left: `${x1 * 100}%`,
                      top: `${y1 * 100}%`,
                      width: `${Math.max((x2 - x1) * 100, 3)}%`,
                      height: `${Math.max((y2 - y1) * 100, 2)}%`,
                    }}
                    title={`${f.name} (${f.fieldCode}) [${f.regionType}]`}
                  >
                    <span className="absolute -top-4 left-0 rounded bg-slate-800 px-1 text-[9px] text-white whitespace-nowrap">
                      {f.name}
                    </span>
                  </button>
                );
              })}
            </div>
          ) : (
            <div className="py-20 text-center text-xs text-slate-400">选择或新建模板以预览字段框选区域</div>
          )}
        </div>
      </div>

      {/* RIGHT: Fields List, Visual Box Editor & Sample Extract Test */}
      <aside className="flex w-96 shrink-0 flex-col bg-white p-3 overflow-y-auto text-xs">
        <div className="flex items-center justify-between border-b border-slate-200 pb-2">
          <h3 className="font-bold text-slate-800">字段与区域映射（FR-18 / FR-19）</h3>
          <button
            onClick={() => {
              setSelectedFieldId(null);
              setFieldForm({
                fieldCode: "",
                name: "",
                dataType: "text",
                regionType: "text",
                required: false,
                semanticRole: "",
                x1: 0.31,
                y1: 0.4,
                x2: 0.94,
                y2: 0.45,
              });
            }}
            className="text-teal-700 font-medium hover:underline"
          >
            + 新增字段
          </button>
        </div>

        {/* Field Editor Form */}
        <div className="mt-2.5 rounded-lg border border-slate-200 bg-slate-50 p-2.5 space-y-2">
          <div className="grid grid-cols-2 gap-2">
            <div>
              <label className="text-[11px] text-slate-600">字段编码</label>
              <input
                value={fieldForm.fieldCode}
                onChange={(e) => setFieldForm({ ...fieldForm, fieldCode: e.target.value })}
                placeholder="如：rupture_time"
                className="mt-0.5 w-full rounded border border-slate-300 bg-white px-2 py-1 font-mono"
              />
            </div>
            <div>
              <label className="text-[11px] text-slate-600">字段名称</label>
              <input
                value={fieldForm.name}
                onChange={(e) => setFieldForm({ ...fieldForm, name: e.target.value })}
                placeholder="如：破膜时间"
                className="mt-0.5 w-full rounded border border-slate-300 bg-white px-2 py-1"
              />
            </div>
            <div>
              <label className="text-[11px] text-slate-600">数据类型</label>
              <select
                value={fieldForm.dataType}
                onChange={(e) => setFieldForm({ ...fieldForm, dataType: e.target.value })}
                className="mt-0.5 w-full rounded border border-slate-300 bg-white px-2 py-1"
              >
                <option value="text">文本</option>
                <option value="number">数值</option>
                <option value="date">日期</option>
                <option value="time">时间</option>
                <option value="boolean">布尔/勾选</option>
                <option value="table_cell">表格单元格</option>
                <option value="repeating_group">重复记录组</option>
              </select>
            </div>
            <div>
              <label className="text-[11px] text-slate-600">区域判读类型</label>
              <select
                value={fieldForm.regionType}
                onChange={(e) => setFieldForm({ ...fieldForm, regionType: e.target.value })}
                className="mt-0.5 w-full rounded border border-slate-300 bg-white px-2 py-1"
              >
                <option value="text">文字单元格</option>
                <option value="checkbox">勾选框（图像判读）</option>
                <option value="signature">签名区域（图像判空）</option>
                <option value="curve">曲线网格（默认L2）</option>
              </select>
            </div>
          </div>

          <div className="grid grid-cols-4 gap-1.5">
            <div>
              <label className="text-[10px] text-slate-500">X1</label>
              <input
                type="number"
                step="0.01"
                value={fieldForm.x1}
                onChange={(e) => setFieldForm({ ...fieldForm, x1: Number(e.target.value) })}
                className="w-full rounded border border-slate-300 bg-white px-1.5 py-0.5 font-mono"
              />
            </div>
            <div>
              <label className="text-[10px] text-slate-500">Y1</label>
              <input
                type="number"
                step="0.01"
                value={fieldForm.y1}
                onChange={(e) => setFieldForm({ ...fieldForm, y1: Number(e.target.value) })}
                className="w-full rounded border border-slate-300 bg-white px-1.5 py-0.5 font-mono"
              />
            </div>
            <div>
              <label className="text-[10px] text-slate-500">X2</label>
              <input
                type="number"
                step="0.01"
                value={fieldForm.x2}
                onChange={(e) => setFieldForm({ ...fieldForm, x2: Number(e.target.value) })}
                className="w-full rounded border border-slate-300 bg-white px-1.5 py-0.5 font-mono"
              />
            </div>
            <div>
              <label className="text-[10px] text-slate-500">Y2</label>
              <input
                type="number"
                step="0.01"
                value={fieldForm.y2}
                onChange={(e) => setFieldForm({ ...fieldForm, y2: Number(e.target.value) })}
                className="w-full rounded border border-slate-300 bg-white px-1.5 py-0.5 font-mono"
              />
            </div>
          </div>

          <div className="flex items-center justify-between pt-1">
            <label className="flex items-center gap-1.5">
              <input
                type="checkbox"
                checked={fieldForm.required}
                onChange={(e) => setFieldForm({ ...fieldForm, required: e.target.checked })}
              />
              必填字段
            </label>
            <button
              onClick={handleSaveField}
              className="rounded bg-teal-700 px-3 py-1 font-medium text-white hover:bg-teal-800"
            >
              {selectedFieldId ? "更新字段" : "添加字段"}
            </button>
          </div>
        </div>

        {/* Sample Extract Test Output */}
        <div className="mt-4">
          <div className="flex items-center gap-1 font-bold text-slate-800 mb-1.5">
            <FlaskConical className="h-3.5 w-3.5 text-teal-700" /> 样本提取测试结果
          </div>
          <div className="space-y-1.5">
            {extractedPreview.map((ex, i) => (
              <div key={i} className="rounded border border-slate-200 px-2 py-1.5">
                <div className="flex justify-between font-medium text-slate-800">
                  <span>{ex.name}</span>
                  <span className="font-mono text-[10px] text-slate-500">{ex.regionType} · {(ex.confidence * 100).toFixed(0)}%</span>
                </div>
                <div className="text-[11px] text-teal-800 mt-0.5">{ex.extractedValue}</div>
              </div>
            ))}
          </div>
        </div>
      </aside>

      {/* New Doc Type Modal */}
      {showNewTypeModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4">
          <div className="w-full max-w-sm rounded-xl bg-white p-5 shadow-xl text-xs">
            <h3 className="text-base font-bold text-slate-900">新增文书类型（FR-16）</h3>
            <div className="mt-3 space-y-2.5">
              <div>
                <label className="text-slate-600">文书名称</label>
                <input
                  value={newTypeForm.name}
                  onChange={(e) => setNewTypeForm({ ...newTypeForm, name: e.target.value })}
                  placeholder="如：手术返回交接单"
                  className="mt-1 w-full rounded border border-slate-300 px-2.5 py-1.5"
                />
              </div>
              <div>
                <label className="text-slate-600">简称代码</label>
                <input
                  value={newTypeForm.abbreviation}
                  onChange={(e) => setNewTypeForm({ ...newTypeForm, abbreviation: e.target.value })}
                  placeholder="如：SSJJ"
                  className="mt-1 w-full rounded border border-slate-300 px-2.5 py-1.5 font-mono"
                />
              </div>
              <div>
                <label className="text-slate-600">说明</label>
                <input
                  value={newTypeForm.description}
                  onChange={(e) => setNewTypeForm({ ...newTypeForm, description: e.target.value })}
                  className="mt-1 w-full rounded border border-slate-300 px-2.5 py-1.5"
                />
              </div>
            </div>
            <div className="mt-4 flex justify-end gap-2">
              <button onClick={() => setShowNewTypeModal(false)} className="rounded border border-slate-300 px-3 py-1.5">
                取消
              </button>
              <button onClick={handleAddDocType} className="rounded bg-teal-700 px-4 py-1.5 text-white">
                保存
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
