import { NextRequest } from "next/server";
import { db } from "@/db";
import { operationLogs, rules, ruleVersions } from "@/db/schema";
import { eq } from "drizzle-orm";
import { DEFAULT_OPERATOR_NAME, DEFAULT_WINDOWS_USER, nowIso } from "@/lib/constants";
import { ensureSeeded } from "@/lib/seed-data";

export const dynamic = "force-dynamic";

function bumpVersion(ver: string): string {
  const parts = ver.split(".");
  if (parts.length === 2) {
    const minor = Number(parts[1]) || 0;
    return `${parts[0]}.${minor + 1}`;
  }
  return `${ver}.1`;
}

export async function PATCH(req: NextRequest, context: { params: Promise<{ id: string }> }) {
  await ensureSeeded();
  const { id } = await context.params;
  const ruleId = Number(id);
  const body = await req.json();
  const ts = nowIso();
  const operatorName = String(body.operatorName || DEFAULT_OPERATOR_NAME);

  const [existing] = await db.select().from(rules).where(eq(rules.id, ruleId));
  if (!existing) return Response.json({ error: "规则不存在" }, { status: 404 });

  const nextVersion = bumpVersion(existing.version);
  const nextStatus = body.status !== undefined ? String(body.status) : existing.status;
  const nextEnabled = body.enabled !== undefined ? Boolean(body.enabled) : nextStatus === "启用";

  const [updated] = await db
    .update(rules)
    .set({
      name: body.name !== undefined ? String(body.name) : existing.name,
      tier: body.tier !== undefined ? String(body.tier) : existing.tier,
      outputKind:
        (body.tier ?? existing.tier) === "L3"
          ? "checklist"
          : (body.tier ?? existing.tier) === "L2"
          ? "review"
          : "issue",
      severity: body.severity !== undefined ? String(body.severity) : existing.severity,
      premise: body.premise !== undefined ? String(body.premise) : existing.premise,
      paramsJson: body.paramsJson !== undefined ? (body.paramsJson as Record<string, unknown>) : existing.paramsJson,
      exceptionJson: body.exceptionJson !== undefined ? (body.exceptionJson as string[]) : existing.exceptionJson,
      messageTemplate: body.messageTemplate !== undefined ? String(body.messageTemplate) : existing.messageTemplate,
      suggestionTemplate: body.suggestionTemplate !== undefined ? String(body.suggestionTemplate) : existing.suggestionTemplate,
      aiAssist: body.aiAssist !== undefined ? Boolean(body.aiAssist) : existing.aiAssist,
      aiInstruction: body.aiInstruction !== undefined ? String(body.aiInstruction) : existing.aiInstruction,
      confirmationStatus:
        body.confirmationStatus !== undefined ? String(body.confirmationStatus) : existing.confirmationStatus,
      owner: body.owner !== undefined ? String(body.owner) : existing.owner,
      enabled: nextEnabled,
      status: nextStatus,
      version: nextVersion,
      updatedAt: ts,
    })
    .where(eq(rules.id, ruleId))
    .returning();

  await db.insert(ruleVersions).values({
    ruleId,
    version: nextVersion,
    snapshotJson: updated as unknown as Record<string, unknown>,
    changeNote: String(body.changeNote || "台账界面表单化修改规则"),
    changedBy: operatorName,
    changedAt: ts,
  });

  await db.insert(operationLogs).values({
    operatorName,
    windowsUser: DEFAULT_WINDOWS_USER,
    operatedAt: ts,
    actionType: "修改规则台账",
    objectType: "规则",
    objectId: `${existing.ruleNo} (v${nextVersion})`,
    detailJson: {
      changeNote: body.changeNote || "表单修改",
      confirmationStatus: updated.confirmationStatus,
      severity: updated.severity,
      enabled: updated.enabled,
    },
    result: "成功",
  });

  return Response.json({ ok: true, rule: updated });
}
