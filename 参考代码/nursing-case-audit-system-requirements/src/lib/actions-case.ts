"use server";
import fs from "node:fs";
import path from "node:path";
import { revalidatePath } from "next/cache";
import { redirect } from "next/navigation";
import { and, eq, inArray, max } from "drizzle-orm";
import { db } from "@/db";
import {
  caseGroup, caseProfile, docType, document, documentPage, expectedDocument, fieldValue, issue, manualCheckRecord, ocrBlock, problemType, reviewItem, ruleRun,
} from "@/db/schema";
import { dataDir, getActor, logOp, nowIso } from "@/lib/core";
import { suggestPatient, suggestProfile } from "@/lib/engine";
import { createTextDocument, replacePageText } from "@/lib/ingest";
import { loadEngineData, runCase } from "@/lib/runner";
import { ensureSeed } from "@/lib/seed";
import { DEMO_DOCS, DEMO_PROFILE } from "@/lib/seed-data";

const s = (f: FormData, k: string) => String(f.get(k) ?? "").trim();
const n = (f: FormData, k: string) => Number(f.get(k) || 0);
const tri = (f: FormData, k: string): boolean | null => (f.get(k) === "yes" ? true : f.get(k) === "no" ? false : null);
function back(f: FormData | string, msg?: string): never {
  const p = typeof f === "string" ? f : s(f, "back") || "/";
  revalidatePath("/", "layout");
  redirect(msg ? `${p}${p.includes("?") ? "&" : "?"}msg=${encodeURIComponent(msg)}` : p);
}

export async function createCase(f: FormData) {
  await ensureSeed();
  const a = await getActor();
  const now = nowIso();
  const [row] = await db.insert(caseGroup).values({
    caseCode: "TMP", patientName: s(f, "patientName"), inpatientNo: s(f, "inpatientNo"), department: s(f, "department"), bedNo: s(f, "bedNo"),
    admissionDate: s(f, "admissionDate"), note: s(f, "note"), createdBy: a.name, createdAt: now, updatedAt: now,
  }).returning();
  const code = `P${now.slice(0, 10).replace(/-/g, "")}-${String(row.id).padStart(4, "0")}`;
  await db.update(caseGroup).set({ caseCode: code }).where(eq(caseGroup.id, row.id));
  await logOp("新建患者组", "case", row.id, code);
  back(`/cases/${row.id}`);
}

export async function updateCase(f: FormData) {
  const id = n(f, "id");
  await db.update(caseGroup).set({
    caseCode: s(f, "caseCode") || undefined, patientName: s(f, "patientName"), inpatientNo: s(f, "inpatientNo"), department: s(f, "department"),
    bedNo: s(f, "bedNo"), admissionDate: s(f, "admissionDate"), note: s(f, "note"), updatedAt: nowIso(),
  }).where(eq(caseGroup.id, id));
  await logOp("编辑患者组", "case", id, "更新患者信息");
  const has = await db.select().from(document).where(and(eq(document.caseId, id), eq(document.isVoid, false)));
  if (has.length && has.some((d) => d.checkStateJson)) await runCase(id, "重跑规则");
  back(f, "患者信息已保存");
}

export async function suggestPatientInfo(f: FormData) {
  const id = n(f, "id");
  const { edocs } = await loadEngineData(id);
  const text = edocs.flatMap((d) => d.blocks.slice(0, 8)).map((b) => b.text).join("\n");
  const sg = suggestPatient(text);
  const patch: Record<string, string> = {};
  const [cur] = await db.select().from(caseGroup).where(eq(caseGroup.id, id));
  if (!cur.patientName && sg.patientName) patch.patientName = sg.patientName;
  if (!cur.inpatientNo && sg.inpatientNo) patch.inpatientNo = sg.inpatientNo;
  if (!cur.bedNo && sg.bedNo) patch.bedNo = sg.bedNo;
  if (!cur.admissionDate && sg.admissionDate) patch.admissionDate = sg.admissionDate;
  if (Object.keys(patch).length) await db.update(caseGroup).set(patch).where(eq(caseGroup.id, id));
  back(f, Object.keys(patch).length ? `已根据文书表头填入建议：${Object.values(patch).join("、")}（请核对确认）` : "未从文书表头识别到可补充的信息");
}

export async function voidCase(f: FormData) {
  const id = n(f, "id");
  await db.update(caseGroup).set({ isVoid: true, updatedAt: nowIso() }).where(eq(caseGroup.id, id));
  await logOp("删除/作废", "case", id, "患者组作废（进入回收站）");
  back("/", "患者组已作废，可在回收站恢复");
}
export async function restoreCase(f: FormData) {
  const id = n(f, "id");
  await db.update(caseGroup).set({ isVoid: false }).where(eq(caseGroup.id, id));
  await logOp("恢复", "case", id, "从回收站恢复患者组");
  back("/recycle", "已恢复");
}
export async function purgeCase(f: FormData) {
  const id = n(f, "id");
  const docs = await db.select().from(document).where(eq(document.caseId, id));
  const ids = docs.map((d) => d.id);
  if (ids.length) {
    await db.delete(ocrBlock).where(inArray(ocrBlock.documentId, ids));
    await db.delete(documentPage).where(inArray(documentPage.documentId, ids));
    await db.delete(fieldValue).where(inArray(fieldValue.documentId, ids));
    await db.delete(manualCheckRecord).where(inArray(manualCheckRecord.documentId, ids));
    await db.delete(document).where(inArray(document.id, ids));
  }
  await db.delete(issue).where(eq(issue.caseId, id));
  await db.delete(reviewItem).where(eq(reviewItem.caseId, id));
  await db.delete(ruleRun).where(eq(ruleRun.caseId, id));
  await db.delete(expectedDocument).where(eq(expectedDocument.caseId, id));
  await db.delete(caseProfile).where(eq(caseProfile.caseId, id));
  await db.delete(caseGroup).where(eq(caseGroup.id, id));
  fs.rmSync(path.join(dataDir(), "originals", String(id)), { recursive: true, force: true });
  await logOp("物理清理", "case", id, "回收站中永久删除患者组及其原始文件");
  back("/recycle", "已永久清理");
}

export async function mergeCase(f: FormData) {
  const target = n(f, "target");
  const source = n(f, "source");
  if (!target || !source || target === source) back(f, "请选择不同的患者组");
  for (const t of [document, issue, reviewItem, ruleRun, expectedDocument] as const) await db.update(t).set({ caseId: target }).where(eq(t.caseId, source));
  await db.update(caseGroup).set({ isVoid: true }).where(eq(caseGroup.id, source));
  await logOp("合并患者组", "case", target, `并入患者组 #${source}`);
  await runCase(target, "重跑规则");
  back(`/cases/${target}`, "已合并");
}

// ---------- 病例概况 ----------
export async function saveProfile(f: FormData) {
  const caseId = n(f, "caseId");
  const a = await getActor();
  const now = nowIso();
  const vals = {
    deliveryMode: s(f, "deliveryMode") || null, analgesia: tri(f, "analgesia"), critical: tri(f, "critical"), surgery: tri(f, "surgery"),
    newbornTransfer: tri(f, "newbornTransfer"), discharged: tri(f, "discharged"), fetusCount: n(f, "fetusCount") || null,
    extraJson: JSON.stringify({ extra: s(f, "extra") }), source: "manual", confirmedBy: a.name, confirmedAt: now, updatedAt: now,
  };
  const [ex] = await db.select().from(caseProfile).where(eq(caseProfile.caseId, caseId));
  if (ex) await db.update(caseProfile).set(vals).where(eq(caseProfile.id, ex.id));
  else await db.insert(caseProfile).values({ caseId, ...vals });
  await logOp("病例概况修改", "case", caseId, `分娩方式=${vals.deliveryMode ?? "未填"}`);
  const docs = await db.select().from(document).where(and(eq(document.caseId, caseId), eq(document.isVoid, false)));
  if (docs.some((d) => d.checkStateJson)) await runCase(caseId, "重跑规则");
  back(f, "病例概况已保存" + (docs.some((d) => d.checkStateJson) ? "，已重跑依赖概况的规则" : ""));
}

export async function suggestProfileAction(f: FormData) {
  const caseId = n(f, "caseId");
  const { edocs } = await loadEngineData(caseId);
  const text = edocs.flatMap((d) => d.blocks).map((b) => b.text).join("\n");
  const sg = suggestProfile(text);
  const now = nowIso();
  const vals = { deliveryMode: sg.deliveryMode, analgesia: sg.analgesia, critical: sg.critical, surgery: sg.surgery, fetusCount: sg.fetusCount, source: "suggested", confirmedBy: "", confirmedAt: "", updatedAt: now };
  const [ex] = await db.select().from(caseProfile).where(eq(caseProfile.caseId, caseId));
  if (ex) await db.update(caseProfile).set(vals).where(eq(caseProfile.id, ex.id));
  else await db.insert(caseProfile).values({ caseId, ...vals });
  back(f, "已根据文书内容给出概况建议（来源：系统建议），请核对后点击“确认并保存”");
}

export async function confirmExpected(f: FormData) {
  const caseId = n(f, "caseId");
  const code = s(f, "code");
  const status = s(f, "status"); // confirmed_missing / not_applicable / missing_review
  const a = await getActor();
  const [ex] = await db.select().from(expectedDocument).where(and(eq(expectedDocument.caseId, caseId), eq(expectedDocument.docTypeCode, code)));
  const vals = { status, confirmedBy: a.name, confirmedAt: nowIso(), ruleNo: s(f, "ruleNo") };
  if (ex) await db.update(expectedDocument).set(vals).where(eq(expectedDocument.id, ex.id));
  else await db.insert(expectedDocument).values({ caseId, docTypeCode: code, ...vals });
  await logOp("应有文书确认", "case", caseId, `${code} → ${status}`);
  await runCase(caseId, "重跑规则");
  back(f, status === "confirmed_missing" ? "已确认未建立，已记为问题项" : status === "not_applicable" ? "已标记不适用" : "已撤销确认");
}

// ---------- 文书 ----------
export async function setDocType(f: FormData) {
  const id = n(f, "id");
  const t = n(f, "docTypeId") || null;
  await db.update(document).set({ docTypeId: t, updatedAt: nowIso() }).where(eq(document.id, id));
  await logOp("指定文书类型", "document", id, `类型ID=${t ?? "未分类"}`);
  const [d] = await db.select().from(document).where(eq(document.id, id));
  if (d.checkStateJson) await runCase(d.caseId, "重跑规则");
  back(f);
}

export async function renameDoc(f: FormData) {
  await db.update(document).set({ title: s(f, "title") || "未命名文书" }).where(eq(document.id, n(f, "id")));
  back(f);
}

export async function voidDoc(f: FormData) {
  const id = n(f, "id");
  const [d] = await db.select().from(document).where(eq(document.id, id));
  await db.update(document).set({ isVoid: true, status: "已作废", updatedAt: nowIso() }).where(eq(document.id, id));
  await logOp("删除/作废", "document", id, d?.title ?? "");
  if (d?.checkStateJson) await runCase(d.caseId, "重跑规则");
  back(f, "文书已作废，可在回收站恢复");
}
export async function restoreDoc(f: FormData) {
  const id = n(f, "id");
  await db.update(document).set({ isVoid: false, status: "待校对", checkStateJson: "" }).where(eq(document.id, id));
  await logOp("恢复", "document", id, "从回收站恢复文书");
  back("/recycle", "文书已恢复（待校对）");
}

export async function markHis(f: FormData) {
  const id = n(f, "id");
  const on = s(f, "on") === "1";
  const a = await getActor();
  await db.update(document).set({ hisModified: on, hisModifiedBy: on ? a.name : "", hisModifiedAt: on ? nowIso() : "", status: on ? "已处理" : "待处理", updatedAt: nowIso() }).where(eq(document.id, id));
  await logOp(on ? "标记已在HIS修改" : "撤销已在HIS修改", "document", id, "");
  back(f, on ? "已标记“已在 HIS 修改（已处理）”" : "已撤销，文书回到待处理");
}

export async function runCaseAction(f: FormData) {
  const id = n(f, "id");
  try {
    await runCase(id, s(f, "why") || "开始校对");
  } catch (e) {
    back(f, `校对失败：${(e as Error).message}`);
  }
  back(f, "校对完成，已生成问题清单、复核清单和人工检查清单");
}

export async function batchRun(f: FormData) {
  const ids = f.getAll("ids").map(Number).filter(Boolean);
  let ok = 0;
  for (const id of ids) {
    try {
      await runCase(id, "批量校对");
      ok++;
    } catch {
      /* 单个失败不影响其他 */
    }
  }
  back(f, `批量校对完成：成功 ${ok} / ${ids.length}`);
}

export async function movePage(f: FormData) {
  const id = n(f, "id");
  const dir = n(f, "dir");
  const [p] = await db.select().from(documentPage).where(eq(documentPage.id, id));
  const pages = await db.select().from(documentPage).where(eq(documentPage.documentId, p.documentId));
  pages.sort((a, b) => a.pageIndex - b.pageIndex);
  const i = pages.findIndex((x) => x.id === id);
  const j2 = i + dir;
  if (j2 >= 0 && j2 < pages.length) {
    const t = pages[i].pageIndex;
    await db.update(documentPage).set({ pageIndex: pages[j2].pageIndex }).where(eq(documentPage.id, pages[i].id));
    await db.update(documentPage).set({ pageIndex: t }).where(eq(documentPage.id, pages[j2].id));
    await logOp("调整页序", "document", p.documentId, `页 ${t} ↔ ${pages[j2].pageIndex}`);
  }
  back(f);
}
export async function rotatePage(f: FormData) {
  const id = n(f, "id");
  const [p] = await db.select().from(documentPage).where(eq(documentPage.id, id));
  await db.update(documentPage).set({ rotation: (p.rotation + n(f, "deg") + 360) % 360 }).where(eq(documentPage.id, id));
  back(f);
}
export async function deletePage(f: FormData) {
  const id = n(f, "id");
  const [p] = await db.select().from(documentPage).where(eq(documentPage.id, id));
  await db.delete(ocrBlock).where(eq(ocrBlock.pageId, id));
  await db.delete(documentPage).where(eq(documentPage.id, id));
  const rest = (await db.select().from(documentPage).where(eq(documentPage.documentId, p.documentId))).sort((a, b) => a.pageIndex - b.pageIndex);
  for (const [i, r] of rest.entries()) await db.update(documentPage).set({ pageIndex: i + 1 }).where(eq(documentPage.id, r.id));
  await db.update(document).set({ pageCount: rest.length }).where(eq(document.id, p.documentId));
  await logOp("删除页面", "document", p.documentId, `第 ${p.pageIndex} 页`);
  back(f);
}

// ---------- 识别校正 ----------
async function caseOfDoc(documentId: number) {
  const [d] = await db.select().from(document).where(eq(document.id, documentId));
  return d;
}
export async function saveBlock(f: FormData) {
  const id = n(f, "id");
  const text = s(f, "text");
  const a = await getActor();
  const [b] = await db.select().from(ocrBlock).where(eq(ocrBlock.id, id));
  if (!b) back(f);
  await db.update(ocrBlock).set({ text, correctedBy: a.name, correctedAt: nowIso(), ...(b.source === "ai" ? { confirmedBy: a.name, confirmedAt: nowIso() } : {}) }).where(eq(ocrBlock.id, id));
  await logOp("识别校正", "ocr_block", id, `“${b.originalText.slice(0, 20)}” → “${text.slice(0, 20)}”`);
  const d = await caseOfDoc(b.documentId);
  if (d.checkStateJson) await runCase(d.caseId, "重跑规则");
  back(f, "已校正并重跑规则");
}
export async function savePageText(f: FormData) {
  const pageId = n(f, "pageId");
  await replacePageText(pageId, String(f.get("text") ?? ""));
  const [p] = await db.select().from(documentPage).where(eq(documentPage.id, pageId));
  const d = await caseOfDoc(p.documentId);
  if (d.checkStateJson) await runCase(d.caseId, "重跑规则");
  back(f, "页面文字已保存" + (d.checkStateJson ? "，已重跑规则" : "，请点击“开始校对”"));
}
export async function confirmAiBlocks(f: FormData) {
  const pageId = n(f, "pageId");
  const a = await getActor();
  await db.update(ocrBlock).set({ confirmedBy: a.name, confirmedAt: nowIso() }).where(and(eq(ocrBlock.pageId, pageId), eq(ocrBlock.source, "ai")));
  await logOp("AI识别结果人工确认", "page", pageId, "");
  const [p] = await db.select().from(documentPage).where(eq(documentPage.id, pageId));
  const d = await caseOfDoc(p.documentId);
  if (d.checkStateJson) await runCase(d.caseId, "重跑规则");
  back(f, "AI 识别结果已人工确认");
}
export async function saveFieldValue(f: FormData) {
  const id = n(f, "id");
  const v = s(f, "value");
  const a = await getActor();
  const [fv] = await db.select().from(fieldValue).where(eq(fieldValue.id, id));
  await db.update(fieldValue).set({ oldValue: fv.rawText, rawText: v, normalizedValue: v, source: "manual", correctedBy: a.name, correctedAt: nowIso(), qualityOk: true }).where(eq(fieldValue.id, id));
  await logOp("字段值校正", "field_value", id, `${fv.fieldName}: ${fv.rawText} → ${v}`);
  back(f, "字段值已修改");
}

// ---------- 问题 / 复核 / 人工检查 ----------
export async function setIssueStatus(f: FormData) {
  const ids = s(f, "ids").split(",").map(Number).filter(Boolean);
  const status = s(f, "status");
  const a = await getActor();
  if (ids.length) {
    await db.update(issue).set({ status, handledBy: status === "pending" ? "" : a.name, handledAt: status === "pending" ? "" : nowIso(), ...(s(f, "remark") ? { remark: s(f, "remark") } : {}) }).where(inArray(issue.id, ids));
    await logOp(status === "done" ? "标记已处理" : status === "ignored" ? "标记无需处理" : "撤销处理标记", "issue", ids.join(","), s(f, "remark"));
  }
  back(f);
}
export async function bulkIssueStatus(f: FormData) {
  const ids = f.getAll("issueIds").map(Number).filter(Boolean);
  if (!ids.length) back(f, "请先勾选问题项");
  const a = await getActor();
  const status = s(f, "status");
  await db.update(issue).set({ status, handledBy: a.name, handledAt: nowIso() }).where(inArray(issue.id, ids));
  await logOp(status === "done" ? "标记已处理" : "标记无需处理", "issue", ids.join(","), `批量 ${ids.length} 条`);
  back(f, `已标记 ${ids.length} 条`);
}
export async function setIssueRemark(f: FormData) {
  await db.update(issue).set({ remark: s(f, "remark") }).where(eq(issue.id, n(f, "id")));
  await logOp("问题备注", "issue", n(f, "id"), s(f, "remark"));
  back(f);
}
export async function addManualIssue(f: FormData) {
  const a = await getActor();
  const documentId = n(f, "documentId") || null;
  const caseId = n(f, "caseId");
  const checkRuleNo = s(f, "checkRuleNo");
  const [row] = await db.insert(issue).values({
    caseId, documentId, ruleNo: checkRuleNo, problemType: s(f, "problemType"), severity: s(f, "severity") || "警告", source: "manual", originalText: s(f, "originalText"),
    description: s(f, "description") || "人工新增问题", suggestion: s(f, "suggestion"), confirmationStatus: "人工登记", createdAt: nowIso(), handledBy: "", checkRuleNo,
  }).returning();
  if (checkRuleNo && documentId) {
    await db.update(manualCheckRecord).set({ status: "issue_found", issueId: row.id, operator: a.name, checkedAt: nowIso() }).where(and(eq(manualCheckRecord.documentId, documentId), eq(manualCheckRecord.ruleNo, checkRuleNo)));
  }
  await logOp("人工新增问题", "issue", row.id, s(f, "description"));
  back(f, "已登记问题项");
}
export async function resolveReview(f: FormData) {
  const id = n(f, "id");
  const status = s(f, "status");
  const a = await getActor();
  await db.update(reviewItem).set({ status, resolvedBy: status === "pending" ? "" : a.name, resolvedAt: status === "pending" ? "" : nowIso(), note: s(f, "note") }).where(eq(reviewItem.id, id));
  await logOp(status === "verified" ? "复核项已核实" : status === "corrected" ? "复核项已修正" : "复核项撤销", "review_item", id, s(f, "note"));
  back(f);
}
export async function setManualCheck(f: FormData) {
  const documentId = n(f, "documentId");
  const ruleNo = s(f, "ruleNo");
  const status = s(f, "status");
  const a = await getActor();
  await db.update(manualCheckRecord).set({ status, operator: status === "unchecked" ? "" : a.name, checkedAt: status === "unchecked" ? "" : nowIso() }).where(and(eq(manualCheckRecord.documentId, documentId), eq(manualCheckRecord.ruleNo, ruleNo)));
  await logOp("人工检查登记", "document", documentId, `${ruleNo} → ${status}`);
  back(f);
}

export async function logPrintAction(scope: string, kinds: string) {
  await logOp("打印", "case", scope, `清单类型：${kinds}`);
}

// ---------- 文本文书与演示 ----------
export async function createTextDoc(f: FormData) {
  const caseId = n(f, "caseId");
  const title = s(f, "title") || "手工录入文书";
  const text = String(f.get("text") ?? "");
  if (!text.trim()) back(f, "请输入文书文字");
  const doc = await createTextDocument(caseId, title, text, n(f, "docTypeId") || null);
  back(`/documents/${doc.id}`, "文书已创建");
}

const fmtD = (d: Date) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
export async function loadDemo() {
  await ensureSeed();
  const a = await getActor();
  const now = nowIso();
  const base = new Date();
  base.setDate(base.getDate() - 1);
  const d1 = fmtD(base);
  const d2 = fmtD(new Date(base.getTime() + 86400000));
  const edd = fmtD(new Date(base.getTime() + 9 * 86400000));
  const edd2 = fmtD(new Date(base.getTime() + 11 * 86400000));
  const [row] = await db.insert(caseGroup).values({ caseCode: "TMP", patientName: "张小红", inpatientNo: "ZY20261201", department: "产房", bedNo: "12", admissionDate: d1, note: "演示病例：自造模拟数据，已注入已知错误", createdBy: a.name, createdAt: now, updatedAt: now }).returning();
  await db.update(caseGroup).set({ caseCode: `DEMO-${String(row.id).padStart(4, "0")}` }).where(eq(caseGroup.id, row.id));
  await db.insert(caseProfile).values({ caseId: row.id, ...DEMO_PROFILE, source: "manual", confirmedBy: a.name, confirmedAt: now, updatedAt: now });
  const types = await db.select().from(docType);
  for (const d of DEMO_DOCS) {
    const text = d.text.replaceAll("{D1}", d1).replaceAll("{D2}", d2).replaceAll("{EDD2}", edd2).replaceAll("{EDD}", edd);
    await createTextDocument(row.id, d.title, text, types.find((t) => t.code === d.code)?.id ?? null);
  }
  await runCase(row.id, "开始校对");
  back(`/cases/${row.id}`, "已载入演示病例并完成校对（缺少《体征单》将生成应有文书复核项）");
}
void max;
void problemType;
