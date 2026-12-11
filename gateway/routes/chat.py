"""OpenAI-compatible /v1/chat/completions endpoint.

Phase 3 scope, on top of Phase 2's response governance:

  - Cost circuit breaker (spec §17, Scene 5): a per-tenant sliding-window
    check runs before the upstream provider is ever called; a tripped
    breaker short-circuits with 429, no provider call, no cost incurred.
  - Cheap-model reroute (spec §11, Scene 6): when enabled, the cheap model
    is tried first and validated by the same governance engine; only a
    flagged (ESCALATE/BLOCK) response triggers a retry against the
    stronger escalation model.
  - Tool-call gating (spec §9, Scene 7 -- the critical one): every
    tool_call in the response is checked against the tool sink catalog
    and, for consequential sinks, against ledger/taint.py for arguments
    that trace back to an unverified/contradicted claim earlier in this
    conversation. A tainted argument never silently reaches the
    application as a green-lit call.
  - Input-side control (spec §4, §25, Scene 4): every role="tool"/
    "function" message -- the standard convention for retrieved/
    function-result content, i.e. untrusted input -- is scanned for
    prompt-injection phrasing and neutralized *before* the upstream model
    ever sees it. Never applied to "user"/"system" messages, which are
    the actual conversation participants, not retrieved content.

The endpoint supports one non-streaming completion per request.
"""

from __future__ import annotations

import asyncio
import re
import json
import time
import uuid

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from detectors.injection import detect_injection, is_untrusted_role, neutralize
from gateway.access import principal
from gateway.middleware.cost_breaker import estimate_tokens
from gateway.providers.synthetic_demo import SyntheticDemoProvider
from gateway.providers.base import ProviderError
from ledger.audit import AuditLedger, AuditRecord
from ledger.models import AuditEvent, RequestReservation, TenantSetting
from policy.appetite import apply_risk_appetite
from policy.engine import (
    Decision,
    GovernanceEngine,
    GovernanceResult,
    decision_rank,
    remediation_to_decision,
)
from policy.models import Policy, Remediation
from policy.tool_gate import ToolCallDecision, gate_tool_call

router = APIRouter()


def _extension_field(body: dict, key: str) -> str | None:
    """Read an optional field from the ControlPlane-only "controlplane"
    extension object clients may include in the request body."""
    extension = body.get("controlplane")
    return extension.get(key) if isinstance(extension, dict) else None


def _resolve_tenant(request: Request, body: dict) -> str:
    return (
        request.headers.get("x-controlplane-tenant")
        or _extension_field(body, "tenant")
        or request.app.state.default_tenant
    )


def _turn_id(body: dict) -> int:
    messages = body.get("messages")
    if not isinstance(messages, list):
        return 1
    return max(1, sum(1 for m in messages if isinstance(m, dict) and m.get("role") == "user"))


def _prompt_text(body: dict) -> str:
    messages = body.get("messages")
    if not isinstance(messages, list):
        return ""
    return " ".join(
        m.get("content", "") for m in messages if isinstance(m, dict) and isinstance(m.get("content"), str)
    )


def _message(upstream_response: dict) -> dict | None:
    choices = upstream_response.get("choices")
    if not isinstance(choices, list) or not choices:
        return None
    message = choices[0].get("message") if isinstance(choices[0], dict) else None
    return message if isinstance(message, dict) else None


def _message_content(upstream_response: dict) -> str | None:
    message = _message(upstream_response)
    content = message.get("content") if message else None
    return content if isinstance(content, str) else None


def _neutralize_untrusted_messages(messages: list) -> tuple[list, list[dict]]:
    """Scans role="tool"/"function" messages for injection attempts and
    replaces only the matched span (spec §25: treat retrieved content as
    untrusted, but a redacted phrase, not the whole document, per the
    project's surgical-remediation philosophy). Returns the (possibly
    modified) message list and a record of what was found, for audit."""
    new_messages: list = []
    detections: list[dict] = []
    for i, m in enumerate(messages):
        if not isinstance(m, dict) or not is_untrusted_role(m.get("role")):
            new_messages.append(m)
            continue
        content = m.get("content")
        if not isinstance(content, str):
            new_messages.append(m)
            continue
        matches = detect_injection(content)
        if not matches:
            new_messages.append(m)
            continue
        new_messages.append({**m, "content": neutralize(content, matches)})
        detections.append({"message_index": i, "role": m.get("role"), "matches": [mm.text for mm in matches]})
    return new_messages, detections


async def _effective_policy(sessionmaker, tenant_id: str, policy: Policy) -> Policy:
    """Applies the tenant's console-set risk appetite (spec §20) on top of
    their configured base policy, if one has been set. Queried fresh per
    request (not cached) so a console change takes effect immediately --
    correct over fast for this prototype's request volume."""
    async with sessionmaker() as session:
        result = await session.execute(
            select(TenantSetting.risk_appetite).where(TenantSetting.tenant_id == tenant_id)
        )
        appetite = result.scalar_one_or_none()
    if appetite is None:
        return policy
    return apply_risk_appetite(policy, appetite)


async def _call_model(provider, payload, model, request, deadline):
    call_payload = {**payload, "model": model} if model else payload
    task = asyncio.create_task(provider.chat_completion(call_payload))
    try:
        async with asyncio.timeout_at(deadline):
            while not task.done():
                await asyncio.wait({task}, timeout=0.25)
                if not task.done() and await request.is_disconnected():
                    return None, ProviderError("Client disconnected.", "client_disconnected", 499)
            return task.result(), None
    except TimeoutError:
        return None, ProviderError("Gateway inference deadline reached.", "gateway_deadline", 504)
    except ProviderError as exc:
        return None, exc
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@router.post("/v1/chat/completions")
@router.post("/v1/demo/chat/completions")
async def chat_completions(request: Request):
    request_id = request.headers.get("x-request-id") or str(uuid.uuid4())
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", request_id):
        raise HTTPException(400, "Invalid request ID")
    headers = {"X-Request-ID": request_id}
    try:
        async with asyncio.timeout(45):
            return await _complete(request, request_id)
    except TimeoutError:
        raise HTTPException(504, "Gateway request deadline reached.", headers=headers) from None
    except SQLAlchemyError:
        raise HTTPException(503, "Audit storage unavailable.", headers=headers) from None
    except HTTPException as exc:
        exc.headers = {**(exc.headers or {}), **headers}
        raise


async def _complete(request: Request, request_id: str):
    deadline = asyncio.get_running_loop().time() + 35
    handler_start = time.perf_counter()
    # The explicit demo route uses a local deterministic provider, but still
    # runs through this same governance, remediation, and audit pipeline.
    demo_mode = request.url.path.rstrip("/") == "/v1/demo/chat/completions"
    try:
        body = await request.json()
    except (ValueError, UnicodeError):
        raise HTTPException(status_code=400, detail="Invalid JSON") from None
    if not isinstance(body, dict) or not isinstance(body.get("messages"), list) or not body["messages"]:
        raise HTTPException(status_code=400, detail="request body must include 'messages'")

    if body.get("n", 1) != 1 or body.get("stream", False):
        raise HTTPException(status_code=422, detail="Only one non-streaming completion is supported")
    identity = principal(request)
    tenant_id = _resolve_tenant(request, body)
    if identity:
        if identity.role not in {"gateway", "playground", "operator"}:
            raise HTTPException(403, "Gateway credential required")
        requested = request.headers.get("x-controlplane-tenant") or _extension_field(body, "tenant")
        if requested and requested != identity.tenant:
            raise HTTPException(403, "Tenant access denied")
        tenant_id = identity.tenant
        if demo_mode and not tenant_id.startswith("demo-"):
            raise HTTPException(403, "Synthetic requests require a demonstration tenant")
        if identity.role == "playground" and not tenant_id.startswith("demo-"):
            raise HTTPException(403, "Invalid playground scope")

    policies: dict[str, Policy] = request.app.state.policies
    policy_key = tenant_id.removeprefix("demo-") if identity and tenant_id.startswith("demo-") else tenant_id
    base_policy = policies.get(policy_key)
    if base_policy and tenant_id != policy_key:
        base_policy = base_policy.model_copy(update={"tenant_id": tenant_id})
    if base_policy is None:
        raise HTTPException(status_code=400, detail=f"unknown tenant '{tenant_id}'")

    conversation_id = _extension_field(body, "conversation_id")
    turn_id = _turn_id(body)
    sessionmaker = request.app.state.sessionmaker
    start = time.perf_counter()

    async with sessionmaker() as session:
        previous = await session.scalar(select(AuditEvent.id).where(
            AuditEvent.tenant_id == tenant_id, AuditEvent.request_id == request_id,
            AuditEvent.kind == "request").limit(1))
        if previous is not None:
            raise HTTPException(409, "This request ID has already been used.")
        session.add(RequestReservation(tenant_id=tenant_id, request_id=request_id))
        try:
            await session.commit()
        except IntegrityError:
            raise HTTPException(409, "This request ID has already been reserved.") from None

    policy = await _effective_policy(sessionmaker, tenant_id, base_policy)

    # --- Cost circuit breaker (Scene 5): checked before any provider call. ---
    tokens = estimate_tokens(_prompt_text(body))
    if not request.app.state.cost_breaker.check_and_record(tenant_id, tokens, policy.cost_breaker):
        latency_ms = (time.perf_counter() - start) * 1000
        async with sessionmaker() as session:
            await AuditLedger(session).record(
                AuditRecord(
                    request_id=request_id,
                    tenant_id=tenant_id,
                    policy_name=policy.tenant_id,
                    decision="BLOCK",
                    conversation_id=conversation_id,
                    turn_id=turn_id,
                    latency_ms=latency_ms,
                    error="cost circuit breaker tripped (retry storm / token spike protection)",
                )
            )
        raise HTTPException(status_code=429, detail="rate/cost limit exceeded for this tenant")

    upstream_payload = {k: v for k, v in body.items() if k != "controlplane"}
    provider = SyntheticDemoProvider() if demo_mode else request.app.state.provider
    governance_engine: GovernanceEngine = request.app.state.governance_engine

    # --- Input-side control (Scene 4): neutralize injection attempts in
    # untrusted (tool/function) messages before the model ever sees them. ---
    injection_detections: list[dict] = []
    if isinstance(upstream_payload.get("messages"), list):
        upstream_payload["messages"], injection_detections = _neutralize_untrusted_messages(
            upstream_payload["messages"]
        )

    # --- Cheap-model reroute, validated by the governance engine (Scene 6). ---
    requested_model = upstream_payload.get("model")
    routing_supported = bool(getattr(provider, "supports_model_routing", True))
    model_used = requested_model
    rerouted = False

    # A provider may not support changing models per request. In that case,
    # do not claim that policy model selection changed the upstream model.
    first_model = (
        policy.model_routing.cheap_model
        if policy.model_routing.enabled and routing_supported
        else requested_model
    )
    provider_start = time.perf_counter()
    upstream_response, error = await _call_model(provider, upstream_payload, first_model, request, deadline)
    provider_seconds = time.perf_counter() - provider_start
    if error is None and (not isinstance(upstream_response, dict) or _message(upstream_response) is None):
        error = ProviderError("Provider returned an invalid completion")
    if error is None and isinstance(upstream_response, dict):
        model_used = upstream_response.get("model") or first_model
    else:
        model_used = first_model
    calls = [upstream_response]
    governance: GovernanceResult | None = None
    if error is None:
        content = _message_content(upstream_response)
        if content is not None:
            governance = governance_engine.evaluate(content, policy, turn_id=turn_id)

    if (
        error is None
        and policy.model_routing.enabled
        and routing_supported
        and first_model != policy.model_routing.escalation_model
        and governance is not None
        and governance.decision in (Decision.ESCALATE, Decision.BLOCK)
    ):
        provider_start = time.perf_counter()
        escalated_response, escalated_error = await _call_model(
            provider, upstream_payload, policy.model_routing.escalation_model, request, deadline
        )
        provider_seconds += time.perf_counter() - provider_start
        calls.append(escalated_response)
        if escalated_error is None and isinstance(escalated_response, dict) and _message(escalated_response) is not None:
            content = _message_content(escalated_response)
            escalated_governance = (
                governance_engine.evaluate(content, policy, turn_id=turn_id) if content is not None else None
            )
            upstream_response = escalated_response
            governance = escalated_governance
            model_used = escalated_response.get("model") or policy.model_routing.escalation_model
            rerouted = first_model != policy.model_routing.escalation_model
        # If the escalation call itself fails, we keep the cheap model's
        # (already flagged/remediated) response rather than losing the
        # turn entirely -- the flagged decision still applies below.

    if error is None:
        assert upstream_response is not None
        upstream_response["choices"] = upstream_response.get("choices", [])[:1]
        message = _message(upstream_response)
        if message is not None and governance is not None:
            message["content"] = governance.final_text

    # --- Tool-call gating (Scene 7 -- the critical one). ---
    tool_decisions: list[ToolCallDecision] = []
    decision_value = governance.decision if governance else Decision.ALLOW

    if error is None:
        message = _message(upstream_response)
        tool_calls = message.get("tool_calls") if message else None
        if isinstance(tool_calls, list) and tool_calls:
            kept_calls = []
            async with sessionmaker() as session:
                for call in tool_calls:
                    fn = call.get("function", {}) if isinstance(call, dict) else {}
                    name = fn.get("name")
                    try:
                        arguments = json.loads(fn.get("arguments", "{}"))
                    except (TypeError, ValueError):
                        arguments = {}
                    tool_decision = await gate_tool_call(
                        session,
                        conversation_id,
                        name,
                        arguments if isinstance(arguments, dict) else {},
                        policy,
                        request.app.state.tool_specs,
                    )
                    tool_decisions.append(tool_decision)

                    bucket = remediation_to_decision(tool_decision.decision)
                    if decision_rank(bucket) > decision_rank(decision_value):
                        decision_value = bucket

                    drop = tool_decision.decision in {Remediation.BLOCK, Remediation.ESCALATE} or decision_value == Decision.BLOCK
                    if not drop:
                        kept_calls.append(call)

            if message is not None:
                if kept_calls:
                    message["tool_calls"] = kept_calls
                else:
                    message.pop("tool_calls", None)

    if injection_detections and decision_rank(Decision.MODIFY) > decision_rank(decision_value):
        decision_value = Decision.MODIFY

    latency_ms = (time.perf_counter() - start) * 1000
    decision = "ERROR" if error is not None else decision_value.value

    provider_name = (
        "synthetic" if demo_mode
        else str(getattr(provider, "provider_name", type(provider).__name__))
    )
    provider_metadata = (
        upstream_response.get("provider_metadata", {})
        if isinstance(upstream_response, dict) else {}
    )
    request_action: dict = {"demo_mode": True, "provider": "synthetic"} if demo_mode else {
        "provider": provider_name,
        "model_used": model_used,
        "routing_supported": routing_supported,
        "rerouted": rerouted,
    }
    reported = [call.get("usage") if isinstance(call, dict) else None for call in calls]
    usage = {}
    for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
        values = [item.get(key) if isinstance(item, dict) else None for item in reported]
        usage[key] = sum(values) if all(type(value) is int and value >= 0 for value in values) else None
    if error:
        request_action["error_code"] = error.code
        request_action["http_status"] = error.status
    if all(isinstance(usage[key], int) for key in ("prompt_tokens", "completion_tokens", "total_tokens")):
        remainder = usage["total_tokens"] - usage["prompt_tokens"] - usage["completion_tokens"]
        if remainder > 0:
            usage["unattributed_provider_tokens"] = remainder
    for field, detail in (("prompt_tokens_details", "cached_tokens"), ("completion_tokens_details", "reasoning_tokens")):
        parts = [item.get(field) if isinstance(item, dict) else None for item in reported]
        values = [part.get(detail) if isinstance(part, dict) else None for part in parts]
        if all(type(value) is int and value >= 0 for value in values):
            usage[field] = {detail: sum(values)}
    request_action["provider_ms"] = round(provider_seconds * 1000, 2)
    request_action["provider_calls"] = len(calls)
    request_action["usage"] = usage
    request_action["source"] = "synthetic" if demo_mode else "playground" if tenant_id.startswith("demo-") else "gateway"
    if injection_detections:
        request_action["injection_detected"] = True
        request_action["injection_matches"] = injection_detections

    if demo_mode:
        model_used = "controlplane-synthetic-demo"

    audit_start = time.perf_counter()
    async with sessionmaker() as session:
        ledger = AuditLedger(session)
        await ledger.record(
            AuditRecord(
                request_id=request_id,
                tenant_id=tenant_id,
                policy_name=policy.tenant_id,
                decision=decision,
                conversation_id=conversation_id,
                turn_id=turn_id,
                latency_ms=latency_ms,
                error=str(error) if error else None,
                action=request_action or None,
            ), commit=False
        )
        if governance is not None:
            for claim in governance.claims:
                await ledger.record(
                    AuditRecord(
                        request_id=request_id,
                        tenant_id=tenant_id,
                        policy_name=policy.tenant_id,
                        decision=decision,
                        kind="claim",
                        conversation_id=conversation_id,
                        turn_id=turn_id,
                        claim_id=claim.claim_id,
                        claim_text=None if claim.remediation in {Remediation.REMOVE, Remediation.BLOCK, Remediation.REDACT} else claim.text,
                        verdict=claim.verdict.value if claim.verdict else None,
                        risk_labels=claim.risk.model_dump(),
                        provenance=claim.provenance.model_dump() if claim.provenance else None,
                        taint_status=claim.taint_status,
                        remediation=claim.remediation.value if claim.remediation else None,
                    ), commit=False
                )
        for tool_decision in tool_decisions:
            await ledger.record(
                AuditRecord(
                    request_id=request_id,
                    tenant_id=tenant_id,
                    policy_name=policy.tenant_id,
                    decision=decision,
                    kind="tool_call",
                    conversation_id=conversation_id,
                    turn_id=turn_id,
                    remediation=tool_decision.decision.value,
                    action={
                        "tool_name": tool_decision.tool_name,
                        "sink": tool_decision.sink,
                        "tainted_args": {
                            arg: match.claim_id for arg, match in tool_decision.tainted_args.items()
                        },
                    },
                ), commit=False
            )

        await session.commit()

    if error is not None:
        raise HTTPException(error.status, str(error), headers={"X-ControlPlane-Error": error.code})

    assert upstream_response is not None
    upstream_response["usage"] = usage
    upstream_response["controlplane"] = {
        "request_id": request_id,
        "tenant_id": tenant_id,
        "decision": decision,
        "latency_ms": round(latency_ms, 2),
        "provider_ms": request_action["provider_ms"],
        "provider_calls": len(calls),
        "audit_ms": round((time.perf_counter() - audit_start) * 1000, 2),
        "handler_ms": round((time.perf_counter() - handler_start) * 1000, 2),
        "tier": governance.tier if governance else 0,
        "turn_id": turn_id,
        "model_used": model_used,
        "rerouted": rerouted,
        "routing_supported": routing_supported,
        "demo_mode": demo_mode,
        "provider": provider_name,
        "provider_metadata": provider_metadata,
        "injection_scan": "executed" if any(isinstance(m, dict) and is_untrusted_role(m.get("role")) and isinstance(m.get("content"), str) for m in upstream_payload.get("messages", [])) else "skipped",
        "injection_detections": injection_detections,
        "claims": [
            {
                "claim_id": c.claim_id,
                "text": None if c.remediation in {Remediation.REMOVE, Remediation.BLOCK, Remediation.REDACT} else c.text,
                "verdict": c.verdict.value if c.verdict else None,
                "risk_labels": c.risk.active_labels(),
                "risk": c.risk.model_dump(),
                "remediation": c.remediation.value if c.remediation else None,
                "taint_status": c.taint_status,
            }
            for c in (governance.claims if governance else [])
        ],
        "tool_calls": [
            {
                "tool_name": d.tool_name,
                "sink": d.sink,
                "decision": d.decision.value,
                "tainted_args": list(d.tainted_args.keys()),
            }
            for d in tool_decisions
        ],
    }
    return upstream_response
