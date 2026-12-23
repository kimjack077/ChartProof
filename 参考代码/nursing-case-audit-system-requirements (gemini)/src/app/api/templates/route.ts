import { NextRequest } from "next/server";
import { db } from "@/db";
import {
  docTemplates,
  docTypes,
  operationLogs,
  templateFields,
} from "@/db/schema";
import { asc, eq } from "drizzle-orm";
import { DEFAULT_OPERATOR_NAME, DEFAULT_WINDOWS_USER, nowIso } from "@/lib/constants";
import { ensureSeeded } from "@/lib/seed-data";
import { generateNursingFormPage } from "@/lib/form-renderer";

export const dynamic = "force-dynamic";

export async function GET() {
  await ensureSeeded();
  const types = await db.select().from(docTypes).orderBy(asc(docTypes.sortOrder), asc(docTypes.id));
  const templates = await db.select().from(docTemplates).orderBy(asc(docTemplates.id));
  const fields = await db.select().from(templateFields).orderBy(asc(templateFields.sortOrder), asc(templateFields.id));

  return Response.json({
    docTypes: types,
    templates: templates.map((t) => ({
      ...t,
      fields: fields.filter((f) => f.templateId === t.id),
    })),
  });
}

export async function POST(req: NextRequest) {
  await ensureSeeded();
  const body = await req.json();
  const ts = nowIso();
  const operatorName = String(body.operatorName || DEFAULT_OPERATOR_NAME);

  // Add or toggle document type (FR-16)
  if (body.action === "create_doc_type") {
    const [created] = await db
      .insert(docTypes)
      .values({
        code: String(body.code || `CUSTOM_${Date.now().toString().slice(-4)}`),
        abbreviation: String(body.abbreviation || "ZDY"),
        name: String(body.name),
        description: String(body.description || ""),
        enabled: true,
        sortOrder: Number(body.sortOrder || 99),
      })
      .returning();

    await db.insert(operationLogs).values({
      operatorName,
      windowsUser: DEFAULT_WINDOWS_USER,
      operatedAt: ts,
      actionType: "新增文书类型",
      objectType: "文书类型",
      objectId: created.name,
      detailJson: created,
      result: "成功",
    });
    return Response.json({ ok: true, docType: created });
  }

  if (body.action === "toggle_doc_type") {
    await db
      .update(docTypes)
      .set({ enabled: Boolean(body.enabled) })
      .where(eq(docTypes.id, Number(body.id)));
    return Response.json({ ok: true });
  }

  // Create or clone template version (FR-17, FR-19)
  if (body.action === "create_template") {
    const docTypeId = Number(body.docTypeId);
    const cloneFromId = body.cloneFromId ? Number(body.cloneFromId) : null;
    const existingForType = await db.select().from(docTemplates).where(eq(docTemplates.docTypeId, docTypeId));
    const nextVer = `v${existingForType.length + 1}`;

    const [created] = await db
      .insert(docTemplates)
      .values({
        docTypeId,
        name: String(body.name || `自定义模板 ${nextVer}`),
        version: String(body.version || nextVer),
        status: "draft",
        pageCountHint: Number(body.pageCountHint || 1),
        layout: String(body.layout || "single"),
        isPreset: false,
        configJson: (body.configJson as Record<string, unknown>) ?? { hisPrinter: "Microsoft Print to PDF" },
        createdBy: operatorName,
        createdAt: ts,
        note: String(body.note || ""),
      })
      .returning();

    if (cloneFromId) {
      const sourceFields = await db.select().from(templateFields).where(eq(templateFields.templateId, cloneFromId));
      if (sourceFields.length > 0) {
        await db.insert(templateFields).values(
          sourceFields.map((f) => ({
            templateId: created.id,
            fieldCode: f.fieldCode,
            name: f.name,
            dataType: f.dataType,
            regionType: f.regionType,
            unit: f.unit,
            required: f.required,
            pageIndex: f.pageIndex,
            bboxJson: f.bboxJson,
            extractStrategyJson: f.extractStrategyJson,
            qualityRuleJson: f.qualityRuleJson,
            semanticRole: f.semanticRole,
            sortOrder: f.sortOrder,
          }))
        );
      }
    }

    await db.insert(operationLogs).values({
      operatorName,
      windowsUser: DEFAULT_WINDOWS_USER,
      operatedAt: ts,
      actionType: "新建文书模板",
      objectType: "文书模板",
      objectId: `${created.name} (${created.version})`,
      detailJson: { docTypeId, cloneFromId },
      result: "成功",
    });

    return Response.json({ ok: true, template: created });
  }

  // Upsert template field (FR-18, FR-19)
  if (body.action === "upsert_field") {
    if (body.id) {
      await db
        .update(templateFields)
        .set({
          fieldCode: String(body.fieldCode),
          name: String(body.name),
          dataType: String(body.dataType || "text"),
          regionType: String(body.regionType || "text"),
          unit: String(body.unit || ""),
          required: Boolean(body.required),
          pageIndex: Number(body.pageIndex || 1),
          bboxJson: Array.isArray(body.bboxJson) ? body.bboxJson.map(Number) : [0.3, 0.2, 0.9, 0.25],
          semanticRole: String(body.semanticRole || ""),
        })
        .where(eq(templateFields.id, Number(body.id)));
    } else {
      await db.insert(templateFields).values({
        templateId: Number(body.templateId),
        fieldCode: String(body.fieldCode),
        name: String(body.name),
        dataType: String(body.dataType || "text"),
        regionType: String(body.regionType || "text"),
        unit: String(body.unit || ""),
        required: Boolean(body.required),
        pageIndex: Number(body.pageIndex || 1),
        bboxJson: Array.isArray(body.bboxJson) ? body.bboxJson.map(Number) : [0.3, 0.2, 0.9, 0.25],
        extractStrategyJson: { strategy: "anchor_box", anchor: String(body.name) },
        qualityRuleJson: { min_confidence: 0.85, temp_flag: true },
        semanticRole: String(body.semanticRole || ""),
        sortOrder: Number(body.sortOrder || 99),
      });
    }

    await db.insert(operationLogs).values({
      operatorName,
      windowsUser: DEFAULT_WINDOWS_USER,
      operatedAt: ts,
      actionType: "维护模板字段",
      objectType: "模板字段",
      objectId: String(body.fieldCode),
      detailJson: body,
      result: "成功",
    });

    return Response.json({ ok: true });
  }

  // Test template extraction on sample page (FR-19)
  if (body.action === "test_extract") {
    const templateId = Number(body.templateId);
    const [tpl] = await db.select().from(docTemplates).where(eq(docTemplates.id, templateId));
    if (!tpl) return Response.json({ error: "模板不存在" }, { status: 404 });
    const [dt] = await db.select().from(docTypes).where(eq(docTypes.id, tpl.docTypeId));
    const fields = await db.select().from(templateFields).where(eq(templateFields.templateId, templateId));

    const sample = generateNursingFormPage({
      docTypeName: dt?.name || "样本预览",
      title: `${tpl.name}_测试样本.pdf`,
      patientName: "样本测试",
      inpatientNo: "TEST001",
      bedNo: "01床",
      admissionDate: ts.slice(0, 10),
      pageIndex: 1,
      isTextPdf: true,
      lines: fields.map((f) => ({
        label: f.name,
        value: `样本提取值 [${f.regionType}] (${f.fieldCode})`,
        fieldCode: f.fieldCode,
      })),
    });

    return Response.json({
      ok: true,
      sampleImage: sample.imageDataUrl,
      extracted: fields.map((f) => ({
        fieldCode: f.fieldCode,
        name: f.name,
        regionType: f.regionType,
        bbox: f.bboxJson,
        extractedValue: `样本提取值 [${f.regionType}] (${f.fieldCode})`,
        confidence: f.regionType === "curve" ? 0.78 : 0.96,
      })),
    });
  }

  return Response.json({ error: "未知操作" }, { status: 400 });
}
