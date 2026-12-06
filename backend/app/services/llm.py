"""Pluggable LLM provider for the NL->SQL assistant.

The provider is chosen by settings.llm_provider so it can be swapped without
touching the assistant logic (decision #14 in docs/PLAN.md):

* GeminiProvider - calls Google Gemini's REST API (no SDK dependency).
* StubProvider  - an offline keyword matcher so the assistant still answers a
  handful of common questions when no API key is configured (useful for a
  demo on a machine with no internet).
"""
import json
import urllib.error
import urllib.request

from app.config import settings


class LLMError(Exception):
    pass


class LLMProvider:
    name = "base"

    def complete(self, prompt: str) -> str:
        raise NotImplementedError


class GeminiProvider(LLMProvider):
    name = "gemini"

    def __init__(self, api_key: str, model: str):
        if not api_key:
            raise LLMError("GEMINI_API_KEY is not set")
        self.api_key = api_key
        self.model = model

    def complete(self, prompt: str) -> str:
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.model}:generateContent?key={self.api_key}"
        )
        body = json.dumps({
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0, "maxOutputTokens": 512},
        }).encode()
        req = urllib.request.Request(
            url, data=body, headers={"Content-Type": "application/json"}, method="POST"
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as res:
                data = json.load(res)
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="ignore")[:300]
            raise LLMError(f"Gemini request failed ({exc.code}): {detail}")
        except urllib.error.URLError as exc:
            raise LLMError(f"Could not reach Gemini: {exc.reason}")
        try:
            return data["candidates"][0]["content"]["parts"][0]["text"]
        except (KeyError, IndexError):
            raise LLMError(f"Unexpected Gemini response: {json.dumps(data)[:300]}")


class StubProvider(LLMProvider):
    """Offline fallback: maps a few common questions to canned SQL over the
    views. Not an LLM; it just keeps the feature usable without a key."""
    name = "stub"

    CANNED = [
        (("at risk", "delay", "late"),
         "SELECT * FROM v_operations_at_risk"),
        (("equipment", "stock", "available", "committed", "linen", "instrument"),
         "SELECT * FROM v_equipment_usage"),
        (("autoclave", "schedule", "cycle", "machine"),
         "SELECT * FROM v_autoclave_schedule"),
        (("ready", "readiness", "on time", "deadline"),
         "SELECT * FROM v_operation_readiness"),
        (("operation", "surgery", "scheduled", "procedure"),
         "SELECT operation_id, procedure_name, status, scheduled_start "
         "FROM v_operation_readiness ORDER BY scheduled_start"),
    ]

    def complete(self, prompt: str) -> str:
        # The assistant passes the user's question on the last line.
        question = prompt.strip().splitlines()[-1].lower()
        for keywords, sql in self.CANNED:
            if any(k in question for k in keywords):
                return sql
        # No match: say so rather than return unrelated rows as an "answer".
        return "UNANSWERABLE"


def get_provider() -> LLMProvider:
    provider = settings.llm_provider.lower()
    if provider == "gemini" and settings.gemini_api_key:
        return GeminiProvider(settings.gemini_api_key, settings.gemini_model)
    # No key (or provider explicitly "stub"): fall back to the offline stub.
    return StubProvider()
