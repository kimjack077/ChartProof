import { RULES, TEST_CASES } from "../src/lib/seed-data";
import { runTestCase, seedToRuleDef } from "../src/lib/rule-test";
let fail = 0;
for (const [ruleNo, type, doc, exp, text, prof] of TEST_CASES) {
  const s = RULES.find((r) => r.no === ruleNo)!;
  const act = runTestCase({ ruleNo, docCode: doc, inputText: text, profileJson: prof ?? "" }, seedToRuleDef(s));
  const ok = act === exp;
  if (!ok) fail++;
  console.log(ok ? "OK  " : "FAIL", ruleNo, type, "expected", exp, "actual", act);
}
console.log("failures:", fail);
