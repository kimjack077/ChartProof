import { NextRequest } from "next/server";
import * as XLSX from "xlsx";
import { inArray } from "drizzle-orm";
import { db } from "@/db";
import { caseGroup, dictionary, document, issue, manualCheckRecord, problemType, reviewItem, rule, ruleRun, staff, docType } from "@/db/schema";
import { logOp } from "@/lib/core";
import { caseConclusion, docConclusion } from "@/lib/queries";

export const dynamic = "force-dynamic";
type Sheets = Record<string, Record<string, unknown>[]>;

function respond(sheets: Sheets, format: string, name: string, csvSheet: string) {
  if (format === "json") return new Response(JSON.stringify(sheets, null, 2), { headers: { "Content-Type": "application/json; charset=utf-8", "Content-Disposition": `attachment; filename*=UTF-8''${encodeURIComponent(name)}.json` } });
  if (format === "xlsx") {
    const wb = XLSX.utils.book_new();
    for (const [k, v] of Object.entries(sheets)) XLSX.utils.book_append_sheet(wb, XLSX.utils.json_to_sheet(v.length ? v : [{ 无数据: "" }]), k.slice(0, 30));
    const buf = XLSX.write(wb, { type: "buffer", bookType: "xlsx" }) as Buffer;
    return new Response(new Uint8Array(buf), { headers: { "Content-Type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "Content-Disposition": `attachment; filename*=UTF-8''${encodeURIComponent(name)}.xlsx` } });
  }
  const rows = sheets[csvSheet] ?? Object.values(sheets)[0] ?? [];
  const csv = "\uFEFF" + XLSX.utils.sheet_to_csv(XLSX.utils.json_to_sheet(rows.length ? rows : [{ 无数据: "" }]));
  return new Response(csv, { headers: { "Content-Type": "text/csv; charset=utf-8", "Content-Disposition": `attachment; filename*=UTF-8''${encodeURIComponent(name + "_" + csvSheet)}.csv` } });
}

export async function GET(req: NextRequest) {
  const sp = req.nextUrl.searchParams;
  const kind = sp.get("kind") ?? "results";
  const format = sp.get("format") ?? "json";
  const day = new Date().toISOString().slice(0, 10);

  if (kind === "ledger") {
    const pts = await db.select().from(problemType);
    const rules = await db.select().from(rule);
    const sheets: Sheets = {
      问题类型: pts.map((p) => ({ 序号: p.id, 文书: p.docCode, 问题类型: p.name, 历年条数: p.count, 自动化层级: p.tier, 说明: p.note, 确认状态: p.confirmationStatus, 对应规则: rules.filter((r) => JSON.parse(r.problemTypesJson).includes(p.id)).map((r) => r.ruleNo).join("、") })),
      规则: rules.map((r) => ({ 规则编号: r.ruleNo, 名称: r.name, 问题类型: r.problemTypesJson, 规则族: r.ruleFamily, 适用文书: r.docTypesJson, 层级: r.tier, 输出形态: r.outputKind, 严重程度: r.severity, 触发前提: r.premise, 条件参数: r.conditionJson, 提示语: r.messageTemplate, 修改建议: r.suggestionTemplate, 例外条件: r.exceptionJson, 大模型辅助: r.aiAssist ? "是" : "否", 确认状态: r.confirmationStatus, 依据: r.basis, 负责人: r.owner, 启用: r.enabled ? "是" : "否", 版本: r.version })),
    };
    await logOp("导出", "ledger", "", `规则台账 ${format}`);
    return respond(sheets, format, `规则台账_${day}`, sp.get("sheet") ?? "规则");
  }
  if (kind === "dict") {
    const rows = await db.select().from(dictionary);
    return respond({ 词典: rows.map((d) => ({ 类别: d.dictType, 术语: d.term, 别名: JSON.parse(d.aliasesJson).join("|"), 属性: d.attrsJson, 启用: d.enabled ? "是" : "否", 确认状态: d.confirmationStatus })) }, "csv", `词典_${day}`, "词典");
  }
  if (kind === "staff") {
    const rows = await db.select().from(staff);
    return respond({ 名册: rows.map((d) => ({ 姓名: d.name, 工号: d.staffNo, 岗位: d.role, 启用: d.enabled ? "是" : "否" })) }, "csv", `人员名册_${day}`, "名册");
  }

  const ids = (sp.get("ids") ?? "").split(",").map(Number).filter(Boolean);
  if (!ids.length) return new Response("缺少患者组", { status: 400 });
  const withIds = sp.get("withIds") === "1";
  const cases = await db.select().from(caseGroup).where(inArray(caseGroup.id, ids));
  const docs = await db.select().from(document).where(inArray(document.caseId, ids));
  const issues = await db.select().from(issue).where(inArray(issue.caseId, ids));
  const reviews = await db.select().from(reviewItem).where(inArray(reviewItem.caseId, ids));
  const runs = await db.select().from(ruleRun).where(inArray(ruleRun.caseId, ids));
  const types = await db.select().from(docType);
  const checks = docs.length ? await db.select().from(manualCheckRecord).where(inArray(manualCheckRecord.documentId, docs.map((d) => d.id))) : [];
  const rules = await db.select().from(rule);
  const code = (id: number) => cases.find((c) => c.id === id)?.caseCode ?? "";
  const dname = (id: number | null) => (id ? docs.find((d) => d.id === id)?.title ?? "" : "（患者组级）");
  const idCols = (id: number) => {
    const c = cases.find((x) => x.id === id);
    return withIds && c ? { 姓名: c.patientName, 住院号: c.inpatientNo, 床号: c.bedNo } : {};
  };
  const sheets: Sheets = {
    患者组汇总: cases.map((c) => {
      const ds = docs.filter((d) => d.caseId === c.id && !d.isVoid);
      const is = issues.filter((i) => i.caseId === c.id);
      const rs = reviews.filter((r) => r.caseId === c.id);
      return { 患者代号: c.caseCode, ...idCols(c.id), 文书数: ds.length, 审核结论: caseConclusion(ds, is, rs), 问题数: is.length, 复核项待处理: rs.filter((r) => r.status === "pending").length, 已处理: is.filter((i) => i.status === "done").length, 无需处理: is.filter((i) => i.status === "ignored").length, 说明: "“未发现已配置规则问题”不等于绝对合格；规则参数待科室确认" };
    }),
    文书结论: docs.map((d) => ({ 患者代号: code(d.caseId), 文书: d.title, 类型: types.find((t) => t.id === d.docTypeId)?.name ?? "未分类", 审核结论: docConclusion(d, issues.filter((i) => i.caseId === d.caseId), reviews.filter((r) => r.caseId === d.caseId)), 状态: d.status, 已在HIS修改: d.hisModified ? "是" : "否" })),
    问题清单: issues.map((i, k) => ({ 序号: k + 1, 患者代号: code(i.caseId), ...idCols(i.caseId), 严重程度: i.severity, 规则编号: i.ruleNo, 问题类型: i.problemType, 文书: dname(i.documentId), 对方文书: dname(i.relatedDocumentId), 原文: i.originalText, 问题说明: i.description, 修改建议: i.suggestion, 来源: i.source === "rule" ? "规则" : "人工新增", 确认状态: i.confirmationStatus, 处理状态: i.status === "done" ? "已处理" : i.status === "ignored" ? "无需处理" : "待处理", 备注: i.remark })),
    复核清单: reviews.map((r, k) => ({ 序号: k + 1, 患者代号: code(r.caseId), 来源: ({ quality: "识别质量", rule: "规则待复核", l2: "L2提示", expected_doc: "应有文书待确认", ai: "AI提示" } as Record<string, string>)[r.source] ?? r.source, 规则编号: r.ruleNo, 文书: dname(r.documentId), 原文片段: r.evidenceText, 复核原因: r.description, 核对建议: r.suggestedAction, 复核状态: r.status === "pending" ? "待复核" : r.status === "verified" ? "已核实" : "已修正", 备注: r.note })),
    人工检查记录: checks.map((c) => ({ 患者代号: code(docs.find((d) => d.id === c.documentId)?.caseId ?? 0), 文书: dname(c.documentId), 检查项: c.ruleNo, 名称: rules.find((r) => r.ruleNo === c.ruleNo)?.name ?? "", 状态: c.status === "ok" ? "已核对无问题" : c.status === "issue_found" ? "发现问题" : "未检查", 操作人: c.operator, 时间: c.checkedAt })),
    规则执行记录: runs.map((r) => ({ 患者代号: code(r.caseId), 规则编号: r.ruleNo, 版本: r.ruleVersion, 状态: r.status, 原因: r.reason, 执行时间: r.runAt })),
  };
  await logOp("导出", "case", ids.join(","), `结构化结果 ${format}${withIds ? "（含患者标识）" : ""}`);
  return respond(sheets, format, `校对结果_${day}`, sp.get("sheet") ?? "问题清单");
}
