import { desc } from "drizzle-orm";
import { db } from "@/db";
import { backupRecord } from "@/db/schema";
import { ConfirmButton } from "@/components/client";
import { Flash, sp1 } from "@/components/ui";
import { cleanupAction, restoreBackupAction, runBackupAction, saveBackupSettings, saveGeneral, saveLlm, testLlmAction, verifyBackupAction } from "@/lib/actions-admin";
import { DEFAULT_BACKUP, listBackupSets, type BackupSettings } from "@/lib/backup";
import { dataDir, getGeneral, getLlm, getSetting, maskKey, readApiKey } from "@/lib/core";

export const dynamic = "force-dynamic";

export default async function Settings({ searchParams }: { searchParams: Promise<Record<string, string | string[] | undefined>> }) {
  const sp = await searchParams;
  const g = await getGeneral();
  const llm = await getLlm();
  const bk = await getSetting<BackupSettings>("backup", DEFAULT_BACKUP);
  const sets = await listBackupSets();
  const recs = await db.select().from(backupRecord).orderBy(desc(backupRecord.id)).limit(10);
  const key = readApiKey();
  const back = "/settings";
  return (
    <div className="max-w-5xl space-y-4">
      <h1 className="text-xl font-semibold">设置与备份</h1>
      <Flash msg={sp1(sp.msg)} />

      <div className="card">
        <h3 className="mb-2 font-semibold">一般设置</h3>
        <p className="mb-2 text-xs text-slate-500">软件打开即用，不设登录、账号、密码和权限，启动时不要求选择操作人。“当前操作人”默认为“本机操作人”，仅用于留痕和打印件署名（日志同时记录 Windows 用户名）。数据目录：<code>{dataDir()}</code>（默认 Windows：D:\ChartProof，无 D 盘为 C:\ChartProof；可通过环境变量 DATA_DIR 指定）。</p>
        <form action={saveGeneral} className="grid grid-cols-2 gap-3 md:grid-cols-4"><input type="hidden" name="back" value={back} />
          <div><label className="lbl">当前操作人（默认：本机操作人）</label><input name="operator" defaultValue={g.operator} className="input" /></div>
          <div><label className="lbl">识别置信度门槛（临时值）</label><input name="minConfidence" defaultValue={g.minConfidence} className="input" /></div>
          <div><label className="lbl">年份下限（R-ALL-01）</label><input name="minYear" defaultValue={g.minYear} className="input" /></div>
          <div><label className="lbl">识别并发数</label><input name="concurrency" defaultValue={g.concurrency} className="input" /></div>
          <div><label className="lbl">单文件大小上限（MB）</label><input name="maxFileMb" defaultValue={g.maxFileMb} className="input" /></div>
          <div className="col-span-3 flex items-end gap-4 pb-1 text-sm"><span className="text-xs text-slate-600">打印默认显示患者标识：</span>
            <label><input type="checkbox" name="showName" defaultChecked={g.showName} /> 姓名</label><label><input type="checkbox" name="showInpatientNo" defaultChecked={g.showInpatientNo} /> 住院号</label><label><input type="checkbox" name="showBedNo" defaultChecked={g.showBedNo} /> 床号</label></div>
          <button className="btn btn-primary col-span-2 md:col-span-1">保存</button></form>
      </div>

      <div className="card">
        <h3 className="mb-1 font-semibold">大模型 / 多模态辅助（默认关闭）</h3>
        <p className="mb-2 text-xs text-slate-500">关闭时软件不发起任何网络请求。开启后只有该模块会访问下面配置的 OpenAI 兼容接口（公网或院内模型服务均可）；输出只作为“AI 提示”进入复核清单，不自动判不合格。发送前默认对姓名、住院号、床号做标识遮蔽；开启遮蔽时不发送图片。API Key 保存在数据目录独立文件，界面掩码显示，不入库、不进备份和导出。</p>
        <form action={saveLlm} className="grid grid-cols-2 gap-3 md:grid-cols-4"><input type="hidden" name="back" value={back} />
          <div className="col-span-2"><label className="lbl">接口地址（Base URL）</label><input name="baseUrl" defaultValue={llm.baseUrl} placeholder="http://内网地址/v1" className="input" /></div>
          <div className="col-span-2"><label className="lbl">API Key {key && <span className="text-slate-400">当前：{maskKey(key)}（留空保持不变）</span>}</label><input name="apiKey" type="password" autoComplete="off" className="input" /></div>
          <div><label className="lbl">文本模型名称</label><input name="textModel" defaultValue={llm.textModel} className="input" /></div>
          <div><label className="lbl">多模态模型名称</label><input name="mmModel" defaultValue={llm.mmModel} className="input" /></div>
          <div><label className="lbl">单次超时（秒）</label><input name="timeoutSec" defaultValue={llm.timeoutSec} className="input" /></div>
          <div><label className="lbl">并发数</label><input name="concurrency" defaultValue={llm.concurrency} className="input" /></div>
          <label className="col-span-2 text-sm"><input type="checkbox" name="mask" defaultChecked={llm.mask} /> 发送前遮蔽患者标识（默认开启）</label>
          <label className="col-span-2 text-sm font-medium"><input type="checkbox" name="enabled" defaultChecked={llm.enabled} /> 启用大模型辅助</label>
          {!llm.consentAt && <label className="col-span-4 rounded border border-amber-300 bg-amber-50 p-2 text-sm"><input type="checkbox" name="consent" /> 我已知情：开启后，相关文书内容（已按设置遮蔽）将发送到上方所配置的接口。</label>}
          {llm.consentAt && <div className="col-span-4 text-xs text-slate-500">知情确认：{llm.consentBy}　{llm.consentAt.replace("T", " ")}</div>}
          <div className="col-span-4 flex gap-2"><button className="btn btn-primary">保存</button></div></form>
        <form action={testLlmAction} className="mt-2"><input type="hidden" name="back" value={back} /><button className="btn btn-sm" disabled={!llm.enabled}>测试连接（发送不含患者数据的固定测试消息）</button></form>
      </div>

      <div className="card">
        <h3 className="mb-2 font-semibold">备份与恢复</h3>
        <form action={saveBackupSettings} className="mb-3 flex flex-wrap items-end gap-3"><input type="hidden" name="back" value={back} />
          <div><label className="lbl">自动备份</label><select name="mode" defaultValue={bk.mode} className="input"><option value="daily">每天首次启动备份一次</option><option value="off">关闭</option></select></div>
          <div><label className="lbl">保留份数</label><input name="keep" defaultValue={bk.keep} className="input w-20" /></div>
          <div className="min-w-72 flex-1"><label className="lbl">备份位置（留空=数据目录下 backup，可改到其他磁盘）</label><input name="path" defaultValue={bk.path} className="input" /></div>
          <button className="btn">保存</button></form>
        <form action={runBackupAction} className="mb-3"><input type="hidden" name="back" value={back} /><button className="btn btn-primary">立即备份</button>
          <span className="ml-2 text-xs text-slate-500">备份含数据库、原始文件（按内容增量）、规则/模板/词典配置；不含模型接口密钥；带完整性校验。</span></form>
        <table className="tbl"><thead><tr><th>备份集</th><th>时间</th><th>类型</th><th>文件数</th><th>操作</th></tr></thead>
          <tbody>{sets.map((s) => (
            <tr key={s.name}><td className="font-mono text-xs">{s.name}</td><td className="text-xs">{s.createdAt.replace("T", " ")}</td><td>{s.type === "auto" ? "自动" : "手动"}</td><td>{s.files}</td>
              <td className="flex items-center gap-2"><form action={verifyBackupAction}><input type="hidden" name="back" value={back} /><input type="hidden" name="name" value={s.name} /><button className="btn btn-sm">校验</button></form>
                <form action={restoreBackupAction} className="flex items-center gap-1"><input type="hidden" name="back" value={back} /><input type="hidden" name="name" value={s.name} /><label className="text-xs"><input type="checkbox" name="confirm" /> 确认覆盖当前数据</label><ConfirmButton message="恢复将用该备份覆盖当前数据（恢复前会自动备份当前数据）。确认？">恢复</ConfirmButton></form></td></tr>))}
            {!sets.length && <tr><td colSpan={5} className="py-4 text-center text-slate-500">暂无备份</td></tr>}</tbody></table>
        <h4 className="mb-1 mt-3 text-xs font-semibold text-slate-600">备份记录（最近 10 条）</h4>
        <table className="tbl"><tbody>{recs.map((r) => <tr key={r.id}><td className="text-xs">{r.startedAt.replace("T", " ")}</td><td>{r.backupType === "auto" ? "自动" : "手动"}</td><td className={r.status === "成功" ? "text-green-700" : "text-red-700"}>{r.status}</td><td className="text-xs text-slate-500">{r.backupPath}{r.errorMessage}</td></tr>)}</tbody></table>
      </div>

      <div className="card">
        <h3 className="mb-2 font-semibold">数据保留与清理</h3>
        <form action={cleanupAction} className="flex items-end gap-2"><input type="hidden" name="back" value={back} />
          <div><label className="lbl">将“全部文书已在 HIS 修改且超过 N 个月”的患者组移入回收站</label><input name="months" defaultValue={12} className="input w-24" /></div>
          <ConfirmButton message="确认移入回收站？（不会物理删除，自动清理默认关闭）" className="btn">执行</ConfirmButton></form>
      </div>
    </div>
  );
}
