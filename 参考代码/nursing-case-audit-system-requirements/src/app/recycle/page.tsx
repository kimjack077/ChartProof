import { eq } from "drizzle-orm";
import { db } from "@/db";
import { caseGroup, document } from "@/db/schema";
import { ConfirmButton } from "@/components/client";
import { Flash, sp1 } from "@/components/ui";
import { purgeCase, restoreCase, restoreDoc } from "@/lib/actions-case";

export const dynamic = "force-dynamic";

export default async function Recycle({ searchParams }: { searchParams: Promise<Record<string, string | string[] | undefined>> }) {
  const sp = await searchParams;
  const cases = await db.select().from(caseGroup).where(eq(caseGroup.isVoid, true));
  const docs = await db.select().from(document).where(eq(document.isVoid, true));
  const all = await db.select().from(caseGroup);
  return (
    <div>
      <h1 className="text-xl font-semibold">回收站</h1>
      <p className="mb-3 text-sm text-slate-500">删除采用作废（软删除），原始文件和记录保留，可在此恢复；物理清理需单独确认并记入日志。数据默认永久保留。</p>
      <Flash msg={sp1(sp.msg)} />
      <h3 className="mb-1 mt-3 font-semibold">已作废的患者组</h3>
      <div className="card overflow-x-auto p-0"><table className="tbl"><tbody>{cases.map((c) => (
        <tr key={c.id}><td className="font-mono text-xs">{c.caseCode}</td><td>{c.patientName}</td><td>{c.inpatientNo}</td>
          <td className="flex gap-2"><form action={restoreCase}><input type="hidden" name="id" value={c.id} /><button className="btn btn-sm">恢复</button></form>
            <form action={purgeCase}><input type="hidden" name="id" value={c.id} /><ConfirmButton message="永久删除该患者组及其全部原始文件？此操作不可恢复（建议先备份）。">永久清理</ConfirmButton></form></td></tr>))}
        {!cases.length && <tr><td className="py-6 text-center text-slate-500">没有作废的患者组</td></tr>}</tbody></table></div>
      <h3 className="mb-1 mt-4 font-semibold">已作废的文书</h3>
      <div className="card overflow-x-auto p-0"><table className="tbl"><tbody>{docs.map((d) => (
        <tr key={d.id}><td>{d.title}</td><td className="text-xs">{all.find((c) => c.id === d.caseId)?.caseCode}</td>
          <td><form action={restoreDoc}><input type="hidden" name="id" value={d.id} /><button className="btn btn-sm">恢复</button></form></td></tr>))}
        {!docs.length && <tr><td className="py-6 text-center text-slate-500">没有作废的文书</td></tr>}</tbody></table></div>
    </div>
  );
}
