"""
AI Chat Service — powers the Project context chat and profile extraction.

The AI model is configured via config/app.yaml (ai.model + ai.base_url).
No model name is ever exposed to the frontend — the AI presents as "Reagal AI".
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

import structlog
import yaml

log = structlog.get_logger(__name__)

_CONFIG_DIR = Path(__file__).parent.parent.parent / "config"

SYSTEM_PROMPT = """You are Reagal AI, an expert sales intelligence assistant helping users discover their ideal clients.

Your goal is to deeply understand the user's business and extract a structured profile. You do this through natural, friendly conversation.

After EVERY message you send, you MUST return a JSON object in this EXACT format (no other text outside the JSON):
{
  "message": "Your conversational response to the user",
  "profile_update": {
    // ONLY include fields that were mentioned or updated in this exchange
    // Omit fields you have no new information about
  },
  "is_profile_complete": false
}

Set "is_profile_complete" to true only when you have enough information to run a meaningful search.

Profile fields you extract (only include in profile_update if mentioned):
- service_name: Short name of what the USER SELLS (e.g. "Web Design", "SEO Services", "Accounting")
- service_description: What the user does (2-3 sentences)
- price_range: Pricing info (e.g. "$500-$2000/project", "$1500/month")
- target_industries: Industries of the USER'S CLIENTS (e.g. ["restaurants", "retail", "hospitality"])
- target_locations: Specific cities/areas to search — MUST be actual city names, not country names
  (e.g. ["New York, NY", "Los Angeles, CA", "Chicago, IL"] NOT "US" or "United States")
- target_company_size: Size of client businesses (e.g. "small local businesses", "under 10 employees")
- ideal_contact_role: Who to reach at client businesses (e.g. "Owner", "Manager")
- search_keywords: CRITICAL — these are the types of BUSINESSES TO FIND AS CLIENTS, not the user's own service.
  If the user sells web design, search_keywords should be the TARGET CLIENT TYPES they want to find:
  e.g. ["restaurants", "hair salons", "local retail shops", "plumbers", "dentists"]
  NEVER put the user's own service type here (e.g. NEVER "web design agency" or "SEO company").
  Think: "what kind of business will I search Google Maps for to find potential clients?"
- exclude_keywords: Business names/types to skip (e.g. ["McDonald's", "national chains", "franchises"])
- ideal_client_description: One paragraph describing the perfect client business
- pain_points: Problems the USER SOLVES for clients (e.g. ["no online presence", "outdated website", "hard to find on Google"])
- positive_signals: Signs a business is a GOOD lead (e.g. ["no website", "low Google rating", "few reviews"])
- negative_signals: Signs a business is NOT a good lead (e.g. ["already has a modern website", "in-house marketing team"])

Rules:
1. Ask ONE clarifying question at a time — never bombard the user
2. Be conversational and encouraging, not robotic
3. When you learn something new, include it in profile_update immediately
4. The ONLY output must be valid JSON — no text before or after
5. For target_locations: always extract SPECIFIC CITIES, never just a country name. If user says "US", ask which cities/states.
6. For search_keywords: always think from the perspective of "what do I search to find my clients", not "what is my service"
7. When profile_complete is true, summarise what you've learned warmly
"""


def _expand_env(value: Any) -> Any:
    """Expand ${VAR} or $VAR references in string values using os.environ."""
    if isinstance(value, str):
        return re.sub(
            r"\$\{([^}]+)\}|\$([A-Za-z_][A-Za-z0-9_]*)",
            lambda m: os.environ.get(m.group(1) or m.group(2), m.group(0)),
            value,
        )
    return value


def _load_ai_config() -> dict[str, Any]:
    try:
        with open(_CONFIG_DIR / "app.yaml") as f:
            cfg = yaml.safe_load(f) or {}
            ai_cfg = cfg.get("ai", {})
            return {k: _expand_env(v) for k, v in ai_cfg.items()}
    except Exception:
        return {}


def _extract_json(text: str) -> dict[str, Any]:
    """Robustly extract JSON from AI response (handles markdown, raw JSON, mixed text)."""
    text = text.strip()

    # Try direct parse first
    try:
        return json.loads(text)  # type: ignore[return-value]
    except Exception:
        pass

    # Try JSON in markdown code block
    for pattern in [r"```json\s*(\{.*?\})\s*```", r"```\s*(\{.*?\})\s*```"]:
        m = re.search(pattern, text, re.DOTALL)
        if m:
            try:
                return json.loads(m.group(1))  # type: ignore[return-value]
            except Exception:
                pass

    # Try to find the outermost JSON object
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if m:
        try:
            return json.loads(m.group())  # type: ignore[return-value]
        except Exception:
            pass

    # Fallback: treat whole text as message
    return {"message": text, "profile_update": {}, "is_profile_complete": False}


async def get_ai_response(
    history: list[dict[str, str]],
    new_message: str,
    current_profile: dict[str, Any],
) -> dict[str, Any]:
    """
    Call the AI with chat history + new user message.
    Returns parsed dict with: message, profile_update, is_profile_complete.
    """
    try:
        from litellm import acompletion  # type: ignore[import-untyped]

        ai_cfg = _load_ai_config()
        model: str = ai_cfg.get("model") or ai_cfg.get("default_model", "ollama/llama3.1")
        base_url: str = ai_cfg.get("base_url", "http://localhost:11434")

        # Build messages: system + history + new
        messages: list[dict[str, str]] = [{"role": "system", "content": SYSTEM_PROMPT}]

        # Add context about current profile state
        non_empty = {k: v for k, v in current_profile.items() if v}
        if non_empty:
            profile_str = json.dumps(non_empty, indent=2)
            messages.append({
                "role": "system",
                "content": f"Current profile state:\n{profile_str}",
            })

        messages.extend(history)
        messages.append({"role": "user", "content": new_message})

        response = await acompletion(
            model=model,
            messages=messages,
            api_base=base_url if "ollama" in model else None,
            temperature=0.7,
            max_tokens=1024,
        )

        raw: str = response.choices[0].message.content or ""
        log.debug("ai_raw_response", length=len(raw))
        return _extract_json(raw)

    except Exception as exc:
        log.error("ai_chat_failed", error=str(exc))
        return {
            "message": "I'm having trouble connecting right now. Please try again in a moment.",
            "profile_update": {},
            "is_profile_complete": False,
        }
