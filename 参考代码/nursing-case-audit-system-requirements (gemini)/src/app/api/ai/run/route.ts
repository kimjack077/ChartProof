import { NextRequest } from "next/server";
import { db } from "@/db";
import {
  aiCalls,
  appSettings,
  caseGroups,
  documentPages,
  documents,
  ocrBlocks,
  operationLogs,
  reviewItems,
  rules,
} from "@/db/schema";
import { eq, inArray } from "drizzle-orm";
import { DEFAULT_OPERATOR_NAME, DEFAULT_WINDOWS_USER, nowIso } from "@/lib/constants";
import { ensureSeeded } from "@/lib/seed-data";
import { recalculateCaseConclusions } from "@/lib/rule-engine";

export const dynamic = "force-dynamic";

function maskIdentifiers(
  text: string,
  caseGroup: { caseCode: string; patientName: string; inpatientNo: string; bedNo: string }
): string {
  let out = text;
  if (caseGroup.patientName) out = out.split(caseGroup.patientName).join(caseGroup.caseCode);
  if (caseGroup.inpatientNo) out = out.split(caseGroup.inpatientNo).join(caseGroup.caseCode);
  if (caseGroup.bedNo) out = out.split(caseGroup.bedNo).join("床位已遮蔽");
  return out;
}

export async function POST(req: NextRequest) {
  await ensureSeeded();
  const body = await req.json();
  const startedAt = nowIso();
  const t0 = Date.now();
  const operatorName = String(body.operatorName || DEFAULT_OPERATOR_NAME);
  const documentId = Number(body.documentId);
  const callType = String(body.callType || "semantic"); // semantic / multimodal

  const [cfgRow] = await db.select().from(appSettings).where(eq(appSettings.key, "ai_config"));
  const [keyRow] = await db.select().from(appSettings).where(eq(appSettings.key, "ai_api_key_secret"));
  const cfg = (cfgRow?.valueJson as {
    enabled?: boolean;
    baseUrl?: string;
    textModel?: string;
    multimodalModel?: string;
    timeoutSec?: number;
    maskingEnabled?: boolean;
  }) ?? {};

  if (!cfg.enabled) {
    return Response.json(
      { ok: false, error: "当前处于离线模式，“启用大模型辅助”开关未开启，未发起任何网络请求。" },
      { status: 400 }
    );
  }

  const [doc] = await db.select().from(documents).where(eq(documents.id, documentId));
  if (!doc) return Response.json({ error: "文书不存在" }, { status: 404 });
  const [cg] = await db.select().from(caseGroups).where(eq(caseGroups.id, doc.caseId));
  if (!cg) return Response.json({ error: "患者组不存在" }, { status: 404 });

  const pages = await db.select().from(documentPages).where(eq(documentPages.documentId, doc.id));
  const pageIds = pages.map((p) => p.id);
  const blocks = pageIds.length > 0 ? await db.select().from(ocrBlocks).where(inArray(ocrBlocks.pageId, pageIds)) : [];
  const rawDocText = blocks.map((b) => b.text).join("\n") || pages.map((p) => p.rawText).join("\n");

  const aiRules = (await db.select().from(rules)).filter(
    (r) => r.aiAssist && r.enabled && (r.docTypesJson.includes("*") || r.docTypesJson.includes(doc.docTypeName))
  );
  const instructions =
    aiRules.map((r) => `${r.ruleNo}: ${r.aiInstruction}`).join("\n") ||
    "核对文书内容是否存在错别字、诊断不完整或前后叙述矛盾。";

  const masked = cfg.maskingEnabled !== false;
  const contentToSend = masked ? maskIdentifiers(rawDocText, cg) : rawDocText;
  const baseUrl = String(cfg.baseUrl || "").replace(/\/+$/, "");
  const model = callType === "multimodal" ? cfg.multimodalModel || cfg.textModel : cfg.textModel || cfg.multimodalModel;
  const apiKey = String(keyRow?.valueJson || "");
  const timeoutSec = Number(cfg.timeoutSec || 60);

  if (!baseUrl || !model) {
    return Response.json(
      { ok: false, error: "大模型接口地址或模型名称未配置完整，请前往【设置】配置。" },
      { status: 400 }
    );
  }

  const promptText = `检查指令：\n${instructions}\n\n文书类型：${doc.docTypeName}\n文书内容（${
    masked ? `患者标识已替换为 ${cg.caseCode}` : "未遮蔽"
  }）：\n${contentToSend}\n\n请仅返回JSON：{"result":"未发现问题|疑似问题|无法判断","findings":[{"quote":"原文片段","problem":"问题描述","suggestion":"建议"}]}`;

  try {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutSec * 1000);
    const resp = await fetch(`${baseUrl}/chat/completions`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        ...(apiKey ? { Authorization: `Bearer ${apiKey}` } : {}),
      },
      body: JSON.stringify({
        model,
        messages: [
          { role: "system", content: "你是护理文书质控助手。只依据提供的文书内容判断，按指定JSON结构返回，不得推测。" },
          { role: "user", content: promptText },
        ],
        response_format: { type: "json_object" },
      }),
      signal: controller.signal,
    });
    clearTimeout(timer);

    const durationMs = Date.now() - t0;
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new Error(`HTTP ${resp.status}: ${JSON.stringify(data).slice(0, 200)}`);
    }

    const content = String(data?.choices?.[0]?.message?.content || "{}");
    const parsed = JSON.parse(content) as {
      result?: string;
      findings?: Array<{ quote?: string; problem?: string; suggestion?: string }>;
    };

    const [callRecord] = await db
      .insert(aiCalls)
      .values({
        operator: operatorName,
        caseId: cg.id,
        caseCode: cg.caseCode,
        documentId: doc.id,
        docTitle: doc.title,
        callType,
        ruleNo: aiRules[0]?.ruleNo || "AI-SEMANTIC",
        model,
        masked,
        requestText: promptText,
        responseJson: parsed as unknown as Record<string, unknown>,
        usageJson: data?.usage ?? {},
        durationMs,
        status: "success",
        startedAt,
        finishedAt: nowIso(),
      })
      .returning();

    // Verify quotes exist in document text (FR-53) and ONLY create review_items (source='ai')
    let accepted = 0;
    let discarded = 0;
    for (const f of parsed.findings ?? []) {
      const quote = String(f.quote || "").trim();
      const quoteExists = quote && (rawDocText.includes(quote) || contentToSend.includes(quote));
      if (!quoteExists) {
        discarded++;
        continue;
      }
      await db.insert(reviewItems).values({
        caseId: cg.id,
        documentId: doc.id,
        pageId: pages[0]?.id ?? null,
        pageIndex: 1,
        ruleNo: aiRules[0]?.ruleNo || "AI-SEMANTIC",
        source: "ai",
        reasonType: "AI 提示（仅供参考，须人工核对）",
        evidenceText: quote,
        description: String(f.problem || "大模型提示疑似语义问题"),
        suggestedAction: String(f.suggestion || "请对照原文人工核对后决定是否修改"),
        aiCallId: callRecord.id,
        status: "pending",
      });
      accepted++;
    }

    await db.insert(operationLogs).values({
      operatorName,
      windowsUser: DEFAULT_WINDOWS_USER,
      operatedAt: nowIso(),
      actionType: "大模型语义检查",
      objectType: "文书",
      objectId: doc.title,
      detailJson: { model, masked, accepted, discarded, durationMs },
      result: "成功",
    });

    await recalculateCaseConclusions(cg.id);
    return Response.json({ ok: true, accepted, discarded, callId: callRecord.id });
  } catch (err) {
    const durationMs = Date.now() - t0;
    const msg = err instanceof Error ? err.message : "调用失败";
    await db.insert(aiCalls).values({
      operator: operatorName,
      caseId: cg.id,
      caseCode: cg.caseCode,
      documentId: doc.id,
      docTitle: doc.title,
      callType,
      model,
      masked,
      requestText: promptText,
      responseJson: {},
      usageJson: {},
      durationMs,
      status: "failed",
      errorMessage: msg,
      startedAt,
      finishedAt: nowIso(),
    });
    return Response.json({ ok: false, error: `大模型调用失败，已保留本地校对结果：${msg}` }, { status: 200 });
  }
}
