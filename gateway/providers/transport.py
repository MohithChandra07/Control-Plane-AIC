"""Bound a single billable POST. A read timeout leaves provider execution uncertain."""
import httpx

from gateway.providers.base import ProviderError


async def post_completion(url, headers, payload, read_timeout):
    timeout = httpx.Timeout(read_timeout, connect=4, pool=2, write=5)
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.post(url, headers=headers, json=payload)
        response.raise_for_status()
    except httpx.TimeoutException as exc:
        phase = {httpx.ConnectTimeout: "connect", httpx.ReadTimeout: "read",
                 httpx.WriteTimeout: "write", httpx.PoolTimeout: "pool"}.get(type(exc), "transport")
        raise ProviderError(f"Provider {phase} timed out.", f"provider_{phase}_timeout", 504) from exc
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        code = {401: "provider_auth", 403: "provider_access", 404: "provider_endpoint",
                429: "provider_throttled"}.get(status, "provider_http_error")
        raise ProviderError(f"Provider returned HTTP {status}.", code, 503 if status == 429 else 502) from exc
    except httpx.HTTPError as exc:
        raise ProviderError("Provider transport failed.", "provider_transport") from exc
    return response
