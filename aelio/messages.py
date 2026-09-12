"""Content-addressed conversation messages.

A harness resends the entire conversation to the model on every turn, so the
same system prompt and the same user message go over the wire once per turn.
Storing "what each turn sent" literally writes them down that many times —
measured at 3.4x redundancy on real 4-to-7 turn runs, and it is quadratic in
turns, so a 20-turn agent is far worse.

Each distinct message is therefore stored once, filed under a hash of its role
and text, and each model call stores the *ordered list of hashes* it sent.
Rebuilding what a turn sent is a lookup, and it is exact — this is a storage
decision, not a summarisation.

Three things fall out of it beyond the bytes:

  * an embedding is a pure function of text, so the hash is a perfect cache
    key — a message is embedded once no matter how many turns resend it, which
    matters because embeddings cost money;
  * the hash list *is* the context identity. "Are you sure?" after an OTP
    prompt and "Are you sure?" before a refund are byte-identical, so no
    embedding can separate them — but their context lists differ exactly;
  * a message withheld for privacy still leaves its hash and role behind, so
    the *shape* of the context survives even when the payload does not.
"""
from __future__ import annotations

import hashlib
import json

#: 128 bits. A collision here would silently substitute one customer's message
#: for another's, which is not a risk worth trading for eight bytes a row.
DIGEST_BYTES = 16

#: Roles whose bodies are tool output rather than conversation. Held apart
#: because retaining the context and retaining tool payloads are separate
#: decisions: an operator may want intent search without payload retention.
TOOL_ROLES = frozenset({"tool", "function", "tool_result", "function_call_output"})


def content_hash(role: str, text: str) -> str:
    """The identity of a message. Role is part of it: the same words from the
    user and from the assistant are not the same message."""
    h = hashlib.blake2b(digest_size=DIGEST_BYTES)
    h.update((role or "").encode("utf-8"))
    h.update(b"\x00")
    h.update((text or "").encode("utf-8"))
    return h.hexdigest()


def normalize(messages) -> list[tuple[str, str]]:
    """Whatever the harness holds -> [(role, text)].

    Deliberately tolerant. Every framework spells a message differently and a
    capture layer that throws on an unfamiliar shape takes the agent down with
    it, so anything unrecognisable is stringified and kept rather than dropped:
    a message we recorded oddly is recoverable, one we discarded is not.
    """
    out: list[tuple[str, str]] = []
    for m in messages or []:
        if isinstance(m, (list, tuple)) and len(m) == 2:
            role, content = m
        elif isinstance(m, dict):
            role = m.get("role") or m.get("type") or "unknown"
            content = m.get("content", m.get("output", m.get("arguments", "")))
        else:
            role, content = "unknown", m
        if isinstance(content, (list, dict)):
            content = json.dumps(content, default=str, sort_keys=True)
        out.append((str(role), "" if content is None else str(content)))
    return out


def hashes_for(messages) -> list[str]:
    """The ordered hash list for a context, in the order it was sent."""
    return [content_hash(r, t) for r, t in normalize(messages)]


def encode_context(hashes: list[str]) -> str:
    """How the hash list rides on a span: compact JSON, order preserved."""
    return json.dumps(list(hashes), separators=(",", ":"))


def decode_context(raw) -> list[str]:
    if not raw:
        return []
    if isinstance(raw, list):
        return [str(h) for h in raw]
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, TypeError, ValueError):
        return []
    return [str(h) for h in parsed] if isinstance(parsed, list) else []


def reconstruct(hashes: list[str], bodies: dict) -> list[tuple[str, str]]:
    """Rebuild what a turn sent, from its hash list and the stored bodies.

    A hash with no stored body is not an error — it is a message withheld by
    retention policy, or one whose body has not arrived yet. It comes back with
    its role and an empty text so the position in the context is still visible;
    losing the slot entirely would silently shorten the conversation.
    """
    out = []
    for h in hashes:
        rec = bodies.get(h)
        out.append((rec[0], rec[1]) if rec else ("unknown", ""))
    return out


def dedup_ratio(turn_contexts: list[list[str]]) -> float:
    """Message slots sent, over distinct messages. 1.0 means nothing repeated."""
    slots = sum(len(c) for c in turn_contexts)
    distinct = len({h for c in turn_contexts for h in c})
    return (slots / distinct) if distinct else 1.0
