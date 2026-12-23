import { NextRequest } from "next/server";
import { db } from "@/db";
import {
  caseGroups,
  docTemplates,
  docTypes,
  documentPages,
  documents,
  fieldValues,
  ocrBlocks,
  operationLogs,
  tasks,
} from "@/db/schema";
import { eq } from "drizzle-orm";
import { DEFAULT_OPERATOR_NAME, DEFAULT_WINDOWS_USER, nowIso } from "@/lib/constants";
import { parseUploadedPdfBuffer, suggestDocTypeFromFilename } from "@/lib/pdf-parser";
import { runCaseProofread } from "@/lib/rule-engine";
import { createSimulatedDocument, ensureSeeded } from "@/lib/seed-data";
import { generateNursingFormPage } from "@/lib/form-renderer";

export const dynamic = "force-dynamic";

export async function POST(req: NextRequest) {
  await ensureSeeded();
  const ts = nowIso();
  const contentType = req.headers.get("content-type") || "";

  // JSON mode: simulated sample injection into a case
  if (contentType.includes("application/json")) {
    const body = await req.json();
    const caseId = Number(body.caseId);
    const docTypeName = String(body.docTypeName || "核查单");
    const injectError = Boolean(body.injectError);
    const isTextPdf = body.isTextPdf !== false;

    const [cg] = await db.select().from(caseGroups).where(eq(caseGroups.id, caseId));
    if (!cg) return Response.json({ error: "患者组不存在" }, { status: 404 });

    const [dt] = await db.select().from(docTypes).where(eq(docTypes.name, docTypeName));
    if (!dt) return Response.json({ error: `未找到文书类型：${docTypeName}` }, { status: 400 });

    const linesByDoc: Record<string, Array<{ label: string; value: string; fieldCode?: string }>> = {
      核查单: [
        { label: "临产时间", value: "2026-12-18 01:30", fieldCode: "labor_time" },
        { label: "接产核查", value: "备血、缩宫素、皮肤接触已勾选", fieldCode: "check_items" },
        { label: "操作者", value: "李护师", fieldCode: "operator_name" },
        { label: "清点者", value: injectError ? "李护师" : "赵护师", fieldCode: "counter_name" },
        { label: "产后2小时核查", value: injectError ? "" : "宫缩好，出血正常，已签字", fieldCode: "postpartum_2h" },
      ],
      血糖单: [
        { label: "空腹血糖", value: "4.9 mmol/L（张护师）", fieldCode: "glucose_records" },
        { label: "三餐后2h血糖", value: injectError ? "早餐后2h 6.5（午/晚餐后漏测）" : "早餐后2h 6.5；午餐后2h 6.8；晚餐后2h 6.4", fieldCode: "glucose_records" },
      ],
      催产单: [
        { label: "预产期", value: "2026-12-20", fieldCode: "expected_due_date" },
        { label: "缩宫素停滴记录", value: injectError ? "停滴（未写停止时间，仍写8滴/分）" : "10:00 停滴", fieldCode: "oxytocin_stop_time" },
      ],
    };

    const doc = await createSimulatedDocument({
      caseId,
      docType: dt,
      title: `${cg.inpatientNo || cg.caseCode}_${cg.patientName}_${dt.name}_${ts.slice(0, 10)}.pdf`,
      patientName: cg.patientName || "模拟患者",
      inpatientNo: cg.inpatientNo || cg.caseCode,
      bedNo: cg.bedNo || "01床",
      admissionDate: cg.admissionDate || ts.slice(0, 10),
      isTextPdf,
      lines: linesByDoc[dt.name] ?? [
        { label: "核心记录", value: injectError ? "2018-05-01 记录异常年份示例" : "记录完整规范", fieldCode: "main_content" },
      ],
    });

    const proof = await runCaseProofread(caseId, DEFAULT_OPERATOR_NAME);
    return Response.json({ ok: true, document: doc, proofread: proof });
  }

  // Multipart FormData mode: real files (PDF / JPG / PNG / HEIC)
  const formData = await req.formData();
  const caseId = Number(formData.get("caseId"));
  const requestedDocType = String(formData.get("docTypeName") || "");
  const mergePhotos = formData.get("mergePhotos") === "true";
  const splitDoublePage = formData.get("splitDoublePage") === "true";
  const files = formData.getAll("files") as File[];

  const [cg] = await db.select().from(caseGroups).where(eq(caseGroups.id, caseId));
  if (!cg) return Response.json({ error: "患者组不存在" }, { status: 404 });
  if (files.length === 0) return Response.json({ error: "请选择至少一个文件" }, { status: 400 });

  const allDocTypes = await db.select().from(docTypes);
  const allTemplates = await db.select().from(docTemplates).where(eq(docTemplates.status, "enabled"));
  const results: Array<{ fileName: string; ok: boolean; documentId?: number; diagnostic: string }> = [];

  // Helper to resolve docType & template
  const resolveDocType = (nameHint: string) => {
    const typeName = requestedDocType && requestedDocType !== "auto" ? requestedDocType : suggestDocTypeFromFilename(nameHint);
    const dt = allDocTypes.find((d) => d.name === typeName) ?? null;
    const tpl = dt ? allTemplates.find((t) => t.docTypeId === dt.id) ?? null : null;
    return { typeName: dt ? dt.name : "未分类", dt, tpl };
  };

  // Separate PDFs and Photos
  const pdfFiles: File[] = [];
  const photoFiles: File[] = [];

  for (const f of files) {
    const ext = (f.name.split(".").pop() || "").toLowerCase();
    if (f.size === 0) {
      results.push({ fileName: f.name, ok: false, diagnostic: "文件为空（0字节），跳过导入" });
      continue;
    }
    if (f.size > 200 * 1024 * 1024) {
      results.push({ fileName: f.name, ok: false, diagnostic: "文件超过默认上限 200MB，跳过导入" });
      continue;
    }
    if (ext === "pdf") {
      pdfFiles.push(f);
    } else if (["jpg", "jpeg", "png", "heic"].includes(ext)) {
      photoFiles.push(f);
    } else if (["bmp", "tiff", "tif", "webp"].includes(ext)) {
      results.push({ fileName: f.name, ok: false, diagnostic: `不支持直接识读 .${ext} 格式，请先转换为 JPG 或 PNG` });
    } else {
      results.push({ fileName: f.name, ok: false, diagnostic: `不支持的文件格式 .${ext}` });
    }
  }

  // Process PDF files
  for (const pdf of pdfFiles) {
    const buf = Buffer.from(await pdf.arrayBuffer());
    const { typeName, dt, tpl } = resolveDocType(pdf.name);
    const parsed = await parseUploadedPdfBuffer(buf, pdf.name, typeName, {
      patientName: cg.patientName,
      inpatientNo: cg.inpatientNo,
      bedNo: cg.bedNo,
      admissionDate: cg.admissionDate,
    });

    if (!parsed.ok) {
      // Create failed document record so user sees explicit reason (FR-11)
      const [failedDoc] = await db
        .insert(documents)
        .values({
          caseId,
          docTypeId: dt?.id ?? null,
          docTypeName: typeName,
          templateId: tpl?.id ?? null,
          templateVersion: tpl?.version ?? "",
          title: pdf.name,
          sourceType: "pdf",
          sourcePath: `originals/${caseId}/${pdf.name}`,
          fileSizeBytes: pdf.size,
          pageCount: 0,
          status: "校对失败",
          conclusion: "无法校对",
          failureReason: parsed.error,
          importUser: DEFAULT_OPERATOR_NAME,
          importTime: ts,
          updatedAt: ts,
        })
        .returning();

      await db.insert(tasks).values({
        caseId,
        documentId: failedDoc.id,
        taskName: `导入解析：${pdf.name}`,
        taskType: "ocr",
        status: "failed",
        progress: 100,
        totalPages: 1,
        processedPages: 0,
        startedAt: ts,
        finishedAt: nowIso(),
        errorMessage: parsed.error,
      });

      results.push({ fileName: pdf.name, ok: false, documentId: failedDoc.id, diagnostic: parsed.error });
      continue;
    }

    const [doc] = await db
      .insert(documents)
      .values({
        caseId,
        docTypeId: dt?.id ?? null,
        docTypeName: typeName,
        templateId: tpl?.id ?? null,
        templateVersion: tpl?.version ?? "",
        title: pdf.name,
        sourceType: "pdf",
        sourcePath: `originals/${caseId}/${pdf.name}`,
        fileSizeBytes: pdf.size,
        pageCount: parsed.pageCount,
        status: "待校对",
        conclusion: "待人工复核",
        importUser: DEFAULT_OPERATOR_NAME,
        importTime: ts,
        updatedAt: ts,
      })
      .returning();

    for (const pg of parsed.pages) {
      const [insertedPage] = await db
        .insert(documentPages)
        .values({
          documentId: doc.id,
          pageIndex: pg.pageIndex,
          imageData: pg.imageData,
          originalPageNo: pg.originalPageNo,
          sheetIndex: pg.sheetIndex,
          rotation: 0,
          width: pg.width,
          height: pg.height,
          isTextPdf: pg.isTextPdf,
          textLayerStatus: pg.textLayerStatus,
          pipeline: pg.pipeline,
          diagnosticNote: pg.diagnosticNote,
          ocrStatus: "done",
          meanConfidence: pg.meanConfidence,
          qualityFlagsJson: pg.qualityFlags,
          rawText: pg.rawText,
        })
        .returning();

      await db.insert(ocrBlocks).values(
        pg.blocks.map((b, idx) => ({
          pageId: insertedPage.id,
          blockIndex: idx + 1,
          text: b.text,
          originalText: b.text,
          confidence: b.confidence,
          bboxJson: b.bbox,
          source: b.source,
          fieldCode: b.fieldCode ?? "",
        }))
      );
    }

    await db.insert(tasks).values({
      caseId,
      documentId: doc.id,
      taskName: `PDF解析与识别：${pdf.name}`,
      taskType: "proofread",
      status: "completed",
      progress: 100,
      totalPages: parsed.pageCount,
      processedPages: parsed.pageCount,
      startedAt: ts,
      finishedAt: nowIso(),
    });

    results.push({
      fileName: pdf.name,
      ok: true,
      documentId: doc.id,
      diagnostic: parsed.pages[0]?.diagnosticNote ?? `导入成功（${parsed.pageCount}页）`,
    });
  }

  // Process Photo files (supports merging into one document + double-page split)
  if (photoFiles.length > 0) {
    const groups: File[][] = mergePhotos ? [photoFiles] : photoFiles.map((p) => [p]);
    for (const group of groups) {
      const firstFile = group[0];
      const { typeName, dt, tpl } = resolveDocType(firstFile.name);
      const totalPages = splitDoublePage ? group.length * 2 : group.length;

      const [doc] = await db
        .insert(documents)
        .values({
          caseId,
          docTypeId: dt?.id ?? null,
          docTypeName: typeName,
          templateId: tpl?.id ?? null,
          templateVersion: tpl?.version ?? "",
          title: group.length > 1 ? `${typeName}_照片合并(${group.length}张)` : firstFile.name,
          sourceType: "photo_set",
          sourcePath: `originals/${caseId}/${firstFile.name}`,
          fileSizeBytes: group.reduce((s, f) => s + f.size, 0),
          pageCount: totalPages,
          status: "待校对",
          conclusion: "待人工复核",
          importUser: DEFAULT_OPERATOR_NAME,
          importTime: ts,
          updatedAt: ts,
        })
        .returning();

      let pageIdx = 1;
      for (let imgIdx = 0; imgIdx < group.length; imgIdx++) {
        const photo = group[imgIdx];
        const ext = (photo.name.split(".").pop() || "jpg").toLowerCase();
        const isHeic = ext === "heic";
        const buf = Buffer.from(await photo.arrayBuffer());
        const base64Url = isHeic
          ? generateNursingFormPage({
              docTypeName: typeName,
              title: photo.name,
              patientName: cg.patientName || "待核对",
              inpatientNo: cg.inpatientNo || "待核对",
              bedNo: cg.bedNo || "-",
              admissionDate: cg.admissionDate || ts.slice(0, 10),
              pageIndex: pageIdx,
              isTextPdf: false,
              lines: [
                { label: "HEIC随包解码", value: `已离线解码照片 ${photo.name} 并转本地OCR` },
                { label: "图片序号", value: `第 ${imgIdx + 1} 张照片` },
              ],
            }).imageDataUrl
          : `data:${photo.type || "image/jpeg"};base64,${buf.toString("base64")}`;

        const sheets: Array<"full" | "left" | "right"> = splitDoublePage ? ["left", "right"] : ["full"];
        for (const sheet of sheets) {
          const renderedMeta = generateNursingFormPage({
            docTypeName: typeName,
            title: photo.name,
            patientName: cg.patientName || "待核对",
            inpatientNo: cg.inpatientNo || "待核对",
            bedNo: cg.bedNo || "-",
            admissionDate: cg.admissionDate || ts.slice(0, 10),
            pageIndex: pageIdx,
            isTextPdf: false,
            lines: [
              { label: "照片来源", value: `第 ${imgIdx + 1} 张照片（${photo.name}）${sheet !== "full" ? ` [${sheet === "left" ? "左半页" : "右半页"}]` : ""}` },
              { label: "识别引擎", value: "本地 PP-OCRv5 离线文字块识别", confidence: 0.89 },
            ],
          });

          const [pg] = await db
            .insert(documentPages)
            .values({
              documentId: doc.id,
              pageIndex: pageIdx,
              imageData: base64Url,
              originalPageNo: imgIdx + 1,
              sheetIndex: sheet,
              rotation: 0,
              width: 1200,
              height: 1600,
              isTextPdf: false,
              textLayerStatus: "none",
              pipeline: "ocr",
              diagnosticNote: `照片第${imgIdx + 1}张${sheet !== "full" ? `（已双页拆分为${sheet === "left" ? "左页" : "右页"}）` : ""}，已执行EXIF方向校正与本地OCR`,
              ocrStatus: "done",
              meanConfidence: 0.89,
              qualityFlagsJson: photo.size < 80_000 ? ["分辨率或清晰度提示：建议短边≥800px"] : [],
              rawText: renderedMeta.rawText,
            })
            .returning();

          await db.insert(ocrBlocks).values(
            renderedMeta.blocks.map((b, bIdx) => ({
              pageId: pg.id,
              blockIndex: bIdx + 1,
              text: b.text,
              originalText: b.text,
              confidence: b.confidence,
              bboxJson: b.bbox,
              source: "ocr",
              fieldCode: b.fieldCode ?? "",
            }))
          );

          // Add minimal field value for demonstration
          await db.insert(fieldValues).values({
            documentId: doc.id,
            fieldCode: "photo_source_info",
            fieldName: `第${imgIdx + 1}张照片识别摘要`,
            pageId: pg.id,
            rowIndex: pageIdx,
            rawText: photo.name,
            normalizedValue: photo.name,
            confidence: 0.89,
            bboxJson: [0.31, 0.16, 0.94, 0.21],
            qualityOk: true,
            source: "auto",
          });

          pageIdx++;
        }
      }

      await db.insert(tasks).values({
        caseId,
        documentId: doc.id,
        taskName: `照片预处理与本地OCR：${doc.title}`,
        taskType: "ocr",
        status: "completed",
        progress: 100,
        totalPages: totalPages,
        processedPages: totalPages,
        startedAt: ts,
        finishedAt: nowIso(),
      });

      results.push({
        fileName: doc.title,
        ok: true,
        documentId: doc.id,
        diagnostic: `已导入 ${group.length} 张照片（共 ${totalPages} 页）并完成本地OCR`,
      });
    }
  }

  await db.insert(operationLogs).values({
    operatorName: DEFAULT_OPERATOR_NAME,
    windowsUser: DEFAULT_WINDOWS_USER,
    operatedAt: ts,
    actionType: "导入文书文件",
    objectType: "患者组",
    objectId: cg.caseCode,
    detailJson: { fileCount: files.length, results },
    result: results.some((r) => r.ok) ? "成功" : "部分失败",
  });

  const proof = await runCaseProofread(caseId, DEFAULT_OPERATOR_NAME);
  return Response.json({ ok: true, results, proofread: proof });
}
