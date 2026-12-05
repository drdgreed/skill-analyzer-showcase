"""A Doc plus the answer key for it: what was planted, what looks wrong but is fine, and what the file's state is.

Every planted item names a snippet that must appear in the document text; `finish()` refuses to write a key whose snippet is missing,
so the key cannot drift from the file.
"""
from __future__ import annotations

import json
from decimal import ROUND_HALF_UP, Decimal

from .docxkit import Doc


def rnd(x, places: int = 1) -> Decimal:
    q = Decimal(1).scaleb(-places)
    return Decimal(str(x)).quantize(q, rounding=ROUND_HALF_UP)


def pct(x, places: int = 1) -> str:
    return f"{rnd(x, places)}%"


def num(n: int | float) -> str:
    return f"{int(n):,}"


def neg(n: int) -> str:
    return f"({abs(n):,})" if n < 0 else f"{n:,}"


def words_neg(n: int) -> str:
    return f"negative {abs(n):,}" if n < 0 else f"{n:,}"


def bps(delta_pct) -> str:
    v = int(rnd(Decimal(str(delta_pct)) * 100, 0))
    return f"{'+' if v >= 0 else '-'}{abs(v)} bps"


def chg(a, b) -> str:
    v = rnd((Decimal(str(b)) / Decimal(str(a)) - 1) * 100, 1)
    return f"{'+' if v >= 0 else '-'}{abs(v)}%"


def flat(content) -> str:
    """Plain text of a paragraph's pieces: every string, inserted or deleted, in order (for snippet lookup)."""
    if isinstance(content, str):
        return content
    out = []
    for p in content:
        out.append(p if isinstance(p, str) else (p[1] if p[0] in ("b", "i", "hl", "ins", "del", "hide") else ""))
    return "".join(out)


class Report:
    def __init__(self, fixture: str, **docargs):
        self.fixture = fixture
        self.doc = Doc(**docargs)
        self.section = None
        self.texts: list[str] = []
        self.planted: list[dict] = []
        self.decoys: list[dict] = []
        self.meta: dict = {}

    # writing -------------------------------------------------------------------
    def title(self, content):
        self.texts.append(flat(content))
        self.doc.title(content)

    def sec(self, name: str, style: str = "rptHEADINGLEVEL3"):
        self.section = name
        self.texts.append(name)
        self.doc.heading(name, style)

    def p(self, content, style=None):
        self.texts.append(flat(content))
        self.doc.para(content, style)

    def source(self, text: str):
        self.texts.append(text)
        self.doc.source(text)

    def table(self, rows, **kw):
        for r in rows:
            self.texts.append(" | ".join(flat(c) for c in r))
        self.doc.table(rows, **kw)

    def image(self, png, alt, **kw):
        self.texts.append(alt)
        self.doc.image(png, alt, **kw)

    # key -------------------------------------------------------------------------
    def plant(self, id: str, snippet: str, **meta):
        self.planted.append({"id": id, "where": self.section, "snippet": snippet, **meta})

    def decoy(self, id: str, snippet: str, **meta):
        self.decoys.append({"id": id, "where": self.section, "snippet": snippet, **meta})

    def finish(self, out_dir, targets: list[str], **meta) -> dict:
        blob = "\n".join(self.texts)
        for item in self.planted + self.decoys:
            if item["snippet"] not in blob:
                raise AssertionError(f"{self.fixture}: key item {item['id']} snippet not in document: {item['snippet']!r}")
        sha = self.doc.save(f"{out_dir}/{self.fixture}")
        key = {"fixture": self.fixture, "sha256": sha, "targets": targets, **self.meta, **meta,
               "planted": self.planted, "decoys": self.decoys}
        with open(f"{out_dir}/{self.fixture.rsplit('.', 1)[0]}.key.json", "w", encoding="utf-8") as f:
            json.dump(key, f, indent=1, ensure_ascii=False)
            f.write("\n")
        return key
