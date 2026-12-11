import { NextRequest, NextResponse } from "next/server";

export const dynamic = "force-dynamic";
export async function GET(request: NextRequest, { params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  const policy = request.nextUrl.searchParams.get("policy") || "";
  if (!["customer_support", "internal_copilot", "regulated_agent"].includes(policy) ||
      !/^[0-9a-f-]{36}$/i.test(id)) return NextResponse.json({detail: "Invalid receipt"}, {status: 400});
  const token = process.env[`PLAYGROUND_TOKEN_${policy.toUpperCase()}`];
  const dev = process.env.NODE_ENV === "development";
  const origin = process.env.CONSOLE_INTERNAL_URL || process.env.CONSOLE_BACKEND_URL || (dev ? "http://127.0.0.1:8002" : "");
  if (!origin || (!dev && !token)) return NextResponse.json({detail: "Verification unavailable"}, {status: 503});
  try {
    const url = new URL(`/api/events/${id}/verification`, origin);
    if (url.protocol !== "https:" && !(dev && ["localhost","127.0.0.1"].includes(url.hostname))) throw Error();
    const upstream = await fetch(url, {headers: token ? {Authorization: `Bearer ${token}`} : {},
      cache: "no-store", redirect: "error", signal: AbortSignal.timeout(8000)});
    if (!upstream.ok) return NextResponse.json({detail: "Receipt unavailable"}, {status: upstream.status});
    const {request_id, persisted, chain, decision, tenant_id} = await upstream.json();
    return NextResponse.json({request_id, persisted, chain, decision, tenant_id});
  } catch {
    return NextResponse.json({detail: "Verification service unavailable"}, {status: 502});
  }
}
