import { db } from "@/db";
import {
  caseGroups,
  caseProfiles,
  dictionaries,
  documentPages,
  documents,
  expectedDocConfigs,
  expectedDocuments,
  fieldValues,
  issues,
  manualCheckRecords,
  ocrBlocks,
  operationLogs,
  problemTypes,
  reviewItems,
  ruleRuns,
  rules,
  staffRoster,
} from "@/db/schema";
import { and, eq, inArray } from "drizzle-orm";
import { CONCLUSION_SEVERITY_ORDER, DEFAULT_WINDOWS_USER, nowIso } from "./constants";

interface TimeRecord {
  minutes: number;
  label: string;
}

function parseTimePointsFromText(text: string): TimeRecord[] {
  const regex = /(\d{1,2})[:：](\d{2})/g;
  const results: TimeRecord[] = [];
  let match: RegExpExecArray | null;
  while ((match = regex.exec(text)) !== null) {
    const hh = Number(match[1]);
    const mm = Number(match[2]);
    if (hh >= 0 && hh <= 23 && mm >= 0 && mm <= 59) {
      results.push({ minutes: hh * 60 + mm, label: `${String(hh).padStart(2, "0")}:${String(mm).padStart(2, "0")}` });
    }
  }
  return results;
}

function parseOrderFrequency(
  orderText: string,
  freqDict: Array<{ term: string; aliases: string[]; intervalMinutes: number; timesPerDay: number }>
): { matchedTerm: string; intervalMinutes: number; timesPerDay: number } | null {
  const lower = orderText.toLowerCase();
  for (const item of freqDict) {
    const candidates = [item.term, ...item.aliases].map((s) => s.toLowerCase());
    if (candidates.some((c) => lower.includes(c))) {
      return {
        matchedTerm: item.term,
        intervalMinutes: item.intervalMinutes,
        timesPerDay: item.timesPerDay,
      };
    }
  }
  return null;
}

export async function runCaseProofread(caseId: number, operatorName = "本机操作人"): Promise<{
  caseConclusion: string;
  issueCount: number;
  reviewCount: number;
  manualTotal: number;
}> {
  const ts = nowIso();
  const batchId = `RUN-${Date.now()}`;

  const [caseGroup] = await db.select().from(caseGroups).where(eq(caseGroups.id, caseId));
  if (!caseGroup) {
    throw new Error("患者组不存在");
  }

  const [profile] = await db.select().from(caseProfiles).where(eq(caseProfiles.caseId, caseId));
  const allDocs = await db
    .select()
    .from(documents)
    .where(and(eq(documents.caseId, caseId), eq(documents.isVoid, false)));

  const allRules = await db.select().from(rules).where(eq(rules.enabled, true));
  const allProblemTypes = await db.select().from(problemTypes);
  const ptMap = new Map(allProblemTypes.map((p) => [p.seqNo, p.name]));

  const allDicts = await db.select().from(dictionaries).where(eq(dictionaries.enabled, true));
  const staffList = await db.select().from(staffRoster).where(eq(staffRoster.enabled, true));

  const freqDict = allDicts
    .filter((d) => d.dictType === "频次代码")
    .map((d) => ({
      term: d.term,
      aliases: d.aliasesJson ?? [],
      intervalMinutes: Number((d.attrsJson as Record<string, unknown>)?.intervalMinutes ?? 0),
      timesPerDay: Number((d.attrsJson as Record<string, unknown>)?.timesPerDay ?? 0),
    }));

  // Preserve previous manual marks on rule-generated issues (Section 4.5)
  const existingRuleIssues = await db
    .select()
    .from(issues)
    .where(and(eq(issues.caseId, caseId), eq(issues.source, "rule"), eq(issues.isVoid, false)));
  const preservedStatusMap = new Map<string, { status: string; handledBy: string; handledAt: string; remark: string }>();
  for (const iss of existingRuleIssues) {
    if (iss.status !== "pending" || iss.remark) {
      preservedStatusMap.set(`${iss.documentId}::${iss.ruleNo}`, {
        status: iss.status,
        handledBy: iss.handledBy,
        handledAt: iss.handledAt,
        remark: iss.remark,
      });
    }
  }

  // Clear previous rule-generated runs, rule issues, non-resolved rule/l2/quality/expected reviews
  await db.delete(ruleRuns).where(eq(ruleRuns.caseId, caseId));
  await db.delete(issues).where(and(eq(issues.caseId, caseId), eq(issues.source, "rule")));
  await db
    .delete(reviewItems)
    .where(and(eq(reviewItems.caseId, caseId), inArray(reviewItems.source, ["quality", "rule", "l2", "expected_doc"])));

  // Gather pages, blocks, fields for all docs in case
  const docDataMap = new Map<
    number,
    {
      doc: typeof allDocs[number];
      pages: Array<typeof documentPages.$inferSelect>;
      blocks: Array<typeof ocrBlocks.$inferSelect>;
      fields: Array<typeof fieldValues.$inferSelect>;
      fullText: string;
    }
  >();

  for (const doc of allDocs) {
    const pages = await db.select().from(documentPages).where(eq(documentPages.documentId, doc.id));
    const pageIds = pages.map((p) => p.id);
    const blocks =
      pageIds.length > 0 ? await db.select().from(ocrBlocks).where(inArray(ocrBlocks.pageId, pageIds)) : [];
    const fields = await db.select().from(fieldValues).where(eq(fieldValues.documentId, doc.id));
    const fullText = blocks.map((b) => b.text).join("\n") || pages.map((p) => p.rawText).join("\n");
    docDataMap.set(doc.id, { doc, pages, blocks, fields, fullText });
  }

  // Helper to insert rule issue with preservation
  async function emitIssue(params: {
    documentId: number;
    pageId?: number | null;
    pageIndex?: number;
    ruleNo: string;
    ruleVersion: string;
    problemTypeNums: number[];
    severity: string;
    relatedDocumentId?: number | null;
    relatedDocName?: string;
    bbox?: number[];
    originalText: string;
    description: string;
    suggestion: string;
    confidenceMeta?: string;
    confirmationStatus: string;
  }) {
    const ptLabels = params.problemTypeNums
      .map((num) => (ptMap.get(num) ? `#${num} ${ptMap.get(num)}` : `#${num}`))
      .join("；");
    const preserved = preservedStatusMap.get(`${params.documentId}::${params.ruleNo}`);
    await db.insert(issues).values({
      caseId,
      documentId: params.documentId,
      pageId: params.pageId ?? null,
      pageIndex: params.pageIndex ?? 1,
      ruleNo: params.ruleNo,
      ruleVersion: params.ruleVersion,
      problemType: ptLabels || "未归类",
      severity: params.severity,
      source: "rule",
      relatedDocumentId: params.relatedDocumentId ?? null,
      relatedDocName: params.relatedDocName ?? "",
      bboxJson: params.bbox ?? [],
      originalText: params.originalText,
      description: params.description,
      suggestion: params.suggestion,
      confidenceMeta: params.confidenceMeta ?? "",
      confirmationStatus: params.confirmationStatus,
      status: preserved?.status ?? "pending",
      handledBy: preserved?.handledBy ?? "",
      handledAt: preserved?.handledAt ?? "",
      remark: preserved?.remark ?? "",
      createdAt: ts,
      isVoid: false,
    });
  }

  async function emitReview(params: {
    documentId: number | null;
    pageId?: number | null;
    pageIndex?: number;
    ruleNo: string;
    source: "quality" | "rule" | "l2" | "expected_doc" | "ai";
    reasonType: string;
    evidenceText: string;
    bbox?: number[];
    description: string;
    suggestedAction: string;
  }) {
    await db.insert(reviewItems).values({
      caseId,
      documentId: params.documentId,
      pageId: params.pageId ?? null,
      pageIndex: params.pageIndex ?? 1,
      ruleNo: params.ruleNo,
      source: params.source,
      reasonType: params.reasonType,
      evidenceText: params.evidenceText,
      bboxJson: params.bbox ?? [],
      description: params.description,
      suggestedAction: params.suggestedAction,
      status: "pending",
    });
  }

  // Find order doc in this case for order_frequency rules
  const orderDocEntry = Array.from(docDataMap.values()).find((d) => d.doc.docTypeName === "医嘱单");

  // 1. Evaluate per-document rules
  for (const [docId, data] of docDataMap.entries()) {
    const { doc, pages, blocks, fields, fullText } = data;
    const firstPage = pages[0];

    // Update doc status to 校对中 briefly
    await db.update(documents).set({ status: "校对中", updatedAt: ts }).where(eq(documents.id, docId));

    // Unknown doc type or unreadable pages check (Section 4.4)
    if (doc.docTypeName === "未分类" && !fullText.trim()) {
      await db
        .update(documents)
        .set({ status: "待处理", conclusion: "无法校对", failureReason: "文书类型未知且未获得有效识别文字", updatedAt: ts })
        .where(eq(documents.id, docId));
      continue;
    }

    // Quality Gate: Check low-confidence OCR blocks / unconfirmed AI blocks (FR-10, FR-25)
    for (const blk of blocks) {
      if (blk.source === "ai" && !blk.correctedBy) {
        const pg = pages.find((p) => p.id === blk.pageId);
        await emitReview({
          documentId: docId,
          pageId: blk.pageId,
          pageIndex: pg?.pageIndex ?? 1,
          ruleNo: "QUALITY-AI",
          source: "quality",
          reasonType: "AI识别待核对",
          evidenceText: blk.text,
          bbox: blk.bboxJson,
          description: `AI多模态识别内容尚未经人工确认：“${blk.text}”`,
          suggestedAction: "在原图旁核对并确认或修正文字块后重跑规则",
        });
      } else if (blk.confidence < 0.85) {
        const pg = pages.find((p) => p.id === blk.pageId);
        await emitReview({
          documentId: docId,
          pageId: blk.pageId,
          pageIndex: pg?.pageIndex ?? 1,
          ruleNo: "QUALITY-CONF",
          source: "quality",
          reasonType: "低置信度字段（临时门槛0.85）",
          evidenceText: blk.text,
          bbox: blk.bboxJson,
          description: `识别置信度 ${(blk.confidence * 100).toFixed(1)}% 低于临时门槛 85%：${blk.text}`,
          suggestedAction: "对照原图核对文字或曲线读数，必要时进行人工校正",
        });
      }
    }

    // Patient identity check (FR-02): if header name/inpatientNo differs from caseGroup -> 疑似非本患者文书
    if (caseGroup.patientName) {
      const nameBlock = blocks.find((b) => b.fieldCode === "patient_name" || b.text.startsWith("姓名："));
      if (nameBlock && !nameBlock.text.includes(caseGroup.patientName)) {
        await emitReview({
          documentId: docId,
          pageId: nameBlock.pageId,
          pageIndex: 1,
          ruleNo: "IDENTITY-CHECK",
          source: "rule",
          reasonType: "疑似非本患者文书",
          evidenceText: nameBlock.text,
          bbox: nameBlock.bboxJson,
          description: `文书表头【${nameBlock.text}】与患者组登记姓名【${caseGroup.patientName}】不一致`,
          suggestedAction: "核对原图患者信息，若误归组请拆分或调整患者组",
        });
      }
    }

    // No template review hint (Section 4.4 / FR-20)
    if (doc.docTypeName !== "未分类" && !doc.templateId) {
      await emitReview({
        documentId: docId,
        pageId: firstPage?.id ?? null,
        pageIndex: 1,
        ruleNo: "TEMPLATE-MISSING",
        source: "rule",
        reasonType: "文书类型已知但缺少模板",
        evidenceText: doc.docTypeName,
        description: `《${doc.docTypeName}》尚无启用模板，字段类规则已跳过，仅执行全文类规则`,
        suggestedAction: "前往【模板与字段】为该文书建立启用模板后重新校对",
      });
    }

    // Evaluate all enabled rules applicable to this docType
    for (const rule of allRules) {
      const applies =
        rule.docTypesJson.includes("*") || rule.docTypesJson.includes(doc.docTypeName);
      if (!applies) continue;

      // L3 rules -> Manual Check Records (FR-49)
      if (rule.tier === "L3") {
        await db.insert(ruleRuns).values({
          documentId: docId,
          caseId,
          ruleNo: rule.ruleNo,
          ruleVersion: rule.version,
          status: "manual_only",
          reason: "L3规则仅列入人工检查清单，不自动判定",
          runBatchId: batchId,
          runAt: ts,
        });

        const existingCheck = await db
          .select()
          .from(manualCheckRecords)
          .where(and(eq(manualCheckRecords.documentId, docId), eq(manualCheckRecords.ruleNo, rule.ruleNo)));
        if (existingCheck.length === 0) {
          const ptLabels = rule.problemTypesJson
            .map((num) => (ptMap.get(num) ? `#${num} ${ptMap.get(num)}` : `#${num}`))
            .join("；");
          await db.insert(manualCheckRecords).values({
            caseId,
            documentId: docId,
            ruleNo: rule.ruleNo,
            ruleName: rule.name,
            problemType: ptLabels,
            status: "unchecked",
          });
        }
        continue;
      }

      // Skip expected_doc rule here (handled at case level)
      if (rule.ruleFamily === "应有文书") {
        continue;
      }

      // Check field confidence gate helper
      const getField = (code: string) => fields.find((f) => f.fieldCode === code);
      const getBlock = (code: string) => blocks.find((b) => b.fieldCode === code);

      let runStatus: "hit" | "miss" | "skipped" | "needs_review" | "hint" | "error" = "miss";
      let runReason = "条件未触发或记录完整";

      try {
        // --- Rule-specific deterministic implementations ---
        if (rule.ruleNo === "R-ALL-01") {
          const yearMatches = fullText.match(/(?:19|20)\d{2}(?=[-/.年])/g) ?? [];
          const badYear = yearMatches.find((y) => {
            const num = Number(y);
            return num < 2020 || num > new Date().getFullYear() + 1;
          });
          if (badYear) {
            runStatus = "hit";
            runReason = `检测到异常年份：${badYear}`;
            const blk = blocks.find((b) => b.text.includes(badYear));
            await emitIssue({
              documentId: docId,
              pageId: blk?.pageId ?? firstPage?.id,
              ruleNo: rule.ruleNo,
              ruleVersion: rule.version,
              problemTypeNums: rule.problemTypesJson,
              severity: rule.severity,
              bbox: blk?.bboxJson ?? [],
              originalText: blk?.text ?? badYear,
              description: rule.messageTemplate.replace("{evidence}", badYear),
              suggestion: rule.suggestionTemplate,
              confirmationStatus: rule.confirmationStatus,
            });
          }
        } else if (rule.ruleNo === "R-TW-01") {
          const f = getField("admission_vitals");
          if (!f) {
            runStatus = "skipped";
            runReason = "未提取到入院生命体征字段";
          } else if (!f.qualityOk) {
            runStatus = "needs_review";
            runReason = "生命体征字段置信度低于门槛";
          } else {
            const txt = f.normalizedValue;
            const hasAll = /T/i.test(txt) && /P/i.test(txt) && /R/i.test(txt) && /Bp/i.test(txt);
            if (!hasAll) {
              runStatus = "hit";
              runReason = "入院生命体征 T/P/R/Bp 不齐全";
              await emitIssue({
                documentId: docId,
                pageId: f.pageId,
                ruleNo: rule.ruleNo,
                ruleVersion: rule.version,
                problemTypeNums: rule.problemTypesJson,
                severity: rule.severity,
                bbox: f.bboxJson,
                originalText: f.rawText,
                description: rule.messageTemplate.replace("{evidence}", f.rawText || "字段为空"),
                suggestion: rule.suggestionTemplate,
                confidenceMeta: `置信度 ${(f.confidence * 100).toFixed(0)}%`,
                confirmationStatus: rule.confirmationStatus,
              });
            }
          }
        } else if (rule.ruleNo === "R-TW-02") {
          const f = getField("stool_record");
          if (!f) {
            runStatus = "skipped";
            runReason = "未找到大便记录字段";
          } else if (!f.qualityOk) {
            runStatus = "needs_review";
            runReason = "大便记录置信度不足";
          } else {
            const val = f.normalizedValue;
            const isZero = /^0次?$/.test(val);
            const hasPair = (val.includes("次") && (val.includes("g") || val.includes("ml") || val.includes("/"))) && !val.includes("未记录大便量");
            if (!isZero && val && !hasPair) {
              runStatus = "hit";
              runReason = "大便次数与量未成对记录";
              await emitIssue({
                documentId: docId,
                pageId: f.pageId,
                ruleNo: rule.ruleNo,
                ruleVersion: rule.version,
                problemTypeNums: rule.problemTypesJson,
                severity: rule.severity,
                bbox: f.bboxJson,
                originalText: f.rawText,
                description: rule.messageTemplate.replace("{evidence}", f.rawText),
                suggestion: rule.suggestionTemplate,
                confidenceMeta: `置信度 ${(f.confidence * 100).toFixed(0)}%`,
                confirmationStatus: rule.confirmationStatus,
              });
            }
          }
        } else if (rule.ruleNo === "R-TW-03" || rule.ruleNo === "R-TW-04") {
          const f = getField("pain_assessment");
          if (!f) {
            runStatus = "skipped";
            runReason = "缺少疼痛评估字段";
          } else {
            const val = f.normalizedValue;
            if (rule.ruleNo === "R-TW-03") {
              const missingPoints: string[] = [];
              if (!val.includes("入院")) missingPoints.push("入院");
              if (profile?.deliveryMode && !val.includes("分娩")) missingPoints.push("分娩");
              if (!val.includes("产后2")) missingPoints.push("产后2小时");
              if (missingPoints.length > 0) {
                runStatus = "hit";
                runReason = `缺少疼痛评估时点：${missingPoints.join("、")}`;
                await emitIssue({
                  documentId: docId,
                  pageId: f.pageId,
                  ruleNo: rule.ruleNo,
                  ruleVersion: rule.version,
                  problemTypeNums: rule.problemTypesJson,
                  severity: rule.severity,
                  bbox: f.bboxJson,
                  originalText: f.rawText || "（空）",
                  description: rule.messageTemplate.replace("{evidence}", `缺少 ${missingPoints.join("、")}`),
                  suggestion: rule.suggestionTemplate,
                  confirmationStatus: rule.confirmationStatus,
                });
              }
            } else {
              const scoreMatch = val.match(/(\d+)\s*分/);
              if (scoreMatch && Number(scoreMatch[1]) >= 4 && !val.includes("复评")) {
                runStatus = "hit";
                runReason = `疼痛评分 ${scoreMatch[1]} 分未见复评记录`;
                await emitIssue({
                  documentId: docId,
                  pageId: f.pageId,
                  ruleNo: rule.ruleNo,
                  ruleVersion: rule.version,
                  problemTypeNums: rule.problemTypesJson,
                  severity: rule.severity,
                  bbox: f.bboxJson,
                  originalText: f.rawText,
                  description: rule.messageTemplate.replace("{evidence}", f.rawText),
                  suggestion: rule.suggestionTemplate,
                  confirmationStatus: rule.confirmationStatus,
                });
              }
            }
          }
        } else if (rule.ruleNo === "R-TW-05") {
          if (!profile || (!profile.analgesia && !profile.surgery)) {
            runStatus = "skipped";
            runReason = "病例概况非无痛分娩且无手术，跳过";
          } else {
            const f = getField("temp_records");
            if (!f || !f.normalizedValue) {
              runStatus = "hit";
              runReason = "无痛/术后缺少2小时体温监测记录";
              await emitIssue({
                documentId: docId,
                pageId: firstPage?.id,
                ruleNo: rule.ruleNo,
                ruleVersion: rule.version,
                problemTypeNums: rule.problemTypesJson,
                severity: rule.severity,
                bbox: f?.bboxJson ?? [],
                originalText: f?.rawText || "无记录",
                description: rule.messageTemplate.replace("{evidence}", "无痛/术后体温监测记录缺失"),
                suggestion: rule.suggestionTemplate,
                confirmationStatus: rule.confirmationStatus,
              });
            }
          }
        } else if (rule.ruleNo === "R-TW-06") {
          const f = getField("weight");
          if (!f) {
            runStatus = "skipped";
            runReason = "未定义或提取到体重字段";
          } else if (!f.normalizedValue || f.normalizedValue === "（空）") {
            runStatus = "hit";
            runReason = "体重字段为空且未标注卧床";
            await emitIssue({
              documentId: docId,
              pageId: f.pageId,
              ruleNo: rule.ruleNo,
              ruleVersion: rule.version,
              problemTypeNums: rule.problemTypesJson,
              severity: rule.severity,
              bbox: f.bboxJson,
              originalText: f.rawText || "（空）",
              description: rule.messageTemplate.replace("{evidence}", "体重为空"),
              suggestion: rule.suggestionTemplate,
              confirmationStatus: rule.confirmationStatus,
            });
          }
        } else if (rule.ruleNo === "R-YZ-01") {
          const sig = getField("signature_region");
          const sigBlk = getBlock("signature_region");
          const tempOrderTxt = getField("temp_orders")?.normalizedValue ?? fullText;
          if (tempOrderTxt.includes("临时") || tempOrderTxt.includes("临嘱")) {
            if (!sig || !sig.normalizedValue || sig.normalizedValue.includes("空")) {
              if (sigBlk && sigBlk.confidence < 0.70) {
                runStatus = "needs_review";
                runReason = "签名区域图像判读不确定，转人工复核";
                await emitReview({
                  documentId: docId,
                  pageId: sigBlk.pageId,
                  ruleNo: rule.ruleNo,
                  source: "rule",
                  reasonType: "签名区域判空不确定",
                  evidenceText: sigBlk.text,
                  bbox: sigBlk.bboxJson,
                  description: "临时医嘱护士签名区域识别置信度低，请对照原图确认是否已签字",
                  suggestedAction: "查看原图签名区域，确认未签字后可回HIS补签",
                });
              } else {
                runStatus = "hit";
                runReason = "有效临时医嘱缺少护士执行签名";
                await emitIssue({
                  documentId: docId,
                  pageId: sig?.pageId ?? firstPage?.id,
                  ruleNo: rule.ruleNo,
                  ruleVersion: rule.version,
                  problemTypeNums: rule.problemTypesJson,
                  severity: rule.severity,
                  bbox: sig?.bboxJson ?? sigBlk?.bboxJson ?? [],
                  originalText: sig?.rawText || "签名区域为空",
                  description: rule.messageTemplate.replace("{evidence}", "临时医嘱护士签名栏为空"),
                  suggestion: rule.suggestionTemplate,
                  confirmationStatus: rule.confirmationStatus,
                });
              }
            }
          } else {
            runStatus = "skipped";
            runReason = "未检测到临时医嘱";
          }
        } else if (rule.ruleNo === "R-YZ-02") {
          const st = getField("order_status");
          if (st && (st.normalizedValue.includes("未接") || st.normalizedValue.includes("未执行"))) {
            runStatus = "hit";
            runReason = `医嘱状态异常：${st.normalizedValue}`;
            await emitIssue({
              documentId: docId,
              pageId: st.pageId,
              ruleNo: rule.ruleNo,
              ruleVersion: rule.version,
              problemTypeNums: rule.problemTypesJson,
              severity: rule.severity,
              bbox: st.bboxJson,
              originalText: st.rawText,
              description: rule.messageTemplate.replace("{evidence}", st.rawText),
              suggestion: rule.suggestionTemplate,
              confirmationStatus: rule.confirmationStatus,
            });
          }
        } else if (rule.ruleNo === "R-YZ-03") {
          if (fullText.includes("新生儿") || fullText.includes("护婴")) {
            runStatus = "hint";
            runReason = "L2新生儿医嘱归属提示";
            await emitReview({
              documentId: docId,
              pageId: firstPage?.id,
              ruleNo: rule.ruleNo,
              source: "l2",
              reasonType: "L2辅助提示（母婴医嘱归属）",
              evidenceText: "包含新生儿相关医嘱",
              description: rule.messageTemplate.replace("{evidence}", "医嘱单含新生儿相关条目"),
              suggestedAction: rule.suggestionTemplate,
            });
          }
        } else if (rule.ruleNo === "R-FM-01") {
          const med = getField("medication_usage");
          const drugDict = allDicts.find((d) => d.dictType === "药名与途径" && d.term === "卡孕栓");
          if (!drugDict) {
            runStatus = "skipped";
            runReason = "词典中未配置“卡孕栓”允许途径，按规则跳过";
          } else if (med && med.normalizedValue.includes("卡孕栓")) {
            const allowedRoutes = ((drugDict.attrsJson as Record<string, unknown>)?.allowedRoutes as string[]) ?? [];
            const hasValidRoute = allowedRoutes.some((rt) => med.normalizedValue.includes(rt));
            if (!hasValidRoute) {
              runStatus = "hit";
              runReason = `卡孕栓给药途径不在允许词典(${allowedRoutes.join("、")})中`;
              await emitIssue({
                documentId: docId,
                pageId: med.pageId,
                ruleNo: rule.ruleNo,
                ruleVersion: rule.version,
                problemTypeNums: rule.problemTypesJson,
                severity: rule.severity,
                bbox: med.bboxJson,
                originalText: med.rawText,
                description: rule.messageTemplate.replace("{evidence}", med.rawText),
                suggestion: rule.suggestionTemplate,
                confidenceMeta: `置信度 ${(med.confidence * 100).toFixed(0)}%`,
                confirmationStatus: rule.confirmationStatus,
              });
            }
          } else {
            runStatus = "skipped";
            runReason = "分娩单未识别到卡孕栓用药记录";
          }
        } else if (rule.ruleNo === "R-XSE-01") {
          const a1 = getField("apgar_1");
          const a5 = getField("apgar_5");
          const a10 = getField("apgar_10");
          const missing: string[] = [];
          if (!a1?.normalizedValue) missing.push("1分钟");
          if (!a5?.normalizedValue) missing.push("5分钟");
          if (!a10?.normalizedValue) missing.push("10分钟");
          if (missing.length > 0) {
            runStatus = "hit";
            runReason = `缺少 ${missing.join("、")} Apgar评分`;
            const targetF = a5 ?? a1 ?? a10;
            await emitIssue({
              documentId: docId,
              pageId: targetF?.pageId ?? firstPage?.id,
              ruleNo: rule.ruleNo,
              ruleVersion: rule.version,
              problemTypeNums: rule.problemTypesJson,
              severity: rule.severity,
              bbox: targetF?.bboxJson ?? [],
              originalText: targetF?.rawText || "（评分栏为空）",
              description: rule.messageTemplate.replace("{evidence}", `缺少 ${missing.join("、")} 评分`),
              suggestion: rule.suggestionTemplate,
              confirmationStatus: rule.confirmationStatus,
            });
          }
        } else if (rule.ruleNo === "R-DC-03") {
          // Order frequency check for fetal heart (FR-48)
          const fhField = getField("fetal_heart_records");
          const orderText = orderDocEntry?.fullText ?? "";
          const matchingOrderLine = orderText
            .split("\n")
            .find((ln) => ln.includes("胎心监测") || ln.includes("胎心监护"));
          if (!matchingOrderLine) {
            runStatus = "skipped";
            runReason = "医嘱单未见胎心监测频次医嘱，交由固定阈值规则 R-DC-01";
          } else {
            const parsedFreq = parseOrderFrequency(matchingOrderLine, freqDict);
            if (!parsedFreq || parsedFreq.intervalMinutes <= 0) {
              runStatus = "needs_review";
              runReason = "医嘱频次无法解析，转人工复核";
              await emitReview({
                documentId: docId,
                pageId: firstPage?.id,
                ruleNo: rule.ruleNo,
                source: "rule",
                reasonType: "医嘱频次无法解析",
                evidenceText: matchingOrderLine,
                description: `发现胎心监测医嘱【${matchingOrderLine}】，但频次代码未能自动解析`,
                suggestedAction: "请人工核对医嘱频次并在词典中补充频次代码",
              });
            } else if (fhField) {
              const pts = parseTimePointsFromText(fhField.normalizedValue);
              const gaps: string[] = [];
              for (let i = 1; i < pts.length; i++) {
                const diff = pts[i].minutes - pts[i - 1].minutes;
                if (diff > parsedFreq.intervalMinutes) {
                  gaps.push(`${pts[i - 1].label} 至 ${pts[i].label}（间隔 ${diff} 分钟，医嘱要求 ${parsedFreq.matchedTerm}/${parsedFreq.intervalMinutes}分钟）`);
                }
              }
              if (gaps.length > 0) {
                runStatus = "hit";
                runReason = `按医嘱频次 ${parsedFreq.matchedTerm} 核对存在缺漏：${gaps.join("；")}`;
                await emitIssue({
                  documentId: docId,
                  pageId: fhField.pageId,
                  ruleNo: rule.ruleNo,
                  ruleVersion: rule.version,
                  problemTypeNums: rule.problemTypesJson,
                  severity: rule.severity,
                  bbox: fhField.bboxJson,
                  originalText: fhField.rawText,
                  description: rule.messageTemplate.replace("{evidence}", gaps.join("；")),
                  suggestion: rule.suggestionTemplate,
                  confirmationStatus: rule.confirmationStatus,
                });
              }
            }
          }
        } else if (rule.ruleNo === "R-DC-01") {
          const orderText = orderDocEntry?.fullText ?? "";
          const hasOrderFreq = orderText.includes("胎心监测") || orderText.includes("胎心监护");
          if (hasOrderFreq) {
            runStatus = "skipped";
            runReason = "已有胎心监测医嘱，由医嘱频次规则 R-DC-03 核对";
          } else {
            const fhField = getField("fetal_heart_records");
            if (fhField) {
              const pts = parseTimePointsFromText(fhField.normalizedValue);
              for (let i = 1; i < pts.length; i++) {
                const diff = pts[i].minutes - pts[i - 1].minutes;
                if (diff > 240) {
                  runStatus = "hit";
                  runReason = `${pts[i - 1].label} 至 ${pts[i].label} 间隔 ${diff} 分钟 (>240分钟)`;
                  await emitIssue({
                    documentId: docId,
                    pageId: fhField.pageId,
                    ruleNo: rule.ruleNo,
                    ruleVersion: rule.version,
                    problemTypeNums: rule.problemTypesJson,
                    severity: rule.severity,
                    bbox: fhField.bboxJson,
                    originalText: fhField.rawText,
                    description: rule.messageTemplate.replace("{evidence}", `${pts[i - 1].label} 至 ${pts[i].label}（间隔${diff}分钟）`),
                    suggestion: rule.suggestionTemplate,
                    confirmationStatus: rule.confirmationStatus,
                  });
                  break;
                }
              }
            } else {
              runStatus = "skipped";
              runReason = "未提取到胎心记录序列";
            }
          }
        } else if (rule.ruleNo === "R-DC-02") {
          const f = getField("admission_fetal_heart");
          if (f && !f.normalizedValue) {
            runStatus = "hit";
            runReason = "入院/交接胎心为空";
            await emitIssue({
              documentId: docId,
              pageId: f.pageId,
              ruleNo: rule.ruleNo,
              ruleVersion: rule.version,
              problemTypeNums: rule.problemTypesJson,
              severity: rule.severity,
              bbox: f.bboxJson,
              originalText: "（空）",
              description: rule.messageTemplate.replace("{evidence}", "入院胎心栏为空"),
              suggestion: rule.suggestionTemplate,
              confirmationStatus: rule.confirmationStatus,
            });
          }
        } else if (rule.ruleNo === "R-TZ-03") {
          const bpField = getField("bp_records");
          const orderText = orderDocEntry?.fullText ?? "";
          const matchingOrderLine = orderText
            .split("\n")
            .find((ln) => ln.includes("测血压") || ln.includes("血压监测"));
          if (!matchingOrderLine) {
            runStatus = "skipped";
            runReason = "医嘱单未见测血压医嘱，改由 R-TZ-01 核对";
          } else {
            const parsedFreq = parseOrderFrequency(matchingOrderLine, freqDict);
            if (!parsedFreq || parsedFreq.intervalMinutes <= 0) {
              runStatus = "needs_review";
              runReason = "测血压医嘱频次无法解析";
            } else if (bpField) {
              const pts = parseTimePointsFromText(bpField.normalizedValue);
              const gaps: string[] = [];
              for (let i = 1; i < pts.length; i++) {
                const diff = pts[i].minutes - pts[i - 1].minutes;
                if (diff > parsedFreq.intervalMinutes) {
                  gaps.push(`${pts[i - 1].label} 至 ${pts[i].label}（间隔 ${diff} 分钟 > 医嘱 ${parsedFreq.matchedTerm}）`);
                }
              }
              if (gaps.length > 0 || bpField.normalizedValue.includes("缺")) {
                runStatus = "hit";
                runReason = `按测血压医嘱 ${parsedFreq.matchedTerm} 存在漏记：${gaps.join("；") || bpField.normalizedValue}`;
                await emitIssue({
                  documentId: docId,
                  pageId: bpField.pageId,
                  ruleNo: rule.ruleNo,
                  ruleVersion: rule.version,
                  problemTypeNums: rule.problemTypesJson,
                  severity: rule.severity,
                  bbox: bpField.bboxJson,
                  originalText: bpField.rawText,
                  description: rule.messageTemplate.replace("{evidence}", gaps.join("；") || bpField.rawText),
                  suggestion: rule.suggestionTemplate,
                  confirmationStatus: rule.confirmationStatus,
                });
              }
            }
          }
        } else if (rule.ruleNo === "R-TZ-02") {
          const ecg = getField("ecg_checkbox");
          const hasOrder = (orderDocEntry?.fullText ?? "").includes("心电监护");
          if (ecg || hasOrder) {
            runStatus = "hint";
            runReason = "L2心电监护勾选与医嘱双向提示";
            await emitReview({
              documentId: docId,
              pageId: ecg?.pageId ?? firstPage?.id,
              ruleNo: rule.ruleNo,
              source: "l2",
              reasonType: "L2勾选框图像判读提示",
              evidenceText: ecg?.rawText ?? "心电显示区域",
              bbox: ecg?.bboxJson ?? [],
              description: rule.messageTemplate.replace("{evidence}", ecg?.rawText ?? "心电监护勾选与医嘱核对"),
              suggestedAction: rule.suggestionTemplate,
            });
          }
        } else if (rule.ruleNo === "R-BZ-01") {
          const v = getField("critical_vitals");
          const s = getField("shift_assessment");
          const e = getField("excretion_traits");
          const missing: string[] = [];
          if (v && !v.normalizedValue) missing.push("下病重即刻生命体征");
          if (s && !s.normalizedValue) missing.push("接班评估");
          if (e && !e.normalizedValue) missing.push("大小便性状颜色");
          if (missing.length > 0) {
            runStatus = "hit";
            runReason = `缺少：${missing.join("、")}`;
            await emitIssue({
              documentId: docId,
              pageId: firstPage?.id,
              ruleNo: rule.ruleNo,
              ruleVersion: rule.version,
              problemTypeNums: rule.problemTypesJson,
              severity: rule.severity,
              originalText: missing.join("、"),
              description: rule.messageTemplate.replace("{evidence}", missing.join("、")),
              suggestion: rule.suggestionTemplate,
              confirmationStatus: rule.confirmationStatus,
            });
          }
        } else if (rule.ruleNo === "R-HC-02") {
          const op = getField("operator_name");
          const ct = getField("counter_name");
          if (op && ct && op.normalizedValue && ct.normalizedValue && op.normalizedValue === ct.normalizedValue) {
            runStatus = "hit";
            runReason = `操作者/接生者与清点者/护婴者同为 ${op.normalizedValue}`;
            await emitIssue({
              documentId: docId,
              pageId: op.pageId,
              ruleNo: rule.ruleNo,
              ruleVersion: rule.version,
              problemTypeNums: rule.problemTypesJson,
              severity: rule.severity,
              bbox: op.bboxJson,
              originalText: `${op.fieldName}:${op.rawText} / ${ct.fieldName}:${ct.rawText}`,
              description: rule.messageTemplate.replace("{evidence}", op.normalizedValue),
              suggestion: rule.suggestionTemplate,
              confirmationStatus: rule.confirmationStatus,
            });
          }
        } else if (rule.ruleNo === "R-HC-03") {
          // L2 staff roster reference check
          if (staffList.length > 0) {
            const matchedStaff = staffList.find((s) => fullText.includes(s.staffNo) && !fullText.includes(s.name));
            if (matchedStaff) {
              runStatus = "hint";
              runReason = `发现仅记录工号(${matchedStaff.staffNo})未显示姓名(${matchedStaff.name})`;
              await emitReview({
                documentId: docId,
                pageId: firstPage?.id,
                ruleNo: rule.ruleNo,
                source: "l2",
                reasonType: "L2名册工号姓名核对",
                evidenceText: matchedStaff.staffNo,
                description: `文书中出现工号 ${matchedStaff.staffNo}（名册对应：${matchedStaff.name}），建议核对签名显示`,
                suggestedAction: rule.suggestionTemplate,
              });
            }
          }
        }
      } catch (err) {
        runStatus = "error";
        runReason = err instanceof Error ? err.message : "规则执行异常";
      }

      await db.insert(ruleRuns).values({
        documentId: docId,
        caseId,
        ruleNo: rule.ruleNo,
        ruleVersion: rule.version,
        status: runStatus,
        reason: runReason,
        runBatchId: batchId,
        runAt: ts,
      });
    }
  }

  // 2. Cross-document consistency check (R-X-01 破膜时间一致, R-X-02 基本信息/分娩时间一致)
  const crossRules = allRules.filter((r) => r.ruleFamily === "跨文书" && r.tier === "L1");
  for (const cr of crossRules) {
    const rolesToCheck =
      cr.ruleNo === "R-X-01"
        ? [{ role: "rupture_time", label: "破膜/破水时间" }]
        : [
            { role: "delivery_time", label: "分娩时间" },
            { role: "expected_due_date", label: "预产期" },
          ];

    for (const target of rolesToCheck) {
      const occurrences: Array<{ docId: number; docName: string; pageId: number | null; value: string; raw: string; bbox: number[] }> = [];
      for (const [docId, data] of docDataMap.entries()) {
        const f = data.fields.find((fv) => fv.fieldCode === target.role);
        if (f && f.normalizedValue) {
          // Extract timestamp / date token for comparison
          const tokenMatch = f.normalizedValue.match(/\d{4}-\d{2}-\d{2}(?:\s+\d{1,2}:\d{2})?|\d{1,2}:\d{2}/);
          const normToken = tokenMatch ? tokenMatch[0] : f.normalizedValue;
          occurrences.push({
            docId,
            docName: data.doc.docTypeName,
            pageId: f.pageId,
            value: normToken,
            raw: f.rawText,
            bbox: f.bboxJson,
          });
        }
      }

      if (occurrences.length >= 2) {
        const distinctValues = Array.from(new Set(occurrences.map((o) => o.value)));
        if (distinctValues.length > 1) {
          const summary = occurrences.map((o) => `《${o.docName}》(${o.value})`).join(" vs ");
          // List in BOTH documents per FR-26
          for (let idx = 0; idx < occurrences.length; idx++) {
            const cur = occurrences[idx];
            const other = occurrences.find((o) => o.docId !== cur.docId && o.value !== cur.value) ?? occurrences[0];
            await emitIssue({
              documentId: cur.docId,
              pageId: cur.pageId,
              ruleNo: cr.ruleNo,
              ruleVersion: cr.version,
              problemTypeNums: cr.problemTypesJson,
              severity: cr.severity,
              relatedDocumentId: other.docId,
              relatedDocName: other.docName,
              bbox: cur.bbox,
              originalText: `${cur.docName}: ${cur.raw} ｜ ${other.docName}: ${other.raw}`,
              description: `与《${other.docName}》不一致 — ${target.label}存在冲突：${summary}`,
              suggestion: cr.suggestionTemplate,
              confirmationStatus: cr.confirmationStatus,
            });
            await db.insert(ruleRuns).values({
              documentId: cur.docId,
              caseId,
              ruleNo: cr.ruleNo,
              ruleVersion: cr.version,
              status: "hit",
              reason: `${target.label}跨文书不一致：${summary}`,
              runBatchId: batchId,
              runAt: ts,
            });
          }
        }
      }
    }
  }

  // 3. Expected document check (FR-45 / R-HC-01)
  const expectedConfigs = await db.select().from(expectedDocConfigs).where(eq(expectedDocConfigs.enabled, true));
  const existingExpDocs = await db.select().from(expectedDocuments).where(eq(expectedDocuments.caseId, caseId));
  const expDocStatusMap = new Map(existingExpDocs.map((e) => [e.docTypeName, e]));

  const presentDocNames = new Set(allDocs.map((d) => d.docTypeName));

  if (!profile || !profile.deliveryMode) {
    await emitReview({
      documentId: allDocs[0]?.id ?? null,
      ruleNo: "R-HC-01",
      source: "expected_doc",
      reasonType: "病例概况未填写（应有文书待确认）",
      evidenceText: "分娩方式未填写",
      description: "病例概况尚未填写分娩方式，系统暂无法完整核对《应有文书清单》",
      suggestedAction: "点击患者组【病例概况】填写分娩方式、是否无痛/病重后将自动核对应有文书",
    });
  } else {
    const requiredDocNames = new Set<string>();
    for (const cfg of expectedConfigs) {
      if (cfg.conditionKey === "all") requiredDocNames.add(cfg.docTypeName);
      if (cfg.conditionKey === profile.deliveryMode) requiredDocNames.add(cfg.docTypeName);
      if (cfg.conditionKey === "critical" && profile.critical) requiredDocNames.add(cfg.docTypeName);
      const extra = (profile.extraJson ?? {}) as Record<string, boolean>;
      if (cfg.conditionKey === "oxytocin" && extra.oxytocin) requiredDocNames.add(cfg.docTypeName);
      if (cfg.conditionKey === "glucose" && extra.glucoseOrder) requiredDocNames.add(cfg.docTypeName);
    }

    // Clear old pending records and sync expected_document rows
    for (const reqName of requiredDocNames) {
      const prev = expDocStatusMap.get(reqName);
      if (presentDocNames.has(reqName)) {
        if (prev) {
          await db.update(expectedDocuments).set({ status: "present" }).where(eq(expectedDocuments.id, prev.id));
        } else {
          await db.insert(expectedDocuments).values({
            caseId,
            docTypeName: reqName,
            ruleNo: "R-HC-01",
            status: "present",
          });
        }
      } else {
        // Missing expected doc!
        if (prev?.status === "not_applicable") {
          continue; // User explicitly marked not applicable
        } else if (prev?.status === "confirmed_missing") {
          // User already confirmed it was NOT created in HIS -> turns into issue on first doc
          const targetDocId = allDocs[0]?.id;
          if (targetDocId) {
            await emitIssue({
              documentId: targetDocId,
              ruleNo: "R-HC-01",
              ruleVersion: "0.1",
              problemTypeNums: [70, 71],
              severity: "严重",
              originalText: `病例概况（${profile.deliveryMode}）应有《${reqName}》但已确认未建立`,
              description: `缺少应有文书《${reqName}》（经人工确认“HIS中未建立”）`,
              suggestion: `请回HIS补建并录入《${reqName}》`,
              confirmationStatus: "待科室确认",
            });
          }
        } else {
          if (!prev) {
            await db.insert(expectedDocuments).values({
              caseId,
              docTypeName: reqName,
              ruleNo: "R-HC-01",
              status: "missing_review",
            });
          } else if (prev.status === "present") {
            await db.update(expectedDocuments).set({ status: "missing_review" }).where(eq(expectedDocuments.id, prev.id));
          }
          await emitReview({
            documentId: allDocs[0]?.id ?? null,
            ruleNo: "R-HC-01",
            source: "expected_doc",
            reasonType: "应有文书缺失待确认",
            evidenceText: `病例概况：${profile.deliveryMode}，未导入《${reqName}》`,
            description: `缺少《${reqName}》，请确认是漏导出还是HIS未建立`,
            suggestedAction: "在【应有文书检查】中确认“未建立”（转为问题项）或“不适用”",
          });
        }
      }
    }
  }

  // 4. Recompute per-document conclusions & status (Section 4.4)
  let totalIssues = 0;
  let totalPendingReviews = 0;
  let totalManual = 0;
  let worstCaseConclusion = "未发现已配置规则问题";

  const allCaseIssues = await db
    .select()
    .from(issues)
    .where(and(eq(issues.caseId, caseId), eq(issues.isVoid, false)));
  const allCaseReviews = await db.select().from(reviewItems).where(eq(reviewItems.caseId, caseId));
  const allCaseManuals = await db.select().from(manualCheckRecords).where(eq(manualCheckRecords.caseId, caseId));

  totalIssues = allCaseIssues.length;
  totalPendingReviews = allCaseReviews.filter((r) => r.status === "pending").length;
  totalManual = allCaseManuals.length;

  for (const doc of allDocs) {
    const docIssues = allCaseIssues.filter((i) => i.documentId === doc.id);
    const docL1RuleHits = docIssues.filter((i) => i.source === "rule");
    const docPendingReviews = allCaseReviews.filter((r) => r.documentId === doc.id && r.status === "pending");

    let conclusion = "未发现已配置规则问题";
    if (doc.status === "校对失败" || (doc.docTypeName === "未分类" && docIssues.length === 0)) {
      conclusion = "无法校对";
    } else if (docL1RuleHits.length > 0) {
      conclusion = "不合格";
    } else if (docPendingReviews.length > 0 || !doc.templateId) {
      conclusion = "待人工复核";
    } else {
      conclusion = "未发现已配置规则问题";
    }

    if ((CONCLUSION_SEVERITY_ORDER[conclusion] ?? 0) > (CONCLUSION_SEVERITY_ORDER[worstCaseConclusion] ?? 0)) {
      worstCaseConclusion = conclusion;
    }

    const nextStatus = doc.handledAt ? "已处理" : "待处理";
    await db
      .update(documents)
      .set({
        status: nextStatus,
        conclusion,
        updatedAt: ts,
      })
      .where(eq(documents.id, doc.id));
  }

  // Also check case-level expected_doc pending reviews
  if (totalPendingReviews > 0 && worstCaseConclusion === "未发现已配置规则问题") {
    worstCaseConclusion = "待人工复核";
  }

  await db.insert(operationLogs).values({
    operatorName,
    windowsUser: DEFAULT_WINDOWS_USER,
    operatedAt: ts,
    actionType: "执行自动校对",
    objectType: "患者组",
    objectId: caseGroup.caseCode,
    detailJson: {
      caseId,
      docCount: allDocs.length,
      issueCount: totalIssues,
      pendingReviewCount: totalPendingReviews,
      conclusion: worstCaseConclusion,
    },
    result: "成功",
  });

  return {
    caseConclusion: worstCaseConclusion,
    issueCount: totalIssues,
    reviewCount: totalPendingReviews,
    manualTotal: totalManual,
  };
}

export async function recalculateCaseConclusions(caseId: number): Promise<string> {
  const ts = nowIso();
  const allDocs = await db
    .select()
    .from(documents)
    .where(and(eq(documents.caseId, caseId), eq(documents.isVoid, false)));
  const allCaseIssues = await db
    .select()
    .from(issues)
    .where(and(eq(issues.caseId, caseId), eq(issues.isVoid, false)));
  const allCaseReviews = await db.select().from(reviewItems).where(eq(reviewItems.caseId, caseId));

  let worst = "未发现已配置规则问题";
  for (const doc of allDocs) {
    const docL1Hits = allCaseIssues.filter((i) => i.documentId === doc.id && i.source === "rule");
    const docPendingReviews = allCaseReviews.filter((r) => r.documentId === doc.id && r.status === "pending");

    let conclusion = "未发现已配置规则问题";
    if (doc.status === "校对失败" || (doc.docTypeName === "未分类" && docL1Hits.length === 0)) {
      conclusion = "无法校对";
    } else if (docL1Hits.length > 0) {
      conclusion = "不合格";
    } else if (docPendingReviews.length > 0 || !doc.templateId) {
      conclusion = "待人工复核";
    }

    if ((CONCLUSION_SEVERITY_ORDER[conclusion] ?? 0) > (CONCLUSION_SEVERITY_ORDER[worst] ?? 0)) {
      worst = conclusion;
    }

    await db.update(documents).set({ conclusion, updatedAt: ts }).where(eq(documents.id, doc.id));
  }

  const caseLevelPending = allCaseReviews.some((r) => !r.documentId && r.status === "pending");
  if (caseLevelPending && worst === "未发现已配置规则问题") {
    worst = "待人工复核";
  }

  return worst;
}
