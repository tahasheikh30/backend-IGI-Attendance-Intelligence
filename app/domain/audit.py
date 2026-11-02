"""
The tamper evident chain behind the audit log.

Every entry stores the hash of the entry before it (``prev_hash``) and its own hash (``row_hash``, the
SHA-256 of the previous hash plus the entry's content). Changing, removing or inserting a past entry
breaks the chain from that point on, which ``verify`` reports. These functions are pure so the rule can be
tested without a database.

The chain shows tampering; it cannot stop someone with full control of the database from rewriting the
whole table and every hash after it. Keep a copy of the newest hash (``head``) somewhere else, such as a
ticket or an email, and a rewrite of the entire table is detectable too.
"""

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

GENESIS = "0" * 64

_HASHED_FIELDS = ("at", "actor_id", "actor_name", "action", "target_type", "target_id", "detail", "request_id", "ip")


def canonical_detail(detail: Mapping | None) -> str | None:
    """The detail as one fixed piece of text, so the same facts always hash the same."""
    if detail is None:
        return None
    return json.dumps(detail, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str)


def entry_hash(prev_hash: str, entry: Mapping) -> str:
    """SHA-256 over the previous hash and every content field of the entry, in a fixed order."""
    body = json.dumps(
        [prev_hash, *(entry.get(name) for name in _HASHED_FIELDS)],
        separators=(",", ":"),
        ensure_ascii=True,
        default=str,
    )
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Verification:
    ok: bool
    checked: int
    first_bad_id: int | None
    head: str | None  # the newest hash when the chain is intact and not empty

    def to_dict(self) -> dict:
        return {"ok": self.ok, "checked": self.checked, "firstBadId": self.first_bad_id, "head": self.head}


def verify(entries: Iterable[Mapping]) -> Verification:
    """Walk ``entries`` (oldest first). Stops at the first one whose link or content does not match."""
    previous, checked = GENESIS, 0
    for entry in entries:
        if entry["prev_hash"] != previous or entry["row_hash"] != entry_hash(entry["prev_hash"], entry):
            return Verification(False, checked, entry["id"], None)
        previous, checked = entry["row_hash"], checked + 1
    return Verification(True, checked, None, previous if checked else None)
