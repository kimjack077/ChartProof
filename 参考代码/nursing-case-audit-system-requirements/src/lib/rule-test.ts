import { runRules, type Block, type Ctx, type DictEntry, type EDoc, type ExpectedCfg, type ProfileE, type RuleDef, type StaffE } from "./engine";
import type { RuleSeed } from "./seed-data";
import { DICT_SEED, DOC_TYPES, EXPECTED_CFG } from "./seed-data";

export function seedToRuleDef(s: RuleSeed): RuleDef {
  return {
    ruleNo: s.no,
    name: s.name,
    docCodes: s.docs,
    tier: s.tier,
    family: s.fam ?? "单文书",
    severity: s.sev,
    requiresProfile: s.req ?? [],
    cond: s.cond,
    message: s.msg ?? "",
    suggestion: s.sug,
    exceptions: s.ex ?? [],
    enabled: true,
    version: 1,
    confirmation: "待科室确认",
    problemTypes: s.pt,
  };
}

export const seedDict = (): DictEntry[] =>
  DICT_SEED.map((d) => ({ type: d.type, term: d.term, aliases: d.aliases ?? [], attrs: d.attrs ?? {}, enabled: true }));

export function splitSections(text: string, defaultCode: string): { code: string; text: string }[] {
  const parts = text.split(/^@@(\w+)\s*$/m);
  const out: { code: string; text: string }[] = [{ code: defaultCode, text: parts[0] }];
  for (let i = 1; i < parts.length; i += 2) out.push({ code: parts[i], text: parts[i + 1] ?? "" });
  return out;
}

let uid = 1;
export function makeDocs(sections: { code: string; text: string; title?: string }[], nameOf: (code: string) => string): EDoc[] {
  return sections.map((s, i) => {
    const docId = i + 1;
    const blocks: Block[] = s.text
      .split(/\r?\n/)
      .filter((l) => l.trim())
      .map((l) => ({ id: uid++, pageId: docId, pageIndex: 1, docId, text: l.trim(), conf: null, bbox: null, source: "manual", confirmed: true }));
    return { id: docId, code: s.code, name: nameOf(s.code), title: s.title ?? nameOf(s.code), blocks };
  });
}

export function runTestCase(
  tc: { ruleNo: string; docCode: string; inputText: string; profileJson: string },
  rule: RuleDef,
  opts: { dict?: DictEntry[]; staff?: StaffE[]; expectedCfg?: ExpectedCfg; docTypes?: { code: string; name: string }[] } = {},
): string {
  const docTypes = opts.docTypes ?? DOC_TYPES.map((d) => ({ code: d.code, name: d.name }));
  const nameOf = (c: string) => docTypes.find((t) => t.code === c)?.name ?? c;
  const docs = makeDocs(splitSections(tc.inputText, tc.docCode), nameOf);
  let profile: ProfileE = null;
  if (tc.profileJson) {
    const p = JSON.parse(tc.profileJson);
    profile = { deliveryMode: p.deliveryMode ?? null, analgesia: p.analgesia ?? null, critical: p.critical ?? null, surgery: p.surgery ?? null, newbornTransfer: null, discharged: null, fetusCount: 1 };
  }
  const ctx: Ctx = {
    caseInfo: { patientName: "", inpatientNo: "" },
    profile,
    docs,
    dict: opts.dict ?? seedDict(),
    staff: opts.staff ?? [],
    expectedCfg: opts.expectedCfg ?? EXPECTED_CFG,
    expectedRecords: [],
    docTypes,
    now: new Date(),
    minYear: 2020,
    minConf: 0.85,
  };
  const res = runRules(ctx, [rule]);
  return res[0]?.status ?? "disabled";
}
