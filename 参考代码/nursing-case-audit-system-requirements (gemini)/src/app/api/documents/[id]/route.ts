import { NextRequest } from "next/server";
import { db } from "@/db";
import {
  docTemplates,
  docTypes,
  documentPages,
  documents,
  issueActionLogs,
  ocrBlocks,
  operationLogs,
} from "@/db/schema";
import { eq } from "drizzle-orm";
import { DEFAULT_OPERATOR_NAME, DEFAULT_WINDOWS_USER, nowIso } from "@/lib/constants";
import { runCaseProofread } from "@/lib/rule-engine";
import { ensureSeeded } from "@/lib/seed-data";

export const dynamic = "force-dynamic";

export async function PATCH(req: NextRequest, context: { params: Promise<{ id: string }> }) {
  await ensureSeeded();
  const { id } = await context.params;
  const docId = Number(id);
  const body = await req.json();
  const ts = nowIso();
  const operatorName = String(body.operatorName || DEFAULT_OPERATOR_NAME);

  const [doc] = await db.select().from(documents).where(eq(documents.id, docId));
  if (!doc) return Response.json({ error: "文书不存在" }, { status: 404 });

  if (body.action === "mark_his_modified") {
    await db
      .update(documents)
      .set({
        status: "已处理",
        handledBy: operatorName,
        handledAt: ts,
        updatedAt: ts,
      })
      .where(eq(documents.id, docId));

    await db.insert(issueActionLogs).values({
      documentId: docId,
      action: "标记已在HIS修改（已处理）",
      remark: String(body.remark || ""),
      operatorName,
      windowsUser: DEFAULT_WINDOWS_USER,
      operatedAt: ts,
    });
    await db.insert(operationLogs).values({
      operatorName,
      windowsUser: DEFAULT_WINDOWS_USER,
      operatedAt: ts,
      actionType: "标记已在HIS修改",
      objectType: "文书",
      objectId: doc.title,
      detailJson: { docId },
      result: "成功",
    });
    return Response.json({ ok: true });
  }

  if (body.action === "reopen_pending") {
    await db
      .update(documents)
      .set({
        status: "待处理",
        handledBy: "",
        handledAt: "",
        updatedAt: ts,
      })
      .where(eq(documents.id, docId));
    await db.insert(issueActionLogs).values({
      documentId: docId,
      action: "撤销已处理，重新打开为待处理",
      remark: String(body.remark || ""),
      operatorName,
      windowsUser: DEFAULT_WINDOWS_USER,
      operatedAt: ts,
    });
    return Response.json({ ok: true });
  }

  if (body.action === "assign_doc_type") {
    const docTypeName = String(body.docTypeName);
    const [dt] = await db.select().from(docTypes).where(eq(docTypes.name, docTypeName));
    const tpl = dt
      ? (await db.select().from(docTemplates).where(eq(docTemplates.docTypeId, dt.id))).find((t) => t.status === "enabled")
      : undefined;

    await db
      .update(documents)
      .set({
        docTypeId: dt?.id ?? null,
        docTypeName: dt?.name ?? docTypeName,
        templateId: tpl?.id ?? null,
        templateVersion: tpl?.version ?? "",
        updatedAt: ts,
      })
      .where(eq(documents.id, docId));

    await runCaseProofread(doc.caseId, operatorName);
    return Response.json({ ok: true });
  }

  if (body.action === "rotate_page") {
    const pageId = Number(body.pageId);
    const delta = Number(body.delta || 90);
    const [pg] = await db.select().from(documentPages).where(eq(documentPages.id, pageId));
    if (pg) {
      const nextRot = (pg.rotation + delta + 360) % 360;
      await db.update(documentPages).set({ rotation: nextRot }).where(eq(documentPages.id, pageId));
    }
    return Response.json({ ok: true });
  }

  if (body.action === "toggle_contrast") {
    const pageId = Number(body.pageId);
    const [pg] = await db.select().from(documentPages).where(eq(documentPages.id, pageId));
    if (pg) {
      await db.update(documentPages).set({ contrastBoost: !pg.contrastBoost }).where(eq(documentPages.id, pageId));
    }
    return Response.json({ ok: true });
  }

  if (body.action === "split_double_page") {
    const pageId = Number(body.pageId);
    const [pg] = await db.select().from(documentPages).where(eq(documentPages.id, pageId));
    if (!pg) return Response.json({ error: "页面不存在" }, { status: 404 });

    await db.update(documentPages).set({ sheetIndex: "left" }).where(eq(documentPages.id, pageId));
    const [rightPg] = await db
      .insert(documentPages)
      .values({
        documentId: docId,
        pageIndex: pg.pageIndex + 1,
        imageData: pg.imageData,
        originalPageNo: pg.originalPageNo,
        sheetIndex: "right",
        rotation: pg.rotation,
        width: pg.width,
        height: pg.height,
        isTextPdf: pg.isTextPdf,
        textLayerStatus: pg.textLayerStatus,
        pipeline: pg.pipeline,
        diagnosticNote: "从双页并排照片拆分出右半页",
        ocrStatus: "done",
        meanConfidence: pg.meanConfidence,
        qualityFlagsJson: pg.qualityFlagsJson,
        rawText: pg.rawText,
      })
      .returning();

    const oldBlocks = await db.select().from(ocrBlocks).where(eq(ocrBlocks.pageId, pageId));
    if (oldBlocks.length > 0) {
      await db.insert(ocrBlocks).values(
        oldBlocks.map((b) => ({
          pageId: rightPg.id,
          blockIndex: b.blockIndex,
          text: b.text,
          originalText: b.originalText,
          confidence: b.confidence,
          bboxJson: b.bboxJson,
          source: b.source,
          fieldCode: b.fieldCode,
        }))
      );
    }
    await db
      .update(documents)
      .set({ pageCount: doc.pageCount + 1, updatedAt: ts })
      .where(eq(documents.id, docId));
    return Response.json({ ok: true });
  }

  if (body.action === "void") {
    await db
      .update(documents)
      .set({ isVoid: true, voidReason: String(body.reason || "人工移入回收站"), status: "已作废", updatedAt: ts })
      .where(eq(documents.id, docId));
    await db.insert(operationLogs).values({
      operatorName,
      windowsUser: DEFAULT_WINDOWS_USER,
      operatedAt: ts,
      actionType: "作废文书",
      objectType: "文书",
      objectId: doc.title,
      detailJson: { docId },
      result: "成功",
    });
    await runCaseProofread(doc.caseId, operatorName);
    return Response.json({ ok: true });
  }

  return Response.json({ error: "未知操作" }, { status: 400 });
}
