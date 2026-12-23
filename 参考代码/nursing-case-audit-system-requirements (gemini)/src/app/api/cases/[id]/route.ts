import { NextRequest } from "next/server";
import { db } from "@/db";
import {
  caseGroups,
  caseIdentities,
  caseProfiles,
  documentPages,
  documents,
  expectedDocuments,
  fieldValues,
  issueActionLogs,
  issues,
  manualCheckRecords,
  ocrBlocks,
  operationLogs,
  reviewItems,
  ruleRuns,
} from "@/db/schema";
import { and, asc, desc, eq, inArray } from "drizzle-orm";
import {
  CONCLUSION_SEVERITY_ORDER,
  DEFAULT_OPERATOR_NAME,
  DEFAULT_WINDOWS_USER,
  nowIso,
} from "@/lib/constants";
import { ensureSeeded } from "@/lib/seed-data";
import { runCaseProofread } from "@/lib/rule-engine";

export const dynamic = "force-dynamic";

export async function GET(_req: NextRequest, context: { params: Promise<{ id: string }> }) {
  await ensureSeeded();
  const { id } = await context.params;
  const caseId = Number(id);
  const [cg] = await db.select().from(caseGroups).where(eq(caseGroups.id, caseId));
  if (!cg) return Response.json({ error: "患者组不存在" }, { status: 404 });

  const [profile] = await db.select().from(caseProfiles).where(eq(caseProfiles.caseId, caseId));
  const identities = await db.select().from(caseIdentities).where(eq(caseIdentities.caseId, caseId));
  const docs = await db
    .select()
    .from(documents)
    .where(and(eq(documents.caseId, caseId), eq(documents.isVoid, false)))
    .orderBy(asc(documents.id));

  const docIds = docs.map((d) => d.id);
  const pages =
    docIds.length > 0
      ? await db.select().from(documentPages).where(inArray(documentPages.documentId, docIds)).orderBy(asc(documentPages.pageIndex))
      : [];
  const pageIds = pages.map((p) => p.id);
  const blocks =
    pageIds.length > 0
      ? await db.select().from(ocrBlocks).where(inArray(ocrBlocks.pageId, pageIds)).orderBy(asc(ocrBlocks.blockIndex))
      : [];
  const fValues =
    docIds.length > 0 ? await db.select().from(fieldValues).where(inArray(fieldValues.documentId, docIds)) : [];
  const caseIssues = await db
    .select()
    .from(issues)
    .where(and(eq(issues.caseId, caseId), eq(issues.isVoid, false)))
    .orderBy(asc(issues.id));
  const caseReviews = await db
    .select()
    .from(reviewItems)
    .where(eq(reviewItems.caseId, caseId))
    .orderBy(asc(reviewItems.id));
  const caseManuals = await db
    .select()
    .from(manualCheckRecords)
    .where(eq(manualCheckRecords.caseId, caseId))
    .orderBy(asc(manualCheckRecords.id));
  const expDocs = await db.select().from(expectedDocuments).where(eq(expectedDocuments.caseId, caseId));
  const runs = await db.select().from(ruleRuns).where(eq(ruleRuns.caseId, caseId));
  const actionLogs =
    docIds.length > 0
      ? await db
          .select()
          .from(issueActionLogs)
          .where(inArray(issueActionLogs.documentId, docIds))
          .orderBy(desc(issueActionLogs.id))
      : [];

  let worstConclusion = docs.length === 0 ? "待人工复核" : "未发现已配置规则问题";
  for (const d of docs) {
    if ((CONCLUSION_SEVERITY_ORDER[d.conclusion] ?? 0) > (CONCLUSION_SEVERITY_ORDER[worstConclusion] ?? 0)) {
      worstConclusion = d.conclusion;
    }
  }
  if (caseReviews.some((r) => r.status === "pending") && worstConclusion === "未发现已配置规则问题") {
    worstConclusion = "待人工复核";
  }

  return Response.json({
    caseGroup: cg,
    profile: profile ?? null,
    identities,
    conclusion: worstConclusion,
    documents: docs.map((d) => ({
      ...d,
      pages: pages
        .filter((p) => p.documentId === d.id)
        .map((p) => ({
          ...p,
          blocks: blocks.filter((b) => b.pageId === p.id),
        })),
      fieldValues: fValues.filter((f) => f.documentId === d.id),
      ruleRuns: runs.filter((r) => r.documentId === d.id),
    })),
    issues: caseIssues,
    reviewItems: caseReviews,
    manualChecks: caseManuals,
    expectedDocuments: expDocs,
    actionLogs,
  });
}

export async function PATCH(req: NextRequest, context: { params: Promise<{ id: string }> }) {
  await ensureSeeded();
  const { id } = await context.params;
  const caseId = Number(id);
  const body = await req.json();
  const ts = nowIso();
  const operatorName = String(body.operatorName || DEFAULT_OPERATOR_NAME);

  const [cg] = await db.select().from(caseGroups).where(eq(caseGroups.id, caseId));
  if (!cg) return Response.json({ error: "患者组不存在" }, { status: 404 });

  if (body.action === "update_group") {
    await db
      .update(caseGroups)
      .set({
        caseCode: body.caseCode !== undefined ? String(body.caseCode) : cg.caseCode,
        patientName: body.patientName !== undefined ? String(body.patientName) : cg.patientName,
        inpatientNo: body.inpatientNo !== undefined ? String(body.inpatientNo) : cg.inpatientNo,
        department: body.department !== undefined ? String(body.department) : cg.department,
        bedNo: body.bedNo !== undefined ? String(body.bedNo) : cg.bedNo,
        admissionDate: body.admissionDate !== undefined ? String(body.admissionDate) : cg.admissionDate,
        note: body.note !== undefined ? String(body.note) : cg.note,
        updatedAt: ts,
      })
      .where(eq(caseGroups.id, caseId));
    await runCaseProofread(caseId, operatorName);
    return Response.json({ ok: true });
  }

  if (body.action === "update_profile") {
    const existing = await db.select().from(caseProfiles).where(eq(caseProfiles.caseId, caseId));
    const profileValues = {
      deliveryMode: String(body.deliveryMode ?? ""),
      analgesia: Boolean(body.analgesia),
      critical: Boolean(body.critical),
      surgery: Boolean(body.surgery),
      newbornTransfer: Boolean(body.newbornTransfer),
      discharged: Boolean(body.discharged),
      fetusCount: Number(body.fetusCount || 1),
      extraJson: (body.extraJson as Record<string, unknown>) ?? {},
      source: String(body.source || "manual"),
      confirmedBy: operatorName,
      confirmedAt: ts,
      updatedAt: ts,
    };
    if (existing.length > 0) {
      await db.update(caseProfiles).set(profileValues).where(eq(caseProfiles.caseId, caseId));
    } else {
      await db.insert(caseProfiles).values({ caseId, ...profileValues });
    }
    await db.insert(operationLogs).values({
      operatorName,
      windowsUser: DEFAULT_WINDOWS_USER,
      operatedAt: ts,
      actionType: "病例概况修改",
      objectType: "患者组",
      objectId: cg.caseCode,
      detailJson: profileValues,
      result: "成功",
    });
    const result = await runCaseProofread(caseId, operatorName);
    return Response.json({ ok: true, proofread: result });
  }

  if (body.action === "confirm_expected_doc") {
    const expId = Number(body.expectedDocId);
    const status = String(body.status); // confirmed_missing / not_applicable
    const note = String(body.note || "");
    await db
      .update(expectedDocuments)
      .set({
        status,
        confirmedBy: operatorName,
        confirmedAt: ts,
        note,
      })
      .where(eq(expectedDocuments.id, expId));

    await db.insert(operationLogs).values({
      operatorName,
      windowsUser: DEFAULT_WINDOWS_USER,
      operatedAt: ts,
      actionType: "应有文书确认",
      objectType: "患者组",
      objectId: cg.caseCode,
      detailJson: { expId, status, note },
      result: "成功",
    });

    const result = await runCaseProofread(caseId, operatorName);
    return Response.json({ ok: true, proofread: result });
  }

  if (body.action === "split_document") {
    const docId = Number(body.documentId);
    const newCode = `P${ts.slice(0, 10).replace(/-/g, "")}-${Math.floor(1000 + Math.random() * 9000)}`;
    const [newCase] = await db
      .insert(caseGroups)
      .values({
        caseCode: newCode,
        patientName: String(body.newPatientName || `${cg.patientName}(拆分)`),
        inpatientNo: String(body.newInpatientNo || ""),
        department: cg.department,
        bedNo: "",
        admissionDate: cg.admissionDate,
        note: `从患者组 ${cg.caseCode} 拆分`,
        createdBy: operatorName,
        createdAt: ts,
        updatedAt: ts,
      })
      .returning();

    await db.insert(caseProfiles).values({
      caseId: newCase.id,
      deliveryMode: "",
      updatedAt: ts,
    });
    await db.update(documents).set({ caseId: newCase.id, updatedAt: ts }).where(eq(documents.id, docId));
    await runCaseProofread(caseId, operatorName);
    await runCaseProofread(newCase.id, operatorName);
    await db.insert(operationLogs).values({
      operatorName,
      windowsUser: DEFAULT_WINDOWS_USER,
      operatedAt: ts,
      actionType: "拆分患者组",
      objectType: "文书",
      objectId: String(docId),
      detailJson: { fromCaseId: caseId, toCaseId: newCase.id },
      result: "成功",
    });
    return Response.json({ ok: true, newCaseId: newCase.id });
  }

  if (body.action === "add_identity") {
    const [ident] = await db
      .insert(caseIdentities)
      .values({
        caseId,
        role: String(body.role || "新生儿"),
        patientName: String(body.patientName || ""),
        inpatientNo: String(body.inpatientNo || ""),
        babyNo: String(body.babyNo || ""),
        gender: String(body.gender || ""),
        birthTime: String(body.birthTime || ""),
        note: String(body.note || ""),
      })
      .returning();
    return Response.json({ ok: true, identity: ident });
  }

  return Response.json({ error: "未知操作" }, { status: 400 });
}

export async function DELETE(req: NextRequest, context: { params: Promise<{ id: string }> }) {
  await ensureSeeded();
  const { id } = await context.params;
  const caseId = Number(id);
  const ts = nowIso();
  const reason = req.nextUrl.searchParams.get("reason") || "人工移入回收站";
  const [cg] = await db.select().from(caseGroups).where(eq(caseGroups.id, caseId));
  if (!cg) return Response.json({ error: "患者组不存在" }, { status: 404 });

  await db
    .update(caseGroups)
    .set({ isVoid: true, voidReason: reason, updatedAt: ts })
    .where(eq(caseGroups.id, caseId));

  await db.insert(operationLogs).values({
    operatorName: DEFAULT_OPERATOR_NAME,
    windowsUser: DEFAULT_WINDOWS_USER,
    operatedAt: ts,
    actionType: "作废患者组",
    objectType: "患者组",
    objectId: cg.caseCode,
    detailJson: { reason },
    result: "成功",
  });

  return Response.json({ ok: true });
}
