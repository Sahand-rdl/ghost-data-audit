"""Minimal Anthropic Messages client (stdlib only): disk cache, retries, token + cost accounting."""
import hashlib
import json
import os
import time
import threading
import urllib.error
import urllib.request
from pathlib import Path

# USD per million tokens (input, output) — update if pricing changes.
PRICES = {"claude-haiku-5-5": (1.00, 5.00), "claude-sonnet-5-5": (3.00, 15.00)}
API_URL = "https://api.anthropic.com/v1/messages"


class LLM:
    def __init__(self, api_key, cache_dir):
        self.api_key = api_key
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.usage = {}  # model -> dict(calls, cached, input, output)
        self.lock = threading.Lock()

    @classmethod
    def from_env(cls, root):
        key = os.environ.get("API_KEY") or os.environ.get("ANTHROPIC_API_KEY")
        for env in (Path(root) / ".env", Path(root).parent / ".env"):
            if not key and env.exists():
                for line in env.read_text().splitlines():
                    if line.startswith(("API_KEY=", "ANTHROPIC_API_KEY=")):
                        key = line.split("=", 1)[1].strip().strip('"')
        if not key:
            raise RuntimeError("API_KEY not set; run with --no-llm or provide .env")
        return cls(key, Path(__file__).parent / "cache" / "llm")

    def complete(self, model, system, user, max_tokens=200):
        """user: a string, or a list of content blocks (images / documents + text)."""
        # Note: temperature is deprecated for the 5.x models; determinism comes from the response cache.
        body = {"model": model, "max_tokens": max_tokens, "system": system,
                "messages": [{"role": "user", "content": user}]}
        digest = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
        path = self.cache_dir / f"{digest}.json"
        cached = path.exists()
        if cached:
            data = json.loads(path.read_text())
        else:
            data = self._post(body)
            if any(b.get("text", "").strip() for b in data["content"]):  # never cache an empty answer
                path.write_text(json.dumps(data))
        with self.lock:
            stats = self.usage.setdefault(model, {"calls": 0, "cached": 0, "input": 0, "output": 0})
            stats["cached"] += cached
            stats["calls"] += 1
            stats["input"] += data["usage"]["input_tokens"]
            stats["output"] += data["usage"]["output_tokens"]
        return "".join(b.get("text", "") for b in data["content"])

    def _post(self, body):
        req = urllib.request.Request(API_URL, data=json.dumps(body).encode(), headers={
            "x-api-key": self.api_key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
        for attempt in range(4):
            try:
                with urllib.request.urlopen(req, timeout=60) as resp:
                    return json.load(resp)
            except urllib.error.HTTPError as exc:
                if exc.code < 500 and exc.code != 429:  # client errors will not succeed on retry
                    raise
                if attempt == 3:
                    raise
                time.sleep(2 ** attempt)
            except Exception:
                if attempt == 3:
                    raise
                time.sleep(2 ** attempt)

    def write_usage_report(self, path, n_requests):
        lines = ["# Usage Report — final full-dataset run", "",
                 f"Requests processed: **{n_requests}** (dataset/deletion_requests.csv). Provider: **Anthropic**.", "",
                 "Token counts are the API-reported usage of every model call made by the run "
                 "(calls served from the local response cache are counted with their original usage, "
                 "so the totals reflect the true cost of producing output.csv from scratch).", "",
                 "| Model | Calls | Served from cache | Input tokens | Output tokens | Total tokens | Est. cost (USD) |",
                 "|---|---|---|---|---|---|---|"]
        tot = {"calls": 0, "cached": 0, "input": 0, "output": 0, "cost": 0.0}
        for model, s in sorted(self.usage.items()):
            pin, pout = PRICES.get(model, (0, 0))
            cost = s["input"] / 1e6 * pin + s["output"] / 1e6 * pout
            lines.append(f"| {model} | {s['calls']} | {s['cached']} | {s['input']:,} | {s['output']:,} | "
                         f"{s['input'] + s['output']:,} | ${cost:.4f} |")
            for k in ("calls", "cached", "input", "output"):
                tot[k] += s[k]
            tot["cost"] += cost
        total_tokens = tot["input"] + tot["output"]
        lines += [f"| **Overall** | {tot['calls']} | {tot['cached']} | {tot['input']:,} | {tot['output']:,} | "
                  f"{total_tokens:,} | ${tot['cost']:.4f} |", "",
                  "## Per-request averages", "",
                  f"- Average tokens per request: **{total_tokens / max(1, n_requests):.1f}**",
                  f"- Average model calls per request: **{tot['calls'] / max(1, n_requests):.2f}**",
                  f"- Estimated cost per request: **${tot['cost'] / max(1, n_requests):.6f}**", "",
                  "## Pricing assumptions", ""]
        for model, (pin, pout) in PRICES.items():
            lines.append(f"- {model}: ${pin:.2f} / MTok input, ${pout:.2f} / MTok output")
        lines += ["", "## Why so cheap", "",
                  "Models are used only for request-intent classification (one short Haiku call per request) and a "
                  "one-time Sonnet transcription of the 15 screenshot/PDF artifacts. "
                  "Evidence parsing, identity resolution, state reconstruction, policy application and step "
                  "ordering are deterministic code, so cost does not grow with evidence volume."]
        Path(path).write_text("\n".join(lines) + "\n")
