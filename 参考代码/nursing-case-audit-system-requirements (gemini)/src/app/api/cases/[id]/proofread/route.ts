import { NextRequest } from "next/server";
import { ensureSeeded } from "@/lib/seed-data";
import { runCaseProofread } from "@/lib/rule-engine";
import { DEFAULT_OPERATOR_NAME } from "@/lib/constants";

export const dynamic = "force-dynamic";

export async function POST(req: NextRequest, context: { params: Promise<{ id: string }> }) {
  await ensureSeeded();
  const { id } = await context.params;
  const caseId = Number(id);
  let operatorName = DEFAULT_OPERATOR_NAME;
  try {
    const body = await req.json();
    if (body?.operatorName) operatorName = String(body.operatorName);
  } catch {
    // ignore empty body
  }
  const res = await runCaseProofread(caseId, operatorName);
  return Response.json({ ok: true, ...res });
}
