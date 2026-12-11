import { NextRequest, NextResponse } from "next/server";

import { issueReceipt, receiptCookie, receiptLifetime, receiptPath } from "@/lib/receipt-access";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const ALLOWED_TENANTS = new Set(["customer_support", "internal_copilot", "regulated_agent"]);
const MAX_BODY_BYTES = 32_000;

function gatewayUrl(): string | null {
  const configured = (process.env.GATEWAY_INTERNAL_URL || process.env.CONTROLPLANE_GATEWAY_URL)?.trim();
  if (!configured) return null;
  try {
    const url = new URL(configured);
    const local = process.env.NODE_ENV === "development" && ["localhost", "127.0.0.1"].includes(url.hostname);
    if (url.username || url.password || url.search || url.hash || url.pathname !== "/") return null;
    if (url.protocol !== "https:" && !(local && url.protocol === "http:")) return null;
    return url.toString().replace(/\/$/, "");
  } catch {
    return null;
  }
}

export async function POST(request: NextRequest) {
  const baseUrl = gatewayUrl();
  if (!baseUrl) {
    return NextResponse.json(
      { detail: "Live playground is not configured. Set CONTROLPLANE_GATEWAY_URL to the HTTPS base URL of the deployed gateway." },
      { status: 503 },
    );
  }

  const tenant = request.headers.get("x-controlplane-tenant") ?? "customer_support";
  if (!ALLOWED_TENANTS.has(tenant)) {
    return NextResponse.json({ detail: "Unknown tenant policy." }, { status: 400 });
  }

  const hosted = process.env.NODE_ENV === "production";
  const token = process.env[`PLAYGROUND_TOKEN_${tenant.toUpperCase()}`];
  if (hosted && !token) return NextResponse.json({ detail: "Playground credential unavailable." }, { status: 503 });

  const rawBody = await request.text();
  if (new TextEncoder().encode(rawBody).byteLength > MAX_BODY_BYTES) {
    return NextResponse.json({ detail: "Request body is too large." }, { status: 413 });
  }

  let body: unknown;
  try {
    body = JSON.parse(rawBody);
  } catch {
    return NextResponse.json({ detail: "Request body must be valid JSON." }, { status: 400 });
  }
  if (!body || typeof body !== "object" || !Array.isArray((body as { messages?: unknown }).messages)) {
    return NextResponse.json({ detail: "Request must include a messages array." }, { status: 400 });
  }

  const input = body as {messages: unknown[]; source?: {type?: string; content?: string}};
  const messages = [];
  for (const message of input.messages) {
    if (!message || typeof message !== "object" || !("role" in message) || message.role !== "user" ||
        !("content" in message) || typeof message.content !== "string" || !message.content.trim()) {
      return NextResponse.json({detail: "Enter a user message with text content."}, {status: 400});
    }
    messages.push({role: "user", content: message.content});
  }
  if (!messages.length) return NextResponse.json({detail: "A user message is required."}, {status: 400});
  if (input.source !== undefined) {
    const source = input.source;
    if (!source || !["document", "tool"].includes(source.type ?? "") || typeof source.content !== "string" || !source.content.trim()) {
      return NextResponse.json({detail: "Invalid source content."}, {status: 400});
    }
    const callId = crypto.randomUUID();
    messages.push({role: "assistant", content: null, tool_calls: [{id: callId, type: "function",
      function: {name: source.type === "document" ? "retrieve_document" : "read_tool_output", arguments: "{}"}}]});
    messages.push({role: "tool", tool_call_id: callId, content: source.content});
  }

  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 125_000);
  try {
    const requestId = crypto.randomUUID();
    const upstream = await fetch(`${baseUrl}/v1/chat/completions`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-ControlPlane-Tenant": token ? `demo-${tenant}` : tenant,
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
        "X-Request-ID": requestId,
      },
      body: JSON.stringify({messages, stream: false}),
      redirect: "error",
      cache: "no-store",
      signal: controller.signal,
    });
    const responseText = await upstream.text();
    let parsed: unknown;
    try {
      parsed = JSON.parse(responseText);
    } catch {
      return NextResponse.json({ detail: upstream.status === 410
        ? "The configured gateway deployment has been removed."
        : "Gateway returned a non-JSON response." }, { status: 502 });
    }
    const response = NextResponse.json(parsed, {
      status: upstream.status,
      headers: { "Cache-Control": "no-store" },
    });
    const key = token || (!hosted && process.env.RECEIPT_SIGNING_KEY);
    const metadata = (parsed as {controlplane?: {request_id?: string}} | null)?.controlplane;
    if (key && upstream.ok && metadata?.request_id === requestId) {
      response.cookies.set(receiptCookie, issueReceipt(key, tenant, requestId), {
        path: receiptPath(requestId), maxAge: receiptLifetime, httpOnly: true, sameSite: "strict", secure: hosted,
      });
    }
    return response;
  } catch (error) {
    const isTimeout = error instanceof Error && error.name === "AbortError";
    return NextResponse.json(
      { detail: isTimeout ? "The gateway request timed out." : "Could not connect to the configured ControlPlane gateway." },
      { status: isTimeout ? 504 : 502 },
    );
  } finally {
    clearTimeout(timeout);
  }
}
