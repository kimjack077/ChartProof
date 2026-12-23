import { db } from "@/db";
import { staff } from "@/db/schema";
import { Flash, sp1 } from "@/components/ui";
import { importStaffCsv, saveStaff, toggleStaff } from "@/lib/actions-admin";

export const dynamic = "force-dynamic";

export default async function StaffPage({ searchParams }: { searchParams: Promise<Record<string, string | string[] | undefined>> }) {
  const sp = await searchParams;
  const rows = await db.select().from(staff).orderBy(staff.id);
  return (
    <div>
      <div className="mb-3 flex items-end justify-between"><div><h1 className="text-xl font-semibold">人员名册</h1><p className="text-sm text-slate-500">仅用于工号与姓名对照核对、“只显示工号不显示姓名”等提示和人工核对签名的参照；<b>不用于登录</b>，软件启动时不要求选择操作人。名册初始为空，由维护人员录入。</p></div>
        <a className="btn" href="/api/export?kind=staff">导出 CSV</a></div>
      <Flash msg={sp1(sp.msg)} />
      <div className="grid gap-4 lg:grid-cols-[1fr_320px]">
        <div className="card overflow-x-auto p-0"><table className="tbl"><thead><tr><th>姓名</th><th>工号</th><th>岗位</th><th>状态</th><th>备注</th><th>操作</th></tr></thead>
          <tbody>{rows.map((r) => <tr key={r.id} className={r.enabled ? "" : "text-slate-400"}><td>{r.name}</td><td>{r.staffNo}</td><td>{r.role}</td><td>{r.enabled ? "启用" : "停用"}</td><td className="text-xs">{r.note}</td>
            <td><form action={toggleStaff}><input type="hidden" name="back" value="/staff" /><input type="hidden" name="id" value={r.id} /><input type="hidden" name="enabled" value={r.enabled ? "0" : "1"} /><button className="btn btn-sm">{r.enabled ? "停用" : "启用"}</button></form></td></tr>)}
            {!rows.length && <tr><td colSpan={6} className="py-8 text-center text-slate-500">名册为空。</td></tr>}</tbody></table></div>
        <div className="space-y-4">
          <div className="card"><h3 className="mb-2 text-sm font-semibold">新增人员</h3>
            <form action={saveStaff} className="space-y-2"><input type="hidden" name="back" value="/staff" /><input name="name" placeholder="姓名" className="input" required /><input name="staffNo" placeholder="工号" className="input" />
              <select name="role" className="input"><option>护士</option><option>医师</option><option>其他</option></select><input name="note" placeholder="备注" className="input" /><button className="btn btn-primary w-full">保存</button></form></div>
          <div className="card"><h3 className="mb-2 text-sm font-semibold">CSV 导入</h3>
            <form action={importStaffCsv} className="space-y-2"><input type="hidden" name="back" value="/staff" /><input type="file" name="file" accept=".csv" className="text-xs" /><p className="text-xs text-slate-500">列：姓名,工号,岗位（医师/护士/其他）</p><button className="btn w-full">导入</button></form></div>
        </div>
      </div>
    </div>
  );
}
