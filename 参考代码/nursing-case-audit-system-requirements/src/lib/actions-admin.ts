"use server";
import { revalidatePath } from "next/cache";
import { redirect } from "next/navigation";
import { and, desc, eq, inArray, lt, max } from "drizzle-orm";
import { db } from "@/db";
import {
  caseGroup, dictionary, docTemplate, docType, document, problemType, rule, ruleTestCase, ruleVersion, staff, templateField,
} from "@/db/schema";
import { multimodalOcr, semanticCheck, testConnection } from "@/lib/ai";
import { createBackup, restoreBackup, verifyBackup, type BackupSettings } from "@/lib/backup";
import { DEFAULT_GENERAL, getActor, getGeneral, getLlm, logOp, nowIso, setSetting, writeApiKey, type LlmSettings } from "@/lib/core";
import { CONDITION_TYPES } from "@/lib/engine";
import { rowToRuleDef } from "@/lib/runner";
import { runTestCase } from "@/lib/rule-test";
import { j } from "@/lib/runner";
import { runCase } from "@/lib/runner";

const s = (f: FormData, k: string) => String(f.get(k) ?? "").trim();
const n = (f: FormData, k: string) => Number(f.get(k) || 0);
const list = (v: string) => v.split(/[,，、\s]+/).map((x) => x.trim()).filter(Boolean);
function back(f: FormData | string, msg?: string): never {
  const p = typeof f === "string" ? f : s(f, "back") || "/";
  revalidatePath("/", "layout");
  redirect(msg ? `${p}${p.includes("?") ? "&" : "?"}msg=${encodeURIComponent(msg)}` : p);
}

// ---------- 规则台账 ----------
async function recomputeProblemTiers() {
  const rules = await db.select().from(rule);
  const pts = await db.select().from(problemType);
  const rank: Record<string, number> = { L1: 3, L2: 2, L3: 1 };
  for (const p of pts) {
    const rs = rules.filter((r) => r.enabled && j<number[]>(r.problemTypesJson, []).includes(p.id));
    let tier = "L3";
    for (const r of rs) if (rank[r.tier] > rank[tier]) tier = r.tier;
    const note = rs.length ? "" : p.name.includes("其他记录问题") ? "暂无可执行规则" : "暂无启用的规则";
    if (tier !== p.tier || note !== p.note) await db.update(problemType).set({ tier, note }).where(eq(problemType.id, p.id));
  }
}

export async function saveRule(f: FormData) {
  const id = n(f, "id");
  const a = await getActor();
  const now = nowIso();
  let cond: any;
  try {
    cond = JSON.parse(s(f, "conditionJson") || "{}");
  } catch {
    back(f, "条件/参数 JSON 格式错误，未保存");
  }
  const tier = s(f, "tier");
  if (tier !== "L3" && !CONDITION_TYPES.includes(cond?.type)) back(f, `条件类型「${cond?.type ?? ""}」不存在。可用类型：${CONDITION_TYPES.join("、")}`);
  if (tier === "L3") cond = { ...cond, type: cond?.type ?? "checklist" };
  const vals = {
    name: s(f, "name"), problemTypesJson: JSON.stringify(list(s(f, "problemTypes")).map(Number).filter(Boolean)), ruleFamily: s(f, "ruleFamily") || "单文书",
    docTypesJson: JSON.stringify(list(s(f, "docTypes"))), tier, outputKind: tier === "L1" ? "issue" : tier === "L2" ? "review" : "checklist", severity: s(f, "severity") || "警告",
    premise: s(f, "premise"), requiresProfileJson: JSON.stringify(list(s(f, "requiresProfile"))), requiredFields: s(f, "requiredFields"), conditionJson: JSON.stringify(cond),
    locator: s(f, "locator"), messageTemplate: s(f, "messageTemplate"), suggestionTemplate: s(f, "suggestionTemplate"), qualityRequirement: s(f, "qualityRequirement"),
    exceptionJson: JSON.stringify(String(f.get("exceptions") ?? "").split(/\r?\n/).map((x) => x.trim()).filter(Boolean)), aiAssist: f.get("aiAssist") === "on" && tier !== "L1",
    aiInstruction: s(f, "aiInstruction"), confirmationStatus: s(f, "confirmationStatus") || "待科室确认", basis: s(f, "basis"), owner: s(f, "owner") || "待定",
    enabled: f.get("enabled") === "on", updatedAt: now,
  };
  if (!vals.name) back(f, "规则名称不能为空");
  if (id) {
    const [old] = await db.select().from(rule).where(eq(rule.id, id));
    const version = old.version + 1;
    await db.update(rule).set({ ...vals, version }).where(eq(rule.id, id));
    await db.insert(ruleVersion).values({ ruleNo: old.ruleNo, version, snapshotJson: JSON.stringify({ ...old, ...vals, version }), changeNote: s(f, "changeNote") || "表单修改", changedBy: a.name, changedAt: now });
    await logOp("规则修改", "rule", old.ruleNo, `v${old.version}→v${version}：${s(f, "changeNote")}`);
    await recomputeProblemTiers();
    back(`/rules/${old.ruleNo}`, `规则已保存，版本 v${version}`);
  }
  const ruleNo = s(f, "ruleNo");
  if (!/^R-[A-Z]+-[A-Za-z0-9]+$/.test(ruleNo)) back(f, "规则编号格式应为 R-<文书简称>-<序号>，如 R-DC-09");
  const dup = await db.select().from(rule).where(eq(rule.ruleNo, ruleNo));
  if (dup.length) back(f, "规则编号已存在");
  await db.insert(rule).values({ ruleNo, ...vals, version: 1 });
  await db.insert(ruleVersion).values({ ruleNo, version: 1, snapshotJson: JSON.stringify(vals), changeNote: "新增规则", changedBy: a.name, changedAt: now });
  await logOp("规则修改", "rule", ruleNo, "新增规则");
  await recomputeProblemTiers();
  back(`/rules/${ruleNo}`, "规则已新增（草稿请先用测试用例验证）");
}

export async function toggleRule(f: FormData) {
  const [r] = await db.select().from(rule).where(eq(rule.ruleNo, s(f, "ruleNo")));
  const en = s(f, "enabled") === "1";
  const a = await getActor();
  const version = r.version + 1;
  await db.update(rule).set({ enabled: en, version, updatedAt: nowIso() }).where(eq(rule.id, r.id));
  await db.insert(ruleVersion).values({ ruleNo: r.ruleNo, version, snapshotJson: JSON.stringify({ ...r, enabled: en, version }), changeNote: en ? "启用" : "停用", changedBy: a.name, changedAt: nowIso() });
  await logOp("规则修改", "rule", r.ruleNo, en ? "启用" : "停用");
  await recomputeProblemTiers();
  back(f);
}

export async function saveProblemTypeNote(f: FormData) {
  await db.update(problemType).set({ note: s(f, "note"), confirmationStatus: s(f, "confirmationStatus") || "待科室确认" }).where(eq(problemType.id, n(f, "id")));
  await logOp("规则修改", "problem_type", n(f, "id"), "问题类型说明/确认状态");
  back(f);
}

export async function addTestCase(f: FormData) {
  const ruleNo = s(f, "ruleNo");
  const cnt = (await db.select().from(ruleTestCase).where(eq(ruleTestCase.ruleNo, ruleNo))).length + 1;
  const type = s(f, "caseType");
  await db.insert(ruleTestCase).values({ caseNo: `TC-${ruleNo.replace(/^R-/, "")}-${type.toUpperCase()}-${cnt}`, ruleNo, caseType: type, docCode: s(f, "docCode"), inputText: String(f.get("inputText") ?? ""), profileJson: s(f, "profileJson"), expectedResult: s(f, "expectedResult") });
  await logOp("规则修改", "rule", ruleNo, "新增测试用例");
  back(f, "测试用例已添加");
}

export async function runRuleTests(f: FormData) {
  const ruleNo = s(f, "ruleNo");
  const cases = ruleNo ? await db.select().from(ruleTestCase).where(eq(ruleTestCase.ruleNo, ruleNo)) : await db.select().from(ruleTestCase);
  const rules = await db.select().from(rule);
  const dictRows = await db.select().from(dictionary).where(eq(dictionary.enabled, true));
  const types = await db.select().from(docType);
  const dict = dictRows.map((d) => ({ type: d.dictType, term: d.term, aliases: j<string[]>(d.aliasesJson, []), attrs: j<Record<string, any>>(d.attrsJson, {}), enabled: true }));
  let pass = 0;
  for (const c of cases) {
    const r = rules.find((x) => x.ruleNo === c.ruleNo);
    let actual = "规则不存在";
    if (r) {
      try {
        actual = runTestCase({ ruleNo: c.ruleNo, docCode: c.docCode, inputText: c.inputText, profileJson: c.profileJson }, { ...rowToRuleDef(r), enabled: true }, { dict, docTypes: types.map((t) => ({ code: t.code, name: t.name })) });
      } catch (e) {
        actual = `error: ${(e as Error).message}`;
      }
    }
    const ok = actual === c.expectedResult;
    if (ok) pass++;
    await db.update(ruleTestCase).set({ actualResult: actual, lastRunAt: nowIso(), note: ok ? "通过" : `差异：期望 ${c.expectedResult}，实际 ${actual}` }).where(eq(ruleTestCase.id, c.id));
  }
  await logOp("规则测试", "rule", ruleNo || "全部", `通过 ${pass}/${cases.length}`);
  back(f, `测试用例执行完成：通过 ${pass} / ${cases.length}`);
}

export async function saveExpectedCfg(f: FormData) {
  const cfg: Record<string, string[]> = {};
  for (const line of String(f.get("cfg") ?? "").split(/\r?\n/)) {
    const m = /^\s*([^:：]+)[:：](.*)$/.exec(line);
    if (m) cfg[m[1].trim()] = list(m[2]).map((x) => x.toUpperCase());
  }
  await setSetting("expected_docs", cfg);
  await logOp("规则修改", "expected_docs", "", "应有文书清单修改");
  back(f, "应有文书清单已保存（下次校对生效）");
}

// ---------- 词典 / 名册 ----------
function parseCsv(text: string): string[][] {
  const rows: string[][] = [];
  let cur: string[] = [];
  let cell = "";
  let q = false;
  const t = text.replace(/^\uFEFF/, "");
  for (let i = 0; i < t.length; i++) {
    const c = t[i];
    if (q) {
      if (c === '"' && t[i + 1] === '"') {
        cell += '"';
        i++;
      } else if (c === '"') q = false;
      else cell += c;
    } else if (c === '"') q = true;
    else if (c === ",") {
      cur.push(cell);
      cell = "";
    } else if (c === "\n" || c === "\r") {
      if (c === "\r" && t[i + 1] === "\n") i++;
      cur.push(cell);
      if (cur.some((x) => x.trim())) rows.push(cur);
      cur = [];
      cell = "";
    } else cell += c;
  }
  cur.push(cell);
  if (cur.some((x) => x.trim())) rows.push(cur);
  return rows;
}

export async function saveDict(f: FormData) {
  const a = await getActor();
  const id = n(f, "id");
  let attrs = "{}";
  try {
    attrs = JSON.stringify(JSON.parse(s(f, "attrs") || "{}"));
  } catch {
    back(f, "属性 JSON 格式错误");
  }
  const vals = {
    dictType: s(f, "dictType"), term: s(f, "term"), aliasesJson: JSON.stringify(list(s(f, "aliases"))), attrsJson: attrs, enabled: f.get("enabled") === "on",
    confirmationStatus: s(f, "confirmationStatus") || "待科室确认", note: s(f, "note"), updatedBy: a.name, updatedAt: nowIso(),
  };
  if (!vals.term || !vals.dictType) back(f, "类别和术语不能为空");
  if (id) {
    const [old] = await db.select().from(dictionary).where(eq(dictionary.id, id));
    await db.update(dictionary).set({ ...vals, version: old.version + 1 }).where(eq(dictionary.id, id));
  } else await db.insert(dictionary).values({ ...vals, source: "维护人员" });
  await logOp("词典修改", "dictionary", id || vals.term, `${vals.dictType}:${vals.term}`);
  back(f, "词典已保存");
}
export async function toggleDict(f: FormData) {
  await db.update(dictionary).set({ enabled: s(f, "enabled") === "1", updatedAt: nowIso() }).where(eq(dictionary.id, n(f, "id")));
  await logOp("词典修改", "dictionary", n(f, "id"), s(f, "enabled") === "1" ? "启用" : "停用");
  back(f);
}
export async function importDictCsv(f: FormData) {
  const file = f.get("file") as File | null;
  if (!file || !file.size) back(f, "请选择 CSV 文件");
  const rows = parseCsv(await file!.text());
  const a = await getActor();
  let c = 0;
  for (const r of rows.slice(rows[0]?.[0] === "类别" || rows[0]?.[0] === "dict_type" ? 1 : 0)) {
    if (!r[0] || !r[1]) continue;
    let attrs = "{}";
    try {
      attrs = JSON.stringify(JSON.parse(r[3] || "{}"));
    } catch {
      /* ignore */
    }
    await db.insert(dictionary).values({ dictType: r[0].trim(), term: r[1].trim(), aliasesJson: JSON.stringify((r[2] ?? "").split("|").map((x) => x.trim()).filter(Boolean)), attrsJson: attrs, source: "CSV导入", updatedBy: a.name, updatedAt: nowIso() });
    c++;
  }
  await logOp("词典修改", "dictionary", "", `CSV 导入 ${c} 条`);
  back(f, `已导入 ${c} 条`);
}

export async function saveStaff(f: FormData) {
  const id = n(f, "id");
  const vals = { name: s(f, "name"), staffNo: s(f, "staffNo"), role: s(f, "role") || "护士", enabled: f.get("enabled") !== "off", note: s(f, "note"), updatedAt: nowIso() };
  if (!vals.name) back(f, "姓名不能为空");
  if (id) await db.update(staff).set(vals).where(eq(staff.id, id));
  else await db.insert(staff).values(vals);
  await logOp("名册修改", "staff", id || vals.name, vals.name);
  back(f, "名册已保存");
}
export async function toggleStaff(f: FormData) {
  await db.update(staff).set({ enabled: s(f, "enabled") === "1", updatedAt: nowIso() }).where(eq(staff.id, n(f, "id")));
  await logOp("名册修改", "staff", n(f, "id"), "启停");
  back(f);
}
export async function importStaffCsv(f: FormData) {
  const file = f.get("file") as File | null;
  if (!file || !file.size) back(f, "请选择 CSV 文件");
  const rows = parseCsv(await file!.text());
  let c = 0;
  for (const r of rows.slice(rows[0]?.[0] === "姓名" ? 1 : 0)) {
    if (!r[0]) continue;
    await db.insert(staff).values({ name: r[0].trim(), staffNo: (r[1] ?? "").trim(), role: (r[2] ?? "护士").trim() || "护士", updatedAt: nowIso() });
    c++;
  }
  await logOp("名册修改", "staff", "", `CSV 导入 ${c} 人`);
  back(f, `已导入 ${c} 人`);
}

// ---------- 文书类型 / 模板 / 字段 ----------
export async function saveDocType(f: FormData) {
  const id = n(f, "id");
  const vals = { code: s(f, "code").toUpperCase(), abbreviation: s(f, "code").toUpperCase(), name: s(f, "name"), description: s(f, "description"), enabled: f.get("enabled") === "on", sortOrder: n(f, "sortOrder") };
  if (!vals.code || !vals.name) back(f, "编码和名称不能为空");
  if (id) await db.update(docType).set(vals).where(eq(docType.id, id));
  else {
    if ((await db.select().from(docType).where(eq(docType.code, vals.code))).length) back(f, "编码已存在");
    await db.insert(docType).values(vals);
  }
  await logOp("模板修改", "doc_type", id || vals.code, vals.name);
  back(f, "文书类型已保存");
}
export async function createTemplate(f: FormData) {
  const docTypeId = n(f, "docTypeId");
  const a = await getActor();
  const [m] = await db.select({ v: max(docTemplate.version) }).from(docTemplate).where(eq(docTemplate.docTypeId, docTypeId));
  const ver = (m?.v ?? 0) + 1;
  const copyFrom = n(f, "copyFrom");
  const [t] = await db.insert(docTemplate).values({ docTypeId, name: s(f, "name") || `模板 v${ver}`, version: ver, status: "draft", createdBy: a.name, createdAt: nowIso(), note: s(f, "note") }).returning();
  if (copyFrom) {
    const fs_ = await db.select().from(templateField).where(eq(templateField.templateId, copyFrom));
    if (fs_.length) await db.insert(templateField).values(fs_.map(({ id: _id, templateId: _t, ...r }) => ({ ...r, templateId: t.id })));
  }
  await logOp("模板修改", "template", t.id, `新建模板版本 v${ver}`);
  back(f, `已创建草稿模板 v${ver}`);
}
export async function setTemplateStatus(f: FormData) {
  const id = n(f, "id");
  const status = s(f, "status");
  const [t] = await db.select().from(docTemplate).where(eq(docTemplate.id, id));
  if (status === "enabled") await db.update(docTemplate).set({ status: "retired" }).where(and(eq(docTemplate.docTypeId, t.docTypeId), eq(docTemplate.status, "enabled")));
  await db.update(docTemplate).set({ status }).where(eq(docTemplate.id, id));
  await logOp("模板修改", "template", id, `状态 → ${status}`);
  back(f, status === "enabled" ? "已启用（同类型原启用版本转为已停用，历史文书仍绑定原版本）" : "状态已更新");
}
export async function saveTemplateField(f: FormData) {
  const id = n(f, "id");
  const vals = {
    templateId: n(f, "templateId"), fieldCode: s(f, "fieldCode"), name: s(f, "name"), dataType: s(f, "dataType") || "text", regionType: s(f, "regionType") || "text", unit: s(f, "unit"),
    required: f.get("required") === "on", pageIndex: n(f, "pageIndex") || 1, bboxJson: s(f, "bboxJson"), anchor: s(f, "anchor"), regex: s(f, "regex"),
    minConfidence: Number(s(f, "minConfidence") || 0.85), semanticRole: s(f, "semanticRole"),
  };
  if (!vals.fieldCode || !vals.name) back(f, "字段编码和名称不能为空");
  if (vals.regex) {
    try {
      new RegExp(vals.regex);
    } catch {
      back(f, "提取正则无效");
    }
  }
  const [t] = await db.select().from(docTemplate).where(eq(docTemplate.id, vals.templateId));
  if (t?.status === "retired") back(f, "已停用的模板只读，请复制为新版本后修改");
  if (id) await db.update(templateField).set(vals).where(eq(templateField.id, id));
  else await db.insert(templateField).values(vals);
  await logOp("模板修改", "template", vals.templateId, `字段 ${vals.fieldCode}`);
  back(f, "字段已保存");
}
export async function deleteTemplateField(f: FormData) {
  await db.delete(templateField).where(eq(templateField.id, n(f, "id")));
  await logOp("模板修改", "template", n(f, "templateId"), "删除字段");
  back(f);
}

// ---------- 设置 ----------
export async function saveGeneral(f: FormData) {
  const g = {
    ...DEFAULT_GENERAL,
    operator: s(f, "operator") || "本机操作人",
    minConfidence: Math.min(1, Math.max(0, Number(s(f, "minConfidence") || 0.85))),
    minYear: n(f, "minYear") || 2020,
    concurrency: n(f, "concurrency") || 1,
    maxFileMb: n(f, "maxFileMb") || 200,
    showName: f.get("showName") === "on",
    showInpatientNo: f.get("showInpatientNo") === "on",
    showBedNo: f.get("showBedNo") === "on",
  };
  await setSetting("general", g);
  await logOp("设置修改", "setting", "general", `操作人=${g.operator}；置信度门槛=${g.minConfidence}`);
  back(f, "设置已保存");
}
export async function saveBackupSettings(f: FormData) {
  const b: BackupSettings = { mode: s(f, "mode") === "off" ? "off" : "daily", keep: n(f, "keep") || 7, path: s(f, "path") };
  await setSetting("backup", b);
  await logOp("设置修改", "setting", "backup", `${b.mode}，保留 ${b.keep} 份，位置 ${b.path || "默认"}`);
  back(f, "备份设置已保存");
}
export async function runBackupAction(f: FormData) {
  const r = await createBackup("manual");
  back(f, r.ok ? `备份完成：${r.dir}` : `备份失败：${r.error}`);
}
export async function verifyBackupAction(f: FormData) {
  const r = await verifyBackup(s(f, "name"));
  back(f, r.message);
}
export async function restoreBackupAction(f: FormData) {
  if (f.get("confirm") !== "on") back(f, "请勾选确认后再恢复");
  const r = await restoreBackup(s(f, "name"));
  back(f, r.message);
}
export async function cleanupAction(f: FormData) {
  const months = n(f, "months") || 12;
  const cut = new Date();
  cut.setMonth(cut.getMonth() - months);
  const cutIso = cut.toISOString().slice(0, 19);
  const cases = await db.select().from(caseGroup).where(and(eq(caseGroup.isVoid, false), lt(caseGroup.updatedAt, cutIso)));
  let c = 0;
  for (const cs of cases) {
    const docs = await db.select().from(document).where(and(eq(document.caseId, cs.id), eq(document.isVoid, false)));
    if (docs.length && docs.every((d) => d.hisModified)) {
      await db.update(caseGroup).set({ isVoid: true }).where(eq(caseGroup.id, cs.id));
      c++;
    }
  }
  await logOp("数据清理", "case", "", `已处理且超过 ${months} 个月：作废 ${c} 个患者组（进入回收站）`);
  back(f, `已将 ${c} 个患者组移入回收站（物理清理需在回收站中单独确认）`);
}

export async function saveLlm(f: FormData) {
  const cur = await getLlm();
  const a = await getActor();
  const enable = f.get("enabled") === "on";
  let consentBy = cur.consentBy;
  let consentAt = cur.consentAt;
  if (enable && !cur.consentAt) {
    if (f.get("consent") !== "on") back(f, "首次开启须确认知情：开启后相关文书内容将发送到所配置的接口");
    consentBy = a.name;
    consentAt = nowIso();
  }
  const v: LlmSettings = {
    enabled: enable, baseUrl: s(f, "baseUrl"), textModel: s(f, "textModel"), mmModel: s(f, "mmModel"), timeoutSec: n(f, "timeoutSec") || 60, concurrency: n(f, "concurrency") || 1,
    mask: f.get("mask") === "on", consentBy, consentAt, autoMultimodal: false,
  };
  if (enable && (!v.baseUrl || !(v.textModel || v.mmModel))) back(f, "开启前请配置接口地址和至少一个模型名称");
  await setSetting("llm", v);
  const key = s(f, "apiKey");
  if (key) writeApiKey(key);
  await logOp("大模型开关与配置修改", "setting", "llm", `开关=${enable ? "开启" : "关闭"}；遮蔽=${v.mask ? "开" : "关"}；接口=${v.baseUrl}（密钥不记录）`);
  back(f, enable ? "大模型辅助已开启" : "已保存（大模型辅助关闭，软件不发起任何网络请求）");
}
export async function testLlmAction(f: FormData) {
  const r = await testConnection();
  back(f, r.message);
}
export async function aiSemanticAction(f: FormData) {
  const r = await semanticCheck(n(f, "documentId"));
  back(f, r.message);
}
export async function aiMultimodalAction(f: FormData) {
  const r = await multimodalOcr(n(f, "pageId"));
  if (r.ok) {
    const [p] = await db.select().from(document).where(eq(document.id, n(f, "documentId")));
    if (p?.checkStateJson) await runCase(p.caseId, "重跑规则");
  }
  back(f, r.message);
}
void desc;
void inArray;
void getGeneral;
