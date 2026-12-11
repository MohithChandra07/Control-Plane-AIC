import { useEffect, useState, useCallback } from "react";
import { api } from "./api";
import type { Summary, EventRow, EventDetail } from "./types";
import { SummaryCards } from "./components/SummaryCards";
import { DecisionBars } from "./components/DecisionBars";
import { EventsTable } from "./components/EventsTable";
import { EventDetailDrawer } from "./components/EventDetailDrawer";
import { RiskAppetiteControl } from "./components/RiskAppetiteControl";
import { HumanFeedbackPanel } from "./components/HumanFeedbackPanel";
import { MetricsCharts } from "./components/MetricsCharts";

const PAGE_SIZE = 25;

export default function App() {
  const [tenants, setTenants] = useState<string[]>([]);
  const [tenant, setTenant] = useState<string>("");
  const [summary, setSummary] = useState<Summary | null>(null);
  const [events, setEvents] = useState<EventRow[]>([]);
  const [offset, setOffset] = useState(0);
  const [detail, setDetail] = useState<EventDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [feedbackRefreshKey, setFeedbackRefreshKey] = useState(0);
  const [seedingDemo, setSeedingDemo] = useState(false);
  const [demoMessage, setDemoMessage] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    try {
      const [s, e] = await Promise.all([
        api.summary(tenant || undefined),
        api.events({ tenant: tenant || undefined, limit: PAGE_SIZE, offset }),
      ]);
      setSummary(s);
      setEvents(e);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, [tenant, offset]);

  useEffect(() => {
    api.tenants().then(setTenants).catch(() => setTenants([]));
  }, []);

  useEffect(() => {
    refresh();
    const interval = setInterval(refresh, 5000);
    return () => clearInterval(interval);
  }, [refresh]);

  useEffect(() => {
    setOffset(0);
  }, [tenant]);

  async function loadDemoData() {
    setSeedingDemo(true);
    setDemoMessage(null);
    try {
      const result = await api.seedDemo();
      setDemoMessage(result.message + (result.note ? ` ${result.note}` : ""));
      const nextTenants = await api.tenants();
      setTenants(nextTenants);
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSeedingDemo(false);
    }
  }

  const readSelection = () => new URLSearchParams(window.location.search).get("request");
  const [selection, setSelection] = useState(readSelection);
  const [detailRevision, setDetailRevision] = useState(0);
  const [detailError, setDetailError] = useState("");
  useEffect(() => {
    const sync = () => setSelection(readSelection());
    window.addEventListener("popstate", sync);
    return () => window.removeEventListener("popstate", sync);
  }, []);
  useEffect(() => {
    let active = true;
    setDetail(null);
    setDetailError("");
    if (selection) api.eventDetail(selection)
      .then(value => { if (active) setDetail(value); })
      .catch(() => { if (active) setDetailError("The selected request is unavailable to this console session."); });
    return () => { active = false; };
  }, [selection, detailRevision]);

  function openDetail(requestId: string | null) {
    if (selection === requestId) return;
    const url = new URL(window.location.href);
    if (requestId) url.searchParams.set("request", requestId);
    else url.searchParams.delete("request");
    window.history.pushState({}, "", url);
    setSelection(requestId);
  }

  async function refreshOpenDetail() {
    setDetailRevision(k => k + 1);
    setFeedbackRefreshKey((k) => k + 1);
  }

  return (
    <>
      <header>
        <div className="brand-title">
          <div className="brand-icon">CP</div>
          <div>
            <h1>ControlPlane.ai Governance Console</h1>
            <p>Live, tamper-evident audit ledger stream & policy calibration engine</p>
          </div>
        </div>
        <div style={{ display: "flex", alignItems: "center", gap: 12, flexWrap: "wrap", justifyContent: "flex-end" }}>
          <button className="demo-button" onClick={loadDemoData} disabled={seedingDemo}>
            {seedingDemo ? "Loading demo…" : "▶ Load Demo Data"}
          </button>
          <span className="status-badge">
            <span className="pulse-dot" /> Audit Ledger Active
          </span>
          <select value={tenant} onChange={(e) => setTenant(e.target.value)}>
            <option value="">All Tenant Policies</option>
            {tenants.map((t) => (
              <option key={t} value={t}>
                Policy: {t}
              </option>
            ))}
          </select>
        </div>
      </header>

      {error && (
        <div className="error-banner">
          ⚠️ Could not connect to Audit Ledger API: {error}. Make sure <code>console/backend</code> is running on port 8001.
        </div>
      )}

      {detailError && <div role="alert" className="error-banner">{detailError}</div>}

      {demoMessage && <div className="demo-banner">{demoMessage}</div>}

      <SummaryCards summary={summary} />

      <MetricsCharts summary={summary} />

      {tenant && <RiskAppetiteControl tenant={tenant} />}
      {tenant && <HumanFeedbackPanel tenant={tenant} refreshKey={feedbackRefreshKey} />}

      <div className="panel">
        <h2>Decision Taxonomy Breakdown</h2>
        <DecisionBars counts={summary?.decision_counts ?? {}} />
      </div>

      <div className="panel">
        <h2>Audit Ledger Events & Requests</h2>
        <EventsTable events={events} onSelect={openDetail} />
        <div className="pager">
          <button disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}>
            ← Previous
          </button>
          <button disabled={events.length < PAGE_SIZE} onClick={() => setOffset(offset + PAGE_SIZE)}>
            Next →
          </button>
        </div>
      </div>

      <EventDetailDrawer detail={detail} onClose={() => openDetail(null)} onReviewSubmitted={refreshOpenDetail} />
    </>
  );
}
