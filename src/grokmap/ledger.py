"""The understanding ledger: an append-only record of who has shown they understand which code.

Each record stores a short key for every meaningful line the person was checked on: the line
together with the meaningful lines around it (format v2). A line counts as understood only while it
and its neighbours are unchanged (whitespace aside), so edits made after the quiz, and identical
lines added elsewhere later, show up as new, not-yet-understood code.

Older v1 records store a hash of each line on its own. They still count, but only for lines whose
commit is no newer than the record, so they can't cover code written after the quiz.

The ledger lives in `.grokmap/ledger.jsonl` and is meant to be committed, so the
whole team shares it. One JSON object per line keeps git merges painless
(grokmap init adds `merge=union` for it in .gitattributes).
"""

from __future__ import annotations

import json
import math
import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from grokmap.fsutil import safe_append
from grokmap.scan import STATE_DIR

LEDGER_NAME = "ledger.jsonl"
METHODS = ("quiz", "explain", "review", "pair")
# methods older versions wrote that are read but no longer recorded: "wrote" turned any score into a
# pass, so old records count as a review (skimmed) now
LEGACY_METHODS = {"wrote": "review"}


@dataclass
class Record:
    path: str
    who: str
    score: float
    method: str
    at: datetime
    hashes: frozenset[str]  # v1 records: bare line hashes
    note: str = ""
    keys: tuple[str, ...] = ()  # v2 records: lines in context, one entry per line (repeats allowed)
    extra: tuple[tuple[str, object], ...] = ()  # other fields to write (source, quiz_id, confirmed)

    @property
    def legacy(self) -> bool:
        return not self.keys

    @property
    def size(self) -> int:
        return len(self.keys) if self.keys else len(self.hashes)

    def to_json(self) -> str:
        lines = {"v": 2, "keys": "".join(sorted(self.keys))} if self.keys else {"v": 1, "lines": "".join(sorted(self.hashes))}
        return json.dumps(
            {
                "v": lines.pop("v"),
                "path": self.path,
                "who": self.who,
                "score": round(self.score, 3),
                "method": self.method,
                "at": self.at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                **lines,
                **({"note": self.note} if self.note else {}),
                **dict(self.extra),
            },
            ensure_ascii=False,
        )


def ledger_path(root: Path) -> Path:
    return root / STATE_DIR / LEDGER_NAME


def parse_time(value: object) -> datetime:
    """An ISO time from the ledger, always timezone-aware (a time without a zone is taken as UTC)."""
    if not isinstance(value, str):
        raise ValueError(f"time must be a string, not {type(value).__name__}")
    t = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def valid_score(value: object) -> float:
    score = float(value)  # type: ignore[arg-type]
    if not math.isfinite(score) or not 0.0 <= score <= 1.0:
        raise ValueError(f"score must be between 0 and 1, not {value!r}")
    return score


def _record(d: dict) -> Record:
    path, who = d["path"], d.get("who", "unknown")
    if not isinstance(path, str) or not path or not isinstance(who, str):
        raise ValueError("path and who must be text")
    lines, keys = d.get("lines", ""), d.get("keys", "")
    if not isinstance(lines, str) or not isinstance(keys, str):
        raise ValueError("lines and keys must be text")
    method = d.get("method", "quiz")
    method = LEGACY_METHODS.get(method, method)
    if method not in METHODS:
        raise ValueError(f"unknown method {method!r}")
    note = d.get("note", "")
    return Record(
        path=path,
        who=who,
        score=valid_score(d.get("score", 0)),
        method=method,
        at=parse_time(d["at"]) if "at" in d else datetime.fromtimestamp(0, UTC),  # no time: oldest
        hashes=frozenset(lines[i : i + 8] for i in range(0, len(lines), 8)),
        note=note if isinstance(note, str) else "",
        keys=tuple(keys[i : i + 8] for i in range(0, len(keys), 8)),
        extra=tuple((k, d[k]) for k in ("source", "quiz_id", "confirmed") if k in d),
    )


_LINE_KEY = re.compile(r"[0-9a-f]{8}")  # what scan.line_hash writes
_WARNED: set[tuple] = set()


LEDGER_OVERRIDE: Path | None = None  # --ledger-file: read records from here (writes still go to the repository)


def record_key(rec: Record) -> tuple:
    return (rec.path, rec.who, rec.at, rec.method, rec.score, rec.hashes, rec.keys)


def _read(p: Path) -> Iterator[tuple[int, Record | str]]:
    """Each line of the ledger file that isn't blank or a comment: its number, and its record or what is wrong with it."""
    if not p.exists():
        return
    # not splitlines(): it also splits at U+2028 and U+0085, which a note can hold unescaped
    for n, raw in enumerate(p.read_text(encoding="utf-8", errors="replace").split("\n"), start=1):
        raw = raw.strip()
        if not raw or raw.startswith("#"):
            continue
        try:
            d = json.loads(raw)
            if not isinstance(d, dict):
                raise ValueError("not an object")
            yield n, _record(d)
        except json.JSONDecodeError as exc:
            yield n, f"not valid JSON: {exc.msg} (column {exc.colno})"
        except KeyError as exc:
            yield n, f"no {exc.args[0]}"
        except (ValueError, TypeError, AttributeError, OverflowError) as exc:
            yield n, str(exc)


def verify_ledger(root: Path) -> tuple[int, list[tuple[int, str]]]:
    """How many records of the ledger are fine, and the number and problem of every other line.

    Those are the lines load_ledger skips, and records with a cut-off `keys` or `lines`: they load, but match no code.
    """
    good = 0
    errors: list[tuple[int, str]] = []
    for n, rec in _read(LEDGER_OVERRIDE or ledger_path(root)):
        if isinstance(rec, str):
            errors.append((n, rec))
            continue
        damaged = [
            name for name, parts in (("keys", rec.keys), ("lines", rec.hashes)) if not all(map(_LINE_KEY.fullmatch, parts))
        ]
        if damaged:
            errors.append((n, f"{' and '.join(damaged)} must be groups of 8 hex digits"))
        else:
            good += 1
    return good, errors


def load_ledger(root: Path, warn: bool = True, path: Path | None = None) -> list[Record]:
    p = path or LEDGER_OVERRIDE or ledger_path(root)
    records: list[Record] = []
    seen: set[tuple] = set()
    bad: list[int] = []
    for n, rec in _read(p):
        if isinstance(rec, str):
            bad.append(n)  # hand edits and merge debris: skip the line, keep the rest
            continue
        # union merges and cherry-picks can copy the same record twice; count it once
        key = record_key(rec)
        if key in seen:
            continue
        seen.add(key)
        records.append(rec)
    if bad and warn and (str(p), tuple(bad)) not in _WARNED:
        _WARNED.add((str(p), tuple(bad)))
        shown = ", ".join(map(str, bad[:5])) + (" …" if len(bad) > 5 else "")
        print(f"grokmap: skipped {len(bad)} malformed line(s) in {p.name} (line {shown})", file=sys.stderr)
    return records


def append_records(root: Path, records: list[Record]) -> Path:
    p = ledger_path(root)
    if records:
        safe_append(p, "".join(rec.to_json() + "\n" for rec in records), root)
    return p
