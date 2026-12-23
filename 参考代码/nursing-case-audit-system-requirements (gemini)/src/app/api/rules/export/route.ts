import { NextRequest } from "next/server";
import { db } from "@/db";
import { expectedDocConfigs, problemTypes, rules } from "@/db/schema";
import { asc } from "drizzle-orm";
import * as XLSX from "xlsx";
import { ensureSeeded } from "@/lib/seed-data";

export const dynamic = "force-dynamic";

export async function GET(req: NextRequest) {
  await ensureSeeded();
  const format = (req.nextUrl.searchParams.get("format") || "json").toLowerCase();

  const pts = await db.select().from(problemTypes).orderBy(asc(problemTypes.seqNo));
  const ruleList = await db.select().from(rules).orderBy(asc(rules.ruleNo));
  const expConfigs = await db.select().from(expectedDocConfigs).orderBy(asc(expectedDocConfigs.id));

  const mappingRows = pts.map((pt) => {
    const matchedRules = ruleList.filter((r) => r.problemTypesJson.includes(pt.seqNo));
    return {
      问题序号: pt.seqNo,
      文书类型: pt.docTypeName,
      问题类型: pt.name,
      历年条数: pt.historicalCount,
      自动化层级: pt.automationTier,
      对应规则编号: matchedRules.map((r) => r.ruleNo).join("、") || "暂无可执行规则（L3人工检查）",
      对应规则名称: matchedRules.map((r) => r.name).join("、") || "-",
      确认状态: matchedRules[0]?.confirmationStatus ?? "待科室确认",
      说明: pt.notes,
    };
  });

  if (format === "json") {
    return new Response(
      JSON.stringify({ problemTypes: pts, rules: ruleList, expectedDocConfigs: expConfigs, mappingTable: mappingRows }, null, 2),
      {
        headers: {
          "Content-Type": "application/json; charset=utf-8",
          "Content-Disposition": `attachment; filename="chartproof-rules-94-v7.json"`,
        },
      }
    );
  }

  if (format === "csv") {
    const ws = XLSX.utils.json_to_sheet(mappingRows);
    const csv = "\uFEFF" + XLSX.utils.sheet_to_csv(ws);
    return new Response(csv, {
      headers: {
        "Content-Type": "text/csv; charset=utf-8",
        "Content-Disposition": `attachment; filename="chartproof-94-mapping.csv"`,
      },
    });
  }

  const wb = XLSX.utils.book_new();
  XLSX.utils.book_append_sheet(wb, XLSX.utils.json_to_sheet(mappingRows), "94类问题映射表");
  XLSX.utils.book_append_sheet(
    wb,
    XLSX.utils.json_to_sheet(
      ruleList.map((r) => ({
        规则编号: r.ruleNo,
        规则名称: r.name,
        规则族: r.ruleFamily,
        适用文书: r.docTypesJson.join(","),
        层级: r.tier,
        严重程度: r.severity,
        确认状态: r.confirmationStatus,
        状态: r.status,
        版本: r.version,
        大模型辅助: r.aiAssist ? "是" : "否",
        依据: r.basis,
      }))
    ),
    "规则台账明细"
  );
  XLSX.utils.book_append_sheet(wb, XLSX.utils.json_to_sheet(expConfigs), "应有文书清单");

  const buf = XLSX.write(wb, { type: "buffer", bookType: "xlsx" });
  return new Response(buf, {
    headers: {
      "Content-Type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
      "Content-Disposition": `attachment; filename="chartproof-rule-ledger-v7.xlsx"`,
    },
  });
}
