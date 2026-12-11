
from __future__ import annotations

import logging
import time
import uuid
from typing import Any

from gateway.providers.transport import post_completion

from gateway.providers.base import Provider, ProviderError

logger = logging.getLogger(__name__)


class AntigravityProvider(Provider):
    """Adapt the Antigravity Interactions API to ControlPlane's chat interface."""

    provider_name = "antigravity"
    supports_model_routing = False

    def __init__(
        self,
        api_key: str,
        agent: str = "antigravity-preview-09-2026",
        model: str | None = None,
        max_total_tokens: int = 12000,
        timeout_s: float = 25.0,
    ) -> None:
        self._api_key = api_key.strip()
        self._agent = agent.strip()
        self._model = model.strip() if model else None
        self._max_total_tokens = max_total_tokens
        self._timeout_s = timeout_s
        self._url = (
            "https://generativelanguage.googleapis.com/v1beta/interactions"
        )

    async def chat_completion(
        self, payload: dict[str, Any]
    ) -> dict[str, Any]:
        if not self._api_key:
            raise ProviderError(
                "Antigravity is not configured: UPSTREAM_API_KEY is missing."
            )

        messages = payload.get("messages")
        if not isinstance(messages, list) or not messages:
            raise ProviderError(
                "Antigravity requires a non-empty messages list."
            )

        if (len(messages) != 1 or not isinstance(messages[0], dict)
                or messages[0].get("role") != "user" or not isinstance(messages[0].get("content"), str)
                or payload.get("tools") or payload.get("response_format") or payload.get("tool_choice")):
            raise ProviderError("Experimental agent supports one plain-text user message.",
                                "unsupported_provider_input", 422)
        user_input = messages[0]["content"]

        agent_config: dict[str, Any] = {
            "type": "antigravity",
            "max_total_tokens": self._max_total_tokens,
        }

        if self._model:
            agent_config["model"] = self._model

        request_body = {
            "agent": self._agent,
            "input": user_input,
            "environment": "remote",
            "agent_config": agent_config,
        }

        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": self._api_key,
        }

        response = await post_completion(self._url, headers, request_body, self._timeout_s)

        try:
            result = response.json()
        except ValueError as exc:
            raise ProviderError(
                "Antigravity returned a non-JSON response."
            ) from exc

        if not isinstance(result, dict):
            raise ProviderError(
                "Antigravity returned an invalid response format."
            )

        status = result.get("status")

        if status != "completed":
            raise ProviderError("Provider interaction did not complete.", "provider_incomplete")

        # Extract text only from model-output steps.
        output_parts: list[str] = []
        steps = result.get("steps", [])

        if isinstance(steps, list):
            for step in steps:
                if (
                    not isinstance(step, dict)
                    or step.get("type") != "model_output"
                ):
                    continue

                content = step.get("content", [])
                if not isinstance(content, list):
                    continue

                for item in content:
                    if (
                        isinstance(item, dict)
                        and isinstance(item.get("text"), str)
                    ):
                        output_parts.append(item["text"])

        output_text = "\n".join(
            part for part in output_parts if part.strip()
        ).strip()

        if not output_text:
            raise ProviderError(
                "Antigravity completed without returning assistant text."
            )

        # Antigravity usage fields use total_input_tokens and
        # total_output_tokens. Support alternate names defensively.
        upstream_usage = result.get("usage")
        usage = upstream_usage if isinstance(upstream_usage, dict) else {}

        def token_count(*keys: str) -> int | None:
            for key in keys:
                value = usage.get(key)
                if isinstance(value, int) and not isinstance(value, bool):
                    if value >= 0:
                        return value
            return None

        input_tokens = token_count(
            "total_input_tokens",
            "input_tokens",
            "prompt_tokens",
        )
        output_tokens = token_count(
            "total_output_tokens",
            "output_tokens",
            "completion_tokens",
        )
        total_tokens = token_count("total_tokens")

        if total_tokens is None and input_tokens is not None and output_tokens is not None:
            total_tokens = input_tokens + output_tokens

        response_agent = result.get("agent")
        agent_label = (
            response_agent
            if isinstance(response_agent, str) and response_agent
            else self._agent
        )

        return {
            "id": f"chatcmpl-{uuid.uuid4().hex}",
            "object": "chat.completion",
            "created": int(time.time()),
            # This identifies the configured agent/model label, not
            # independently verified identity of the internal model.
            "model": self._model or agent_label,
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": output_text,
                    },
                    "finish_reason": "stop",
                }
            ],
            "usage": {
                "prompt_tokens": input_tokens,
                "completion_tokens": output_tokens,
                "total_tokens": total_tokens,
            },
            "provider_metadata": {
                "provider": self.provider_name,
                "agent": agent_label,
                "configured_model": self._model,
                "actual_model": None,
                "model_identity_verified": False,
                "usage_available": bool(usage),
            },
        }
