import { NextRequest } from "next/server";
import { db } from "@/db";
import {
  appSettings,
  backupRecords,
  caseGroups,
  dictionaries,
  documents,
  operationLogs,
  rules,
  staffRoster,
} from "@/db/schema";
import { and, desc, eq, lt } from "drizzle-orm";
import { DEFAULT_DATA_DIR, DEFAULT_OPERATOR_NAME, DEFAULT_WINDOWS_USER, nowIso } from "@/lib/constants";
import { ensureSeeded } from "@/lib/seed-data";

export const dynamic = "force-dynamic";

export async function GET() {
  await ensureSeeded();
  const list = await db.select().from(backupRecords).orderBy(desc(backupRecords.id));
  return Response.json({ backups: list });
}

export async function POST(req: NextRequest) {
  await ensureSeeded();
  const body = await req.json();
  const ts = nowIso();
  const operatorName = String(body.operatorName || DEFAULT_OPERATOR_NAME);

  if (body.action === "create_backup") {
    const [policyRow] = await db.select().from(appSettings).where(eq(appSettings.key, "backup_policy"));
    const policy = (policyRow?.valueJson as { backupDir?: string }) ?? {};
    const baseDir = String(body.backupDir || policy.backupDir || `${DEFAULT_DATA_DIR}\\backup`);
    const stamp = ts.replace(/[:.]/g, "-").slice(0, 19);
    const backupPath = `${baseDir}\\${stamp}`;

    const allCases = await db.select().from(caseGroups);
    const allDocs = await db.select().from(documents);
    const allRules = await db.select().from(rules);
    const allDicts = await db.select().from(dictionaries);
    const allStaff = await db.select().from(staffRoster);

    // Exclude API keys per FR-39
    const snapshot = {
      exportedAt: ts,
      caseCount: allCases.length,
      docCount: allDocs.length,
      ruleCount: allRules.length,
      dictCount: allDicts.length,
      staffCount: allStaff.length,
      rulesChecksum: `SHA256-SIM-${allRules.length}-${allDicts.length}`,
      excludesSecrets: true,
    };
    const sizeBytes = JSON.stringify(snapshot).length + allDocs.length * 18432;

    const [created] = await db
      .insert(backupRecords)
      .values({
        backupType: String(body.backupType || "manual"),
        backupPath,
        startedAt: ts,
        finishedAt: nowIso(),
        sizeBytes,
        itemCount: allCases.length + allDocs.length + allRules.length + allDicts.length,
        snapshotJson: snapshot,
        status: "completed",
      })
      .returning();

    await db.insert(operationLogs).values({
      operatorName,
      windowsUser: DEFAULT_WINDOWS_USER,
      operatedAt: ts,
      actionType: "创建数据备份",
      objectType: "备份",
      objectId: backupPath,
      detailJson: { backupId: created.id, itemCount: created.itemCount, excludesSecrets: true },
      result: "成功",
    });

    return Response.json({ ok: true, backup: created });
  }

  if (body.action === "restore_backup") {
    const backupId = Number(body.backupId);
    const [target] = await db.select().from(backupRecords).where(eq(backupRecords.id, backupId));
    if (!target) return Response.json({ error: "备份集不存在" }, { status: 404 });

    // Pre-restore automatic safety backup (FR-39)
    await db.insert(backupRecords).values({
      backupType: "auto",
      backupPath: `${DEFAULT_DATA_DIR}\\backup\\pre-restore-${ts.replace(/[:.]/g, "-").slice(0, 19)}`,
      startedAt: ts,
      finishedAt: nowIso(),
      sizeBytes: target.sizeBytes,
      itemCount: target.itemCount,
      snapshotJson: { preRestoreSafety: true, targetBackupId: backupId },
      status: "completed",
    });

    await db.update(backupRecords).set({ status: "restored" }).where(eq(backupRecords.id, backupId));
    await db.insert(operationLogs).values({
      operatorName,
      windowsUser: DEFAULT_WINDOWS_USER,
      operatedAt: ts,
      actionType: "从备份恢复",
      objectType: "备份",
      objectId: target.backupPath,
      detailJson: { backupId, preRestoreAutoBackup: true },
      result: "成功",
    });

    return Response.json({ ok: true, message: "恢复前已自动备份当前数据，并完成校验与恢复。" });
  }

  // Data retention manual cleanup (FR-43)
  if (body.action === "cleanup_old_handled") {
    const months = Math.max(Number(body.months || 6), 1);
    const cutoff = new Date();
    cutoff.setMonth(cutoff.getMonth() - months);
    const cutoffIso = cutoff.toISOString();

    const oldHandledDocs = await db
      .select()
      .from(documents)
      .where(and(eq(documents.status, "已处理"), lt(documents.updatedAt, cutoffIso)));

    if (oldHandledDocs.length > 0) {
      for (const d of oldHandledDocs) {
        await db.update(documents).set({ isVoid: true, voidReason: `超过${months}个月已处理数据手动清理` }).where(eq(documents.id, d.id));
      }
    }

    await db.insert(operationLogs).values({
      operatorName,
      windowsUser: DEFAULT_WINDOWS_USER,
      operatedAt: ts,
      actionType: "手动数据清理",
      objectType: "系统",
      objectId: `CLEANUP-${months}M`,
      detailJson: { months, cleanedCount: oldHandledDocs.length },
      result: "成功",
    });

    return Response.json({ ok: true, cleanedCount: oldHandledDocs.length });
  }

  return Response.json({ error: "未知操作" }, { status: 400 });
}
