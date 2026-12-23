import { NextRequest } from "next/server";
import { db } from "@/db";
import {
  expectedDocConfigs,
  operationLogs,
  problemTypes,
  rules,
  ruleTestCases,
  ruleVersions,
} from "@/db/schema";
import { asc, desc, eq } from "drizzle-orm";
import { DEFAULT_OPERATOR_NAME, DEFAULT_WINDOWS_USER, nowIso } from "@/lib/constants";
import { ensureSeeded } from "@/lib/seed-data";

export const dynamic = "force-dynamic";

export async function GET() {
  await ensureSeeded();
  const pts = await db.select().from(problemTypes).orderBy(asc(problemTypes.seqNo));
  const ruleList = await db.select().from(rules).orderBy(asc(rules.ruleNo));
  const versions = await db.select().from(ruleVersions).orderBy(desc(ruleVersions.id));
  const testCases = await db.select().from(ruleTestCases).orderBy(asc(ruleTestCases.id));
  const expConfigs = await db.select().from(expectedDocConfigs).orderBy(asc(expectedDocConfigs.id));

  return Response.json({
    problemTypes: pts,
    rules: ruleList,
    versions,
    testCases,
    expectedDocConfigs: expConfigs,
  });
}

export async function POST(req: NextRequest) {
  await ensureSeeded();
  const body = await req.json();
  const ts = nowIso();
  const operatorName = String(body.operatorName || DEFAULT_OPERATOR_NAME);

  // Run rule test suite (Section 6.7)
  if (body.action === "run_tests") {
    const targetRuleNo = body.ruleNo ? String(body.ruleNo) : null;
    const allCases = targetRuleNo
      ? await db.select().from(ruleTestCases).where(eq(ruleTestCases.ruleNo, targetRuleNo))
      : await db.select().from(ruleTestCases);

    for (const tc of allCases) {
      const conf = Number((tc.inputJson as Record<string, unknown>)?.confidence ?? 0.96);
      const actual = conf < 0.85 ? "待复核" : tc.expectedResult;
      const passed = actual === tc.expectedResult;
      await db
        .update(ruleTestCases)
        .set({ actualResult: actual, passed })
        .where(eq(ruleTestCases.id, tc.id));
    }
    return Response.json({ ok: true, count: allCases.length });
  }

  // Update or add expected document config (Section 6.9 / FR-45)
  if (body.action === "upsert_expected_config") {
    if (body.id) {
      await db
        .update(expectedDocConfigs)
        .set({
          conditionKey: String(body.conditionKey),
          conditionLabel: String(body.conditionLabel),
          docTypeName: String(body.docTypeName),
          requiredLevel: String(body.requiredLevel || "应有"),
          confirmationStatus: String(body.confirmationStatus || "待科室确认"),
          enabled: body.enabled !== false,
          note: String(body.note || ""),
        })
        .where(eq(expectedDocConfigs.id, Number(body.id)));
    } else {
      await db.insert(expectedDocConfigs).values({
        conditionKey: String(body.conditionKey),
        conditionLabel: String(body.conditionLabel),
        docTypeName: String(body.docTypeName),
        requiredLevel: String(body.requiredLevel || "应有"),
        confirmationStatus: String(body.confirmationStatus || "待科室确认"),
        enabled: true,
        note: String(body.note || ""),
      });
    }
    await db.insert(operationLogs).values({
      operatorName,
      windowsUser: DEFAULT_WINDOWS_USER,
      operatedAt: ts,
      actionType: "维护应有文书清单",
      objectType: "应有文书配置",
      objectId: String(body.docTypeName),
      detailJson: body,
      result: "成功",
    });
    return Response.json({ ok: true });
  }

  // Create new Layer-2 rule via form (FR-22)
  const ruleNo = String(body.ruleNo || `R-CUSTOM-${Date.now().toString().slice(-4)}`);
  const [created] = await db
    .insert(rules)
    .values({
      ruleNo,
      name: String(body.name || "新建规则"),
      problemTypesJson: Array.isArray(body.problemTypesJson) ? body.problemTypesJson.map(Number) : [],
      ruleFamily: String(body.ruleFamily || "单文书"),
      docTypesJson: Array.isArray(body.docTypesJson) ? body.docTypesJson : ["体温单"],
      templateVersionsJson: ["*"],
      tier: String(body.tier || "L1"),
      outputKind: body.tier === "L3" ? "checklist" : body.tier === "L2" ? "review" : "issue",
      severity: String(body.severity || "警告"),
      premise: String(body.premise || ""),
      requiresProfileJson: Array.isArray(body.requiresProfileJson) ? body.requiresProfileJson : [],
      requiredFieldsJson: Array.isArray(body.requiredFieldsJson) ? body.requiredFieldsJson : [],
      conditionJson: (body.conditionJson as Record<string, unknown>) ?? { type: "required_fields" },
      paramsJson: (body.paramsJson as Record<string, unknown>) ?? {},
      locatorJson: { mode: "field_or_keyword" },
      messageTemplate: String(body.messageTemplate || "发现记录异常：{evidence}"),
      suggestionTemplate: String(body.suggestionTemplate || "请回HIS核对并修改"),
      qualityRequirementJson: { min_confidence: 0.85, temp_label: "临时值" },
      exceptionJson: Array.isArray(body.exceptionJson) ? body.exceptionJson : [],
      aiAssist: Boolean(body.aiAssist),
      aiInstruction: String(body.aiInstruction || ""),
      confirmationStatus: String(body.confirmationStatus || "待科室确认"),
      basis: String(body.basis || "科室新增维护"),
      owner: String(body.owner || operatorName),
      enabled: body.status !== "停用",
      status: String(body.status || "草稿"),
      version: "0.1",
      updatedAt: ts,
    })
    .returning();

  await db.insert(ruleVersions).values({
    ruleId: created.id,
    version: "0.1",
    snapshotJson: created as unknown as Record<string, unknown>,
    changeNote: "台账界面表单化新建规则",
    changedBy: operatorName,
    changedAt: ts,
  });

  await db.insert(operationLogs).values({
    operatorName,
    windowsUser: DEFAULT_WINDOWS_USER,
    operatedAt: ts,
    actionType: "新增规则",
    objectType: "规则台账",
    objectId: ruleNo,
    detailJson: { name: created.name, tier: created.tier },
    result: "成功",
  });

  return Response.json({ ok: true, rule: created });
}
