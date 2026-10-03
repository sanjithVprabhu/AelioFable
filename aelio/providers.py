"""Optional live model provider for workflow `model` nodes.

Off by default. It is used only when the operator starts the server with
`--provider openai-compatible` and the key is present in the environment; the
key is read from the environment at start-up and never stored, logged or
returned by the API. Only interactive playground tasks use it: benchmarks and
sandbox experiments always use the deterministic fixture provider, so no
evaluation spends money implicitly.

The model chooses which of the supplied candidates to recommend and writes the
answer text. Product claims are rebuilt from the catalog records the workflow
retrieved, and any product id the model invents is rejected, so the workflow's
validate step and fallback keep their meaning.

Environment:
  AELIO_PROVIDER_API_KEY     required
  AELIO_PROVIDER_MODEL       required, e.g. gpt-4o-mini
  AELIO_PROVIDER_BASE_URL    default https://api.openai.com/v1
  AELIO_PROVIDER_MAX_CALLS   per-process call budget, default 50
  AELIO_PROVIDER_TIMEOUT_S   request timeout, default 20
"""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request

from .outcomes import from_selection

ENV_KEY = "AELIO_PROVIDER_API_KEY"
ENV_MODEL = "AELIO_PROVIDER_MODEL"
ENV_BASE = "AELIO_PROVIDER_BASE_URL"
ENV_MAX = "AELIO_PROVIDER_MAX_CALLS"
ENV_TIMEOUT = "AELIO_PROVIDER_TIMEOUT_S"

SYSTEM_PROMPT = (
    "You are a shop assistant. Recommend products using ONLY the candidate products "
    "provided. Never mention a product, price, stock state or feature that is not in the "
    "candidates. Reply with a JSON object: {\"product_ids\": [ids in recommended order]}. "
    "Only the selection is used; the application writes the customer-facing text from the "
    "catalog. If no candidate fits, return an empty product_ids list.")


class ProviderError(RuntimeError):
    pass


class ProviderBudgetExceeded(ProviderError):
    pass


class OpenAICompatibleProvider:
    usage_source = "provider"

    def __init__(self, api_key: str, model: str, base_url: str = "https://api.openai.com/v1",
                 max_calls: int = 50, timeout_s: float = 20.0):
        if not api_key or not model:
            raise ValueError("api_key and model are required")
        self._key = api_key
        self.model = model
        self.name = "openai-compatible"
        self.base_url = base_url.rstrip("/")
        self.max_calls = max_calls
        self.timeout_s = timeout_s
        self.calls = 0
        self._lock = threading.Lock()
        self._last = threading.local()

    def __repr__(self) -> str:
        return f"OpenAICompatibleProvider(model={self.model!r}, base_url={self.base_url!r})"

    def describe(self) -> dict:
        return {"mode": "openai-compatible", "model": self.model, "base_url": self.base_url,
                "max_calls": self.max_calls, "calls": self.calls,
                "scope": "workflow model nodes in interactive playground tasks only"}

    def compose(self, prompt_version: str, inputs: dict, world=None,
                timeout_s: float | None = None) -> dict:
        """`timeout_s` (the workflow's remaining deadline) caps the HTTP timeout."""
        req = inputs.get("request") or {}
        products = inputs.get("products") or []
        with self._lock:
            if self.calls >= self.max_calls:
                raise ProviderBudgetExceeded(f"provider call budget {self.max_calls} reached")
            self.calls += 1
        candidates = [{k: p.get(k) for k in ("id", "name", "category", "price", "in_stock",
                                              "features", "rating")} for p in products]
        body = {"model": self.model, "temperature": 0,
                "response_format": {"type": "json_object"},
                "messages": [{"role": "system", "content": SYSTEM_PROMPT},
                             {"role": "user", "content": json.dumps(
                                 {"prompt_version": prompt_version,
                                  "request": {k: req.get(k) for k in
                                              ("category", "budget", "features")},
                                  "candidates": candidates})}]}
        limit = self.timeout_s if timeout_s is None else min(self.timeout_s, timeout_s)
        if limit <= 0:
            raise ProviderError("no time left before the workflow deadline")
        data = self._post("/chat/completions", body, limit)
        try:
            msg = json.loads(data["choices"][0]["message"]["content"])
        except (KeyError, IndexError, TypeError, json.JSONDecodeError) as e:
            raise ProviderError(f"unparseable provider response ({type(e).__name__})") from None
        usage = data.get("usage") or {}
        self._last.usage = (usage.get("prompt_tokens"), usage.get("completion_tokens"))
        try:
            res = from_selection(msg.get("product_ids") or [], products, req)
        except ValueError:
            raise ProviderError("provider recommended a product that was not a candidate"
                                ) from None
        res["provider_text_discarded"] = isinstance(msg.get("answer_text"), str)
        return res

    def usage(self, inputs: dict) -> tuple:
        return getattr(self._last, "usage", (None, None))

    def _post(self, path: str, body: dict, timeout_s: float | None = None) -> dict:
        r = urllib.request.Request(self.base_url + path, data=json.dumps(body).encode(),
                                   method="POST",
                                   headers={"Content-Type": "application/json",
                                            "Authorization": f"Bearer {self._key}"})
        try:
            with urllib.request.urlopen(r, timeout=timeout_s or self.timeout_s) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as e:
            raise ProviderError(f"provider HTTP {e.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise ProviderError(f"provider unreachable ({type(e).__name__})") from None


def from_env(environ) -> OpenAICompatibleProvider:
    missing = [k for k in (ENV_KEY, ENV_MODEL) if not environ.get(k)]
    if missing:
        raise ValueError(f"--provider openai-compatible needs {', '.join(missing)} in the "
                         "environment")
    return OpenAICompatibleProvider(environ[ENV_KEY], environ[ENV_MODEL],
                                    environ.get(ENV_BASE) or "https://api.openai.com/v1",
                                    int(environ.get(ENV_MAX) or 50),
                                    float(environ.get(ENV_TIMEOUT) or 20))
