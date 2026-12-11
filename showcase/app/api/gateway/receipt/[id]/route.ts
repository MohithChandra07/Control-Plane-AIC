import { NextRequest, NextResponse } from "next/server";

import { canReadReceipt, receiptCookie } from "@/lib/receipt-access";

export const dynamic = "force-dynamic";
export async function GET(request: NextRequest, { params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  const policy = request.nextUrl.searchParams.get("policy") || "";
  if (!["customer_support", "internal_copilot", "regulated_agent"].includes(policy) ||
      !/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(id)) return NextResponse.json({detail: "Invalid receipt"}, {status: 400});
  const token = process.env[`PLAYGROUND_TOKEN_${policy.toUpperCase()}`];
  const dev = process.env.NODE_ENV === "development";
  const key = token || (dev && process.env.RECEIPT_SIGNING_KEY);
  if (!key) return NextResponse.json({detail: "Verification unavailable"}, {status: 503});
  if (!canReadReceipt(key, policy, id, request.cookies.get(receiptCookie)?.value)) {
    return NextResponse.json({detail: "Receipt access required"}, {status: 403, headers: {"Cache-Control": "private, no-store"}});
  }
  const origin = process.env.CONSOLE_INTERNAL_URL || process.env.CONSOLE_BACKEND_URL || (dev ? "http://127.0.0.1:8002" : "");
  if (!origin || (!dev && !token)) return NextResponse.json({detail: "Verification unavailable"}, {status: 503});
  try {
    const url = new URL(`/api/events/${id}/verification`, origin);
    if (url.protocol !== "https:" && !(dev && ["localhost","127.0.0.1"].includes(url.hostname))) throw Error();
    const upstream = await fetch(url, {headers: token ? {Authorization: `Bearer ${token}`} : {},
      cache: "no-store", redirect: "error", signal: AbortSignal.timeout(8000)});
    if (!upstream.ok) return NextResponse.json({detail: "Receipt unavailable"}, {status: upstream.status});
    const {request_id, persisted, chain, decision, tenant_id} = await upstream.json();
    if (request_id !== id || persisted !== true || tenant_id !== (token ? `demo-${policy}` : policy)) {
      return NextResponse.json({detail: "Receipt unavailable"}, {status: 404});
    }
    return NextResponse.json({
      request_id, persisted, chain: ["verified", "failed"].includes(chain) ? chain : "unavailable",
      decision: ["ALLOW", "MODIFY", "ESCALATE", "BLOCK", "ERROR"].includes(decision) ? decision : null,
    }, {headers: {"Cache-Control": "private, no-store"}});
  } catch {
    return NextResponse.json({detail: "Verification service unavailable"}, {status: 502});
  }
}
