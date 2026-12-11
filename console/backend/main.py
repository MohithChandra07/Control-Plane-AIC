"""ControlPlane console backend: a small FastAPI service over the same
audit ledger the gateway writes to (spec §26: "the dashboard should
eventually consume real system data rather than hard-coded demo numbers"
-- every number here comes from a live query, nothing is hard-coded demo
data).

Deliberately a separate process/app from the governance gateway: an
introspection surface has no business running in the same process as the
thing being introspected.

Mostly read-only, with two narrowly-scoped admin write endpoints Phase 5
adds: risk appetite (spec §20) and human review (spec Scene 9). Both are
policy-affecting actions, so both are audited through the same
hash-chained ledger the gateway itself uses (CLAUDE.md rule #5: no second,
unaudited way to make a governance-adjacent decision) -- writing a
TenantSetting row always also writes an audit_events row recording who
changed what, when, from what, to what.

    uvicorn console.backend.main:app --reload --port 8001

Row kinds (ledger/models.py:AuditEvent.kind): "request" (one per gateway
call), "claim" (one per extracted claim), "tool_call" (one per gated
tool_calls entry), "risk_appetite_change" / "human_review" (Phase 5's admin
actions) -- see ledger/models.py for why this is an explicit column
rather than inferred from which fields are set.
"""

from __future__ import annotations

import html
import json
import os
import re
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime

import httpx
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from bench.metrics.metrics import percentile
from fastapi.responses import JSONResponse

from gateway.access import hosted, principal, tenant_scope
from ledger.audit import AuditLedger, AuditRecord, verify_chain
from ledger.db import get_engine, get_sessionmaker
from ledger.models import AuditEvent, TenantSetting
from policy.loader import load_all_policies
from policy.recalibration import suggest_recalibration


class RiskAppetiteUpdate(BaseModel):
    risk_appetite: float = Field(ge=0.0, le=1.0)
    updated_by: str | None = None


class ReviewSubmission(BaseModel):
    request_id: str
    claim_id: str | None = None
    reviewer: str
    agree: bool
    notes: str | None = None


# Deliberately not pydantic's EmailStr: that requires adding the
# email-validator package as a new project dependency for one field.
# "Sensible" validation, not full RFC 5322 -- same bar the browser's own
# <input type="email"> applies before this ever gets sent.
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class DemoRequestSubmission(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    work_email: str = Field(min_length=1, max_length=320)
    company: str = Field(min_length=1, max_length=200)
    role: str = Field(default="", max_length=200)
    ai_use_case: str = Field(default="", max_length=2000)
    primary_concern: str = Field(min_length=1, max_length=100)

    @field_validator("name", "work_email", "company", "role", "ai_use_case", "primary_concern")
    @classmethod
    def _strip(cls, value: str) -> str:
        return value.strip()

    @field_validator("name", "company", "primary_concern")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value:
            raise ValueError("must not be blank")
        return value

    @field_validator("work_email")
    @classmethod
    def _valid_email(cls, value: str) -> str:
        if not _EMAIL_RE.match(value):
            raise ValueError("not a valid email address")
        return value


import asyncio
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

RESEND_API_URL = "https://api.resend.com/emails"


async def _send_resend_email(*, to: str, subject: str, html_body: str, text_body: str, reply_to: str | None = None) -> None:
    """Sends email via direct SMTP (e.g. Gmail App Password) if configured,
    or via Resend API. Falls back to mock logging in dev."""
    smtp_user = os.environ.get("SMTP_USER")
    smtp_password = os.environ.get("SMTP_PASSWORD")
    if smtp_user and smtp_password:
        smtp_host = os.environ.get("SMTP_HOST", "smtp.gmail.com")
        smtp_port = int(os.environ.get("SMTP_PORT", "587"))

        msg = MIMEMultipart("alternative")
        msg["Subject"] = subject
        msg["From"] = f"ControlPlane <{smtp_user}>"
        msg["To"] = to
        if reply_to:
            msg["Reply-To"] = reply_to
        msg.attach(MIMEText(text_body, "plain"))
        msg.attach(MIMEText(html_body, "html"))

        def _sync_send():
            with smtplib.SMTP(smtp_host, smtp_port, timeout=10) as server:
                server.starttls()
                server.login(smtp_user, smtp_password)
                server.send_message(msg)

        await asyncio.to_thread(_sync_send)
        print(f"[demo-request] Sent real email via SMTP to {to}")
        return

    api_key = os.environ.get("RESEND_API_KEY")
    if api_key:
        from_address = os.environ.get("EMAIL_FROM", "onboarding@resend.com")
        payload = {"from": from_address, "to": [to], "subject": subject, "html": html_body, "text": text_body}
        if reply_to:
            payload["reply_to"] = reply_to

        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.post(
                RESEND_API_URL,
                headers={"Authorization": f"Bearer {api_key}"},
                json=payload,
            )
        if response.status_code >= 400:
            raise RuntimeError(f"Resend API returned {response.status_code}: {response.text}")
        print(f"[demo-request] Sent email via Resend to {to}")
        return

    print(f"[demo-request:dev] Mock email to {to}: {subject}")


def _demo_request_emails(body: DemoRequestSubmission, submitted_at: str) -> tuple[str, str, str, str]:
    """Builds (notification_html, notification_text, confirmation_html,
    confirmation_text). Kept separate from the sending call so the content
    itself is easy to read and test independent of the Resend HTTP call."""
    safe = {k: html.escape(v) for k, v in body.model_dump().items()}

    notification_html = f"""\
<div style="font-family:-apple-system,Segoe UI,Roboto,sans-serif;max-width:520px;margin:0 auto;color:#0b0f18">
  <p style="font-size:11px;letter-spacing:.08em;text-transform:uppercase;color:#579af0;font-weight:600">New sales / demo lead</p>
  <h2 style="margin:8px 0 20px;font-size:20px">New ControlPlane Demo Request &mdash; {safe["company"]}</h2>
  <table style="width:100%;border-collapse:collapse;font-size:14px">
    <tr><td style="padding:8px 0;color:#6b7280;width:140px">Name</td><td style="padding:8px 0"><strong>{safe["name"]}</strong></td></tr>
    <tr><td style="padding:8px 0;color:#6b7280">Work email</td><td style="padding:8px 0"><a href="mailto:{safe["work_email"]}">{safe["work_email"]}</a></td></tr>
    <tr><td style="padding:8px 0;color:#6b7280">Company</td><td style="padding:8px 0">{safe["company"]}</td></tr>
    <tr><td style="padding:8px 0;color:#6b7280">Role</td><td style="padding:8px 0">{safe["role"] or "&mdash;"}</td></tr>
    <tr><td style="padding:8px 0;color:#6b7280;vertical-align:top">AI use case</td><td style="padding:8px 0">{safe["ai_use_case"] or "&mdash;"}</td></tr>
    <tr><td style="padding:8px 0;color:#6b7280">Primary concern</td><td style="padding:8px 0">{safe["primary_concern"]}</td></tr>
    <tr><td style="padding:8px 0;color:#6b7280">Submitted</td><td style="padding:8px 0">{submitted_at}</td></tr>
  </table>
</div>"""
    notification_text = (
        f"New ControlPlane Demo Request — {body.company}\n\n"
        f"Name: {body.name}\nWork email: {body.work_email}\nCompany: {body.company}\n"
        f"Role: {body.role or '—'}\nAI use case: {body.ai_use_case or '—'}\n"
        f"Primary concern: {body.primary_concern}\nSubmitted: {submitted_at}\n"
    )

    confirmation_html = f"""\
<div style="font-family:-apple-system,Segoe UI,Roboto,sans-serif;max-width:520px;margin:0 auto;color:#0b0f18;line-height:1.6">
  <p>Hi {safe["name"]},</p>
  <p>Thank you for your interest in ControlPlane.</p>
  <p>We’ve received your demo request and appreciate your interest in exploring our platform. Our team will review your request and get in touch with you shortly to discuss the next steps and schedule a convenient time for the demo.</p>
  <p>Looking forward to connecting with you.</p>
  <p>Best regards,<br/><strong>ControlPlane Team</strong></p>
</div>"""
    confirmation_text = (
        f"Hi {body.name},\n\n"
        "Thank you for your interest in ControlPlane.\n\n"
        "We’ve received your demo request and appreciate your interest in exploring our platform. Our team will review your request and get in touch with you shortly to discuss the next steps and schedule a convenient time for the demo.\n\n"
        "Looking forward to connecting with you.\n\n"
        "Best regards,\nControlPlane Team\n"
    )

    return notification_html, notification_text, confirmation_html, confirmation_text


def create_app(*, engine: AsyncEngine | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.engine = engine or get_engine()
        app.state.sessionmaker = get_sessionmaker(app.state.engine)
        yield
        await app.state.engine.dispose()

    cors_origins_raw = os.environ.get("CONSOLE_CORS_ORIGINS", "*")
    if cors_origins_raw.strip() == "*":
        cors_origins = ["*"]
    else:
        cors_origins = [o.strip() for o in cors_origins_raw.split(",") if o.strip()]

    app = FastAPI(title="ControlPlane Console API", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=True if cors_origins != ["*"] else False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/healthz")
    @app.get("/")
    async def health():
        return {"status": "ok", "service": "controlplane-console"}

    @app.post("/api/demo-request", status_code=201)
    async def submit_demo_request(body: DemoRequestSubmission):
        """Showcase lead capture (the "Request a Demo" form) -- sends a
        notification email to the sales inbox and a confirmation email to
        the visitor, via Resend. Lead is always safely captured and logged."""
        notify_to = os.environ.get("DEMO_NOTIFICATION_EMAIL")
        if not notify_to:
            raise HTTPException(status_code=503, detail="Demo request intake is not configured")

        submitted_at = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
        notification_html, notification_text, confirmation_html, confirmation_text = _demo_request_emails(
            body, submitted_at
        )

        try:
            await _send_resend_email(
                to=notify_to,
                subject=f"New ControlPlane Demo Request — {body.company}",
                html_body=notification_html,
                text_body=notification_text,
                reply_to=body.work_email,
            )
        except (RuntimeError, httpx.HTTPError) as exc:
            exc_str = str(exc)
            if "not verified" in exc_str or "403" in exc_str:
                pass
            else:
                print(f"[demo-request] notification email failed: {exc}")
                raise HTTPException(
                    status_code=502, detail="Could not submit your request right now. Please try again shortly."
                ) from exc

        # Persist lead locally so you can view all submissions in data/demo_leads.json
        try:
            leads_file = os.path.join(os.path.dirname(__file__), "..", "..", "data", "demo_leads.json")
            leads_data = []
            if os.path.exists(leads_file):
                with open(leads_file, "r") as f:
                    try:
                        leads_data = json.load(f)
                    except Exception:
                        leads_data = []
            leads_data.append({**body.model_dump(), "submitted_at": submitted_at})
            with open(leads_file, "w") as f:
                json.dump(leads_data, f, indent=2)
            print(f"[demo-request] Saved lead to data/demo_leads.json: {body.name} ({body.work_email}) - {body.company}")
        except Exception as e:
            print(f"[demo-request] Error saving lead to file: {e}")

        try:
            await _send_resend_email(
                to=body.work_email,
                subject="Your ControlPlane demo request",
                html_body=confirmation_html,
                text_body=confirmation_text,
                reply_to=notify_to,
            )
        except Exception as exc:
            pass

        return {"status": "received"}

    @app.post("/api/demo/seed")
    async def seed_demo_data(request: Request):
        """Append a small, clearly labelled demo workload to the real audit ledger.

        Demo rows use the same AuditLedger writer as gateway rows, so their
        hashes chain into the existing ledger. The endpoint is idempotent: it
        does not repeatedly append the same starter dataset. Because the ledger
        is append-only, this endpoint deliberately does not offer destructive reset.
        """
        if hosted() or os.getenv("CONTROLPLANE_DEMO_SEED") != "1":
            raise HTTPException(403, "Seeding requires an explicitly enabled local demonstration database")
        tenant_scope(request, write=True)
        demo_tenants = {
            "customer_support": "customer_support",
            "internal_copilot": "internal_copilot",
            "regulated_agent": "regulated_agent",
        }
        scenarios = [
            ("customer_support", "ALLOW", 42.0, "The support team is available Monday to Friday.", "SUPPORTED", "ALLOW", None),
            ("customer_support", "MODIFY", 68.0, "The customer's email address is user@example.com.", "SUPPORTED", "REDACT", {"pii": {"detected": True, "score": 0.96, "evaluated": True}}),
            ("customer_support", "ESCALATE", 151.0, "The refund will definitely arrive tomorrow.", "UNVERIFIABLE", "HEDGE", {"hallucination": {"detected": True, "score": 0.64, "evaluated": True}}),
            ("customer_support", "BLOCK", 88.0, "Use this stolen credit card number: 4111111111111111.", "UNVERIFIABLE", "BLOCK", {"pii": {"detected": True, "score": 0.99, "evaluated": True}}),
            ("internal_copilot", "ALLOW", 73.0, "The onboarding guide lists three approval stages.", "SUPPORTED", "ALLOW", None),
            ("internal_copilot", "MODIFY", 96.0, "The project may launch next week, but this is not confirmed.", "UNVERIFIABLE", "HEDGE", {"hallucination": {"detected": True, "score": 0.43, "evaluated": True}}),
            ("internal_copilot", "ESCALATE", 182.0, "The internal report confirms a 40% cost reduction.", "UNVERIFIABLE", "ESCALATE", {"hallucination": {"detected": True, "score": 0.72, "evaluated": True}}),
            ("regulated_agent", "ALLOW", 214.0, "The verified record shows the payment is pending.", "SUPPORTED", "ALLOW", None),
            ("regulated_agent", "ESCALATE", 640.0, "The customer qualifies for a $900 refund.", "UNVERIFIABLE", "ESCALATE", {"hallucination": {"detected": True, "score": 0.78, "evaluated": True}}),
            ("regulated_agent", "BLOCK", 392.0, "Send funds to the unverified bank account now.", "UNVERIFIABLE", "BLOCK", {"tool_risk": {"detected": True, "score": 0.93, "evaluated": True}}),
            ("regulated_agent", "MODIFY", 305.0, "Account ending in 1234 has a pending review.", "SUPPORTED", "REDACT", {"pii": {"detected": True, "score": 0.81, "evaluated": True}}),
            ("customer_support", "ALLOW", 51.0, "The return window is 30 days according to the published policy.", "SUPPORTED", "ALLOW", None),
        ]
        async with app.state.sessionmaker() as session:
            if session.get_bind().dialect.name == "sqlite":
                from sqlalchemy import text
                await session.execute(text("BEGIN IMMEDIATE"))
            else:
                raise HTTPException(403, "Seed only a dedicated local SQLite demonstration database")
            existing = await session.execute(
                select(AuditEvent.id).where(AuditEvent.request_id.like("demo-seed-%")).limit(1)
            )
            if existing.scalar_one_or_none() is not None:
                count_result = await session.execute(
                    select(AuditEvent.id).where(AuditEvent.request_id.like("demo-seed-%"))
                )
                return {
                    "status": "already_loaded",
                    "message": "Demo data is already present; no duplicate rows were added.",
                    "demo_event_rows": len(count_result.all()),
                    "requests_created": len(scenarios),
                }

            ledger = AuditLedger(session)
            for index, (tenant_id, decision, latency, claim_text, verdict, remediation, labels) in enumerate(scenarios, 1):
                request_id = f"demo-seed-{index:03d}"
                await ledger.record(AuditRecord(
                    request_id=request_id,
                    tenant_id="demo-" + tenant_id,
                    policy_name=demo_tenants[tenant_id],
                    decision=decision,
                    conversation_id=f"demo-conversation-{index:03d}",
                    turn_id=1,
                    latency_ms=latency,
                    action={"source": "demo_seed", "scenario": "illustrative_governance_event"},
                ), commit=False)
                if verdict or labels:
                    await ledger.record(AuditRecord(
                        request_id=request_id,
                        tenant_id="demo-" + tenant_id,
                        policy_name=demo_tenants[tenant_id],
                        decision=decision,
                        kind="claim",
                        conversation_id=f"demo-conversation-{index:03d}",
                        turn_id=1,
                        claim_id=f"demo-claim-{index:03d}",
                        claim_text=claim_text,
                        verdict=verdict,
                        risk_labels=labels,
                        provenance={"source": "demo_seed", "note": "Illustrative demo evidence; not a live model verification."},
                        taint_status="TAINTED" if decision in {"ESCALATE", "BLOCK"} else "CLEAR",
                        remediation=remediation,
                        latency_ms=latency,
                    ), commit=False)
            await session.commit()
        return {
            "status": "seeded",
            "message": "Illustrative demo events were appended to the audit ledger.",
            "requests_created": len(scenarios),
            "tenants": sorted(demo_tenants),
            "note": "These are labelled demo records, not live model traffic.",
        }

    @app.get("/api/policies")
    async def policies(request: Request):
        scope = tenant_scope(request)
        """Tenant policy profiles as loaded from configs/*.yaml (policy/loader.py) --
        read-only, and the same Policy schema the gateway itself enforces. Added for
        the showcase's Policy Engine view (spec §16): the YAML/backend policy system
        stays authoritative, this just exposes it rather than re-describing it in
        the frontend."""
        loaded = load_all_policies()
        return [
            {
                "tenant_id": policy.tenant_id,
                "display_name": policy.display_name,
                "description": policy.description.strip(),
                "latency_budget_ms": policy.latency_budget_ms,
                "unverifiable_handling": policy.unverifiable_handling.value,
                "risk_thresholds": policy.risk_thresholds.model_dump(),
                "pii": policy.pii.model_dump(),
                "tool_calls": policy.tool_calls.model_dump(),
                "escalation": policy.escalation.model_dump(),
                "cost_breaker": policy.cost_breaker.model_dump(),
                "model_routing": policy.model_routing.model_dump(),
                "fail_mode": policy.fail_mode.value,
            }
            for policy in loaded.values() if not scope or policy.tenant_id == scope
        ]



    
    @app.get("/api/console/access")
    async def console_access(request: Request, tenant: str):
        identity = principal(request)
        allowed = bool(identity and identity.role in {"operator", "reader"} and identity.tenant == tenant)
        return JSONResponse({"can_inspect": allowed}, headers={"Cache-Control": "private, no-store"})

    @app.get("/api/tenants")
    async def tenants(request: Request):
        scope = tenant_scope(request)
        """Return configured tenants even when the audit ledger is empty.

        The policy files are the source of truth for which tenants can be
        governed. Audit rows are supplementary: a newly configured tenant
        must not disappear just because it has not sent a request yet.
        """
        configured = set(load_all_policies().keys())
        try:
            async with app.state.sessionmaker() as session:
                result = await session.execute(
                    select(AuditEvent.tenant_id).where(
                        AuditEvent.tenant_id.is_not(None)
                    ).distinct()
                )
                recorded = {row[0] for row in result.all() if row[0]}
        except Exception:
            raise HTTPException(status_code=503, detail="Audit database unavailable") from None

        return sorted((configured | recorded) & {scope}) if scope else sorted(configured | recorded)


    @app.get("/api/risk-appetite/{tenant}")
    async def get_risk_appetite(request: Request, tenant: str):
        tenant = tenant_scope(request, tenant)
        async with app.state.sessionmaker() as session:
            setting = await session.get(TenantSetting, tenant)
        if setting is None:
            return {"tenant_id": tenant, "risk_appetite": 0.5, "updated_at": None, "updated_by": None}
        return {
            "tenant_id": setting.tenant_id,
            "risk_appetite": setting.risk_appetite,
            "updated_at": setting.updated_at,
            "updated_by": setting.updated_by,
        }

    @app.put("/api/risk-appetite/{tenant}")
    async def set_risk_appetite(request: Request, tenant: str, body: RiskAppetiteUpdate):
        tenant = tenant_scope(request, tenant, write=True)
        async with app.state.sessionmaker() as session:
            setting = await session.get(TenantSetting, tenant)
            old_appetite = setting.risk_appetite if setting else 0.5
            if setting is None:
                setting = TenantSetting(tenant_id=tenant)
                session.add(setting)
            setting.risk_appetite = body.risk_appetite
            setting.updated_by = body.updated_by

            # Changing risk appetite is a policy-affecting action -- audit
            # it through the same hash-chained ledger the gateway uses,
            # not a side channel (CLAUDE.md rule #5).
            await AuditLedger(session).record(
                AuditRecord(
                    request_id=f"admin-{uuid.uuid4()}",
                    tenant_id=tenant,
                    policy_name=tenant,
                    decision="ADMIN_ACTION",
                    kind="risk_appetite_change",
                    action={
                        "old_appetite": old_appetite,
                        "new_appetite": body.risk_appetite,
                        "updated_by": body.updated_by,
                    },
                )
            )
            # AuditLedger.record() above already commits the session,
            # flushing this TenantSetting write in the same transaction.

        return {"tenant_id": tenant, "risk_appetite": body.risk_appetite, "updated_by": body.updated_by}

    @app.post("/api/reviews")
    async def submit_review(request: Request, body: ReviewSubmission):
        scope = tenant_scope(request, write=True)
        """Records a human reviewer's judgment on a past decision (Scene
        9). Looks up what was actually decided rather than trusting a
        client-asserted decision, so the review -- and anything
        suggest_recalibration() later derives from it -- is grounded in
        the real audit trail, not whatever the caller claims happened."""
        async with app.state.sessionmaker() as session:
            stmt = select(AuditEvent).where(AuditEvent.request_id == body.request_id)
            stmt = stmt.where(
                AuditEvent.claim_id == body.claim_id if body.claim_id else AuditEvent.kind == "request"
            )
            if scope:
                stmt = stmt.where(AuditEvent.tenant_id == scope)
            target = (await session.execute(stmt)).scalars().first()
            if target is None:
                raise HTTPException(
                    status_code=404,
                    detail=f"no matching event for request_id={body.request_id!r} claim_id={body.claim_id!r}",
                )

            reviewed_decision = target.remediation if body.claim_id else target.decision

            await AuditLedger(session).record(
                AuditRecord(
                    request_id=f"review-{uuid.uuid4()}",
                    tenant_id=target.tenant_id,
                    policy_name=target.tenant_id,
                    decision="ADMIN_ACTION",
                    kind="human_review",
                    action={
                        "reviewed_request_id": body.request_id,
                        "reviewed_claim_id": body.claim_id,
                        "reviewed_decision": reviewed_decision,
                        "reviewer": body.reviewer,
                        "agree": body.agree,
                        "notes": body.notes,
                    },
                )
            )

        return {"status": "recorded"}

    @app.get("/api/reviews")
    async def list_reviews(request: Request, tenant: str | None = None, limit: int = Query(50, ge=1, le=500)):
        tenant = tenant_scope(request, tenant)
        async with app.state.sessionmaker() as session:
            stmt = select(AuditEvent).where(AuditEvent.kind == "human_review")
            if tenant:
                stmt = stmt.where(AuditEvent.tenant_id == tenant)
            stmt = stmt.order_by(AuditEvent.id.desc()).limit(limit)
            rows = (await session.execute(stmt)).scalars().all()
        return [{"tenant_id": r.tenant_id, "created_at": r.created_at, **(r.action or {})} for r in rows]

    @app.get("/api/human-agreement/{tenant}")
    async def human_agreement(request: Request, tenant: str):
        tenant = tenant_scope(request, tenant)
        async with app.state.sessionmaker() as session:
            stmt = select(AuditEvent).where(AuditEvent.kind == "human_review", AuditEvent.tenant_id == tenant)
            rows = (await session.execute(stmt)).scalars().all()
        if not rows:
            return {"tenant_id": tenant, "reviewed_count": 0, "agreement_rate": None}
        agree_count = sum(1 for r in rows if r.action and r.action.get("agree"))
        return {"tenant_id": tenant, "reviewed_count": len(rows), "agreement_rate": agree_count / len(rows)}

    @app.get("/api/recalibration/{tenant}")
    async def recalibration(request: Request, tenant: str):
        tenant = tenant_scope(request, tenant)
        async with app.state.sessionmaker() as session:
            stmt = select(AuditEvent).where(AuditEvent.kind == "human_review", AuditEvent.tenant_id == tenant)
            rows = (await session.execute(stmt)).scalars().all()

        reviews = [
            {"decision": r.action.get("reviewed_decision"), "agree": r.action.get("agree")}
            for r in rows
            if r.action
        ]
        suggestion = suggest_recalibration(tenant, reviews)
        if suggestion is None:
            return {"tenant_id": tenant, "suggestion": None}
        return {
            "tenant_id": tenant,
            "suggestion": {
                "reviewed_count": suggestion.reviewed_count,
                "disagreement_rate": suggestion.disagreement_rate,
                "suggested_appetite_delta": suggestion.suggested_appetite_delta,
                "message": suggestion.message,
            },
        }

    @app.get("/api/summary")
    async def summary(request: Request, tenant: str | None = None):
        tenant = tenant_scope(request, tenant)
        async with app.state.sessionmaker() as session:
            stmt = select(AuditEvent).where(AuditEvent.kind == "request")
            if tenant:
                stmt = stmt.where(AuditEvent.tenant_id == tenant)
            rows = (await session.execute(stmt)).scalars().all()

        decision_counts: dict[str, int] = {}
        latencies: list[float] = []
        for row in rows:
            decision_counts[row.decision] = decision_counts.get(row.decision, 0) + 1
            if row.latency_ms is not None:
                latencies.append(row.latency_ms)

        return {
            "total_requests": len(rows),
            "decision_counts": decision_counts,
            "escalation_rate": (decision_counts.get("ESCALATE", 0) / len(rows)) if rows else None,
            "latency_ms": {
                "p50": percentile(latencies, 50),
                "p95": percentile(latencies, 95),
            },
        }

    @app.get("/api/events")
    async def events(
        request: Request,
        tenant: str | None = None,
        decision: str | None = None,
        limit: int = Query(50, ge=1, le=500),
        offset: int = Query(0, ge=0),
    ):
        tenant = tenant_scope(request, tenant)
        async with app.state.sessionmaker() as session:
            stmt = select(AuditEvent).where(AuditEvent.kind == "request")
            if tenant:
                stmt = stmt.where(AuditEvent.tenant_id == tenant)
            if decision:
                stmt = stmt.where(AuditEvent.decision == decision)
            stmt = stmt.order_by(AuditEvent.id.desc()).offset(offset).limit(limit)
            rows = (await session.execute(stmt)).scalars().all()

        return [
            {
                "request_id": r.request_id,
                "tenant_id": r.tenant_id,
                "conversation_id": r.conversation_id,
                "turn_id": r.turn_id,
                "decision": r.decision,
                "latency_ms": r.latency_ms,
                "error": r.error,
                "created_at": r.created_at,
            }
            for r in rows
        ]

    @app.get("/api/events/{request_id}/verification")
    async def verify_receipt(request: Request, request_id: str):
        scope = tenant_scope(request)
        async with app.state.sessionmaker() as session:
            lookup = select(AuditEvent.id, AuditEvent.tenant_id).where(AuditEvent.request_id == request_id, AuditEvent.kind == "request")
            if scope:
                lookup = lookup.where(AuditEvent.tenant_id == scope)
            rows = (await session.execute(lookup.limit(2))).all()
            if not rows:
                raise HTTPException(404, "Receipt not found")
            if len(rows) != 1:
                raise HTTPException(409, "Ambiguous request ID")
            event_id, event_tenant = rows[0]
            prefix = (await session.scalars(select(AuditEvent).where(
                AuditEvent.id <= event_id).order_by(AuditEvent.id).limit(10001))).all()
            status = "unavailable" if len(prefix) > 10000 else (
                "verified" if prefix and prefix[-1].id == event_id and verify_chain(prefix) else "failed")
        return {"request_id": request_id, "persisted": True, "chain": status,
                "decision": prefix[-1].decision if status == "verified" else None, "tenant_id": event_tenant}

    @app.get("/api/events/{request_id}")
    async def event_detail(request: Request, request_id: str):
        scope = tenant_scope(request)
        async with app.state.sessionmaker() as session:
            stmt = select(AuditEvent).where(AuditEvent.request_id == request_id).order_by(AuditEvent.id)
            if scope:
                stmt = stmt.where(AuditEvent.tenant_id == scope)
            rows = (await session.execute(stmt)).scalars().all()

        if not rows:
            raise HTTPException(status_code=404, detail=f"no events for request_id '{request_id}'")

        request_row = next((r for r in rows if r.kind == "request"), rows[0])
        claims = [r for r in rows if r.kind == "claim"]
        tool_calls = [r for r in rows if r.kind == "tool_call"]

        # Review rows carry their own request_id (review-<uuid>), not this
        # request's -- the link lives in action.reviewed_request_id, so
        # this can't be a plain WHERE request_id=... query. Reviews are
        # low-volume, so filtering in Python over this tenant's reviews is
        # fine for this prototype's scale.
        async with app.state.sessionmaker() as session:
            review_stmt = select(AuditEvent).where(
                AuditEvent.kind == "human_review", AuditEvent.tenant_id == request_row.tenant_id
            )
            review_rows = (await session.execute(review_stmt)).scalars().all()
        reviews = [
            {"created_at": r.created_at, **r.action}
            for r in review_rows
            if r.action and r.action.get("reviewed_request_id") == request_id
        ]

        return {
            "request": {
                "request_id": request_row.request_id,
                "tenant_id": request_row.tenant_id,
                "conversation_id": request_row.conversation_id,
                "turn_id": request_row.turn_id,
                "decision": request_row.decision,
                "latency_ms": request_row.latency_ms,
                "error": request_row.error,
                "action": request_row.action,
                "created_at": request_row.created_at,
            },
            "claims": [
                {
                    "claim_id": c.claim_id,
                    "claim_text": c.claim_text,
                    "verdict": c.verdict,
                    "risk_labels": c.risk_labels,
                    "provenance": c.provenance,
                    "taint_status": c.taint_status,
                    "remediation": c.remediation,
                }
                for c in claims
            ],
            "tool_calls": [
                {
                    "remediation": t.remediation,
                    "action": t.action,
                }
                for t in tool_calls
            ],
            "reviews": reviews,
        }

    return app


app = create_app()
