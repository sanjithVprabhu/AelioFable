"""Embedding providers: turning what people said into something searchable.

This is the first component in Aelio that has a per-message marginal cost, and
the first that can send customer message text off the machine. Both facts are
made explicit rather than implied:

  * every vector is stamped with the provider and model that produced it, so
    an auditor can see exactly which text went where, and so vectors from two
    different models are never compared — a silent model swap would quietly
    turn a search index into noise;
  * `OpenAIEmbedder` reads its key only from the environment, never from a
    request, a config file or a UI field, matching how the shop demo already
    handles it. The key is never attached to telemetry.

`HashingEmbedder` is deliberately not a toy: it is the provider for anyone who
cannot let message text leave their infrastructure, and it is what the test
suite uses so that no test needs a key or a network. It is honest about what it
is — lexical overlap, not meaning. "refund my order" and "I want my money back"
score near zero against each other. Use it to prove plumbing and to serve
air-gapped deployments; use a real model when search quality is the point.
"""
from __future__ import annotations

import hashlib
import math
import os
import re

#: OpenAI's embedding models cap input at 8192 tokens. Going over is a hard
#: API failure, so long messages are truncated — and counted, because silently
#: embedding half a message is the kind of thing that is impossible to notice.
MAX_TOKENS = 8192
DEFAULT_OPENAI_MODEL = "text-embedding-3-small"

_WORD = re.compile(r"[a-z0-9']+")

#: Function words carry no signal about what a message is *about*, and in short
#: messages a single shared one dominates the similarity. Measured on real
#: support questions: "refund my money back" scored "where is my parcel" at
#: 0.250 — above a genuine refund request — on the strength of the word "my"
#: alone. Dropping them removes that class of false positive entirely.
#:
#: It does not make this embedder semantic. "money back" still scores zero
#: against "refund", because no amount of word filtering invents meaning. It
#: removes wrong answers; it cannot add right ones.
STOPWORDS = frozenset("""
a about all am an and any are as at be been being but by can could did do does
doing done for from get got had has have having he her here hers him his how i
if in into is it its just me more most my need needs no not now of on once only
or other our out over own please re s so some still such t than that the their
them then there these they this those to too up us very want wants was we were
what when where which while who whom why will with would you your yours
""".split())


class EmbeddingError(RuntimeError):
    """Raised with something the operator can act on, never a bare stack."""


class HashingEmbedder:
    """Deterministic, offline, lexical. No key, no network, no egress.

    A hashed bag of content words with sublinear term weighting and L2
    normalisation, so cosine similarity behaves. Function words are dropped —
    see STOPWORDS for why that is not cosmetic.

    It matches paraphrases only when they share words, which is exactly the
    limitation to state out loud rather than let someone discover from bad
    search results.
    """

    name = "hashing"

    def __init__(self, dim: int = 256):
        self.dim = dim
        self.model = f"hashing-{dim}"
        self.truncated = 0

    def embed(self, texts: list[str]) -> list[list[float]]:
        out = []
        for text in texts:
            vec = [0.0] * self.dim
            counts: dict[str, int] = {}
            words = [w for w in _WORD.findall((text or "").lower())
                     if w not in STOPWORDS]
            # A message that is nothing but function words ("are you sure?")
            # would otherwise embed to the zero vector and match nothing at
            # all. Keep the original words in that case: a weak signal beats
            # none, and the context vector is what disambiguates it anyway.
            for word in (words or _WORD.findall((text or "").lower())):
                counts[word] = counts.get(word, 0) + 1
            for word, n in counts.items():
                h = hashlib.blake2b(word.encode(), digest_size=8).digest()
                idx = int.from_bytes(h[:4], "big") % self.dim
                sign = 1.0 if h[4] & 1 else -1.0
                vec[idx] += sign * (1.0 + math.log(n))
            norm = math.sqrt(sum(v * v for v in vec))
            out.append([v / norm for v in vec] if norm else vec)
        return out


class OpenAIEmbedder:
    """OpenAI embeddings. Sends message text to OpenAI — that is the trade.

    Constructing this without `OPENAI_API_KEY` raises immediately rather than
    failing later inside a batch worker, because a background job that dies
    halfway through leaves an index that is silently partial.
    """

    name = "openai"
    #: Published dimensions, so a store can be laid out before the first call.
    DIMS = {"text-embedding-3-small": 1536,
            "text-embedding-3-large": 3072,
            "text-embedding-ada-002": 1536}

    def __init__(self, model: str | None = None, batch_size: int = 128,
                 client=None):
        self.model = model or os.environ.get("AELIO_EMBED_MODEL",
                                             DEFAULT_OPENAI_MODEL)
        self.batch_size = batch_size
        self.truncated = 0
        self.dim = self.DIMS.get(self.model, 1536)
        if client is not None:
            self._client = client
            return
        if not os.environ.get("OPENAI_API_KEY"):
            raise EmbeddingError(
                "OPENAI_API_KEY is not set, so the OpenAI embedder cannot start. "
                "Export it, or use the offline embedder "
                "(AELIO_EMBEDDER=hashing) if message text must not leave this "
                "machine.")
        try:
            from openai import OpenAI
        except ImportError as e:                       # pragma: no cover
            raise EmbeddingError(
                "the openai package is required for AELIO_EMBEDDER=openai; "
                "pip install openai") from e
        self._client = OpenAI()                        # key from env only

    def embed(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self.batch_size):
            batch = [self._prepare(t) for t in texts[start:start + self.batch_size]]
            try:
                resp = self._client.embeddings.create(model=self.model, input=batch)
            except Exception as e:                     # noqa: BLE001
                raise EmbeddingError(
                    f"embedding request failed against {self.model!r}: {e}") from e
            # The API returns items with an `index`; sorting by it rather than
            # trusting arrival order is the difference between a correct index
            # and one where every vector belongs to the wrong message.
            for item in sorted(resp.data, key=lambda d: d.index):
                vectors.append(list(item.embedding))
        return vectors

    def _prepare(self, text: str) -> str:
        text = text or " "                             # the API rejects empty input
        budget = _token_budget(text)
        if budget is not None:
            self.truncated += 1
            return budget
        return text


def _token_budget(text: str) -> str | None:
    """Truncate to MAX_TOKENS, returning None when the text already fits."""
    try:
        import tiktoken
        enc = tiktoken.get_encoding("cl100k_base")
        tokens = enc.encode(text)
        if len(tokens) <= MAX_TOKENS:
            return None
        return enc.decode(tokens[:MAX_TOKENS])
    except Exception:                                  # noqa: BLE001
        # No tiktoken: fall back to a conservative character budget. Four
        # characters per token under-counts for most prose, which errs toward
        # sending less than the limit rather than failing the request.
        limit = MAX_TOKENS * 4
        return text[:limit] if len(text) > limit else None


def get_embedder(name: str | None = None, **kw):
    """The configured embedder. `AELIO_EMBEDDER` selects; openai is the default.

    Explicit rather than inferred: an embedder is not chosen by noticing that a
    key happens to be present, because that turns "someone exported a key for
    something else" into "message text is now leaving the building".
    """
    name = (name or os.environ.get("AELIO_EMBEDDER") or "openai").lower()
    if name == "openai":
        return OpenAIEmbedder(**kw)
    if name == "hashing":
        return HashingEmbedder(**kw)
    raise EmbeddingError(f"unknown embedder {name!r}; expected openai or hashing")


def cosine(a, b) -> float:
    """Similarity between two vectors of equal length."""
    if len(a) != len(b):
        raise ValueError(f"dimension mismatch: {len(a)} vs {len(b)}")
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return 0.0 if not na or not nb else dot / (na * nb)


def vector_stamp(embedder) -> dict:
    """What must travel with every stored vector.

    Mixing vectors from two models in one index produces confident nonsense —
    the numbers are all valid, the distances are all meaningless. Storing the
    stamp is what makes that detectable instead of mysterious.
    """
    return {"embedder": embedder.name, "embed_model": embedder.model,
            "embed_dim": embedder.dim}
