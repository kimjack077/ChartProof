"use client";
import { useRouter } from "next/navigation";
import { useRef, useState, type ReactNode } from "react";
import { logPrintAction } from "@/lib/actions-case";

export function ConfirmButton({ children, message, className = "btn btn-danger btn-sm" }: { children: ReactNode; message: string; className?: string }) {
  return (
    <button
      type="submit"
      className={className}
      onClick={(e) => {
        if (!confirm(message)) e.preventDefault();
      }}
    >
      {children}
    </button>
  );
}

export function PrintButton({ scope, kinds }: { scope: string; kinds: string }) {
  return (
    <button
      className="btn btn-primary"
      onClick={async () => {
        await logPrintAction(scope, kinds);
        window.print();
      }}
    >
      🖨 打印 / 另存为 PDF
    </button>
  );
}

export function SelectAll({ name }: { name: string }) {
  return (
    <input
      type="checkbox"
      aria-label="全选"
      onChange={(e) => document.querySelectorAll<HTMLInputElement>(`input[name="${name}"]`).forEach((c) => (c.checked = e.target.checked))}
    />
  );
}

type Item = { name: string; state: "wait" | "run" | "ok" | "fail"; msg: string; file: File };

// 导入队列：逐个文件上传，显示进度和失败原因，失败可重试，单个失败不影响其他
export function UploadBox({ caseId, groupMode }: { caseId?: number; groupMode?: boolean }) {
  const router = useRouter();
  const [items, setItems] = useState<Item[]>([]);
  const [merge, setMerge] = useState(false);
  const [busy, setBusy] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);
  const dirRef = useRef<HTMLInputElement>(null);
  const [drag, setDrag] = useState(false);

  const upd = (names: string[], patch: Partial<Item>) => setItems((it) => it.map((x) => (names.includes(x.name) ? { ...x, ...patch } : x)));

  async function send(list: Item[]) {
    setBusy(true);
    const pdfs = list.filter((i) => /\.pdf$/i.test(i.name));
    const imgs = list.filter((i) => !/\.pdf$/i.test(i.name));
    let cid = caseId ?? 0;
    // 批量导入：按所在文件夹自动分组（无文件夹则全部归入一个新患者组）
    const groups = new Map<string, Item[]>();
    if (!caseId) {
      for (const i of list) {
        const rel = (i.file as File & { webkitRelativePath?: string }).webkitRelativePath ?? "";
        const parts = rel.split("/");
        const key = parts.length > 2 ? parts.slice(0, -1).join("/") : parts.length === 2 ? parts[0] : "__one__";
        groups.set(key, [...(groups.get(key) ?? []), i]);
      }
    } else groups.set("__case__", list);
    for (const [gname, gl] of groups) {
      cid = caseId ?? 0;
      const sendOne = async (batch: Item[], mergeFlag: boolean) => {
        upd(batch.map((b) => b.name), { state: "run", msg: "上传中…" });
        const fd = new FormData();
        if (cid) fd.set("caseId", String(cid));
        else fd.set("groupName", gname === "__one__" ? "" : gname.split("/").pop() ?? "");
        fd.set("merge", mergeFlag ? "1" : "0");
        batch.forEach((b) => fd.append("files", b.file));
        try {
          const res = await fetch("/api/upload", { method: "POST", body: fd });
          const data = await res.json();
          if (data.caseId) cid = data.caseId;
          for (const r of data.results as { name: string; ok: boolean; message: string }[]) upd([r.name], { state: r.ok ? "ok" : "fail", msg: r.message });
        } catch (e) {
          upd(batch.map((b) => b.name), { state: "fail", msg: `上传失败：${(e as Error).message}` });
        }
      };
      const gp = gl.filter((i) => /\.pdf$/i.test(i.name));
      const gi = gl.filter((i) => !/\.pdf$/i.test(i.name));
      for (const p of gp) await sendOne([p], false);
      if (gi.length) await sendOne(gi, merge);
    }
    void pdfs;
    void imgs;
    setBusy(false);
    router.refresh();
  }

  function add(files: FileList | File[]) {
    const arr = Array.from(files).map((f) => ({ name: f.name, state: "wait" as const, msg: "排队中", file: f }));
    setItems((cur) => [...cur, ...arr]);
    void send(arr);
  }

  return (
    <div
      className={`rounded-lg border-2 border-dashed p-4 text-sm ${drag ? "border-blue-500 bg-blue-50" : "border-slate-300 bg-white"}`}
      onDragOver={(e) => {
        e.preventDefault();
        setDrag(true);
      }}
      onDragLeave={() => setDrag(false)}
      onDrop={(e) => {
        e.preventDefault();
        setDrag(false);
        if (e.dataTransfer.files.length) add(e.dataTransfer.files);
      }}
    >
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium text-slate-700">{groupMode ? "批量导入（PDF / JPG / PNG）" : "导入文书"}：拖拽文件到此处，或</span>
        <button type="button" className="btn btn-primary btn-sm" disabled={busy} onClick={() => inputRef.current?.click()}>选择文件</button>
        <button type="button" className="btn btn-sm" disabled={busy} onClick={() => dirRef.current?.click()}>选择文件夹</button>
        <label className="flex items-center gap-1 text-xs text-slate-600">
          <input type="checkbox" checked={merge} onChange={(e) => setMerge(e.target.checked)} /> 同批图片合并为一份文书（多张照片按文件名排序）
        </label>
        <input ref={inputRef} type="file" multiple accept=".pdf,.jpg,.jpeg,.png,.heic,.bmp,.tif,.tiff,.webp" className="hidden" onChange={(e) => e.target.files && add(e.target.files)} />
        <input ref={dirRef} type="file" multiple className="hidden" {...({ webkitdirectory: "" } as object)} onChange={(e) => e.target.files && add(Array.from(e.target.files).filter((f) => /\.(pdf|jpe?g|png|heic|bmp|tiff?|webp)$/i.test(f.name)))} />
      </div>
      {groupMode && <p className="mt-1 text-xs text-slate-500">选择文件夹时，每个子文件夹自动建为一个患者组；直接选择文件则全部归入一个新患者组。</p>}
      {items.length > 0 && (
        <ul className="mt-3 max-h-48 space-y-1 overflow-auto">
          {items.map((i, k) => (
            <li key={k} className="flex items-center gap-2 text-xs">
              <span className={i.state === "ok" ? "text-green-600" : i.state === "fail" ? "text-red-600" : "text-slate-500"}>{i.state === "ok" ? "✔" : i.state === "fail" ? "✖" : i.state === "run" ? "⏳" : "…"}</span>
              <span className="font-medium">{i.name}</span>
              <span className="text-slate-500">{i.msg}</span>
              {i.state === "fail" && <button className="btn btn-sm" onClick={() => { upd([i.name], { state: "wait", msg: "重试中" }); void send([i]); }}>重试</button>}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

// 原页预览：缩放、旋转、文字块叠加、点击定位
export type VBlock = { id: number; text: string; conf: number | null; bbox: number[] | null; source: string };
export function PageViewer({ imageUrl, blocks, focusId, rotation, aspect }: { imageUrl: string | null; blocks: VBlock[]; focusId: number | null; rotation: number; aspect: number }) {
  const [zoom, setZoom] = useState(1);
  const [show, setShow] = useState(true);
  const [sel, setSel] = useState<number | null>(focusId);
  const [rot, setRot] = useState(0);
  const cur = blocks.find((b) => b.id === sel);
  return (
    <div>
      <div className="no-print mb-2 flex flex-wrap items-center gap-2 text-xs">
        <button className="btn btn-sm" onClick={() => setZoom((z) => Math.max(0.4, z - 0.2))}>－</button>
        <span>{Math.round(zoom * 100)}%</span>
        <button className="btn btn-sm" onClick={() => setZoom((z) => Math.min(3, z + 0.2))}>＋</button>
        <button className="btn btn-sm" onClick={() => setRot((r) => (r + 90) % 360)}>⟳ 旋转查看</button>
        <label className="flex items-center gap-1"><input type="checkbox" checked={show} onChange={(e) => setShow(e.target.checked)} /> 显示文字块</label>
        <span className="text-slate-500">蓝=普通　<span className="text-red-600">红=低置信</span>　<span className="text-purple-600">紫=AI 来源</span>　<span className="text-orange-500">橙=当前定位</span></span>
      </div>
      <div className="overflow-auto rounded border border-slate-300 bg-slate-200 p-2" style={{ maxHeight: "72vh" }}>
        <div className="relative mx-auto bg-white shadow" style={{ width: `${zoom * 100}%`, aspectRatio: String(aspect || 0.707), transform: `rotate(${(rotation + rot) % 360}deg)`, transformOrigin: "center center" }}>
          {imageUrl ? (
            // eslint-disable-next-line @next/next/no-img-element
            <img src={imageUrl} alt="原页" className="absolute inset-0 h-full w-full object-contain" />
          ) : (
            <div className="absolute inset-0 border border-slate-100" />
          )}
          {show &&
            blocks.map((b) => {
              if (!b.bbox) return null;
              const [x1, y1, x2, y2] = b.bbox;
              const low = b.conf != null && b.conf < 0.85;
              const color = b.id === sel ? "border-orange-500 bg-orange-300/40 z-10" : low ? "border-red-500 bg-red-200/30" : b.source === "ai" ? "border-purple-500 bg-purple-200/30" : "border-blue-400/70 bg-blue-100/20";
              return (
                <div
                  key={b.id}
                  title={b.text}
                  onClick={() => setSel(b.id)}
                  className={`absolute cursor-pointer overflow-hidden border text-[10px] leading-none ${color}`}
                  style={{ left: `${x1 * 100}%`, top: `${y1 * 100}%`, width: `${(x2 - x1) * 100}%`, height: `${(y2 - y1) * 100}%` }}
                >
                  {!imageUrl && <span className="whitespace-nowrap text-[11px] leading-tight text-slate-800">{b.text}</span>}
                </div>
              );
            })}
        </div>
      </div>
      {cur && (
        <div className="no-print mt-2 rounded border border-orange-300 bg-orange-50 p-2 text-xs">
          <b>选中文字块：</b>{cur.text}　<span className="text-slate-500">置信度：{cur.conf == null ? "—（文本层/手工）" : `${(cur.conf * 100).toFixed(0)}%`}　来源：{cur.source}</span>
        </div>
      )}
    </div>
  );
}
