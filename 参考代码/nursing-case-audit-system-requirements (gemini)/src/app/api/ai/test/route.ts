import { NextRequest } from "next/server";
import { db } from "@/db";
import { aiCalls, appSettings } from "@/db/schema";
import { eq } from "drizzle-orm";
import { DEFAULT_OPERATOR_NAME, nowIso } from "@/lib/constants";
import { ensureSeeded } from "@/lib/seed-data";

export const dynamic = "force-dynamic";

export async function POST(req: NextRequest) {
  await ensureSeeded();
  const body = await req.json();
  const startedAt = nowIso();
  const t0 = Date.now();

  const [cfgRow] = await db.select().from(appSettings).where(eq(appSettings.key, "ai_config"));
  const [keyRow] = await db.select().from(appSettings).where(eq(appSettings.key, "ai_api_key_secret"));
  const cfg = (cfgRow?.valueJson as Record<string, unknown>) ?? {};

  const baseUrl = String(body.baseUrl || cfg.baseUrl || "").replace(/\/+$/, "");
  const rawKeyInput = body.apiKey && !String(body.apiKey).includes("****") ? String(body.apiKey) : "";
  const apiKey = rawKeyInput || String(keyRow?.valueJson || "");
  const model = String(body.model || cfg.textModel || cfg.multimodalModel || "");
  const timeoutSec = Number(body.timeoutSec || cfg.timeoutSec || 60);

  if (!baseUrl || !model) {
    return Response.json(
      { ok: false, error: "请先填写接口地址（Base URL）和模型名称后再测试连接。" },
      { status: 400 }
    );
  }

  const testMessage = "请回复：连接测试正常（本测试不含任何患者数据）。";
  try {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutSec * 1000);
    const resp = await fetch(`${baseUrl}/chat/completions`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        ...(apiKey ? { Authorization: `Bearer ${apiKey}` } : {}),
      },
      body: JSON.stringify({
        model,
        messages: [{ role: "user", content: testMessage }],
        max_tokens: 60,
      }),
      signal: controller.signal,
    });
    clearTimeout(timer);

    const durationMs = Date.now() - t0;
    const data = await resp.json().catch(() => ({}));
    const ok = resp.ok;
    const reply = data?.choices?.[0]?.message?.content || JSON.stringify(data).slice(0, 300);

    await db.insert(aiCalls).values({
      operator: DEFAULT_OPERATOR_NAME,
      callType: "test",
      model,
      masked: true,
      requestText: testMessage,
      responseJson: { reply },
      usageJson: data?.usage ?? {},
      durationMs,
      status: ok ? "success" : "failed",
      errorMessage: ok ? "" : `HTTP ${resp.status}`,
      startedAt,
      finishedAt: nowIso(),
    });

    return Response.json({ ok, status: resp.status, durationMs, reply });
  } catch (err) {
    const durationMs = Date.now() - t0;
    const errMsg = err instanceof Error ? err.message : "网络请求异常或超时";
    await db.insert(aiCalls).values({
      operator: DEFAULT_OPERATOR_NAME,
      callType: "test",
      model,
      masked: true,
      requestText: testMessage,
      responseJson: {},
      usageJson: {},
      durationMs,
      status: "failed",
      errorMessage: errMsg,
      startedAt,
      finishedAt: nowIso(),
    });
    return Response.json({ ok: false, durationMs, error: errMsg }, { status: 200 });
  }
}
