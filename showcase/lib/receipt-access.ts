import { createHmac, timingSafeEqual } from "node:crypto";

export const receiptLifetime = 3600;
export const receiptCookie = "cp-receipt";
export const receiptPath = (id: string) => `/api/gateway/receipt/${id}`;

function signature(key: string, policy: string, id: string, expiry: number) {
  return createHmac("sha256", key).update(`controlplane.receipt.v1/${policy}/${id}/${expiry}`).digest("hex");
}

export function issueReceipt(key: string, policy: string, id: string) {
  const expiry = Math.floor(Date.now() / 1000) + receiptLifetime;
  return `${expiry}.${signature(key, policy, id, expiry)}`;
}

export function canReadReceipt(key: string, policy: string, id: string, grant = "") {
  const match = /^(\d{10})\.([0-9a-f]{64})$/.exec(grant);
  if (!match || Number(match[1]) <= Date.now() / 1000) return false;
  return timingSafeEqual(Buffer.from(match[2], "hex"), Buffer.from(signature(key, policy, id, Number(match[1])), "hex"));
}
