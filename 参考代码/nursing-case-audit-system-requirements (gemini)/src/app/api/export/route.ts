import { NextRequest } from "next/server";
import { db } from "@/db";
import {
  caseGroups,
  documents,
  issues,
  manualCheckRecords,
  operationLogs,
  reviewItems,
  ruleRuns,
} from "@/db/schema";
import { and, eq, inArray } from "drizzle-orm";
import * as XLSX from "xlsx";
import { PDFDocument, StandardFonts, rgb } from "pdf-lib";
import { DEFAULT_OPERATOR_NAME, DEFAULT_WINDOWS_USER, nowIso } from "@/lib/constants";
import { ensureSeeded } from "@/lib/seed-data";

export const dynamic = "force-dynamic";

export async function GET(req: NextRequest) {
  await ensureSeeded();
  const caseIdParam = req.nextUrl.searchParams.get("caseId");
  const format = (req.nextUrl.searchParams.get("format") || "json").toLowerCase();
  const includePatientId = req.nextUrl.searchParams.get("includePatientId") !== "false";

  const targetCases = caseIdParam
    ? await db.select().from(caseGroups).where(eq(caseGroups.id, Number(caseIdParam)))
    : await db.select().from(caseGroups).where(eq(caseGroups.isVoid, false));

  const caseIds = targetCases.map((c) => c.id);
  const allDocs =
    caseIds.length > 0
      ? await db.select().from(documents).where(and(inArray(documents.caseId, caseIds), eq(documents.isVoid, false)))
      : [];
  const allIssues =
    caseIds.length > 0
      ? await db.select().from(issues).where(and(inArray(issues.caseId, caseIds), eq(issues.isVoid, false)))
      : [];
  const allReviews =
    caseIds.length > 0 ? await db.select().from(reviewItems).where(inArray(reviewItems.caseId, caseIds)) : [];
  const allManuals =
    caseIds.length > 0 ? await db.select().from(manualCheckRecords).where(inArray(manualCheckRecords.caseId, caseIds)) : [];
  const allRuns =
    caseIds.length > 0 ? await db.select().from(ruleRuns).where(inArray(ruleRuns.caseId, caseIds)) : [];

  const docMap = new Map(allDocs.map((d) => [d.id, d]));
  const caseMap = new Map(targetCases.map((c) => [c.id, c]));

  const summaryRows = targetCases.map((c) => {
    const cDocs = allDocs.filter((d) => d.caseId === c.id);
    const cIss = allIssues.filter((i) => i.caseId === c.id);
    const cRev = allReviews.filter((r) => r.caseId === c.id);
    return {
      患者代号: c.caseCode,
      ...(includePatientId ? { 姓名: c.patientName, 住院号: c.inpatientNo, 床号: c.bedNo } : {}),
      文书数: cDocs.length,
      问题数: cIss.length,
      已处理问题数: cIss.filter((i) => i.status === "done").length,
      待复核数: cRev.filter((r) => r.status === "pending").length,
      导出的时间: nowIso(),
    };
  });

  const issueRows = allIssues.map((i, idx) => {
    const c = caseMap.get(i.caseId);
    const d = docMap.get(i.documentId);
    return {
      序号: idx + 1,
      患者代号: c?.caseCode ?? "",
      ...(includePatientId ? { 姓名: c?.patientName ?? "", 住院号: c?.inpatientNo ?? "" } : {}),
      文书类型: d?.docTypeName ?? "",
      页码: i.pageIndex,
      严重程度: i.severity,
      规则编号: i.ruleNo,
      问题类型: i.problemType,
      原文摘录: i.originalText,
      问题说明: i.description,
      修改建议: i.suggestion,
      来源: i.source === "rule" ? "规则" : "人工新增",
      确认状态: i.confirmationStatus,
      处理状态: i.status === "done" ? "已处理" : i.status === "ignored" ? "无需处理" : "待处理",
      备注: i.remark,
    };
  });

  const reviewRows = allReviews.map((r, idx) => {
    const c = caseMap.get(r.caseId);
    const d = r.documentId ? docMap.get(r.documentId) : undefined;
    return {
      序号: idx + 1,
      患者代号: c?.caseCode ?? "",
      来源: r.source,
      复核原因: r.reasonType,
      文书类型: d?.docTypeName ?? "病例级",
      页码: r.pageIndex,
      原文片段: r.evidenceText,
      描述: r.description,
      建议核对动作: r.suggestedAction,
      状态: r.status,
    };
  });

  await db.insert(operationLogs).values({
    operatorName: DEFAULT_OPERATOR_NAME,
    windowsUser: DEFAULT_WINDOWS_USER,
    operatedAt: nowIso(),
    actionType: `导出校对结果 (${format.toUpperCase()})`,
    objectType: caseIdParam ? "患者组" : "批量患者组",
    objectId: targetCases[0]?.caseCode || "ALL",
    detailJson: { format, includePatientId, caseCount: targetCases.length, issueCount: issueRows.length },
    result: "成功",
  });

  if (format === "json") {
    return new Response(
      JSON.stringify(
        {
          exportedAt: nowIso(),
          includePatientId,
          disclaimer: "“未发现已配置规则问题”不等同于绝对合格；AI提示仅供参考。",
          summary: summaryRows,
          issues: issueRows,
          reviews: reviewRows,
          manualChecks: allManuals,
          ruleRuns: allRuns,
        },
        null,
        2
      ),
      {
        headers: {
          "Content-Type": "application/json; charset=utf-8",
          "Content-Disposition": `attachment; filename="chartproof-export-${targetCases[0]?.caseCode || "batch"}.json"`,
        },
      }
    );
  }

  if (format === "csv") {
    const ws = XLSX.utils.json_to_sheet(issueRows.length > 0 ? issueRows : summaryRows);
    const csv = "\uFEFF" + XLSX.utils.sheet_to_csv(ws);
    return new Response(csv, {
      headers: {
        "Content-Type": "text/csv; charset=utf-8",
        "Content-Disposition": `attachment; filename="chartproof-issues-${targetCases[0]?.caseCode || "batch"}.csv"`,
      },
    });
  }

  if (format === "pdf") {
    // Generate A4 PDF backup using pdf-lib (FR-36)
    const pdfDoc = await PDFDocument.create();
    const font = await pdfDoc.embedFont(StandardFonts.Helvetica);
    const page = pdfDoc.addPage([595.28, 841.89]); // A4
    let y = 795;
    page.drawText("ChartProof V7 - Nursing Record Audit Export (A4 Backup)", { x: 42, y, size: 14, font, color: rgb(0.06, 0.1, 0.18) });
    y -= 24;
    page.drawText(`Operator: Local Operator | Exported: ${nowIso().slice(0, 19)} | Cases: ${targetCases.length}`, { x: 42, y, size: 9, font });
    y -= 20;
    for (const c of targetCases.slice(0, 12)) {
      const cIss = allIssues.filter((i) => i.caseId === c.id);
      const cRev = allReviews.filter((r) => r.caseId === c.id && r.status === "pending");
      page.drawText(`Case ${c.caseCode} | Issues: ${cIss.length} | Pending Reviews: ${cRev.length}`, { x: 42, y, size: 10, font });
      y -= 16;
      for (const iss of cIss.slice(0, 10)) {
        if (y < 60) break;
        page.drawText(`  - [${iss.ruleNo}] (Page ${iss.pageIndex}) Status: ${iss.status}`, { x: 50, y, size: 8.5, font });
        y -= 13;
      }
      y -= 8;
    }
    const bytes = await pdfDoc.save();
    return new Response(Buffer.from(bytes), {
      headers: {
        "Content-Type": "application/pdf",
        "Content-Disposition": `attachment; filename="chartproof-${targetCases[0]?.caseCode || "batch"}-${nowIso().slice(0, 10)}.pdf"`,
      },
    });
  }

  const wb = XLSX.utils.book_new();
  XLSX.utils.book_append_sheet(wb, XLSX.utils.json_to_sheet(summaryRows), "患者组汇总");
  XLSX.utils.book_append_sheet(wb, XLSX.utils.json_to_sheet(issueRows), "问题清单");
  XLSX.utils.book_append_sheet(wb, XLSX.utils.json_to_sheet(reviewRows), "复核清单");
  XLSX.utils.book_append_sheet(wb, XLSX.utils.json_to_sheet(allManuals), "人工检查记录");
  const buf = XLSX.write(wb, { type: "buffer", bookType: "xlsx" });
  return new Response(buf, {
    headers: {
      "Content-Type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
      "Content-Disposition": `attachment; filename="chartproof-${targetCases[0]?.caseCode || "batch"}.xlsx"`,
    },
  });
}
