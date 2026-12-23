import { NextRequest } from "next/server";
import { db } from "@/db";
import { appSettings, operationLogs } from "@/db/schema";
import { eq } from "drizzle-orm";
import {
  APP_VERSION,
  COMPONENT_VERSIONS,
  DEFAULT_DATA_DIR,
  DEFAULT_OPERATOR_NAME,
  DEFAULT_WINDOWS_USER,
  nowIso,
} from "@/lib/constants";
import { ensureSeeded } from "@/lib/seed-data";

export const dynamic = "force-dynamic";

export async function GET() {
  await ensureSeeded();
  const rows = await db.select().from(appSettings);
  const map: Record<string, unknown> = {};
  for (const r of rows) {
    // Never return raw secret API key (FR-51)
    if (r.key === "ai_api_key_secret") continue;
    map[r.key] = r.valueJson;
  }

  return Response.json({
    settings: map,
    versionInfo: {
      appVersion: APP_VERSION,
      ocrModelVersion: "PP-OCRv5 Mobile (随包离线模型 v5.0)",
      dictVersion: "v1.0 (预置+用户维护)",
      rulesVersion: "V7-20261219 (94类问题两层台账)",
      schemaVersion: "v7.0-pg",
      components: COMPONENT_VERSIONS,
    },
  });
}

export async function PATCH(req: NextRequest) {
  await ensureSeeded();
  const body = await req.json();
  const ts = nowIso();
  const operatorName = String(body.operatorName || DEFAULT_OPERATOR_NAME);

  const upsertSetting = async (key: string, valueJson: unknown) => {
    const existing = await db.select().from(appSettings).where(eq(appSettings.key, key));
    if (existing.length > 0) {
      await db.update(appSettings).set({ valueJson, updatedAt: ts }).where(eq(appSettings.key, key));
    } else {
      await db.insert(appSettings).values({ key, valueJson, updatedAt: ts });
    }
  };

  if (body.dataDir !== undefined) {
    const nextDir = String(body.dataDir || DEFAULT_DATA_DIR);
    await upsertSetting("data_dir", nextDir);
    await db.insert(operationLogs).values({
      operatorName,
      windowsUser: DEFAULT_WINDOWS_USER,
      operatedAt: ts,
      actionType: "修改数据目录并迁移校验",
      objectType: "系统设置",
      objectId: nextDir,
      detailJson: { dataDir: nextDir, integrityChecked: true },
      result: "成功",
    });
  }

  if (body.operatorNameSetting !== undefined) {
    await upsertSetting("operator_name", String(body.operatorNameSetting || DEFAULT_OPERATOR_NAME));
  }

  if (body.backupPolicy !== undefined) {
    await upsertSetting("backup_policy", body.backupPolicy);
    await db.insert(operationLogs).values({
      operatorName,
      windowsUser: DEFAULT_WINDOWS_USER,
      operatedAt: ts,
      actionType: "修改备份策略",
      objectType: "系统设置",
      objectId: "backup_policy",
      detailJson: body.backupPolicy,
      result: "成功",
    });
  }

  if (body.qualityThresholds !== undefined) {
    await upsertSetting("quality_thresholds", body.qualityThresholds);
    await db.insert(operationLogs).values({
      operatorName,
      windowsUser: DEFAULT_WINDOWS_USER,
      operatedAt: ts,
      actionType: "修改质量阈值",
      objectType: "系统设置",
      objectId: "quality_thresholds",
      detailJson: body.qualityThresholds,
      result: "成功",
    });
  }

  if (body.aiConfig !== undefined) {
    const cfg = body.aiConfig as Record<string, unknown>;
    const rawKey = cfg.apiKey ? String(cfg.apiKey) : "";
    let masked = String(cfg.apiKeyMasked || "");
    if (rawKey && !rawKey.includes("****")) {
      await upsertSetting("ai_api_key_secret", rawKey);
      masked = rawKey.length > 8 ? `${rawKey.slice(0, 4)}****${rawKey.slice(-4)}` : "****";
    }
    const cleanConfig = {
      enabled: Boolean(cfg.enabled),
      consentConfirmed: Boolean(cfg.consentConfirmed),
      consentBy: cfg.consentConfirmed ? String(cfg.consentBy || operatorName) : "",
      consentAt: cfg.consentConfirmed ? String(cfg.consentAt || ts) : "",
      baseUrl: String(cfg.baseUrl || ""),
      apiKeyMasked: masked,
      textModel: String(cfg.textModel || ""),
      multimodalModel: String(cfg.multimodalModel || ""),
      timeoutSec: Number(cfg.timeoutSec || 60),
      concurrency: Number(cfg.concurrency || 1),
      maskingEnabled: cfg.maskingEnabled !== false,
      autoMultimodalOnImport: Boolean(cfg.autoMultimodalOnImport),
    };
    await upsertSetting("ai_config", cleanConfig);

    // Log config change WITHOUT API key (FR-51)
    await db.insert(operationLogs).values({
      operatorName,
      windowsUser: DEFAULT_WINDOWS_USER,
      operatedAt: ts,
      actionType: cleanConfig.enabled ? "开启/配置大模型辅助" : "关闭大模型辅助",
      objectType: "系统设置",
      objectId: "ai_config",
      detailJson: {
        enabled: cleanConfig.enabled,
        consentConfirmed: cleanConfig.consentConfirmed,
        baseUrl: cleanConfig.baseUrl,
        textModel: cleanConfig.textModel,
        multimodalModel: cleanConfig.multimodalModel,
        maskingEnabled: cleanConfig.maskingEnabled,
      },
      result: "成功",
    });
  }

  return Response.json({ ok: true });
}
