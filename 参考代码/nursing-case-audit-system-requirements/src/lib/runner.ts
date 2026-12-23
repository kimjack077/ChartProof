import { db } from "@/db";
import {
  caseGroup, caseProfile, dictionary, docTemplate, docType, document, documentPage, expectedDocument, fieldValue, issue,
  manualCheckRecord, ocrBlock, problemType, reviewItem, rule, ruleRun, staff, task, templateField,
} from "@/db/schema";
import { and, asc, eq, inArray, ne } from "drizzle-orm";
import {
  extractFields, qualityReviews, runRules, type Block, type Ctx, type DictEntry, type EDoc, type ExpectedCfg, type Finding, type PageInfo, type RuleDef, type RuleResult,
} from "./engine";
import { getGeneral, getSettingRaw, getActor, logOp, nowIso } from "./core";
import { EXPECTED_CFG } from "./seed-data";

export const j = <T,>(s: string | null | undefined, def: T): T => {
  try {
    return s ? (JSON.parse(s) as T) : def;
  } catch {
    return def;
  }
};

export function rowToRuleDef(r: typeof rule.$inferSelect): RuleDef {
  return {
    ruleNo: r.ruleNo,
    name: r.name,
    docCodes: j<string[]>(r.docTypesJson, []),
    tier: r.tier as RuleDef["tier"],
    family: r.ruleFamily,
    severity: r.severity,
    requiresProfile: j<string[]>(r.requiresProfileJson, []),
    cond: j<any>(r.conditionJson, {}),
    message: r.messageTemplate,
    suggestion: r.suggestionTemplate,
    exceptions: j<string[]>(r.exceptionJson, []),
    enabled: r.enabled,
    version: r.version,
    confirmation: r.confirmationStatus,
    problemTypes: j<number[]>(r.problemTypesJson, []),
  };
}

export async function loadEngineData(caseId: number) {
  const [cs] = await db.select().from(caseGroup).where(eq(caseGroup.id, caseId));
  const docs = await db.select().from(document).where(and(eq(document.caseId, caseId), eq(document.isVoid, false))).orderBy(asc(document.id));
  const types = await db.select().from(docType);
  const docIds = docs.map((d) => d.id);
  const pages = docIds.length ? await db.select().from(documentPage).where(inArray(documentPage.documentId, docIds)).orderBy(asc(documentPage.pageIndex)) : [];
  const blocks = docIds.length ? await db.select().from(ocrBlock).where(inArray(ocrBlock.documentId, docIds)).orderBy(asc(ocrBlock.blockIndex)) : [];
  const pageIdx = new Map(pages.map((p) => [p.id, p.pageIndex]));
  const typeById = new Map(types.map((t) => [t.id, t]));
  const edocs: EDoc[] = docs.map((d) => {
    const t = d.docTypeId ? typeById.get(d.docTypeId) : undefined;
    const bs: Block[] = blocks
      .filter((b) => b.documentId === d.id)
      .sort((a, b) => (pageIdx.get(a.pageId) ?? 0) - (pageIdx.get(b.pageId) ?? 0) || a.blockIndex - b.blockIndex)
      .map((b) => ({
        id: b.id, pageId: b.pageId, pageIndex: pageIdx.get(b.pageId) ?? 1, docId: d.id, text: b.text, conf: b.confidence,
        bbox: j<number[] | null>(b.bboxJson, null), source: b.source, confirmed: !!b.confirmedBy || b.source !== "ai",
      }));
    return { id: d.id, code: t?.code ?? null, name: t?.name ?? "未分类", title: d.title, blocks: bs };
  });
  return { cs, docs, types, pages, blocks, edocs };
}

export async function runCase(caseId: number, why = "开始校对") {
  const actor = await getActor();
  const g = await getGeneral();
  const startedAt = nowIso();
  const [tk] = await db.insert(task).values({ caseId, taskType: "check", status: "running", startedAt, createdAt: startedAt }).returning();
  try {
    const { cs, docs, types, pages, edocs } = await loadEngineData(caseId);
    if (!cs) throw new Error("患者组不存在");
    const [prof] = await db.select().from(caseProfile).where(eq(caseProfile.caseId, caseId));
    const dictRows = await db.select().from(dictionary).where(eq(dictionary.enabled, true));
    const staffRows = await db.select().from(staff).where(eq(staff.enabled, true));
    const expectedRecords = await db.select().from(expectedDocument).where(eq(expectedDocument.caseId, caseId));
    const expectedCfg = await getSettingRaw<ExpectedCfg>("expected_docs", EXPECTED_CFG);
    const ruleRows = await db.select().from(rule);
    const rules = ruleRows.map(rowToRuleDef);
    const dict: DictEntry[] = dictRows.map((d) => ({ type: d.dictType, term: d.term, aliases: j<string[]>(d.aliasesJson, []), attrs: j<Record<string, any>>(d.attrsJson, {}), enabled: d.enabled }));
    const ctx: Ctx = {
      caseInfo: { patientName: cs.patientName, inpatientNo: cs.inpatientNo },
      profile: prof
        ? { deliveryMode: prof.deliveryMode, analgesia: prof.analgesia, critical: prof.critical, surgery: prof.surgery, newbornTransfer: prof.newbornTransfer, discharged: prof.discharged, fetusCount: prof.fetusCount }
        : null,
      docs: edocs,
      dict,
      staff: staffRows.map((s) => ({ name: s.name, staffNo: s.staffNo })),
      expectedCfg,
      expectedRecords: expectedRecords.map((e) => ({ docTypeCode: e.docTypeCode, status: e.status })),
      docTypes: types.map((t) => ({ code: t.code, name: t.name })),
      now: new Date(),
      minYear: g.minYear,
      minConf: g.minConfidence,
    };
    const results: RuleResult[] = runRules(ctx, rules);

    // 页面质量
    const pageInfos: PageInfo[] = pages.map((p) => {
      const d = docs.find((x) => x.id === p.documentId)!;
      const bs = edocs.find((x) => x.id === p.documentId)!.blocks.filter((b) => b.pageId === p.id);
      const confs = bs.map((b) => b.conf).filter((x): x is number => x != null);
      return { id: p.id, documentId: p.documentId, pageIndex: p.pageIndex, ocrStatus: p.ocrStatus, pipeline: p.pipeline, blockCount: bs.length, charCount: bs.reduce((a, b) => a + b.text.replace(/\s/g, "").length, 0), meanConf: confs.length ? confs.reduce((a, b) => a + b, 0) / confs.length : null, sourceType: d.sourceType };
    });
    const qual = qualityReviews(pageInfos, g.minConfidence);

    // 模板绑定与字段提取
    const tpls = await db.select().from(docTemplate).where(eq(docTemplate.status, "enabled"));
    const allFields = tpls.length ? await db.select().from(templateField).where(inArray(templateField.templateId, tpls.map((t) => t.id))) : [];

    const batch = `B${Date.now()}`;
    const now = nowIso();
    const problemTypes = await db.select().from(problemType);
    const ptName = (no: number) => {
      const p = problemTypes.find((x) => x.id === no);
      return p ? `#${p.id} ${p.name}` : `#${no}`;
    };

    await db.transaction(async (tx) => {
      // 保留的人工处理标记（按指纹）
      const oldIssues = await tx.select().from(issue).where(and(eq(issue.caseId, caseId), eq(issue.source, "rule")));
      const oldReviews = await tx.select().from(reviewItem).where(and(eq(reviewItem.caseId, caseId), ne(reviewItem.source, "ai")));
      const keepIssue = new Map(oldIssues.map((i) => [i.fingerprint, i]));
      const keepReview = new Map(oldReviews.map((i) => [i.fingerprint, i]));
      if (oldIssues.length) await tx.delete(issue).where(and(eq(issue.caseId, caseId), eq(issue.source, "rule")));
      if (oldReviews.length) await tx.delete(reviewItem).where(and(eq(reviewItem.caseId, caseId), ne(reviewItem.source, "ai")));
      await tx.delete(ruleRun).where(eq(ruleRun.caseId, caseId));

      const errorByDoc = new Map<number, string[]>();
      const fp = (ruleNo: string, f: Finding, kind: string) => `${kind}|${ruleNo}|${f.docId ?? 0}|${f.text.slice(0, 50)}|${f.description.slice(0, 50)}`;

      for (const res of results) {
        const r = res.rule;
        await tx.insert(ruleRun).values({
          caseId, ruleNo: r.ruleNo, ruleVersion: r.version, status: res.status, reason: res.reason,
          outputJson: JSON.stringify({ hits: res.hits.length, reviews: res.reviews.length }), runBatchId: batch, runAt: now,
        });
        if (res.status === "error")
          for (const d of edocs) if (r.docCodes.includes("*") || (d.code && r.docCodes.includes(d.code))) errorByDoc.set(d.id, [...(errorByDoc.get(d.id) ?? []), r.ruleNo]);
        for (const f of res.hits) {
          const doc = edocs.find((d) => d.id === f.docId);
          const pts = r.problemTypes;
          const pt = pts.find((n) => problemTypes.find((p) => p.id === n)?.docCode === doc?.code) ?? pts[0];
          const key = fp(r.ruleNo, f, "I");
          const old = keepIssue.get(key);
          await tx.insert(issue).values({
            caseId, documentId: f.docId, pageId: f.pageId ?? null, blockId: f.blockId ?? null, ruleNo: r.ruleNo, ruleVersion: r.version,
            problemType: pt ? ptName(pt) : "", severity: r.severity, source: "rule", relatedDocumentId: f.relatedDocId ?? null, relatedPageId: f.relatedPageId ?? null,
            relatedText: f.relatedText ?? "", bboxJson: f.bbox ? JSON.stringify(f.bbox) : "", originalText: f.text, description: f.description,
            suggestion: f.suggestion ?? r.suggestion, confirmationStatus: r.confirmation, fingerprint: key, createdAt: old?.createdAt ?? now,
            status: old?.status ?? "pending", handledBy: old?.handledBy ?? "", handledAt: old?.handledAt ?? "", remark: old?.remark ?? "",
          });
        }
        for (const f of res.reviews) {
          const key = fp(r.ruleNo, f, "R");
          const old = keepReview.get(key);
          const source = f.reason === "expected_doc" ? "expected_doc" : f.reason === "quality" ? "quality" : r.tier === "L2" ? "l2" : "rule";
          await tx.insert(reviewItem).values({
            caseId, documentId: f.docId, pageId: f.pageId ?? null, blockId: f.blockId ?? null, ruleNo: r.ruleNo, source,
            reasonType: f.expectedCode ? `expected_doc:${f.expectedCode}` : (f.reason ?? "rule"), evidenceText: f.text, bboxJson: f.bbox ? JSON.stringify(f.bbox) : "",
            description: f.description, suggestedAction: f.reason === "expected_doc" ? "确认是未导出还是未建立：未建立请点“确认未建立”，不适用请点“不适用”" : r.tier === "L2" ? r.suggestion : "对照原图核对该处记录；修正识别文字后可重跑规则",
            fingerprint: key, status: old?.status ?? "pending", resolvedBy: old?.resolvedBy ?? "", resolvedAt: old?.resolvedAt ?? "", note: old?.note ?? "", createdAt: old?.createdAt ?? now, confirmationStatus: r.confirmation,
          });
        }
      }

      // 识别质量复核项
      for (const q of qual) {
        const f: Finding = { docId: q.documentId, pageId: q.pageId, text: q.text, description: q.description };
        const key = `Q|${q.pageId}|${q.description.slice(0, 40)}`;
        const old = keepReview.get(key);
        await tx.insert(reviewItem).values({
          caseId, documentId: q.documentId, pageId: q.pageId, ruleNo: "", source: "quality", reasonType: "quality", evidenceText: f.text,
          description: q.description, suggestedAction: q.action, fingerprint: key, status: old?.status ?? "pending", resolvedBy: old?.resolvedBy ?? "", resolvedAt: old?.resolvedAt ?? "", note: old?.note ?? "", createdAt: old?.createdAt ?? now, confirmationStatus: "临时值",
        });
      }

      // 文书：模板绑定、字段、状态
      for (const d of docs) {
        const ed = edocs.find((x) => x.id === d.id)!;
        const tpl = d.docTypeId ? tpls.find((t) => t.docTypeId === d.docTypeId) : undefined;
        const noTemplate = !!d.docTypeId && !tpl;
        const unknownType = !d.docTypeId;
        const totalChars = ed.blocks.reduce((a, b) => a + b.text.replace(/\s/g, "").length, 0);
        let unusable = "";
        if (unknownType) unusable = "文书类型未知（无法套用任何规则），请指定文书类型";
        else if (totalChars === 0) unusable = "没有获得可用文字（本机 OCR 无结果/空白页），请手工录入文字或重新导入";
        if (noTemplate) {
          const key = `T|${d.id}|notemplate`;
          const old = keepReview.get(key);
          await tx.insert(reviewItem).values({ caseId, documentId: d.id, ruleNo: "", source: "rule", reasonType: "no_template", evidenceText: ed.name, description: `《${ed.name}》没有启用的模板，字段类规则未执行（仅执行全文类规则）`, suggestedAction: "在“文书类型与模板”中为该类型创建并启用模板后重新校对", fingerprint: key, status: old?.status ?? "pending", resolvedBy: old?.resolvedBy ?? "", resolvedAt: old?.resolvedAt ?? "", createdAt: now, confirmationStatus: "待科室确认" });
        }
        // 字段
        await tx.delete(fieldValue).where(and(eq(fieldValue.documentId, d.id), eq(fieldValue.source, "auto")));
        if (tpl) {
          const fs_ = allFields.filter((f) => f.templateId === tpl.id).map((f) => ({ id: f.id, code: f.fieldCode, name: f.name, anchor: f.anchor, regex: f.regex, minConfidence: f.minConfidence, required: f.required }));
          const ex = extractFields(ed, fs_);
          const manual = await tx.select().from(fieldValue).where(and(eq(fieldValue.documentId, d.id), ne(fieldValue.source, "auto")));
          const manualCodes = new Set(manual.map((m) => m.fieldCode));
          const vals = ex.filter((e) => !manualCodes.has(e.def.code)).map((e) => ({ documentId: d.id, templateFieldId: e.def.id, fieldCode: e.def.code, fieldName: e.def.name, rawText: e.raw, normalizedValue: e.raw, confidence: e.block?.conf ?? null, blockId: e.block?.id ?? null, qualityOk: e.qualityOk, source: "auto" }));
          if (vals.length) await tx.insert(fieldValue).values(vals);
        }
        const state = { ran: true, unusable, noTemplate, errorRules: errorByDoc.get(d.id) ?? [], ranAt: now };
        await tx.update(document).set({ templateId: tpl?.id ?? null, templateVersion: tpl?.version ?? null, status: "待处理", checkStateJson: JSON.stringify(state), diagnosisNote: unusable, updatedAt: now }).where(eq(document.id, d.id));
        // 人工检查清单记录
        const l3 = rules.filter((r) => r.enabled && (r.tier === "L3" || r.cond.type === "checklist") && (r.docCodes.includes("*") || (ed.code && r.docCodes.includes(ed.code))));
        const have = await tx.select().from(manualCheckRecord).where(eq(manualCheckRecord.documentId, d.id));
        const haveNo = new Set(have.map((h) => h.ruleNo));
        const add = l3.filter((r) => !haveNo.has(r.ruleNo)).map((r) => ({ documentId: d.id, ruleNo: r.ruleNo }));
        if (add.length) await tx.insert(manualCheckRecord).values(add);
      }
    });
    await db.update(task).set({ status: "done", progress: 100, finishedAt: nowIso() }).where(eq(task.id, tk.id));
    await logOp(why, "case", caseId, `患者组 ${cs.caseCode}：执行 ${results.length} 条规则，命中 ${results.reduce((a, r) => a + r.hits.length, 0)} 项问题`);
  } catch (e) {
    await db.update(task).set({ status: "failed", errorMessage: (e as Error).message, finishedAt: nowIso() }).where(eq(task.id, tk.id));
    await db.update(document).set({ status: "校对失败", diagnosisNote: (e as Error).message }).where(eq(document.caseId, caseId));
    await logOp(why, "case", caseId, (e as Error).message, "失败");
    throw e;
  }
  void actor;
}
