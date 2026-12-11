"use client";

import { useEffect, useState } from "react";
import { useParams, useSearchParams } from "next/navigation";

type Receipt = {request_id: string; persisted: boolean; decision: string | null; chain: string};

export default function ReceiptPage() {
  const { id } = useParams<{id: string}>();
  const policy = useSearchParams().get("policy") ?? "";
  const [accessScope, setAccessScope] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    const tenant = `demo-${policy}`;
    fetch(`/api/console/access?tenant=${encodeURIComponent(tenant)}`, {cache: "no-store", signal: controller.signal})
      .then(response => response.ok ? response.json() : null)
      .then(data => { if (!controller.signal.aborted) setAccessScope(data?.can_inspect === true ? tenant : ""); })
      .catch(() => {});
    return () => controller.abort();
  }, [policy]);
  const [receipt, setReceipt] = useState<Receipt | null>(null);
  const [message, setMessage] = useState("Reading the audit ledger…");
  useEffect(() => {
    const controller = new AbortController();
    setReceipt(null);
    setMessage("Reading the audit ledger…");
    async function read() {
      const response = await fetch(`/api/gateway/receipt/${encodeURIComponent(id)}?policy=${encodeURIComponent(policy)}`, {
        cache: "no-store", signal: controller.signal,
      });
      if (response.status === 403) throw Error("Open this receipt in the browser that submitted the request, within one hour.");
      if (response.status === 400) throw Error("This receipt link is incomplete or invalid.");
      if (response.status === 404) throw Error("No matching audit record was found.");
      if (!response.ok) throw Error("The verification service is unavailable. Refresh to try again.");
      const record: Receipt = await response.json();
      if (record.request_id !== id || record.persisted !== true) throw Error("The ledger response could not confirm this receipt.");
      if (!controller.signal.aborted) {
        setReceipt(record);
        setMessage("The ledger contains a record for this request.");
      }
    }
    read().catch(error => {
      if (!controller.signal.aborted) setMessage(error instanceof TypeError ? "Could not reach the verification service. Refresh to retry." : error.message);
    });
    return () => controller.abort();
  }, [id, policy]);

  return <main className="min-h-screen bg-[#080b12] px-5 py-16 text-white">
    <article className="mx-auto max-w-2xl rounded-2xl border border-white/15 bg-white/[0.03] p-6 sm:p-10">
      <a className="text-sm text-cyan-300 underline" href="/#gateway-demo">Back to playground</a>
      <h1 className="my-6 text-3xl font-bold">Audit receipt</h1>
      <p className="text-sm text-white/70">Request ID</p>
      <code className="break-all">{id}</code>
      <p className="my-6 border-t border-white/15 pt-5" role="status">{message}</p>
      {receipt && <dl className="grid gap-4 sm:grid-cols-2">
        <div><dt className="text-white/65">Gateway request</dt><dd>Completed</dd></div>
        <div><dt className="text-white/65">Governance decision</dt><dd>{receipt.decision ?? "Unavailable"}</dd></div>
        <div><dt className="text-white/65">Audit record</dt><dd>Persisted</dd></div>
        <div><dt className="text-white/65">Ledger chain through request</dt><dd>{receipt.chain === "verified" ? "Verified" : receipt.chain === "failed" ? "Verification failed" : "Verification unavailable"}</dd></div>
      </dl>}
      {accessScope === `demo-${policy}` && <a className="mt-6 inline-block text-cyan-300 underline" href={`/app/?request=${encodeURIComponent(id)}`}>Inspect in console</a>}
    </article>
  </main>;
}
