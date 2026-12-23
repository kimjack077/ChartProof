"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import { Download, Plus, ShieldCheck, Upload, UserPlus } from "lucide-react";

interface DictRow {
  id: number;
  dictType: string;
  term: string;
  aliasesJson: string[];
  attrsJson: Record<string, unknown>;
  enabled: boolean;
  confirmationStatus: string;
  source: string;
  note: string;
  version: string;
  updatedBy: string;
  updatedAt: string;
}

interface StaffRow {
  id: number;
  name: string;
  staffNo: string;
  role: string;
  enabled: boolean;
  note: string;
  updatedAt: string;
}

const DICT_TYPES = [
  "全部",
  "药名与途径",
  "检查会诊项目",
  "频次代码",
  "术语同义词",
  "单位",
  "诊断手术关键词",
  "例外用词",
];

export function DictStaffView({
  operatorName,
  onToast,
}: {
  operatorName: string;
  onToast: (msg: string, type?: "ok" | "err") => void;
}) {
  const [tab, setTab] = useState<"dict" | "staff">("dict");
  const [dicts, setDicts] = useState<DictRow[]>([]);
  const [staff, setStaff] = useState<StaffRow[]>([]);
  const [dictFilter, setDictFilter] = useState("全部");

  const [newDict, setNewDict] = useState({
    dictType: "药名与途径",
    term: "",
    aliasesText: "",
    note: "",
  });

  const [newStaff, setNewStaff] = useState({
    name: "",
    staffNo: "",
    role: "护士",
    note: "",
  });

  const loadAll = useCallback(async () => {
    const [dRes, sRes] = await Promise.all([fetch("/api/dictionaries"), fetch("/api/staff")]);
    const dData = await dRes.json();
    const sData = await sRes.json();
    setDicts(dData.dictionaries ?? []);
    setStaff(sData.staff ?? []);
  }, []);

  useEffect(() => {
    loadAll();
  }, [loadAll]);

  const filteredDicts = useMemo(
    () => (dictFilter === "全部" ? dicts : dicts.filter((d) => d.dictType === dictFilter)),
    [dicts, dictFilter]
  );

  const handleAddDict = async () => {
    if (!newDict.term.trim()) return;
    await fetch("/api/dictionaries", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...newDict, operatorName }),
    });
    setNewDict({ dictType: newDict.dictType, term: "", aliasesText: "", note: "" });
    await loadAll();
    onToast("已新增词典词条");
  };

  const handleCsvDictUpload = async (file: File) => {
    const text = await file.text();
    const lines = text.split(/\r?\n/).slice(1).filter(Boolean);
    const rows = lines.map((ln) => {
      const cols = ln.split(",").map((c) => c.replace(/^"|"$/g, "").trim());
      return {
        dictType: cols[0] || "术语同义词",
        term: cols[1] || "",
        aliases: cols[2] ? cols[2].split(";") : [],
        note: cols[6] || "",
      };
    });
    const res = await fetch("/api/dictionaries", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: "import_csv", rows, operatorName }),
    });
    const data = await res.json();
    await loadAll();
    onToast(`已从 CSV 导入 ${data.count} 条词典记录`);
  };

  const handleAddStaff = async () => {
    if (!newStaff.name.trim() || !newStaff.staffNo.trim()) return;
    await fetch("/api/staff", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...newStaff, operatorName }),
    });
    setNewStaff({ name: "", staffNo: "", role: "护士", note: "" });
    await loadAll();
    onToast("已添加人员名册记录");
  };

  return (
    <div className="flex h-[calc(100vh-56px)] flex-col overflow-hidden bg-slate-50 p-4">
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-200 bg-white p-4">
        <div className="flex gap-2 text-xs font-medium">
          <button
            onClick={() => setTab("dict")}
            className={`rounded-lg px-3.5 py-2 ${tab === "dict" ? "bg-teal-700 text-white" : "bg-slate-100 text-slate-700"}`}
          >
            本地业务词典管理 ({dicts.length})
          </button>
          <button
            onClick={() => setTab("staff")}
            className={`rounded-lg px-3.5 py-2 ${tab === "staff" ? "bg-teal-700 text-white" : "bg-slate-100 text-slate-700"}`}
          >
            科室人员名册（工号/签名参照，非登录）({staff.length})
          </button>
        </div>

        <div className="flex items-center gap-2 text-xs">
          {tab === "dict" ? (
            <>
              <label className="flex cursor-pointer items-center gap-1 rounded-lg border border-slate-300 bg-white px-3 py-1.5 hover:bg-slate-50">
                <Upload className="h-3.5 w-3.5" /> CSV 导入
                <input
                  type="file"
                  accept=".csv"
                  className="hidden"
                  onChange={(e) => e.target.files?.[0] && handleCsvDictUpload(e.target.files[0])}
                />
              </label>
              <a
                href="/api/dictionaries?format=csv"
                className="flex items-center gap-1 rounded-lg border border-slate-300 bg-white px-3 py-1.5 hover:bg-slate-50"
              >
                <Download className="h-3.5 w-3.5" /> 导出 CSV
              </a>
            </>
          ) : (
            <>
              <button
                onClick={async () => {
                  await fetch("/api/staff", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ action: "seed_sample_staff", operatorName }),
                  });
                  await loadAll();
                  onToast("已导入示例人员名册（4人）");
                }}
                className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 hover:bg-slate-50"
              >
                导入示例名册(4人)
              </button>
              <a
                href="/api/staff?format=csv"
                className="flex items-center gap-1 rounded-lg border border-slate-300 bg-white px-3 py-1.5 hover:bg-slate-50"
              >
                <Download className="h-3.5 w-3.5" /> 导出名册 CSV
              </a>
            </>
          )}
        </div>
      </div>

      {tab === "dict" ? (
        <div className="mt-3 flex flex-1 flex-col overflow-hidden rounded-xl border border-slate-200 bg-white">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 p-3 text-xs">
            <div className="flex flex-wrap gap-1">
              {DICT_TYPES.map((dt) => (
                <button
                  key={dt}
                  onClick={() => setDictFilter(dt)}
                  className={`rounded px-2.5 py-1 ${
                    dictFilter === dt ? "bg-teal-700 text-white" : "bg-slate-100 text-slate-700 hover:bg-slate-200"
                  }`}
                >
                  {dt}
                </button>
              ))}
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2 border-b border-slate-200 bg-slate-50 p-3 text-xs">
            <select
              value={newDict.dictType}
              onChange={(e) => setNewDict({ ...newDict, dictType: e.target.value })}
              className="rounded border border-slate-300 bg-white px-2 py-1"
            >
              {DICT_TYPES.filter((x) => x !== "全部").map((dt) => (
                <option key={dt} value={dt}>{dt}</option>
              ))}
            </select>
            <input
              value={newDict.term}
              onChange={(e) => setNewDict({ ...newDict, term: e.target.value })}
              placeholder="词条名称（如：米索前列醇）"
              className="w-44 rounded border border-slate-300 bg-white px-2 py-1"
            />
            <input
              value={newDict.aliasesText}
              onChange={(e) => setNewDict({ ...newDict, aliasesText: e.target.value })}
              placeholder="同义词/别名（逗号分隔）"
              className="w-48 rounded border border-slate-300 bg-white px-2 py-1"
            />
            <input
              value={newDict.note}
              onChange={(e) => setNewDict({ ...newDict, note: e.target.value })}
              placeholder="备注/用途..."
              className="flex-1 rounded border border-slate-300 bg-white px-2 py-1"
            />
            <button
              onClick={handleAddDict}
              className="flex items-center gap-1 rounded bg-teal-700 px-3 py-1 font-medium text-white hover:bg-teal-800"
            >
              <Plus className="h-3.5 w-3.5" /> 新增词条
            </button>
          </div>

          <div className="flex-1 overflow-auto">
            <table className="w-full border-collapse text-left text-xs">
              <thead className="sticky top-0 bg-slate-100 text-slate-700">
                <tr>
                  <th className="border-b border-slate-200 px-3 py-2">类别</th>
                  <th className="border-b border-slate-200 px-3 py-2">标准词条</th>
                  <th className="border-b border-slate-200 px-3 py-2">别名/同义词</th>
                  <th className="border-b border-slate-200 px-3 py-2">扩展属性</th>
                  <th className="border-b border-slate-200 px-3 py-2">确认状态</th>
                  <th className="border-b border-slate-200 px-3 py-2">版本/启用</th>
                </tr>
              </thead>
              <tbody>
                {filteredDicts.map((d) => (
                  <tr key={d.id} className="border-b border-slate-100 hover:bg-slate-50">
                    <td className="px-3 py-2 font-medium text-slate-700">{d.dictType}</td>
                    <td className="px-3 py-2 font-semibold text-slate-900">{d.term}</td>
                    <td className="px-3 py-2 text-slate-600">{(d.aliasesJson ?? []).join("、") || "-"}</td>
                    <td className="px-3 py-2 font-mono text-[11px] text-slate-500">
                      {Object.keys(d.attrsJson ?? {}).length > 0 ? JSON.stringify(d.attrsJson) : "-"}
                    </td>
                    <td className="px-3 py-2">
                      <button
                        onClick={async () => {
                          const next = d.confirmationStatus === "已确认" ? "待科室确认" : "已确认";
                          await fetch("/api/dictionaries", {
                            method: "PATCH",
                            headers: { "Content-Type": "application/json" },
                            body: JSON.stringify({ id: d.id, confirmationStatus: next, operatorName }),
                          });
                          await loadAll();
                        }}
                        className={`inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] ${
                          d.confirmationStatus === "已确认"
                            ? "bg-emerald-50 text-emerald-700 border border-emerald-200"
                            : "bg-amber-50 text-amber-800 border border-amber-200"
                        }`}
                      >
                        <ShieldCheck className="h-3 w-3" /> {d.confirmationStatus}
                      </button>
                    </td>
                    <td className="px-3 py-2">
                      <span className="mr-2 font-mono text-slate-500">{d.version}</span>
                      <input
                        type="checkbox"
                        checked={d.enabled}
                        onChange={async (e) => {
                          await fetch("/api/dictionaries", {
                            method: "PATCH",
                            headers: { "Content-Type": "application/json" },
                            body: JSON.stringify({ id: d.id, enabled: e.target.checked, operatorName }),
                          });
                          await loadAll();
                        }}
                      />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      ) : (
        <div className="mt-3 flex flex-1 flex-col overflow-hidden rounded-xl border border-slate-200 bg-white">
          <div className="border-b border-slate-200 bg-sky-50/70 px-4 py-2 text-xs text-sky-900">
            说明：名册初始为空，仅用于核查单/医嘱单中的工号姓名对照（如“只显示工号不显示姓名”）及人工核对签名参照；本软件打开即用，不用于登录或启动选择（FR-47 / FR-50）。
          </div>
          <div className="flex flex-wrap items-center gap-2 border-b border-slate-200 bg-slate-50 p-3 text-xs">
            <input
              value={newStaff.name}
              onChange={(e) => setNewStaff({ ...newStaff, name: e.target.value })}
              placeholder="姓名"
              className="w-32 rounded border border-slate-300 bg-white px-2 py-1"
            />
            <input
              value={newStaff.staffNo}
              onChange={(e) => setNewStaff({ ...newStaff, staffNo: e.target.value })}
              placeholder="工号"
              className="w-32 rounded border border-slate-300 bg-white px-2 py-1 font-mono"
            />
            <select
              value={newStaff.role}
              onChange={(e) => setNewStaff({ ...newStaff, role: e.target.value })}
              className="rounded border border-slate-300 bg-white px-2 py-1"
            >
              <option value="护士">护士</option>
              <option value="医师">医师</option>
              <option value="其他">其他</option>
            </select>
            <input
              value={newStaff.note}
              onChange={(e) => setNewStaff({ ...newStaff, note: e.target.value })}
              placeholder="备注..."
              className="flex-1 rounded border border-slate-300 bg-white px-2 py-1"
            />
            <button
              onClick={handleAddStaff}
              className="flex items-center gap-1 rounded bg-teal-700 px-3 py-1 font-medium text-white hover:bg-teal-800"
            >
              <UserPlus className="h-3.5 w-3.5" /> 添加人员
            </button>
          </div>

          <div className="flex-1 overflow-auto">
            {staff.length === 0 ? (
              <div className="py-16 text-center text-xs text-slate-400">
                名册当前为空（符合 FR-47 默认约定），可手工录入或点击右上角“导入示例名册”。
              </div>
            ) : (
              <table className="w-full border-collapse text-left text-xs">
                <thead className="sticky top-0 bg-slate-100 text-slate-700">
                  <tr>
                    <th className="border-b border-slate-200 px-3 py-2">工号</th>
                    <th className="border-b border-slate-200 px-3 py-2">姓名</th>
                    <th className="border-b border-slate-200 px-3 py-2">岗位类别</th>
                    <th className="border-b border-slate-200 px-3 py-2">备注</th>
                    <th className="border-b border-slate-200 px-3 py-2">启用</th>
                  </tr>
                </thead>
                <tbody>
                  {staff.map((s) => (
                    <tr key={s.id} className="border-b border-slate-100">
                      <td className="px-3 py-2 font-mono font-semibold">{s.staffNo}</td>
                      <td className="px-3 py-2 font-medium">{s.name}</td>
                      <td className="px-3 py-2">{s.role}</td>
                      <td className="px-3 py-2 text-slate-600">{s.note || "-"}</td>
                      <td className="px-3 py-2">
                        <input
                          type="checkbox"
                          checked={s.enabled}
                          onChange={async (e) => {
                            await fetch("/api/staff", {
                              method: "PATCH",
                              headers: { "Content-Type": "application/json" },
                              body: JSON.stringify({ id: s.id, enabled: e.target.checked, operatorName }),
                            });
                            await loadAll();
                          }}
                        />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
