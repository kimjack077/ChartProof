import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { db } from "@/db";
import { appSetting, operationLog } from "@/db/schema";
import { eq } from "drizzle-orm";

export const nowIso = () => new Date(Date.now() - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 19);

// 数据目录：Windows 默认 D:\ChartProof（无 D 盘为 C:\ChartProof），其他环境为项目下 data/
export function dataDir(): string {
  if (process.env.DATA_DIR) return process.env.DATA_DIR;
  if (process.platform === "win32") return fs.existsSync("D:\\") ? "D:\\ChartProof" : "C:\\ChartProof";
  return path.join(process.cwd(), "data");
}
export function ensureDir(p: string) {
  fs.mkdirSync(p, { recursive: true });
  return p;
}

export async function getSetting<T>(key: string, def: T): Promise<T> {
  const rows = await db.select().from(appSetting).where(eq(appSetting.key, key));
  if (!rows.length) return def;
  try {
    return { ...(typeof def === "object" && def !== null && !Array.isArray(def) ? def : {}), ...JSON.parse(rows[0].valueJson) } as T;
  } catch {
    return def;
  }
}
export async function getSettingRaw<T>(key: string, def: T): Promise<T> {
  const rows = await db.select().from(appSetting).where(eq(appSetting.key, key));
  if (!rows.length) return def;
  try {
    return JSON.parse(rows[0].valueJson) as T;
  } catch {
    return def;
  }
}
export async function setSetting(key: string, value: unknown) {
  const v = JSON.stringify(value);
  await db
    .insert(appSetting)
    .values({ key, valueJson: v, updatedAt: nowIso() })
    .onConflictDoUpdate({ target: appSetting.key, set: { valueJson: v, updatedAt: nowIso() } });
}

export type GeneralSettings = {
  operator: string;
  minConfidence: number;
  minYear: number;
  concurrency: number;
  maxFileMb: number;
  showName: boolean;
  showInpatientNo: boolean;
  showBedNo: boolean;
};
export const DEFAULT_GENERAL: GeneralSettings = {
  operator: "本机操作人",
  minConfidence: 0.85,
  minYear: 2020,
  concurrency: 1,
  maxFileMb: 200,
  showName: true,
  showInpatientNo: true,
  showBedNo: true,
};
export const getGeneral = () => getSetting<GeneralSettings>("general", DEFAULT_GENERAL);

// 打开即用：无登录、无选择；当前操作人默认“本机操作人”，同时记录 Windows 用户名
export async function getActor() {
  const g = await getGeneral();
  let winUser = "";
  try {
    winUser = os.userInfo().username;
  } catch {
    winUser = process.env.USERNAME || process.env.USER || "";
  }
  return { name: g.operator || "本机操作人", windowsUser: winUser };
}

export async function logOp(action: string, objectType = "", objectId: string | number = "", detail = "", result = "成功") {
  const a = await getActor();
  await db.insert(operationLog).values({
    operatorName: a.name,
    windowsUser: a.windowsUser,
    operatedAt: nowIso(),
    actionType: action,
    objectType,
    objectId: String(objectId),
    detail,
    result,
  });
}

export type LlmSettings = {
  enabled: boolean;
  baseUrl: string;
  textModel: string;
  mmModel: string;
  timeoutSec: number;
  concurrency: number;
  mask: boolean;
  consentBy: string;
  consentAt: string;
  autoMultimodal: boolean;
};
export const DEFAULT_LLM: LlmSettings = {
  enabled: false,
  baseUrl: "",
  textModel: "",
  mmModel: "",
  timeoutSec: 60,
  concurrency: 1,
  mask: true,
  consentBy: "",
  consentAt: "",
  autoMultimodal: false,
};
export const getLlm = () => getSetting<LlmSettings>("llm", DEFAULT_LLM);

// API Key 保存在数据目录独立文件，不入库、不进备份和导出
const keyFile = () => path.join(dataDir(), "config", "llm.key");
export function readApiKey(): string {
  try {
    return fs.readFileSync(keyFile(), "utf8").trim();
  } catch {
    return "";
  }
}
export function writeApiKey(k: string) {
  ensureDir(path.dirname(keyFile()));
  fs.writeFileSync(keyFile(), k, { mode: 0o600 });
}
export const maskKey = (k: string) => (k ? (k.length <= 8 ? "********" : k.slice(0, 3) + "********" + k.slice(-3)) : "");
