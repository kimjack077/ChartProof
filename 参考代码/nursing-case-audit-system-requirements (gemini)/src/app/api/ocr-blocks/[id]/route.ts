import { NextRequest } from "next/server";
import { db } from "@/db";
import {
  documentPages,
  documents,
  fieldValues,
  issueActionLogs,
  ocrBlocks,
  operationLogs,
} from "@/db/schema";
import { and, eq } from "drizzle-orm";
import { DEFAULT_OPERATOR_NAME, DEFAULT_WINDOWS_USER, nowIso } from "@/lib/constants";
import { runCaseProofread } from "@/lib/rule-engine";
import { ensureSeeded } from "@/lib/seed-data";

export const dynamic = "force-dynamic";

export async function PATCH(req: NextRequest, context: { params: Promise<{ id: string }> }) {
  await ensureSeeded();
  const { id } = await context.params;
  const blockId = Number(id);
  const body = await req.json();
  const ts = nowIso();
  const operatorName = String(body.operatorName || DEFAULT_OPERATOR_NAME);

  const [blk] = await db.select().from(ocrBlocks).where(eq(ocrBlocks.id, blockId));
  if (!blk) return Response.json({ error: "文字块不存在" }, { status: 404 });

  const [pg] = await db.select().from(documentPages).where(eq(documentPages.id, blk.pageId));
  if (!pg) return Response.json({ error: "页面不存在" }, { status: 404 });
  const [doc] = await db.select().from(documents).where(eq(documents.id, pg.documentId));
  if (!doc) return Response.json({ error: "文书不存在" }, { status: 404 });

  const newText = body.text !== undefined ? String(body.text) : blk.text;
  const newFieldCode = body.fieldCode !== undefined ? String(body.fieldCode) : blk.fieldCode;

  await db
    .update(ocrBlocks)
    .set({
      text: newText,
      fieldCode: newFieldCode,
      confidence: 1.0,
      source: blk.source === "ai" && body.confirmAi ? "manual" : "manual",
      correctedBy: operatorName,
      correctedAt: ts,
    })
    .where(eq(ocrBlocks.id, blockId));

  // Sync associated field value if fieldCode matches
  if (newFieldCode) {
    const existingFields = await db
      .select()
      .from(fieldValues)
      .where(and(eq(fieldValues.documentId, doc.id), eq(fieldValues.fieldCode, newFieldCode)));
    if (existingFields.length > 0) {
      await db
        .update(fieldValues)
        .set({
          rawText: newText,
          normalizedValue: newText.trim(),
          confidence: 1.0,
          qualityOk: true,
          source: "manual",
          confirmedBy: operatorName,
          confirmedAt: ts,
          correctedBy: operatorName,
          correctedAt: ts,
        })
        .where(eq(fieldValues.id, existingFields[0].id));
    } else {
      await db.insert(fieldValues).values({
        documentId: doc.id,
        fieldCode: newFieldCode,
        fieldName: newFieldCode,
        pageId: pg.id,
        rowIndex: 1,
        rawText: newText,
        normalizedValue: newText.trim(),
        confidence: 1.0,
        bboxJson: blk.bboxJson,
        qualityOk: true,
        source: "manual",
        confirmedBy: operatorName,
        confirmedAt: ts,
        correctedBy: operatorName,
        correctedAt: ts,
      });
    }
  }

  await db.insert(issueActionLogs).values({
    documentId: doc.id,
    action: "识别校正",
    remark: `文字块 #${blockId} 从“${blk.text}”修正为“${newText}”并重跑本地规则`,
    operatorName,
    windowsUser: DEFAULT_WINDOWS_USER,
    operatedAt: ts,
  });

  await db.insert(operationLogs).values({
    operatorName,
    windowsUser: DEFAULT_WINDOWS_USER,
    operatedAt: ts,
    actionType: "识别校正与重跑规则",
    objectType: "文书",
    objectId: doc.title,
    detailJson: { blockId, oldText: blk.text, newText, fieldCode: newFieldCode },
    result: "成功",
  });

  const proof = await runCaseProofread(doc.caseId, operatorName);
  return Response.json({ ok: true, proofread: proof });
}
