"""ControlPlane gateway entrypoint.

Loads tenant policies, initializes the audit ledger, and configures the
upstream provider. Tests can inject a provider and database engine.
"""

from __future__ import annotations

import os
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.ext.asyncio import AsyncEngine

from detectors.hallucination.claim_verifier import ClaimVerifier
from detectors.hallucination.corpus import load_corpus
from gateway.middleware.cost_breaker import CostBreaker
from gateway.providers.antigravity import AntigravityProvider
from gateway.providers.base import Provider
from gateway.providers.openai_compatible import OpenAICompatibleProvider
from gateway.routes.chat import router as chat_router
from ledger.db import get_engine, get_sessionmaker, init_models
from policy.engine import GovernanceEngine
from policy.loader import load_all_policies
from policy.tools import load_tool_specs

load_dotenv()


def _build_provider_from_env() -> Provider:
    """Select the upstream provider from environment variables."""
    provider_type = (
        os.environ.get("UPSTREAM_PROVIDER", "openai_compatible").strip().lower()
    )
    api_key = os.environ.get("UPSTREAM_API_KEY", "")

    if provider_type == "vercel_ai_gateway":
        model = os.environ.get("UPSTREAM_DEFAULT_MODEL", "").strip()
        if not model:
            raise ValueError("UPSTREAM_DEFAULT_MODEL is required for Vercel AI Gateway")
        return OpenAICompatibleProvider(
            base_url="https://ai-gateway.vercel.sh/v1", fixed_model=model,
            api_key=os.environ.get("VERCEL_OIDC_TOKEN", ""), provider_name="vercel_ai_gateway",
        )

    if provider_type == "antigravity":
        return AntigravityProvider(
            api_key=api_key,
            agent=os.environ.get(
                "ANTIGRAVITY_AGENT", "antigravity-preview-09-2026"
            ),
            model=os.environ.get("ANTIGRAVITY_MODEL") or None,
            max_total_tokens=int(
                os.environ.get("ANTIGRAVITY_MAX_TOTAL_TOKENS", "12000")
            ),
            timeout_s=float(
                os.environ.get("ANTIGRAVITY_TIMEOUT_SECONDS", "25")
            ),
        )

    if provider_type == "openai_compatible":
        return OpenAICompatibleProvider(
            base_url=os.environ.get(
                "UPSTREAM_BASE_URL", "https://api.openai.com/v1"
            ),
            api_key=api_key,
            fixed_model=os.environ.get("UPSTREAM_DEFAULT_MODEL") or None,
        )

    raise ValueError(
        "UPSTREAM_PROVIDER must be 'antigravity' or 'openai_compatible' or 'vercel_ai_gateway'."
    )


def create_app(
    *,
    provider: Provider | None = None,
    engine: AsyncEngine | None = None,
    run_migrations: bool = False,
    governance_engine: GovernanceEngine | None = None,
    cost_breaker: CostBreaker | None = None,
) -> FastAPI:
    """Build the ControlPlane gateway application."""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.policies = load_all_policies()
        app.state.default_tenant = os.environ.get(
            "DEFAULT_TENANT", "customer_support"
        )
        app.state.tool_specs = load_tool_specs()

        app.state.engine = engine or get_engine()
        app.state.sessionmaker = get_sessionmaker(app.state.engine)

        if run_migrations:
            await init_models(app.state.engine)

        # An explicitly injected provider (tests) always wins.
        app.state.provider = (
            provider if provider is not None else _build_provider_from_env()
        )

        app.state.governance_engine = governance_engine or GovernanceEngine(
            ClaimVerifier(load_corpus())
        )
        app.state.cost_breaker = cost_breaker or CostBreaker()

        yield

        await app.state.engine.dispose()

    app = FastAPI(title="ControlPlane Gateway", lifespan=lifespan)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(chat_router)

    @app.get("/")
    @app.get("/healthz")
    async def healthz():
        return {
            "status": "ok",
            "service": "controlplane-gateway",
            "tenants": sorted(app.state.policies.keys()),
        }

    return app


app = create_app()
