import { db } from "@/db";
import { appSetting, dictionary, docTemplate, docType, problemType, rule, ruleTestCase, ruleVersion, templateField } from "@/db/schema";
import { count } from "drizzle-orm";
import { DEFAULT_GENERAL, nowIso } from "./core";
import { DICT_SEED, DOC_TYPES, EXPECTED_CFG, PROBLEM_TYPES, RULES, TEMPLATE_FIELDS, TEST_CASES, type RuleSeed } from "./seed-data";

const COMMON: [string, string, string, string, string][] = [
  ["patient_name", "患者姓名", "姓名", "姓名\\s*[:：]?\\s*([\\u4e00-\\u9fa5·]{2,6})", "patient_name"],
  ["inpatient_no", "住院号", "住院号", "住院号\\s*[:：]?\\s*([A-Za-z0-9]{4,})", "inpatient_no"],
  ["bed_no", "床号", "床号", "床号\\s*[:：]?\\s*([A-Za-z0-9]{1,6})", "bed_no"],
];

function ruleRow(s: RuleSeed, now: string) {
  return {
    ruleNo: s.no,
    name: s.name,
    problemTypesJson: JSON.stringify(s.pt),
    ruleFamily: s.fam ?? (s.docs.includes("*") ? "全文检索" : "单文书"),
    docTypesJson: JSON.stringify(s.docs),
    templateVersions: "*",
    tier: s.tier,
    outputKind: s.tier === "L1" ? "issue" : s.tier === "L2" ? "review" : "checklist",
    severity: s.sev,
    premise: s.prem ?? "",
    requiresProfileJson: JSON.stringify(s.req ?? []),
    requiredFields: s.fields ?? "",
    conditionJson: JSON.stringify(s.cond),
    locator: s.loc ?? "命中的文字块/行",
    messageTemplate: s.msg ?? "",
    suggestionTemplate: s.sug,
    qualityRequirement: "关键字段置信度低于门槛（临时值 0.85）时转人工复核",
    exceptionJson: JSON.stringify(s.ex ?? []),
    aiAssist: !!s.ai,
    aiInstruction: s.aiInstruction ?? "",
    confirmationStatus: "待科室确认",
    basis: s.basis ?? "",
    owner: "待定",
    enabled: true,
    version: 1,
    updatedAt: now,
  };
}

export function allRuleSeeds(): RuleSeed[] {
  const covered = new Set<number>();
  RULES.forEach((r) => r.pt.forEach((p) => covered.add(p)));
  const auto: RuleSeed[] = [];
  for (const [no, code, name] of PROBLEM_TYPES) {
    if (covered.has(no) || name.includes("其他记录问题")) continue;
    auto.push({
      no: `R-${code}-C${String(no).padStart(2, "0")}`,
      name: `人工检查：${name}`,
      pt: [no],
      docs: [code],
      tier: "L3",
      sev: "提示",
      cond: { type: "checklist" },
      sug: `对照原文人工核对「${name}」；发现问题请登记为问题项`,
      basis: `附录A 问题类型 #${no}；现场抽查勾选表`,
      ai: /诊断|错别字|描述|信息|不符|不一致/.test(name),
      aiInstruction: /诊断|错别字|描述|信息|不符|不一致/.test(name) ? `核对文书中与「${name}」相关的内容是否有明显错误或前后矛盾，只引用原文。` : "",
    });
  }
  return [...RULES, ...auto];
}

async function doSeed() {
  const [{ n }] = await db.select({ n: count() }).from(docType);
  if (n > 0) return;
  const now = nowIso();
  await db.transaction(async (tx) => {
    // 文书类型 + 预置模板
    for (const [i, t] of DOC_TYPES.entries()) {
      const [dt] = await tx.insert(docType).values({ code: t.code, abbreviation: t.code, name: t.name, description: t.desc, sortOrder: i + 1 }).returning();
      const [tpl] = await tx
        .insert(docTemplate)
        .values({ docTypeId: dt.id, name: `${t.name}预置模板`, version: 1, status: "enabled", isPreset: true, createdBy: "预置", createdAt: now, note: "预置模板（文本锚点+正则提取）；版式确认后请按真实 PDF 校准" })
        .returning();
      const fields = [...COMMON, ...(TEMPLATE_FIELDS[t.code] ?? [])];
      await tx.insert(templateField).values(
        fields.map((f, k) => ({ templateId: tpl.id, fieldCode: f[0], name: f[1], anchor: f[2], regex: f[3], semanticRole: f[4], required: k < 2, sortOrder: k })),
      );
    }
    // 词典
    await tx.insert(dictionary).values(
      DICT_SEED.map((d) => ({ dictType: d.type, term: d.term, aliasesJson: JSON.stringify(d.aliases ?? []), attrsJson: JSON.stringify(d.attrs ?? {}), updatedBy: "预置", updatedAt: now, note: "历年汇总/勾选表中出现的词" })),
    );
    // 规则
    const seeds = allRuleSeeds();
    for (const s of seeds) {
      await tx.insert(rule).values(ruleRow(s, now));
      await tx.insert(ruleVersion).values({ ruleNo: s.no, version: 1, snapshotJson: JSON.stringify(s), changeNote: "预置初始版本", changedBy: "预置", changedAt: now });
    }
    // 问题类型（含自动化层级 = 对应规则的最高层级）
    const rank = { L1: 3, L2: 2, L3: 1 } as const;
    for (const [no, code, name, cnt] of PROBLEM_TYPES) {
      const rs = seeds.filter((r) => r.pt.includes(no));
      let tier: "L1" | "L2" | "L3" = "L3";
      for (const r of rs) if (rank[r.tier] > rank[tier] || (!rs.length)) tier = r.tier;
      const note = rs.length ? "" : "暂无可执行规则";
      await tx.insert(problemType).values({ id: no, docCode: code, name, count: cnt, tier, note });
    }
    // 测试用例
    const counter: Record<string, number> = {};
    for (const [rn, type, doc, exp, text, prof] of TEST_CASES) {
      counter[rn] = (counter[rn] ?? 0) + 1;
      await tx.insert(ruleTestCase).values({ caseNo: `TC-${rn.replace(/^R-/, "")}-${type.toUpperCase()}-${counter[rn]}`, ruleNo: rn, caseType: type, docCode: doc, inputText: text, profileJson: prof ?? "", expectedResult: exp });
    }
    await tx.insert(appSetting).values([
      { key: "expected_docs", valueJson: JSON.stringify(EXPECTED_CFG), updatedAt: now },
      { key: "general", valueJson: JSON.stringify(DEFAULT_GENERAL), updatedAt: now },
    ]);
  });
}

const g = globalThis as typeof globalThis & { __seedPromise?: Promise<void> };
export function ensureSeed(): Promise<void> {
  if (!g.__seedPromise) {
    g.__seedPromise = doSeed().catch((e) => {
      g.__seedPromise = undefined;
      throw e;
    });
  }
  return g.__seedPromise;
}
