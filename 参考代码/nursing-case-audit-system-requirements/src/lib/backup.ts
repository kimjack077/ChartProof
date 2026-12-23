import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { getTableName, is, sql } from "drizzle-orm";
import { PgTable } from "drizzle-orm/pg-core";
import { db } from "@/db";
import * as S from "@/db/schema";
import { backupRecord } from "@/db/schema";
import { desc, eq } from "drizzle-orm";
import { dataDir, ensureDir, getSetting, logOp, nowIso } from "./core";

export type BackupSettings = { mode: "daily" | "off"; keep: number; path: string };
export const DEFAULT_BACKUP: BackupSettings = { mode: "daily", keep: 7, path: "" };
const tables = (): PgTable[] => (Object.values(S) as unknown[]).filter((t) => is(t, PgTable)) as PgTable[];
const backupRoot = (s: BackupSettings) => ensureDir(s.path || path.join(dataDir(), "backup"));

function walk(dir: string, out: string[] = []) {
  if (!fs.existsSync(dir)) return out;
  for (const e of fs.readdirSync(dir, { withFileTypes: true })) {
    const p = path.join(dir, e.name);
    if (e.isDirectory()) walk(p, out);
    else out.push(p);
  }
  return out;
}
const sha = (b: Buffer | string) => crypto.createHash("sha256").update(b).digest("hex");

export async function createBackup(type: "auto" | "manual") {
  const s = await getSetting<BackupSettings>("backup", DEFAULT_BACKUP);
  const started = nowIso();
  const [rec] = await db.insert(backupRecord).values({ backupType: type, startedAt: started, status: "进行中" }).returning();
  try {
    const root = backupRoot(s);
    const name = started.replace(/[-:T]/g, "").slice(0, 14) + "_" + type;
    const dir = ensureDir(path.join(root, name));
    const pool = ensureDir(path.join(root, "_files"));
    const dump: Record<string, unknown[]> = {};
    for (const t of tables()) dump[getTableName(t)] = await db.select().from(t);
    const dbJson = JSON.stringify(dump);
    fs.writeFileSync(path.join(dir, "db.json"), dbJson);
    // 原始文件按内容增量备份（内容未变不重复复制）；不含模型密钥（config/llm.key 不在 originals 下）
    const orig = path.join(dataDir(), "originals");
    const files: { rel: string; hash: string }[] = [];
    let size = dbJson.length;
    for (const f of walk(orig)) {
      const buf = fs.readFileSync(f);
      const h = sha(buf);
      const target = path.join(pool, h);
      if (!fs.existsSync(target)) fs.writeFileSync(target, buf);
      files.push({ rel: path.relative(dataDir(), f), hash: h });
      size += buf.length;
    }
    const manifest = { createdAt: started, type, dbSha256: sha(dbJson), tables: Object.fromEntries(Object.entries(dump).map(([k, v]) => [k, v.length])), files };
    fs.writeFileSync(path.join(dir, "manifest.json"), JSON.stringify(manifest, null, 1));
    await db.update(backupRecord).set({ backupPath: dir, finishedAt: nowIso(), sizeBytes: Math.min(size, 2_000_000_000), status: "成功" }).where(eq(backupRecord.id, rec.id));
    // 保留份数
    const sets = fs.readdirSync(root).filter((n) => n !== "_files" && fs.existsSync(path.join(root, n, "manifest.json"))).sort();
    for (const old of sets.slice(0, Math.max(0, sets.length - Math.max(1, s.keep)))) fs.rmSync(path.join(root, old), { recursive: true, force: true });
    await logOp("备份", "backup", rec.id, `${type === "auto" ? "自动" : "手动"}备份 → ${dir}`);
    return { ok: true, dir };
  } catch (e) {
    await db.update(backupRecord).set({ finishedAt: nowIso(), status: "失败", errorMessage: (e as Error).message }).where(eq(backupRecord.id, rec.id));
    await logOp("备份", "backup", rec.id, (e as Error).message, "失败");
    return { ok: false, dir: "", error: (e as Error).message };
  }
}

export async function listBackupSets() {
  const s = await getSetting<BackupSettings>("backup", DEFAULT_BACKUP);
  const root = backupRoot(s);
  return fs
    .readdirSync(root)
    .filter((n) => n !== "_files" && fs.existsSync(path.join(root, n, "manifest.json")))
    .sort()
    .reverse()
    .map((n) => {
      const m = JSON.parse(fs.readFileSync(path.join(root, n, "manifest.json"), "utf8"));
      return { name: n, createdAt: m.createdAt as string, type: m.type as string, files: (m.files as unknown[]).length, tables: m.tables as Record<string, number> };
    });
}

export async function verifyBackup(name: string): Promise<{ ok: boolean; message: string }> {
  const s = await getSetting<BackupSettings>("backup", DEFAULT_BACKUP);
  const root = backupRoot(s);
  const dir = path.join(root, path.basename(name));
  try {
    const m = JSON.parse(fs.readFileSync(path.join(dir, "manifest.json"), "utf8"));
    if (sha(fs.readFileSync(path.join(dir, "db.json"), "utf8")) !== m.dbSha256) return { ok: false, message: "数据库备份校验失败（哈希不一致）" };
    for (const f of m.files as { hash: string }[]) if (!fs.existsSync(path.join(root, "_files", f.hash))) return { ok: false, message: "原始文件备份缺失" };
    return { ok: true, message: "校验通过" };
  } catch (e) {
    return { ok: false, message: `校验失败：${(e as Error).message}` };
  }
}

export async function restoreBackup(name: string): Promise<{ ok: boolean; message: string }> {
  const v = await verifyBackup(name);
  if (!v.ok) return v;
  const pre = await createBackup("auto"); // 恢复前自动备份当前数据
  if (!pre.ok) return { ok: false, message: `恢复前自动备份失败：${pre.error}` };
  const s = await getSetting<BackupSettings>("backup", DEFAULT_BACKUP);
  const root = backupRoot(s);
  const dir = path.join(root, path.basename(name));
  const dump = JSON.parse(fs.readFileSync(path.join(dir, "db.json"), "utf8")) as Record<string, Record<string, unknown>[]>;
  const manifest = JSON.parse(fs.readFileSync(path.join(dir, "manifest.json"), "utf8"));
  await db.transaction(async (tx) => {
    const seqRes = await tx.execute(sql`select table_name from information_schema.columns where column_name = 'id' and column_default like 'nextval%' and table_schema = 'public'`);
    const serialTables = new Set((seqRes.rows as { table_name: string }[]).map((r) => r.table_name));
    for (const t of tables()) {
      const tn = getTableName(t);
      await tx.execute(sql.raw(`delete from "${tn}"`));
      const rows = dump[tn] ?? [];
      for (let i = 0; i < rows.length; i += 200) await tx.insert(t).values(rows.slice(i, i + 200) as never);
      if (serialTables.has(tn)) await tx.execute(sql.raw(`select setval(pg_get_serial_sequence('"${tn}"','id'), coalesce((select max(id) from "${tn}"),0)+1, false)`));
    }
  });
  for (const f of manifest.files as { rel: string; hash: string }[]) {
    const target = path.join(dataDir(), f.rel);
    if (!fs.existsSync(target)) {
      ensureDir(path.dirname(target));
      fs.copyFileSync(path.join(root, "_files", f.hash), target);
    }
  }
  await logOp("恢复", "backup", name, `从备份 ${name} 恢复；恢复前已自动备份 ${pre.dir}`);
  return { ok: true, message: `已恢复（恢复前的数据已备份到 ${pre.dir}）` };
}

const g = globalThis as typeof globalThis & { __autoBackupDay?: string };
export async function maybeAutoBackup() {
  const today = nowIso().slice(0, 10);
  if (g.__autoBackupDay === today) return;
  g.__autoBackupDay = today;
  try {
    const s = await getSetting<BackupSettings>("backup", DEFAULT_BACKUP);
    if (s.mode !== "daily") return;
    const last = await db.select().from(backupRecord).where(eq(backupRecord.backupType, "auto")).orderBy(desc(backupRecord.id)).limit(1);
    if (last[0] && last[0].startedAt.slice(0, 10) === today && last[0].status === "成功") return;
    await createBackup("auto");
  } catch {
    /* 自动备份失败不影响使用，记录见备份记录 */
  }
}
