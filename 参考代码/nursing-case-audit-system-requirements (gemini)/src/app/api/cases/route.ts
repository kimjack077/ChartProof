import { NextRequest } from "next/server";
import { db } from "@/db";
import {
  caseGroups,
  caseIdentities,
  caseProfiles,
  docTypes,
  documents,
  expectedDocuments,
  issues,
  manualCheckRecords,
  operationLogs,
  reviewItems,
} from "@/db/schema";
import { desc, eq, inArray } from "drizzle-orm";
import {
  CONCLUSION_SEVERITY_ORDER,
  DEFAULT_OPERATOR_NAME,
  DEFAULT_WINDOWS_USER,
  nowIso,
} from "@/lib/constants";
import { createSimulatedDocument, ensureSeeded } from "@/lib/seed-data";
import { runCaseProofread } from "@/lib/rule-engine";

export const dynamic = "force-dynamic";

export async function GET(req: NextRequest) {
  await ensureSeeded();
  const includeVoid = req.nextUrl.searchParams.get("includeVoid") === "true";

  const allCases = includeVoid
    ? await db.select().from(caseGroups).orderBy(desc(caseGroups.id))
    : await db.select().from(caseGroups).where(eq(caseGroups.isVoid, false)).orderBy(desc(caseGroups.id));

  const allProfiles = await db.select().from(caseProfiles);
  const allDocs = await db.select().from(documents).where(eq(documents.isVoid, false));
  const allIssues = await db.select().from(issues).where(eq(issues.isVoid, false));
  const allReviews = await db.select().from(reviewItems);
  const allManuals = await db.select().from(manualCheckRecords);
  const allExpDocs = await db.select().from(expectedDocuments);

  const profileMap = new Map(allProfiles.map((p) => [p.caseId, p]));

  const enriched = allCases.map((c) => {
    const cDocs = allDocs.filter((d) => d.caseId === c.id);
    const cIssues = allIssues.filter((i) => i.caseId === c.id);
    const cReviews = allReviews.filter((r) => r.caseId === c.id);
    const cManuals = allManuals.filter((m) => m.caseId === c.id);
    const cExp = allExpDocs.filter((e) => e.caseId === c.id);

    let worstConclusion = cDocs.length === 0 ? "待人工复核" : "未发现已配置规则问题";
    for (const d of cDocs) {
      if ((CONCLUSION_SEVERITY_ORDER[d.conclusion] ?? 0) > (CONCLUSION_SEVERITY_ORDER[worstConclusion] ?? 0)) {
        worstConclusion = d.conclusion;
      }
    }
    const pendingReviews = cReviews.filter((r) => r.status === "pending").length;
    if (pendingReviews > 0 && worstConclusion === "未发现已配置规则问题") {
      worstConclusion = "待人工复核";
    }

    const doneIssues = cIssues.filter((i) => i.status === "done").length;
    const ignoredIssues = cIssues.filter((i) => i.status === "ignored").length;
    const pendingIssues = cIssues.filter((i) => i.status === "pending").length;
    const hisModifiedDocs = cDocs.filter((d) => d.status === "已处理").length;

    return {
      ...c,
      profile: profileMap.get(c.id) ?? null,
      docCount: cDocs.length,
      hisModifiedDocs,
      conclusion: worstConclusion,
      issueStats: {
        total: cIssues.length,
        pending: pendingIssues,
        done: doneIssues,
        ignored: ignoredIssues,
      },
      reviewStats: {
        total: cReviews.length,
        pending: pendingReviews,
      },
      manualStats: {
        total: cManuals.length,
        checked: cManuals.filter((m) => m.status !== "unchecked").length,
      },
      expectedMissingCount: cExp.filter((e) => e.status === "missing_review").length,
      documents: cDocs.map((d) => ({
        id: d.id,
        title: d.title,
        docTypeName: d.docTypeName,
        status: d.status,
        conclusion: d.conclusion,
        pageCount: d.pageCount,
        sourceType: d.sourceType,
      })),
    };
  });

  return Response.json({ cases: enriched });
}

export async function POST(req: NextRequest) {
  await ensureSeeded();
  const body = await req.json();
  const ts = nowIso();
  const operatorName = String(body.operatorName || DEFAULT_OPERATOR_NAME);

  // Batch simulated generation for stress test (FR-01 / 10.3)
  if (body.action === "batch_simulate") {
    const count = Math.min(Math.max(Number(body.count ?? 5), 1), 150);
    const allDt = await db.select().from(docTypes);
    const tw = allDt.find((d) => d.name === "体温单");
    const yz = allDt.find((d) => d.name === "医嘱单");
    const createdIds: number[] = [];

    for (let i = 0; i < count; i++) {
      const code = `P20261218-B${String(Date.now()).slice(-4)}${String(i + 1).padStart(3, "0")}`;
      const [cg] = await db
        .insert(caseGroups)
        .values({
          caseCode: code,
          patientName: `批量模拟${i + 1}`,
          inpatientNo: `ZYB${Date.now().toString().slice(-4)}${i + 1}`,
          department: "产房",
          bedNo: `产${(i % 20) + 1}床`,
          admissionDate: "2026-12-18",
          note: "批量质控模拟病例",
          createdBy: operatorName,
          createdAt: ts,
          updatedAt: ts,
        })
        .returning();

      await db.insert(caseProfiles).values({
        caseId: cg.id,
        deliveryMode: i % 2 === 0 ? "顺产" : "剖宫产",
        analgesia: i % 3 === 0,
        critical: false,
        surgery: i % 2 === 1,
        newbornTransfer: false,
        discharged: false,
        fetusCount: 1,
        source: "manual",
        confirmedBy: operatorName,
        confirmedAt: ts,
        updatedAt: ts,
      });

      if (tw) {
        await createSimulatedDocument({
          caseId: cg.id,
          docType: tw,
          title: `${code}_体温单.pdf`,
          patientName: cg.patientName,
          inpatientNo: cg.inpatientNo,
          bedNo: cg.bedNo,
          admissionDate: cg.admissionDate,
          isTextPdf: true,
          lines: [
            { label: "入院生命体征", value: "T 36.7℃ P 80次/分 R 20次/分 Bp 120/78mmHg", fieldCode: "admission_vitals" },
            { label: "大便记录", value: i % 4 === 0 ? "1次（未记录大便量）" : "1次 / 120g", fieldCode: "stool_record" },
            { label: "体重", value: "65kg", fieldCode: "weight" },
            { label: "疼痛评估", value: "入院 1分；分娩 2分；产后2小时 1分", fieldCode: "pain_assessment" },
          ],
        });
      }
      if (yz) {
        await createSimulatedDocument({
          caseId: cg.id,
          docType: yz,
          title: `${code}_医嘱单.pdf`,
          patientName: cg.patientName,
          inpatientNo: cg.inpatientNo,
          bedNo: cg.bedNo,
          admissionDate: cg.admissionDate,
          isTextPdf: true,
          hasSignatureBox: true,
          signaturePresent: i % 3 !== 0,
          lines: [
            { label: "临时医嘱", value: "缩宫素 10U 肌注", fieldCode: "temp_orders" },
            { label: "医嘱接收状态", value: "已接", fieldCode: "order_status" },
          ],
        });
      }
      await runCaseProofread(cg.id, operatorName);
      createdIds.push(cg.id);
    }

    await db.insert(operationLogs).values({
      operatorName,
      windowsUser: DEFAULT_WINDOWS_USER,
      operatedAt: ts,
      actionType: "批量导入模拟病例",
      objectType: "患者组",
      objectId: `BATCH-${count}`,
      detailJson: { count, createdIds },
      result: "成功",
    });

    return Response.json({ ok: true, count: createdIds.length });
  }

  // Merge multiple case groups into target caseId (FR-02)
  if (body.action === "merge") {
    const targetId = Number(body.targetCaseId);
    const sourceIds = (body.sourceCaseIds as number[]).map(Number).filter((id) => id !== targetId);
    if (!targetId || sourceIds.length === 0) {
      return Response.json({ error: "请至少选择两个患者组进行合并" }, { status: 400 });
    }
    await db.update(documents).set({ caseId: targetId, updatedAt: ts }).where(inArray(documents.caseId, sourceIds));
    await db
      .update(caseGroups)
      .set({ isVoid: true, voidReason: `已合并至患者组 #${targetId}`, updatedAt: ts })
      .where(inArray(caseGroups.id, sourceIds));
    await runCaseProofread(targetId, operatorName);
    await db.insert(operationLogs).values({
      operatorName,
      windowsUser: DEFAULT_WINDOWS_USER,
      operatedAt: ts,
      actionType: "合并患者组",
      objectType: "患者组",
      objectId: String(targetId),
      detailJson: { targetId, sourceIds },
      result: "成功",
    });
    return Response.json({ ok: true, targetId });
  }

  // Create new patient group
  const randomSuffix = String(Math.floor(1000 + Math.random() * 9000));
  const caseCode = String(body.caseCode || `P${ts.slice(0, 10).replace(/-/g, "")}-${randomSuffix}`);

  const [created] = await db
    .insert(caseGroups)
    .values({
      caseCode,
      patientName: String(body.patientName || ""),
      inpatientNo: String(body.inpatientNo || ""),
      department: String(body.department || "产房"),
      bedNo: String(body.bedNo || ""),
      admissionDate: String(body.admissionDate || ts.slice(0, 10)),
      note: String(body.note || ""),
      createdBy: operatorName,
      createdAt: ts,
      updatedAt: ts,
    })
    .returning();

  await db.insert(caseProfiles).values({
    caseId: created.id,
    deliveryMode: String(body.deliveryMode || ""),
    analgesia: Boolean(body.analgesia),
    critical: Boolean(body.critical),
    surgery: Boolean(body.surgery),
    newbornTransfer: Boolean(body.newbornTransfer),
    discharged: Boolean(body.discharged),
    fetusCount: Number(body.fetusCount || 1),
    extraJson: (body.extraJson as Record<string, unknown>) ?? {},
    source: "manual",
    confirmedBy: body.deliveryMode ? operatorName : "",
    confirmedAt: body.deliveryMode ? ts : "",
    updatedAt: ts,
  });

  if (body.newbornName || body.babyNo) {
    await db.insert(caseIdentities).values({
      caseId: created.id,
      role: "新生儿",
      patientName: String(body.newbornName || ""),
      babyNo: String(body.babyNo || "B1"),
      gender: String(body.newbornGender || ""),
    });
  }

  await db.insert(operationLogs).values({
    operatorName,
    windowsUser: DEFAULT_WINDOWS_USER,
    operatedAt: ts,
    actionType: "新建患者组",
    objectType: "患者组",
    objectId: created.caseCode,
    detailJson: { patientName: created.patientName, inpatientNo: created.inpatientNo },
    result: "成功",
  });

  return Response.json({ ok: true, caseGroup: created });
}
