import { db } from "@/db";
import { docTemplate, docType, templateField } from "@/db/schema";
import { Flash, sp1 } from "@/components/ui";
import { ConfirmButton } from "@/components/client";
import { createTemplate, deleteTemplateField, saveDocType, saveTemplateField, setTemplateStatus } from "@/lib/actions-admin";

export const dynamic = "force-dynamic";
const ST: Record<string, string> = { draft: "草稿", enabled: "启用", retired: "已停用" };

export default async function TemplatesPage({ searchParams }: { searchParams: Promise<Record<string, string | string[] | undefined>> }) {
  const sp = await searchParams;
  const types = await db.select().from(docType).orderBy(docType.sortOrder, docType.id);
  const tpls = await db.select().from(docTemplate).orderBy(docTemplate.docTypeId, docTemplate.version);
  const fields = await db.select().from(templateField).orderBy(templateField.sortOrder, templateField.id);
  const selT = Number(sp1(sp.t) ?? 0) || null;
  const sel = tpls.find((t) => t.id === selT);
  const back = `/templates${selT ? `?t=${selT}` : ""}`;
  return (
    <div>
      <h1 className="text-xl font-semibold">文书类型与模板</h1>
      <p className="mb-3 text-sm text-slate-500">文书类型可自由新增/停用；每类型同一时间只有一个启用模板版本，旧版本只读保留，历史文书继续绑定其校对时的版本。预置模板用“关键词锚点 + 正则”从文字块中提取字段，版式确认后请按真实导出 PDF 校准。</p>
      <Flash msg={sp1(sp.msg)} />
      <div className="grid gap-4 lg:grid-cols-[1fr_360px]">
        <div className="space-y-3">
          {types.map((t) => {
            const ts = tpls.filter((x) => x.docTypeId === t.id);
            return (
              <div key={t.id} className={`card ${t.enabled ? "" : "opacity-60"}`}>
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div><b>{t.name}</b> <span className="font-mono text-xs text-slate-500">{t.code}</span> {!t.enabled && <span className="tag bg-slate-200">停用</span>}<div className="text-xs text-slate-500">{t.description}</div></div>
                  <form action={createTemplate} className="flex items-center gap-1"><input type="hidden" name="back" value={back} /><input type="hidden" name="docTypeId" value={t.id} />
                    <select name="copyFrom" className="input w-36 py-0.5 text-xs"><option value="">新建空白模板</option>{ts.map((x) => <option key={x.id} value={x.id}>复制 v{x.version}</option>)}</select><button className="btn btn-sm">新建草稿版本</button></form>
                </div>
                <table className="tbl mt-2"><tbody>{ts.map((x) => (
                  <tr key={x.id} className={x.id === selT ? "bg-blue-50" : ""}><td>v{x.version} {x.name}{x.isPreset && <span className="tag ml-1 bg-slate-100">预置</span>}</td><td><span className={`tag ${x.status === "enabled" ? "bg-green-100 text-green-800" : x.status === "draft" ? "bg-yellow-100 text-yellow-800" : "bg-slate-200"}`}>{ST[x.status]}</span></td>
                    <td className="text-xs">{fields.filter((f) => f.templateId === x.id).length} 个字段</td>
                    <td className="flex gap-1"><a className="btn btn-sm" href={`/templates?t=${x.id}`}>字段</a>
                      {x.status !== "enabled" && x.status !== "retired" && <form action={setTemplateStatus}><input type="hidden" name="back" value={back} /><input type="hidden" name="id" value={x.id} /><input type="hidden" name="status" value="enabled" /><button className="btn btn-sm btn-primary">启用</button></form>}
                      {x.status === "enabled" && <form action={setTemplateStatus}><input type="hidden" name="back" value={back} /><input type="hidden" name="id" value={x.id} /><input type="hidden" name="status" value="retired" /><ConfirmButton message="停用后该类型将没有启用模板，字段类规则不再执行。确认？">停用</ConfirmButton></form>}</td></tr>))}
                  {!ts.length && <tr><td className="text-xs text-red-600">该类型没有模板：字段类规则不执行，结论为“待人工复核”</td></tr>}</tbody></table>
              </div>
            );
          })}
        </div>
        <div className="space-y-4">
          <div className="card"><h3 className="mb-2 text-sm font-semibold">新增 / 修改文书类型</h3>
            <form action={saveDocType} className="space-y-2"><input type="hidden" name="back" value={back} /><input name="code" placeholder="编码/简称（如 TW）" className="input" required /><input name="name" placeholder="名称" className="input" required />
              <input name="description" placeholder="说明" className="input" /><input name="sortOrder" type="number" placeholder="排序" className="input" /><label className="text-sm"><input type="checkbox" name="enabled" defaultChecked /> 启用</label>
              <button className="btn btn-primary w-full">保存（编码相同则不覆盖，修改请在下方选择）</button></form>
            <details className="mt-2"><summary className="cursor-pointer text-xs text-blue-700">修改已有类型</summary>
              {types.map((t) => <form key={t.id} action={saveDocType} className="mt-1 flex gap-1 text-xs"><input type="hidden" name="back" value={back} /><input type="hidden" name="id" value={t.id} /><input type="hidden" name="code" value={t.code} /><input name="name" defaultValue={t.name} className="input py-0.5" />
                <input name="sortOrder" type="number" defaultValue={t.sortOrder} className="input w-14 py-0.5" /><label className="flex items-center"><input type="checkbox" name="enabled" defaultChecked={t.enabled} />启</label><button className="btn btn-sm">存</button></form>)}</details></div>
          {sel && (
            <div className="card"><h3 className="mb-2 text-sm font-semibold">字段定义：{sel.name} v{sel.version}（{ST[sel.status]}）</h3>
              <table className="tbl"><thead><tr><th>编码</th><th>名称</th><th>区域类型</th><th>锚点</th><th></th></tr></thead><tbody>{fields.filter((f) => f.templateId === sel.id).map((f) => (
                <tr key={f.id}><td className="font-mono text-xs">{f.fieldCode}</td><td>{f.name}{f.required && <span className="text-red-600">*</span>}</td><td className="text-xs">{f.regionType}</td><td className="text-xs">{f.anchor}</td>
                  <td>{sel.status !== "retired" && <form action={deleteTemplateField}><input type="hidden" name="back" value={back} /><input type="hidden" name="id" value={f.id} /><input type="hidden" name="templateId" value={sel.id} /><ConfirmButton message="删除字段？">删</ConfirmButton></form>}</td></tr>))}</tbody></table>
              {sel.status !== "retired" ? (
                <form action={saveTemplateField} className="mt-3 grid grid-cols-2 gap-2 text-xs"><input type="hidden" name="back" value={back} /><input type="hidden" name="templateId" value={sel.id} />
                  <input name="fieldCode" placeholder="字段编码" className="input" required /><input name="name" placeholder="字段名称" className="input" required />
                  <select name="dataType" className="input"><option value="text">文本</option><option value="number">数值</option><option value="date">日期</option><option value="time">时间</option><option value="enum">枚举</option><option value="bool">布尔</option><option value="cell">表格单元格</option><option value="group">重复记录组</option></select>
                  <select name="regionType" className="input"><option value="text">文字单元格</option><option value="checkbox">勾选框</option><option value="signature">签名区域</option><option value="curve">曲线网格</option></select>
                  <input name="anchor" placeholder="关键词锚点（正则）" className="input" /><input name="regex" placeholder="提取正则（取第1组）" className="input" />
                  <input name="bboxJson" placeholder="归一化区域 [x1,y1,x2,y2]" className="input" /><input name="minConfidence" placeholder="最低置信度 0.85" className="input" />
                  <input name="semanticRole" placeholder="跨文书语义角色" className="input" /><input name="unit" placeholder="单位" className="input" />
                  <label><input type="checkbox" name="required" /> 必填</label><button className="btn btn-primary">添加字段</button></form>
              ) : <p className="mt-2 text-xs text-slate-500">已停用的版本只读，如需修改请复制为新版本。</p>}
              <p className="mt-2 text-xs text-slate-500">勾选框、签名区域、曲线网格的图像判读不在本构建内置，此类区域请按 L2 复核处理；曲线读数默认按 L2。</p>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
