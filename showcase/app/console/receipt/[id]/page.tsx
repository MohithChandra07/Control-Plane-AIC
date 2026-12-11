"use client";
import { useEffect, useState } from "react";
import { useParams } from "next/navigation";

export default function ReceiptPage() {
  const { id } = useParams<{id: string}>();
  const [status, setStatus] = useState("Reading audit receipt…");
  useEffect(() => {
    const controller = new AbortController();
    const policy = new URLSearchParams(window.location.search).get("policy") || "";
    fetch(`/api/gateway/receipt/${encodeURIComponent(id)}?policy=${encodeURIComponent(policy)}`, { cache: "no-store", signal: controller.signal })
      .then(async response => {
        if (!response.ok) throw Error("Receipt unavailable");
        const receipt = await response.json();
        if (receipt.request_id !== id || receipt.persisted !== true) throw Error("Receipt mismatch");
        setStatus(`${receipt.tenant_id} · ${receipt.decision || "Decision unavailable"} · Persisted · Chain ${receipt.chain}`);
      }).catch(error => { if (!controller.signal.aborted) setStatus(error.message); });
    return () => controller.abort();
  }, [id]);
  return <main className="cp-main"><a href="/console">Governance console</a><h1>Request receipt</h1><code>{id}</code><p role="status">{status}</p></main>;
}
