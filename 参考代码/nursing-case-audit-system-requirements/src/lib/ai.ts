// 可选的大模型/多模态辅助层（默认关闭）。全系统只有本模块会发起网络请求。
import fs from "node:fs";
import path from "node:path";
import { db } from "@/db";
import { aiCall, caseGroup, document, documentPage, ocrBlock, reviewItem, rule, docType } from "@/db/schema";
import { and, eq } from "drizzle-orm";
import { dataDir, ensureDir, getActor, getLlm, logOp, nowIso, readApiKey } from "./core";
import { syntheticBboxes } from "./ingest";
import { j, loadEngineData } from "./runner";

type Msg = { role: string; content: any };

async function callModel(opts: { model: string; messages: Msg[]; json?: boolean }) {
  const s = await getLlm();
  if (!s.enabled) throw new Error("大模型辅助未开启");
  if (!s.baseUrl) throw new Error("未配置接口地址");
  if (!opts.model) throw new Error("未配置模型名称");
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), Math.max(5, s.timeoutSec) * 1000);
  const t0 = Date.now();
  try {
    const res = await fetch(s.baseUrl.replace(/\/+$/, "") + "/chat/completions", {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${readApiKey()}` },
      body: JSON.stringify({ model: opts.model, messages: opts.messages, ...(opts.json ? { response_format: { type: "json_object" } } : {}) }),
      signal: ctl.signal,
    });
    const body = await res.text();
    if (!res.ok) throw new Error(`HTTP ${res.status}: ${body.slice(0, 200)}`);
    const data = JSON.parse(body);
    return { content: String(data.choices?.[0]?.message?.content ?? ""), usage: data.usage ?? {}, ms: Date.now() - t0 };
  } catch (e) {
    if ((e as Error).name === "AbortError") throw new Error("调用超时");
    throw e;
  } finally {
    clearTimeout(timer);
  }
}

async function record(p: Partial<typeof aiCall.$inferInsert> & { callType: string }, startedAt: string) {
  const a = await getActor();
  const [row] = await db
    .insert(aiCall)
    .values({ operator: a.name, windowsUser: a.windowsUser, startedAt, finishedAt: nowIso(), ...p })
    .returning();
  await logOp("大模型调用", "ai_call", row.id, `${p.callType}；${p.model ?? ""}；${p.status}；遮蔽=${p.masked ? "是" : "否"}`, p.status === "成功" ? "成功" : "失败");
  return row;
}

export async function testConnection(): Promise<{ ok: boolean; message: string }> {
  const s = await getLlm();
  const started = nowIso();
  const model = s.textModel || s.mmModel;
  try {
    const r = await callModel({ model, messages: [{ role: "user", content: "这是连通性测试，请回复“OK”。" }] });
    await record({ callType: "test", model, masked: true, requestText: "（固定测试消息，不含患者数据）", responseJson: r.content.slice(0, 500), usageJson: JSON.stringify(r.usage), status: "成功", durationMs: r.ms }, started);
    return { ok: true, message: `连通成功，耗时 ${r.ms} ms，模型返回：${r.content.slice(0, 80)}` };
  } catch (e) {
    await record({ callType: "test", model, masked: true, requestText: "（固定测试消息）", status: "失败", errorMessage: (e as Error).message }, started);
    return { ok: false, message: `连接失败：${(e as Error).message}` };
  }
}

const maskWith = (text: string, ids: string[], code: string) => ids.filter(Boolean).reduce((t, id) => t.split(id).join(code), text);

export async function semanticCheck(documentId: number): Promise<{ ok: boolean; message: string }> {
  const s = await getLlm();
  if (!s.enabled) return { ok: false, message: "大模型辅助未开启" };
  const [doc] = await db.select().from(document).where(eq(document.id, documentId));
  if (!doc) return { ok: false, message: "文书不存在" };
  const [cs] = await db.select().from(caseGroup).where(eq(caseGroup.id, doc.caseId));
  const { edocs } = await loadEngineData(doc.caseId);
  const ed = edocs.find((d) => d.id === documentId)!;
  const rules = (await db.select().from(rule)).filter((r) => r.enabled && r.aiAssist && r.tier !== "L1" && (j<string[]>(r.docTypesJson, []).includes("*") || (ed.code && j<string[]>(r.docTypesJson, []).includes(ed.code))));
  if (!rules.length) return { ok: false, message: "该类文书没有标记为“可由大模型辅助”的规则" };
  const original = ed.blocks.map((b) => b.text).join("\n");
  const ids = [cs.patientName, cs.inpatientNo, cs.bedNo];
  let created = 0;
  const msgs: string[] = [];
  for (const r of rules) {
    const started = nowIso();
    const body = s.mask ? maskWith(original, ids, cs.caseCode) : original;
    const user = `检查指令：${r.aiInstruction || r.name}\n文书类型：${ed.name}\n文书内容${s.mask ? `（患者标识已替换为 ${cs.caseCode}）` : ""}：\n${body}\n\n请按 JSON 返回：{"result":"未发现问题|疑似问题|无法判断","findings":[{"quote":"原文引用","problem":"问题","suggestion":"建议"}]}`;
    try {
      const resp = await callModel({ model: s.textModel, json: true, messages: [{ role: "system", content: "你是护理文书质控助手。只依据提供的文书内容判断，按指定 JSON 结构返回，不得推测。" }, { role: "user", content: user }] });
      const parsed = JSON.parse(resp.content.replace(/^```json\s*|```$/g, ""));
      const call = await record({ callType: "semantic", caseId: cs.id, caseCode: cs.caseCode, documentId, ruleNo: r.ruleNo, model: s.textModel, masked: s.mask, requestText: user, responseJson: resp.content, usageJson: JSON.stringify(resp.usage), status: "成功", durationMs: resp.ms }, started);
      await db.delete(reviewItem).where(and(eq(reviewItem.documentId, documentId), eq(reviewItem.ruleNo, r.ruleNo), eq(reviewItem.source, "ai")));
      for (const f of (parsed.findings ?? []) as { quote: string; problem: string; suggestion: string }[]) {
        const quote = String(f.quote ?? "").trim();
        const blk = ed.blocks.find((b) => quote && (b.text.includes(quote) || quote.includes(b.text)));
        const exists = quote && original.includes(quote); // 引用的原文必须存在，否则丢弃
        if (!exists && !blk) continue;
        await db.insert(reviewItem).values({
          caseId: cs.id, documentId, pageId: blk?.pageId ?? null, blockId: blk?.id ?? null, ruleNo: r.ruleNo, source: "ai", reasonType: "ai",
          evidenceText: quote, bboxJson: blk?.bbox ? JSON.stringify(blk.bbox) : "", description: `【AI 提示】${f.problem}`, suggestedAction: f.suggestion || "请人工核对", aiCallId: call.id,
          fingerprint: `AI|${r.ruleNo}|${quote.slice(0, 40)}`, createdAt: nowIso(), confirmationStatus: "待科室确认",
        });
        created++;
      }
      msgs.push(`${r.ruleNo}：${parsed.result ?? "已返回"}`);
    } catch (e) {
      await record({ callType: "semantic", caseId: cs.id, caseCode: cs.caseCode, documentId, ruleNo: r.ruleNo, model: s.textModel, masked: s.mask, requestText: user, status: "失败", errorMessage: (e as Error).message }, started);
      msgs.push(`${r.ruleNo}：失败（${(e as Error).message}）`);
    }
  }
  return { ok: true, message: `完成：生成 ${created} 条 AI 提示。${msgs.join("；")}` };
}

export async function multimodalOcr(pageId: number): Promise<{ ok: boolean; message: string }> {
  const s = await getLlm();
  if (!s.enabled) return { ok: false, message: "大模型辅助未开启" };
  if (!s.mmModel) return { ok: false, message: "未配置多模态模型名称" };
  const [pg] = await db.select().from(documentPage).where(eq(documentPage.id, pageId));
  if (!pg || !pg.imagePath) return { ok: false, message: "该页不是图片页，无需多模态识别" };
  if (s.mask) return { ok: false, message: "已开启标识遮蔽：图片中无法定位患者标识区域，按规定不发送图片。如医院允许，请在设置中关闭遮蔽后重试" };
  const [doc] = await db.select().from(document).where(eq(document.id, pg.documentId));
  const [cs] = await db.select().from(caseGroup).where(eq(caseGroup.id, doc.caseId));
  const file = path.join(dataDir(), pg.imagePath);
  const ext = path.extname(file).toLowerCase() === ".png" ? "png" : "jpeg";
  const url = `data:image/${ext};base64,${fs.readFileSync(file).toString("base64")}`;
  const started = nowIso();
  try {
    const resp = await callModel({
      model: s.mmModel,
      messages: [{ role: "user", content: [{ type: "text", text: "请逐行识别图片中的护理文书文字，按从上到下顺序，仅返回 JSON：{\"lines\":[\"第一行\",\"第二行\"]}。不要推测看不清的内容。" }, { type: "image_url", image_url: { url } }] }],
      json: true,
    });
    const parsed = JSON.parse(resp.content.replace(/^```json\s*|```$/g, ""));
    const lines: string[] = (parsed.lines ?? []).map((x: unknown) => String(x).trim()).filter(Boolean);
    await record({ callType: "multimodal", caseId: cs.id, caseCode: cs.caseCode, documentId: doc.id, model: s.mmModel, masked: false, requestText: `（图片 ${pg.originalName}）`, responseJson: resp.content, usageJson: JSON.stringify(resp.usage), status: "成功", durationMs: resp.ms }, started);
    if (!lines.length) return { ok: false, message: "模型未返回有效文字，已放弃该结果" };
    const boxes = syntheticBboxes(lines);
    await db.delete(ocrBlock).where(eq(ocrBlock.pageId, pageId));
    await db.insert(ocrBlock).values(lines.map((t, i) => ({ pageId, documentId: doc.id, blockIndex: i, text: t, originalText: t, confidence: null, bboxJson: JSON.stringify(boxes[i]), source: "ai" })));
    await db.update(documentPage).set({ pipeline: "ocr", ocrStatus: "done", diagnosis: "AI 多模态识别结果（须人工确认后才作为可信字段参与 L1 判定）" }).where(eq(documentPage.id, pageId));
    return { ok: true, message: `已识别 ${lines.length} 行（AI 来源，需人工确认）` };
  } catch (e) {
    await record({ callType: "multimodal", caseId: cs.id, caseCode: cs.caseCode, documentId: doc.id, model: s.mmModel, masked: false, requestText: `（图片 ${pg.originalName}）`, status: "失败", errorMessage: (e as Error).message }, started);
    return { ok: false, message: `调用失败，已放弃该结果：${(e as Error).message}` };
  }
}
void ensureDir;
void docType;
