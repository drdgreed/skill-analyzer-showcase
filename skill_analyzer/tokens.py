"""Token counting for skill text.

Exact method: a tool-free headless run reports the input tokens it processed. Counting the same
instruction with and without the text and subtracting gives the text's token count (within a token
or two of separator overhead). The Design spike measured model-picker's SKILL.md at 2,731 tokens by
this method against 1,993 from bytes divided by 4, so the byte estimate is kept only as a labelled
fallback and uses a conservative divisor.
"""
from __future__ import annotations

import hashlib
import json
import math
import threading
from pathlib import Path

from .llm import Claude, ClaudeCallError

INSTRUCTION = "Reply with exactly: ok"
MAX_EXACT_BYTES = 60_000
SAMPLE_CHARS = 8_000
ESTIMATE_BYTES_PER_TOKEN = 3.0  # markdown with symbols ran near 2.9 in the spike; prose runs higher


def estimate_tokens(text: str) -> int:
    return math.ceil(len(text.encode("utf-8")) / ESTIMATE_BYTES_PER_TOKEN)


class TokenCounter:
    def __init__(self, claude: Claude | None = None, model: str | None = None,
                 cache_path: Path | None = None, exact: bool = True):
        self.claude = claude
        self.model = model
        self.exact = exact and claude is not None
        self.cache_path = cache_path
        self._lock = threading.Lock()
        self._cache: dict[str, int] = {}
        self._baseline: int | None = None
        if cache_path and cache_path.exists():
            try:
                self._cache = json.loads(cache_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                self._cache = {}

    def _key(self, text: str) -> str:
        return hashlib.sha256(f"{self.model}|".encode() + text.encode("utf-8")).hexdigest()

    def _save(self) -> None:
        if self.cache_path:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            self.cache_path.write_text(json.dumps(self._cache), encoding="utf-8")

    def _baseline_tokens(self) -> int:
        with self._lock:
            if self._baseline is None:
                key = f"baseline|{self.model}"
                if key in self._cache:
                    self._baseline = self._cache[key]
                else:
                    res = self.claude.call(INSTRUCTION, model=self.model, kind="token_baseline")
                    self._baseline = res.total_input_tokens
                    self._cache[key] = self._baseline
            return self._baseline

    def count(self, text: str) -> tuple[int, str]:
        """Return (tokens, method) where method is 'exact', 'sampled' or 'estimate'.

        Text over MAX_EXACT_BYTES is sampled (three slices counted exactly, then scaled) because
        counting a very large file exactly costs real money and the ratio is what matters.
        """
        if not text:
            return 0, "exact"
        if not self.exact:
            return estimate_tokens(text), "estimate"
        raw = text.encode("utf-8")
        if len(raw) > MAX_EXACT_BYTES:
            n = len(text)
            third = SAMPLE_CHARS
            slices = [text[:third], text[n // 2 - third // 2: n // 2 + third // 2], text[-third:]]
            counted = [self._count_exact(s) for s in slices]
            if any(c is None for c in counted):
                return estimate_tokens(text), "estimate"
            ratio = sum(c for c in counted) / max(1, sum(len(s.encode("utf-8")) for s in slices))
            return round(ratio * len(raw)), "sampled"
        tokens = self._count_exact(text)
        if tokens is None:
            return estimate_tokens(text), "estimate"
        return tokens, "exact"

    def _count_exact(self, text: str) -> int | None:
        if not text:
            return 0
        key = self._key(text)
        with self._lock:
            hit = self._cache.get(key)
        if hit is not None:
            return hit
        try:
            base = self._baseline_tokens()
            res = self.claude.call(text + "\n\n" + INSTRUCTION, model=self.model, kind="token_count")
            tokens = max(0, res.total_input_tokens - base)
        except ClaudeCallError:
            return None
        with self._lock:
            self._cache[key] = tokens
            self._save()
        return tokens
