"""
OllamaProvider — IAIProvider implementation wrapping LiteLLM.

LiteLLM handles the actual Ollama API call. Swapping to Claude or OpenAI
requires only a model string change in config — this file stays the same.
"""

from __future__ import annotations

from typing import Any

import structlog
from litellm import acompletion
from tenacity import retry, stop_after_attempt, wait_exponential

from core.exceptions import AIProviderError
from core.interfaces import IAIProvider

log = structlog.get_logger(__name__)


class OllamaProvider:
    """Wraps LiteLLM acompletion. Ollama base URL configured via env/config."""

    def __init__(self, base_url: str = "http://localhost:11434") -> None:
        self._base_url = base_url

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        reraise=True,
    )
    async def complete(
        self,
        prompt: str,
        model: str,
        response_format: dict[str, Any] | None = None,
    ) -> str:
        """Send a completion request to Ollama via LiteLLM.

        model should be in LiteLLM format e.g. 'ollama/llama3.1'
        Retries up to 3 times with exponential backoff on transient errors.
        """
        log.debug("ai_complete", model=model, prompt_len=len(prompt))

        kwargs: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "api_base": self._base_url,
        }
        if response_format:
            kwargs["response_format"] = response_format

        try:
            response = await acompletion(**kwargs)
            text = response.choices[0].message.content
            if not text:
                raise AIProviderError(model, "Empty response content")
            return text
        except AIProviderError:
            raise
        except Exception as exc:
            raise AIProviderError(model, str(exc)) from exc
