from __future__ import annotations

from typing import Any

from gateway.providers.transport import post_completion

from gateway.providers.base import Provider, ProviderError


class OpenAICompatibleProvider(Provider):
    """Forwards requests to an OpenAI-compatible chat completions endpoint."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        timeout_s: float = 25.0,
        fixed_model: str | None = None,
        provider_name: str = "openai_compatible",
    ):
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key.strip()
        self._timeout_s = timeout_s
        self.fixed_model = fixed_model
        self.supports_model_routing = not fixed_model
        self.provider_name = provider_name

    async def chat_completion(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not self._api_key:
            raise ProviderError(
                "AI provider is not configured: UPSTREAM_API_KEY is missing."
            )

        if not self._base_url:
            raise ProviderError(
                "AI provider is not configured: UPSTREAM_BASE_URL is missing."
            )

        url = f"{self._base_url}/chat/completions"
        headers = {"Authorization": f"Bearer {self._api_key}"}

        if self.fixed_model:
            payload = {**payload, "model": self.fixed_model}
        response = await post_completion(url, headers, payload, self._timeout_s)

        try:
            result = response.json()
        except ValueError as exc:
            raise ProviderError("Upstream returned a non-JSON response.") from exc

        if not isinstance(result, dict):
            raise ProviderError("Upstream returned an invalid response format.")

        return result
