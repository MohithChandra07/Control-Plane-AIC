"""Tenant-scoped service credentials. Store SHA-256 digests of random bearer tokens."""

import hashlib
import json
import os
from dataclasses import dataclass

from fastapi import HTTPException, Request


def hosted():
    return os.getenv("VERCEL_ENV") in {"preview", "production"} or os.getenv("CONTROLPLANE_ENV") == "production" or os.getenv("RENDER") == "true"


@dataclass(frozen=True)
class Principal:
    tenant: str
    role: str


def principal(request: Request) -> Principal | None:
    registry = os.getenv("CONTROLPLANE_CREDENTIALS_JSON")
    if not registry and not hosted():
        return None
    if not registry:
        raise HTTPException(503, "Service credentials are not configured")
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(401, "Bearer credential required")
    try:
        entry = json.loads(registry).get(hashlib.sha256(token.encode()).hexdigest())
        if entry and entry["role"] in {"reader", "operator", "gateway", "playground"} and isinstance(entry["tenant"], str) and entry["tenant"]:
            return Principal(entry["tenant"], entry["role"])
    except (AttributeError, KeyError, TypeError, ValueError):
        raise HTTPException(503, "Invalid service credential configuration") from None
    raise HTTPException(401, "Invalid credential")


def tenant_scope(request: Request, requested: str | None = None, *, write=False):
    identity = principal(request)
    if identity is None:
        return requested
    if identity.role == "playground" and (not identity.tenant.startswith("demo-") or request.scope["route"].path != "/api/events/{request_id}/verification"):
        raise HTTPException(403, "Playground credentials can only verify a receipt")
    if write and identity.role != "operator":
        raise HTTPException(403, "Operator credential required")
    if identity.role == "gateway" or (requested and requested != identity.tenant):
        raise HTTPException(403, "Tenant access denied")
    return identity.tenant
