// 规则引擎：纯函数，不依赖数据库/网络。输入为识别文字块、病例概况、词典、名册；输出为规则执行结果。
export type Tier = "L1" | "L2" | "L3";

export type Block = {
  id: number;
  pageId: number;
  pageIndex: number;
  docId: number;
  text: string;
  conf: number | null;
  bbox: number[] | null;
  source: string;
  confirmed: boolean;
};
export type EDoc = { id: number; code: string | null; name: string; title: string; blocks: Block[] };
export type DictEntry = { type: string; term: string; aliases: string[]; attrs: Record<string, any>; enabled: boolean };
export type StaffE = { name: string; staffNo: string };
export type ProfileE = {
  deliveryMode: string | null;
  analgesia: boolean | null;
  critical: boolean | null;
  surgery: boolean | null;
  newbornTransfer: boolean | null;
  discharged: boolean | null;
  fetusCount: number | null;
} | null;
export type ExpectedCfg = Record<string, string[]>;
export type DocTypeInfo = { code: string; name: string };
export type Ctx = {
  caseInfo: { patientName: string; inpatientNo: string };
  profile: ProfileE;
  docs: EDoc[];
  dict: DictEntry[];
  staff: StaffE[];
  expectedCfg: ExpectedCfg;
  expectedRecords: { docTypeCode: string; status: string }[];
  docTypes: DocTypeInfo[];
  now: Date;
  minYear: number;
  minConf: number;
};
export type RuleDef = {
  ruleNo: string;
  name: string;
  docCodes: string[];
  tier: Tier;
  family: string;
  severity: string;
  requiresProfile: string[];
  cond: any;
  message: string;
  suggestion: string;
  exceptions: string[];
  enabled: boolean;
  version: number;
  confirmation: string;
  problemTypes: number[];
};
export type Finding = {
  docId: number | null;
  pageId?: number | null;
  blockId?: number | null;
  bbox?: number[] | null;
  text: string;
  description: string;
  suggestion?: string;
  relatedDocId?: number | null;
  relatedPageId?: number | null;
  relatedText?: string;
  reason?: string; // 复核原因类型
  expectedCode?: string;
};
export type Outcome = { hits: Finding[]; reviews: Finding[]; skipped?: string };
export type RuleStatus = "hit" | "miss" | "skipped" | "needs_review" | "hint" | "manual_only" | "error";
export type RuleResult = {
  rule: RuleDef;
  status: RuleStatus;
  reason: string;
  hits: Finding[];
  reviews: Finding[];
};

// ---------- 通用工具 ----------
const esc = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
const rx = (s: string) => new RegExp(s, "i");
const fmt = (tpl: string, vars: Record<string, string | number>) =>
  tpl.replace(/\{(\w+)\}/g, (_, k) => (vars[k] !== undefined ? String(vars[k]) : `{${k}}`));
const pad = (n: number) => String(n).padStart(2, "0");

export const DT = /(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})日?[ T]*(\d{1,2})[:：时](\d{2})/;
const DT_G = new RegExp(DT.source, "g");
const D_LINE = /^\s*(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})日?\s*$/;
const D_ONLY = /(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})日?/;
const T_ONLY = /(?<!\d)(\d{1,2})[:：](\d{2})(?!\d)/;
const utc = (y: number, mo: number, d: number, h = 0, mi = 0) => Date.UTC(y, mo - 1, d, h, mi) / 60000;
export function fmtT(t: number, withDate = true): string {
  const d = new Date(t * 60000);
  const hm = `${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}`;
  return withDate ? `${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())} ${hm}` : hm;
}
const fmtFull = (t: number) => {
  const d = new Date(t * 60000);
  return `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())} ${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}`;
};

function F(b: Block, description: string, extra: Partial<Finding> = {}): Finding {
  return { docId: b.docId, pageId: b.pageId, blockId: b.id, bbox: b.bbox, text: b.text, description, ...extra };
}
function docFinding(d: EDoc, description: string, extra: Partial<Finding> = {}): Finding {
  return { docId: d.id, text: `（${d.name || d.title} 全文）`, description, ...extra };
}
const docText = (d: EDoc) => d.blocks.map((b) => b.text).join("\n");

function eachDoc(docs: EDoc[], fn: (d: EDoc) => { hits?: Finding[]; reviews?: Finding[]; skip?: string }): Outcome {
  const o: Outcome = { hits: [], reviews: [] };
  const skips: string[] = [];
  let ran = 0;
  for (const d of docs) {
    const r = fn(d);
    if (r.skip) {
      skips.push(`${d.name || d.title}：${r.skip}`);
      continue;
    }
    ran++;
    o.hits.push(...(r.hits ?? []));
    o.reviews.push(...(r.reviews ?? []));
  }
  if (!ran) o.skipped = skips.join("；") || "患者组内没有适用文书";
  return o;
}

// ---------- 时间线 ----------
export type Rec = { t: number; hasDate: boolean; doubtful: boolean; block: Block; docId: number };
export function buildTimeline(docs: EDoc[], pat: RegExp, scopeStart?: RegExp): Rec[] {
  const out: Rec[] = [];
  for (const d of docs) {
    let carry: number | null = null;
    let last: number | null = null;
    let inScope = !scopeStart;
    for (const b of d.blocks) {
      const dt = DT.exec(b.text);
      if (dt) carry = utc(+dt[1], +dt[2], +dt[3]);
      else {
        const dl = D_LINE.exec(b.text);
        if (dl) carry = utc(+dl[1], +dl[2], +dl[3]);
      }
      if (scopeStart && !inScope && scopeStart.test(b.text)) inScope = true;
      if (!inScope || !pat.test(b.text)) continue;
      let t: number;
      let hasDate = true;
      let doubtful = false;
      if (dt) t = utc(+dt[1], +dt[2], +dt[3], +dt[4], +dt[5]);
      else {
        const tm = T_ONLY.exec(b.text);
        if (!tm) continue;
        const mins = +tm[1] * 60 + +tm[2];
        if (carry == null) {
          carry = utc(2000, 1, 1);
          hasDate = false;
        }
        t = carry + mins;
        if (last != null && t < last) {
          doubtful = true; // 跨午夜缺日期
          carry += 1440;
          t += 1440;
        }
      }
      last = t;
      out.push({ t, hasDate, doubtful, block: b, docId: d.id });
    }
  }
  return out.sort((a, b) => a.t - b.t);
}

// ---------- 词典辅助 ----------
function dictOf(c: Ctx, type: string) {
  return c.dict.filter((e) => e.type === type && e.enabled);
}
function termPattern(c: Ctx, term: string): RegExp {
  const e = dictOf(c, "exam").find((x) => x.term === term || x.aliases.includes(term));
  const names = e ? [e.term, ...e.aliases] : [term];
  return new RegExp(names.filter(Boolean).map(esc).join("|"), "i");
}
function parseFreq(c: Ctx, text: string): { minutes: number | null; code: string } | null {
  const ents = [...dictOf(c, "frequency")].sort((a, b) => b.term.length - a.term.length);
  for (const e of ents) {
    const names = [e.term, ...e.aliases].filter(Boolean);
    const hit = names.some((n) => new RegExp(`(?<![A-Za-z])${esc(n)}(?![A-Za-z0-9])`, "i").test(text));
    if (hit) {
      const m = e.attrs?.minutes;
      return { minutes: typeof m === "number" ? m : null, code: e.term };
    }
  }
  let m = /每\s*(\d+(?:\.\d+)?)\s*(小时|h|分钟|min)/i.exec(text);
  if (m) return { minutes: Math.round(+m[1] * (/^(小时|h)$/i.test(m[2]) ? 60 : 1)), code: m[0] };
  m = /q\s*(\d+)\s*(h|min)/i.exec(text);
  if (m) return { minutes: +m[1] * (m[2].toLowerCase() === "h" ? 60 : 1), code: m[0] };
  return null;
}
type OrderRec = { block: Block; freq: { minutes: number | null; code: string } | null; start: number | null; end: number | null };
function findOrders(c: Ctx, term: string, orderDocCodes: string[]): { orders: OrderRec[]; hasOrderDoc: boolean } {
  const pat = termPattern(c, term);
  const odocs = c.docs.filter((d) => d.code && orderDocCodes.includes(d.code));
  const orders: OrderRec[] = [];
  for (const d of odocs)
    for (const b of d.blocks) {
      if (!pat.test(b.text) || /已取消|作废/.test(b.text)) continue;
      const dts = [...b.text.matchAll(DT_G)].map((m) => utc(+m[1], +m[2], +m[3], +m[4], +m[5]));
      orders.push({
        block: b,
        freq: parseFreq(c, b.text),
        start: dts[0] ?? null,
        end: dts[1] != null && dts[1] > dts[0] ? dts[1] : null,
      });
    }
  return { orders, hasOrderDoc: odocs.length > 0 };
}

// ---------- 条件处理器 ----------
type Handler = (c: Ctx, r: RuleDef, docs: EDoc[], cond: any) => Outcome;
const H: Record<string, Handler> = {};

H.year_check = (c, r, docs, cond) => {
  const minY = cond.minYear ?? c.minYear;
  const maxY = c.now.getFullYear();
  return eachDoc(docs, (d) => {
    const hits: Finding[] = [];
    for (const b of d.blocks)
      for (const m of b.text.matchAll(DT_G)) {
        const y = +m[1];
        if (y < minY || y > maxY)
          hits.push(F(b, fmt(r.message || "年份明显不合理：{value}（合理范围 {min}～{max}）", { value: m[0], min: minY, max: maxY })));
      }
    return { hits };
  });
};

H.anchor_required = (c, r, docs, cond) => {
  const win = cond.window ?? 2;
  const anchors: any[] = cond.anchors ?? [];
  let anyAnchor = false;
  const out = eachDoc(docs, (d) => {
    const hits: Finding[] = [];
    let seen = false;
    for (const a of anchors) {
      const are = rx(a.anchor);
      const idxs = d.blocks.map((b, i) => (are.test(b.text) ? i : -1)).filter((i) => i >= 0);
      if (!idxs.length) continue;
      seen = true;
      anyAnchor = true;
      const terms: string[] = a.terms ?? [];
      const labels: string[] | undefined = a.labels;
      const disp = (t: string) => (labels ? labels[terms.indexOf(t)] ?? t : t.replace(/\|/g, "/"));
      const mode = a.mode ?? "all";
      let satisfied = false;
      let firstMissing: string[] = [];
      for (const i of idxs) {
        const w = d.blocks.slice(i, i + 1 + win).map((b) => b.text).join(" ");
        const missing = terms.filter((t) => !rx(t).test(w));
        const ok = mode === "all" ? missing.length === 0 : missing.length < terms.length;
        if (!firstMissing.length) firstMissing = missing;
        if (ok) {
          satisfied = true;
          break;
        }
      }
      if (!satisfied)
        hits.push(
          F(d.blocks[idxs[0]], fmt(r.message || "「{label}」处缺少：{missing}", {
            label: a.label || a.anchor.replace(/\|/g, "/"),
            missing: (mode === "any" ? terms : firstMissing).map(disp).join(mode === "any" ? " 或 " : "、"),
          })),
        );
    }
    return seen ? { hits } : { skip: "文书中未出现触发锚点" };
  });
  if (!anyAnchor && !out.skipped) out.skipped = "文书中未出现触发锚点";
  return out;
};

H.paired_terms = (c, r, docs, cond) =>
  eachDoc(docs, (d) => {
    const t = docText(d);
    const a = rx(cond.a).test(t);
    const b = rx(cond.b).test(t);
    if (!a && !b) return { skip: "未出现相关记录" };
    if (a !== b) {
      const blk = d.blocks.find((x) => rx(a ? cond.a : cond.b).test(x.text))!;
      return { hits: [F(blk, fmt(r.message || "只记录了{have}，缺少{lack}", { have: a ? cond.labelA : cond.labelB, lack: a ? cond.labelB : cond.labelA }))] };
    }
    return {};
  });

H.required_terms = (c, r, docs, cond) =>
  eachDoc(docs, (d) => {
    const t = docText(d);
    if (cond.onlyIf && !rx(cond.onlyIf).test(t)) return { skip: "不满足触发条件" };
    const terms: string[] = cond.terms ?? [];
    const mode = cond.mode ?? "all";
    const missing = terms.filter((x) => !rx(x).test(t));
    const bad = mode === "all" ? missing.length > 0 : missing.length === terms.length;
    return bad
      ? {
          hits: [
            docFinding(d, fmt(r.message || "缺少：{missing}", { missing: (mode === "any" ? terms : missing).map((x) => x.replace(/\|/g, "/")).join(mode === "any" ? " 或 " : "、") })),
          ],
        }
      : {};
  });

H.if_then_terms = (c, r, docs, cond) =>
  eachDoc(docs, (d) => {
    const b = d.blocks.find((x) => rx(cond.if).test(x.text));
    if (!b) return { skip: "未出现触发内容" };
    return rx(cond.then).test(docText(d)) ? {} : { hits: [F(b, fmt(r.message || "有「{if}」但缺少「{then}」", { if: cond.ifLabel || cond.if, then: cond.thenLabel || cond.then }))] };
  });

H.line_require = (c, r, docs, cond) =>
  eachDoc(docs, (d) => {
    const lp = rx(cond.linePattern);
    const ex = cond.exclude ? rx(cond.exclude) : null;
    const win = cond.window ?? 0;
    const lines = d.blocks.map((b, i) => ({ b, i })).filter(({ b }) => lp.test(b.text) && !(ex && ex.test(b.text)));
    if (!lines.length) return { skip: "未出现相关行" };
    const hits: Finding[] = [];
    for (const { b, i } of lines) {
      const w = d.blocks.slice(i, i + 1 + win).map((x) => x.text).join(" ");
      const missing = (cond.require as { re: string; label: string }[]).filter((q) => !rx(q.re).test(w));
      if (missing.length) hits.push(F(b, fmt(r.message || "该行缺少：{missing}", { missing: missing.map((m) => m.label).join("、") })));
    }
    return { hits };
  });

H.after_forbid = (c, r, docs, cond) =>
  eachDoc(docs, (d) => {
    const idx = d.blocks.findIndex((b) => rx(cond.anchor).test(b.text));
    if (idx < 0) return { skip: "未出现触发锚点" };
    const fr = rx(cond.forbid);
    const hits = d.blocks
      .slice(idx + 1)
      .filter((b) => fr.test(b.text))
      .slice(0, 3)
      .map((b) => F(b, fmt(r.message || "「{anchor}」之后仍有记录：{text}", { anchor: cond.anchorLabel || cond.anchor, text: b.text.slice(0, 30) }), { relatedText: d.blocks[idx].text }));
    return { hits };
  });

H.score_reeval = (c, r, docs, cond) =>
  eachDoc(docs, (d) => {
    const pat = rx(cond.pattern);
    const follow = rx(cond.follow);
    const th = cond.threshold ?? 4;
    const hits: Finding[] = [];
    const reviews: Finding[] = [];
    let seen = 0;
    let prev: { score: number; i: number } | null = null;
    d.blocks.forEach((b, i) => {
      const m = pat.exec(b.text);
      if (!m) return;
      seen++;
      const score = +m[1];
      const w = d.blocks.slice(i, i + 4).map((x) => x.text).join(" ");
      if (score >= th && !follow.test(w)) hits.push(F(b, fmt(r.message || "疼痛评分 {score} 分（≥{th}），未见复评/止痛措施记录", { score, th })));
      if (prev && prev.score === score && score > 0 && !follow.test(w))
        reviews.push(F(b, `复评分值（${score}）与上次相同且无干预记录，请核对`, { reason: "rule" }));
      prev = { score, i };
    });
    return seen ? { hits, reviews } : { skip: "未识别到疼痛评分" };
  });

function orderExists(c: Ctx, term: string, orderDocs: string[]): boolean {
  const { orders } = findOrders(c, term, orderDocs);
  return orders.some((o) => o.freq && o.freq.minutes);
}

H.max_gap = (c, r, docs, cond) => {
  if (cond.unlessOrder && orderExists(c, cond.unlessOrder, cond.orderDocs ?? ["YZ"]))
    return { hits: [], reviews: [], skipped: `医嘱单中已有「${cond.unlessOrder}」医嘱频次，由医嘱频次核对规则处理` };
  const pat = rx(cond.pattern);
  const scope = cond.scopeStart ? rx(cond.scopeStart) : undefined;
  const th: number = cond.thresholdMinutes ?? 240;
  const o: Outcome = { hits: [], reviews: [] };
  const groups = cond.pooled ? [docs] : docs.map((d) => [d]);
  let ran = 0;
  for (const g of groups) {
    const tl = buildTimeline(g, pat, scope);
    if (tl.length < 2) continue;
    ran++;
    tl.forEach((rec, i) => {
      if (rec.doubtful)
        o.reviews.push(F(rec.block, `时间（${fmtT(rec.t, rec.hasDate)}）出现回退且缺少日期，可能跨午夜，请补齐日期后复核`, { reason: "rule" }));
      if (i === 0) return;
      const prev = tl[i - 1];
      const gap = rec.t - prev.t;
      if (gap > th)
        o.hits.push(
          F(rec.block, fmt(r.message || "相邻记录间隔超过 {th} 分钟：{prev} 至 {next}", {
            th,
            hours: (th / 60).toFixed(1).replace(/\.0$/, ""),
            prev: fmtT(prev.t, prev.hasDate),
            next: fmtT(rec.t, rec.hasDate),
            gap,
          }), { relatedText: prev.block.text, relatedDocId: prev.docId !== rec.docId ? prev.docId : null }),
        );
    });
  }
  if (!ran) o.skipped = "时段内不足两条可信记录";
  return o;
};

H.daily_count = (c, r, docs, cond) => {
  if (cond.unlessOrder && orderExists(c, cond.unlessOrder, cond.orderDocs ?? ["YZ"]))
    return { hits: [], reviews: [], skipped: `医嘱单中已有「${cond.unlessOrder}」医嘱频次，由医嘱频次核对规则处理` };
  const pat = rx(cond.pattern);
  const min = cond.minPerDay ?? 3;
  return eachDoc(docs, (d) => {
    const tl = buildTimeline([d], pat);
    if (!tl.length) return { skip: "未识别到相关记录" };
    const days = new Map<number, Rec[]>();
    for (const rec of tl) {
      const k = Math.floor(rec.t / 1440);
      days.set(k, [...(days.get(k) ?? []), rec]);
    }
    const keys = [...days.keys()].sort((a, b) => a - b);
    const eval_ = keys.length >= 3 ? keys.slice(1, -1) : keys;
    const hits: Finding[] = [];
    for (const k of eval_) {
      const rs = days.get(k)!;
      if (rs.length < min)
        hits.push(F(rs[0].block, fmt(r.message || "{day} 仅记录 {n} 次，应不少于 {min} 次", { day: rs[0].hasDate ? fmtFull(k * 1440).slice(0, 10) : "当日", n: rs.length, min })));
    }
    return { hits };
  });
};

H.order_frequency = (c, r, docs, cond) => {
  if (!docs.length) return { hits: [], reviews: [], skipped: "患者组内没有适用的记录文书" };
  if (!dictOf(c, "exam").length) return { hits: [], reviews: [], skipped: "项目词典为空，规则跳过" };
  if (!dictOf(c, "frequency").length) return { hits: [], reviews: [], skipped: "频次词典为空，规则跳过" };
  const { orders, hasOrderDoc } = findOrders(c, cond.orderTerm, cond.orderDocs ?? ["YZ"]);
  if (!hasOrderDoc) return { hits: [], reviews: [], skipped: "患者组内没有医嘱单" };
  if (!orders.length) return { hits: [], reviews: [], skipped: `医嘱单中没有「${cond.orderTerm}」医嘱，改用固定阈值规则` };
  const o: Outcome = { hits: [], reviews: [] };
  const recPat = rx(cond.recordPattern);
  const all = buildTimeline(docs, recPat);
  for (const od of orders) {
    if (!od.freq || !od.freq.minutes) {
      o.reviews.push(F(od.block, `医嘱「${od.block.text.slice(0, 40)}」的频次无法解析（${od.freq?.code ?? "未识别到频次"}），请人工核对记录频次`, { reason: "rule" }));
      continue;
    }
    const I = od.freq.minutes;
    const tol = Math.max(10, Math.round(I * 0.25));
    const lastT = all.length ? all[all.length - 1].t : null;
    const start = od.start ?? (all.length ? all[0].t : null);
    const end = od.end ?? lastT;
    if (start == null || end == null) {
      o.reviews.push(F(od.block, "未能确定医嘱起止区间或没有对应记录，请人工核对", { reason: "rule" }));
      continue;
    }
    const recs = all.filter((x) => x.t >= start && x.t <= end);
    const label = `医嘱「${od.block.text.slice(0, 40)}」要求 ${od.freq.code}（每 ${I} 分钟）`;
    if (!recs.length) {
      if (od.start != null)
        o.hits.push(F(od.block, `${label}，但在医嘱区间内没有任何对应记录`, { relatedText: "（无记录）" }));
      continue;
    }
    const pts: { t: number; b: Block | null; explicit: boolean }[] = [];
    if (od.start != null) pts.push({ t: start, b: null, explicit: true });
    recs.forEach((x) => pts.push({ t: x.t, b: x.block, explicit: false }));
    if (od.end != null) pts.push({ t: end, b: null, explicit: true });
    for (let i = 1; i < pts.length; i++) {
      const gap = pts[i].t - pts[i - 1].t;
      if (gap > I + tol) {
        const blk = pts[i].b ?? pts[i - 1].b ?? od.block;
        o.hits.push(F(blk, `${label}；${fmtT(pts[i - 1].t)} 至 ${fmtT(pts[i].t)} 间隔 ${gap} 分钟，疑似漏记`, { relatedDocId: od.block.docId, relatedPageId: od.block.pageId, relatedText: od.block.text }));
      }
    }
  }
  return o;
};

function norm(kind: string, s: string): string {
  const v = s.trim();
  if (kind === "dt") {
    const m = DT.exec(v);
    if (m) return fmtFull(utc(+m[1], +m[2], +m[3], +m[4], +m[5]));
  }
  if (kind === "date") {
    const m = D_ONLY.exec(v);
    if (m) return `${m[1]}-${pad(+m[2])}-${pad(+m[3])}`;
  }
  if (kind === "num") {
    const m = /\d+(\.\d+)?/.exec(v);
    if (m) return String(parseFloat(m[0]));
  }
  return v.replace(/\s+/g, "").toLowerCase();
}

H.cross_equal = (c, r, docs, cond) => {
  const pat = rx(cond.pattern);
  const g = cond.group ?? 1;
  const kind = cond.normalize ?? "text";
  const vals: { d: EDoc; b: Block; v: string; raw: string }[] = [];
  const o: Outcome = { hits: [], reviews: [] };
  for (const d of docs) {
    const mine: typeof vals = [];
    for (const b of d.blocks) {
      const m = pat.exec(b.text);
      if (m && m[g]) mine.push({ d, b, v: norm(kind, m[g]), raw: m[g] });
    }
    if (!mine.length) continue;
    const distinct = new Set(mine.map((x) => x.v));
    if (distinct.size > 1)
      o.reviews.push(F(mine[1].b, `同一文书内「${cond.label}」出现多个不同取值（${[...distinct].join(" / ")}），无法确认是否同一事件，请人工核对`, { reason: "rule", relatedText: mine[0].b.text }));
    vals.push(mine[0]);
  }
  if (vals.length < 2) {
    o.skipped = `仅在 ${vals.length} 份文书中识别到「${cond.label}」，无法跨文书比对`;
    return o;
  }
  const ref = vals[0];
  for (const x of vals.slice(1))
    if (x.v !== ref.v)
      o.hits.push(
        F(x.b, fmt(r.message || "「{label}」不一致：{a}（{da}） 与 {b}（{db}）", { label: cond.label, a: ref.raw, da: ref.d.name || ref.d.title, b: x.raw, db: x.d.name || x.d.title }), {
          relatedDocId: ref.d.id,
          relatedPageId: ref.b.pageId,
          relatedText: ref.b.text,
        }),
      );
  return o;
};

H.same_person = (c, r, docs, cond) => {
  const find = (label: string, ds: EDoc[]) => {
    const re = new RegExp(`(?:${label})\\s*[:：]?\\s*([\\u4e00-\\u9fa5]{2,4})`);
    for (const d of ds)
      for (const b of d.blocks) {
        const m = re.exec(b.text);
        if (m) return { d, b, name: m[1] };
      }
    return null;
  };
  const codesA: string[] | null = cond.docsA ?? null;
  const codesB: string[] | null = cond.docsB ?? null;
  const a = find(cond.labelA, codesA ? docs.filter((d) => d.code && codesA.includes(d.code)) : docs);
  const b = find(cond.labelB, codesB ? docs.filter((d) => d.code && codesB.includes(d.code)) : docs);
  if (!a || !b) return { hits: [], reviews: [], skipped: `未同时识别到「${cond.labelAName ?? cond.labelA}」和「${cond.labelBName ?? cond.labelB}」` };
  if (a.name === b.name)
    return {
      hits: [F(b.b, fmt(r.message || "{la}与{lb}为同一人（{name}）", { la: cond.labelAName ?? cond.labelA, lb: cond.labelBName ?? cond.labelB, name: a.name }), { relatedDocId: a.d.id !== b.d.id ? a.d.id : null, relatedPageId: a.b.pageId, relatedText: a.b.text })],
      reviews: [],
    };
  return { hits: [], reviews: [] };
};

H.drug_usage = (c, r, docs, cond) => {
  const only: string[] | null = cond.drugs ?? null;
  const drugs = dictOf(c, "drug").filter((e) => !only || only.includes(e.term));
  if (!dictOf(c, "drug").length) return { hits: [], reviews: [], skipped: "药名词典为空，规则跳过" };
  if (!drugs.length) return { hits: [], reviews: [], skipped: "药名词典中没有该药品，规则跳过" };
  return eachDoc(docs, (d) => {
    const hits: Finding[] = [];
    let seen = false;
    for (const e of drugs) {
      const names = [e.term, ...e.aliases].filter(Boolean).map(esc).join("|");
      const dre = new RegExp(names);
      const routes: string[] = e.attrs?.routes ?? [];
      const bad: string[] = e.attrs?.badTerms ?? [];
      d.blocks.forEach((b, i) => {
        if (!dre.test(b.text)) return;
        seen = true;
        const w = b.text + " " + (d.blocks[i + 1]?.text ?? "");
        const badHit = bad.find((x) => w.includes(x));
        if (badHit) {
          hits.push(F(b, fmt(r.message || "「{drug}」用法写法不规范：出现「{bad}」，允许：{routes}", { drug: e.term, bad: badHit, routes: routes.join("、") })));
        } else if (routes.length && !routes.some((x) => w.includes(x))) {
          hits.push(F(b, fmt(r.message || "「{drug}」未写用法/给药途径，或途径不在词典允许范围（{routes}）", { drug: e.term, routes: routes.join("、") })));
        }
      });
    }
    return seen ? { hits } : { skip: "未出现相关药品" };
  });
};

H.number_range = (c, r, docs, cond) =>
  eachDoc(docs, (d) => {
    const pat = new RegExp(cond.pattern, "gi");
    const hits: Finding[] = [];
    let seen = false;
    for (const b of d.blocks)
      for (const m of b.text.matchAll(pat)) {
        seen = true;
        const v = parseFloat(m[1]);
        if (isNaN(v) || v < cond.min || v > cond.max)
          hits.push(F(b, fmt(r.message || "{label}数值 {v}{unit} 超出合理范围（{min}～{max}）", { label: cond.label, v: m[1], unit: cond.unit ?? "", min: cond.min, max: cond.max })));
      }
    return seen ? { hits } : { skip: `未识别到${cond.label}` };
  });

H.empty_fields = (c, r, docs, cond) =>
  eachDoc(docs, (d) => {
    const pat = rx(cond.pattern ?? "^\\s*([\\u4e00-\\u9fa5]{2,10})\\s*[:：]\\s*$");
    const hits = d.blocks
      .filter((b) => pat.test(b.text))
      .slice(0, 10)
      .map((b) => F(b, fmt(r.message || "「{label}」项为空", { label: pat.exec(b.text)?.[1] ?? b.text })));
    return { hits };
  });

H.identity_check = (c, r, docs) =>
  eachDoc(docs, (d) => {
    const reviews: Finding[] = [];
    const t = docText(d);
    const nm = /姓名\s*[:：]?\s*([\u4e00-\u9fa5·]{2,6})/.exec(t);
    const no = /住院号\s*[:：]?\s*([A-Za-z0-9]{4,})/.exec(t);
    const bn = d.blocks.find((b) => nm && b.text.includes(nm[0]));
    const bi = d.blocks.find((b) => no && b.text.includes(no[0]));
    if (nm && c.caseInfo.patientName && nm[1] !== c.caseInfo.patientName && bn)
      reviews.push(F(bn, `文书表头姓名「${nm[1]}」与患者组登记「${c.caseInfo.patientName}」不一致，疑似非本患者文书`, { reason: "rule" }));
    if (no && c.caseInfo.inpatientNo && no[1] !== c.caseInfo.inpatientNo && bi)
      reviews.push(F(bi, `文书表头住院号「${no[1]}」与患者组登记「${c.caseInfo.inpatientNo}」不一致，疑似非本患者文书`, { reason: "rule" }));
    return { reviews };
  });

H.staff_check = (c, r, docs) =>
  eachDoc(docs, (d) => {
    const reviews: Finding[] = [];
    for (const b of d.blocks) {
      const m = /(医师|医生|大夫)\s*[:：]?\s*(?:工号)?\s*(\d{3,8})(.{0,6})/.exec(b.text);
      if (!m) continue;
      const near = b.text.slice((m.index ?? 0) + m[0].length - m[3].length - 8);
      if (!/[\u4e00-\u9fa5]{2,4}/.test(m[3]) && !/[\u4e00-\u9fa5]{2,4}.*\d{3,8}/.test(b.text.replace(/医师|医生|大夫|工号/g, "")))
        reviews.push(F(b, `医师只显示工号「${m[2]}」未显示姓名，请核对`, { reason: "l2" }));
      const st = c.staff.find((s) => s.staffNo && s.staffNo === m[2]);
      if (c.staff.length && !st) reviews.push(F(b, `工号「${m[2]}」不在人员名册中，请核对是否录错`, { reason: "l2" }));
      else if (st && !b.text.includes(st.name) && /[\u4e00-\u9fa5]{2,4}/.test(near))
        reviews.push(F(b, `工号「${m[2]}」在名册中对应「${st.name}」，与文书中姓名可能不符，请核对`, { reason: "l2" }));
    }
    return { reviews };
  });

H.keyword_hint = (c, r, docs, cond) =>
  eachDoc(docs, (d) => {
    const p = rx(cond.pattern);
    const hits = d.blocks.filter((b) => p.test(b.text)).slice(0, cond.limit ?? 5).map((b) => F(b, r.message || `请核对：${r.name}`));
    return hits.length ? { hits } : { skip: "未出现相关内容" };
  });

H.cross_hint = (c, r, docs, cond) => {
  const recDocs = c.docs.filter((d) => d.code && cond.recordDocs.includes(d.code));
  const ordDocs = c.docs.filter((d) => d.code && cond.orderDocs.includes(d.code));
  if (!recDocs.length || !ordDocs.length) return { hits: [], reviews: [], skipped: "缺少记录文书或医嘱单，无法双向核对" };
  const rp = rx(cond.recordPattern);
  const op = rx(cond.orderPattern);
  const rb = recDocs.flatMap((d) => d.blocks).filter((b) => rp.test(b.text));
  const ob = ordDocs.flatMap((d) => d.blocks).filter((b) => op.test(b.text) && !/已取消|作废/.test(b.text));
  const o: Outcome = { hits: [], reviews: [] };
  if (rb.length && !ob.length) o.hits.push(F(rb[0], `${cond.label}：文书中有记录/勾选，但医嘱单中未见对应医嘱`));
  if (ob.length && !rb.length) o.hits.push(F(ob[0], `${cond.label}：医嘱单中有对应医嘱，但记录文书中未见记录/勾选`));
  return o;
};

H.document_presence = (c, r, _docs, cond) => {
  const o: Outcome = { hits: [], reviews: [] };
  if (!c.profile || !c.profile.deliveryMode) return { hits: [], reviews: [], skipped: "病例概况未填写（分娩方式），仅提示，不判定" };
  const cfg = c.expectedCfg;
  const expected = new Set<string>([...(cfg["所有病例"] ?? []), ...(cfg[c.profile.deliveryMode] ?? [])]);
  if (c.profile.critical) (cfg["下病重"] ?? []).forEach((x) => expected.add(x));
  let list = [...expected];
  if (cond.codes) list = list.filter((x) => cond.codes.includes(x));
  if (cond.exclude) list = list.filter((x) => !cond.exclude.includes(x));
  const present = new Set(c.docs.map((d) => d.code));
  const nameOf = (code: string) => c.docTypes.find((t) => t.code === code)?.name ?? code;
  let checked = 0;
  for (const code of list) {
    checked++;
    if (present.has(code)) continue;
    const rec = c.expectedRecords.find((x) => x.docTypeCode === code);
    if (rec?.status === "not_applicable") continue;
    if (rec?.status === "confirmed_missing")
      o.hits.push({ docId: null, text: `缺少《${nameOf(code)}》`, description: `《${nameOf(code)}》已确认未建立（${c.profile.deliveryMode}病例应有该文书）`, expectedCode: code });
    else
      o.reviews.push({ docId: null, text: `缺少《${nameOf(code)}》`, description: `${c.profile.deliveryMode}病例应有《${nameOf(code)}》，但患者组内未导入。请确认是未导出还是未建立`, expectedCode: code, reason: "expected_doc" });
  }
  if (!checked) o.skipped = "按当前病例概况没有需要检查的应有文书";
  return o;
};

H.multi = (c, r, docs, cond) => {
  const o: Outcome = { hits: [], reviews: [] };
  const skips: string[] = [];
  let ran = 0;
  for (const sub of cond.conds as any[]) {
    const h = H[sub.type];
    if (!h) throw new Error(`未知条件类型：${sub.type}`);
    const res = h(c, r, docs, sub);
    if (res.skipped) skips.push(res.skipped);
    else ran++;
    o.hits.push(...res.hits);
    o.reviews.push(...res.reviews);
  }
  if (!ran) o.skipped = skips.join("；");
  return o;
};

export const CONDITION_TYPES = [...Object.keys(H), "checklist"];

// ---------- 执行 ----------
function premiseSkip(c: Ctx, r: RuleDef): string | null {
  const p = c.profile;
  if (r.requiresProfile.length) {
    if (!p) return "病例概况未填写";
    for (const k of r.requiresProfile) if ((p as any)[k] == null) return `病例概况「${k}」未填写`;
  }
  const pa: string[] | undefined = r.cond.profileAny;
  if (pa) {
    if (!p) return "病例概况未填写";
    if (!pa.some((k) => (p as any)[k] === true)) return "病例概况不满足触发前提（无痛分娩/手术均未勾选）";
  }
  const pi: Record<string, string[]> | undefined = r.cond.profileIn;
  if (pi) {
    if (!p) return "病例概况未填写";
    for (const [k, vs] of Object.entries(pi)) if (!vs.includes(String((p as any)[k]))) return `病例概况「${k}」不在适用范围`;
  }
  return null;
}

export function runRules(c: Ctx, rules: RuleDef[], onlyRuleNo?: string): RuleResult[] {
  const results: RuleResult[] = [];
  const blockMap = new Map<number, Block>();
  c.docs.forEach((d) => d.blocks.forEach((b) => blockMap.set(b.id, b)));
  for (const r of rules) {
    if (!r.enabled) continue;
    if (onlyRuleNo && r.ruleNo !== onlyRuleNo) continue;
    if (r.tier === "L3" || r.cond.type === "checklist") {
      results.push({ rule: r, status: "manual_only", reason: "L3：不自动判定，进入人工检查清单", hits: [], reviews: [] });
      continue;
    }
    const base = { rule: r, hits: [] as Finding[], reviews: [] as Finding[] };
    const skip = premiseSkip(c, r);
    if (skip) {
      results.push({ ...base, status: "skipped", reason: skip });
      continue;
    }
    let docs = r.docCodes.includes("*") ? c.docs : c.docs.filter((d) => d.code && r.docCodes.includes(d.code));
    if (Array.isArray(r.cond.excludeCodes)) docs = docs.filter((d) => !(d.code && r.cond.excludeCodes.includes(d.code)));
    const isPresence = r.cond.type === "document_presence";
    if (!docs.length && !isPresence && r.cond.type !== "cross_hint") {
      results.push({ ...base, status: "skipped", reason: "患者组内没有适用文书类型" });
      continue;
    }
    try {
      const h = H[r.cond.type];
      if (!h) throw new Error(`未知条件类型：${r.cond.type}`);
      const out = h(c, r, docs, r.cond);
      if (out.skipped) {
        results.push({ ...base, status: "skipped", reason: out.skipped });
        continue;
      }
      let hits = out.hits;
      let reviews = [...out.reviews];
      let note = "";
      // 例外条件
      if (r.exceptions.length) {
        const exs = r.exceptions.map(rx);
        const kept: Finding[] = [];
        for (const f of hits) {
          if (exs.some((e) => e.test(f.text) || e.test(f.description))) note += `命中例外已忽略：${f.text.slice(0, 20)}；`;
          else kept.push(f);
        }
        hits = kept;
      }
      // 字段级质量门槛：低置信/AI 未确认 → 转复核
      const trusted: Finding[] = [];
      for (const f of hits) {
        const b = f.blockId ? blockMap.get(f.blockId) : undefined;
        if (b && b.conf != null && b.conf < c.minConf)
          reviews.push({ ...f, reason: "quality", description: `【识别置信度 ${(b.conf * 100).toFixed(0)}% 低于门槛 ${(c.minConf * 100).toFixed(0)}%（临时值）】${f.description}` });
        else if (b && b.source === "ai" && !b.confirmed)
          reviews.push({ ...f, reason: "quality", description: `【AI 识别内容尚未人工确认】${f.description}` });
        else trusted.push(f);
      }
      hits = trusted;
      if (r.tier === "L2") {
        reviews = [...hits.map((f) => ({ ...f, reason: f.reason ?? "l2" })), ...reviews];
        hits = [];
      }
      const status: RuleStatus = hits.length ? "hit" : r.tier === "L2" && reviews.length ? "hint" : reviews.length ? "needs_review" : "miss";
      results.push({ ...base, hits, reviews, status, reason: note || (status === "miss" ? "已执行，未命中" : "") });
    } catch (e) {
      results.push({ ...base, status: "error", reason: `执行失败：${(e as Error).message}` });
    }
  }
  return results;
}

// ---------- 页面质量检查（FR-10） ----------
export type PageInfo = { id: number; documentId: number; pageIndex: number; ocrStatus: string; pipeline: string; blockCount: number; charCount: number; meanConf: number | null; sourceType: string };
export function qualityReviews(pages: PageInfo[], minConf: number): { documentId: number; pageId: number; text: string; description: string; action: string }[] {
  const out: { documentId: number; pageId: number; text: string; description: string; action: string }[] = [];
  for (const p of pages) {
    const where = `第 ${p.pageIndex} ${p.sourceType === "photo_set" ? "张照片" : "页"}`;
    if (p.blockCount === 0 || p.charCount === 0)
      out.push({ documentId: p.documentId, pageId: p.id, text: where, description: `${where}没有可用文字（${p.pipeline === "ocr" ? "本机 OCR 未获得结果，需手工录入或经多模态辅助识别" : "空白页"}），相关规则无法执行`, action: "在原页预览中打开该页，手工录入文字，或确认为空白页" });
    else if (p.charCount < 15) out.push({ documentId: p.documentId, pageId: p.id, text: where, description: `${where}文字量过少（${p.charCount} 字），可能为缺页/模糊页`, action: "核对原页是否完整" });
    if (p.meanConf != null && p.meanConf < minConf)
      out.push({ documentId: p.documentId, pageId: p.id, text: where, description: `${where}平均识别置信度 ${(p.meanConf * 100).toFixed(0)}% 低于门槛 ${(minConf * 100).toFixed(0)}%（临时值）`, action: "对照原图校正识别文字后重跑规则" });
  }
  return out;
}

// ---------- 结论（4.4） ----------
export type CheckState = { ran: boolean; unusable?: string; noTemplate?: boolean; errorRules?: string[] };
export function conclude(state: CheckState | null, ruleIssueCount: number, pendingReviews: number): string {
  if (!state || !state.ran) return "未校对";
  if (state.unusable) return "无法校对";
  if (ruleIssueCount > 0) return "不合格";
  if (pendingReviews > 0 || state.noTemplate || (state.errorRules && state.errorRules.length)) return "待人工复核";
  return "未发现已配置规则问题";
}
const RANK: Record<string, number> = { 不合格: 5, 待人工复核: 4, 无法校对: 3, 未发现已配置规则问题: 2, 未校对: 1 };
export function worst(list: string[]): string {
  if (!list.length) return "未校对";
  return list.reduce((a, b) => ((RANK[b] ?? 0) > (RANK[a] ?? 0) ? b : a));
}

// ---------- 字段提取 ----------
export type FieldDef = { id: number; code: string; name: string; anchor: string; regex: string; minConfidence: number; required: boolean };
export function extractFields(d: EDoc, fields: FieldDef[]) {
  const out: { def: FieldDef; raw: string; block: Block | null; qualityOk: boolean }[] = [];
  for (const f of fields) {
    if (!f.anchor && !f.regex) continue;
    let found: { raw: string; block: Block } | null = null;
    for (const b of d.blocks) {
      if (f.anchor && !rx(f.anchor).test(b.text)) continue;
      if (f.regex) {
        const m = rx(f.regex).exec(b.text);
        if (m) {
          found = { raw: (m[1] ?? m[0]).trim(), block: b };
          break;
        }
      } else {
        const m = new RegExp(`(?:${f.anchor})\\s*[:：]?\\s*(.+)$`, "i").exec(b.text);
        if (m && m[1].trim()) {
          found = { raw: m[1].trim(), block: b };
          break;
        }
      }
    }
    out.push({ def: f, raw: found?.raw ?? "", block: found?.block ?? null, qualityOk: found ? found.block.conf == null || found.block.conf >= f.minConfidence : false });
  }
  return out;
}

// ---------- 建议类（文书类型 / 患者信息 / 病例概况） ----------
export function suggestDocType(fileName: string, headText: string, types: DocTypeInfo[]): string | null {
  const hay = fileName + " " + headText;
  const sorted = [...types].sort((a, b) => b.name.length - a.name.length);
  for (const t of sorted) {
    const base = t.name.replace(/单$/, "");
    if (hay.includes(t.name) || (base.length >= 2 && hay.includes(base))) return t.code;
  }
  return null;
}
export function suggestPatient(text: string) {
  const g = (re: RegExp) => re.exec(text)?.[1]?.trim() ?? "";
  return {
    patientName: g(/姓名\s*[:：]?\s*([\u4e00-\u9fa5·]{2,6})/),
    inpatientNo: g(/住院号\s*[:：]?\s*([A-Za-z0-9]{4,})/),
    bedNo: g(/床号\s*[:：]?\s*([A-Za-z0-9]{1,6})/),
    admissionDate: g(/入院(?:日期|时间)?\s*[:：]?\s*(\d{4}[-/.年]\d{1,2}[-/.月]\d{1,2})/),
  };
}
export function suggestProfile(text: string) {
  const mode = /顺转剖/.test(text) ? "顺转剖" : /剖宫产|剖宫/.test(text) ? "剖宫产" : /顺产|自然分娩|阴道分娩/.test(text) ? "顺产" : null;
  return {
    deliveryMode: mode,
    analgesia: /无痛|分娩镇痛|硬膜外镇痛/.test(text) ? true : null,
    critical: /下病重|病重|转\s*ICU/i.test(text) ? true : null,
    surgery: /手术|剖宫/.test(text) ? true : null,
    fetusCount: /双胎|双胞胎/.test(text) ? 2 : null,
  };
}

// ---------- 文本层有效性判定（FR-06） ----------
export function judgeTextLayer(text: string): { status: "ok" | "none" | "garbled"; reason: string } {
  const t = text.replace(/\s+/g, "");
  if (t.length < 20) return { status: "none", reason: `文字量不足（${t.length} 字），按无文本层处理` };
  const bad = (t.match(/[\uFFFD\uE000-\uF8FF\u0000-\u0008]/g) ?? []).length;
  const cjk = (t.match(/[\u4e00-\u9fa5]/g) ?? []).length;
  if (bad / t.length > 0.05) return { status: "garbled", reason: `乱码字符占比 ${(bad / t.length * 100).toFixed(1)}%，文本层无效` };
  if (cjk / t.length < 0.1 && !/\d{2}:\d{2}/.test(t)) return { status: "garbled", reason: `中文字符占比仅 ${(cjk / t.length * 100).toFixed(1)}%，疑似字体映射异常` };
  return { status: "ok", reason: `文字量 ${t.length} 字，中文占比 ${(cjk / t.length * 100).toFixed(0)}%，文本层有效` };
}
