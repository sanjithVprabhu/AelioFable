"""The semantic index: what was asked, in the context it was asked in.

Two vectors per run, and the pair is the point.

A **message vector** covers the user's words alone. It keeps discrimination
sharp: searching "refund" should surface the message that asked for one, not
every conversation that mentioned refunds in passing.

A **context vector** covers a bounded window of what came before, plus the
message. It is what makes an ambiguous message searchable at all — "are you
sure?" after an OTP prompt and "are you sure?" before a refund are byte
identical, so the message vectors are necessarily identical too, and only the
surrounding conversation separates them.

Bounded is doing real work in that sentence. Embed the *whole* context and
every message in a run shares almost all of its embedded text, so their vectors
collapse together and the index stops distinguishing anything within a
conversation. The window is small on purpose.

System and developer messages are excluded from the window. They are identical
across every run in a deployment, so they carry no signal to discriminate on
and would spend most of the embedding budget saying the same thing each time.

Embedding is keyed by content hash, so a message resent on twenty turns is
embedded once, and a system prompt shared across ten thousand runs is embedded
once for all of them. That is what makes keeping everything affordable when the
embedder charges per call.
"""
from __future__ import annotations

import json
import os

from .embed import cosine, vector_stamp
from .messages import TOOL_ROLES, decode_context
from .store import duckdb_connect

#: What a stored vector describes.
MESSAGE = "message"      # keyed by content hash — one message's own words
CONTEXT = "context"      # keyed by run id — bounded window + the message

#: Messages before the question that go into the context vector. Two exchanges
#: is enough to disambiguate a follow-up without drowning it.
DEFAULT_WINDOW = 4

#: Never worth embedding: identical in every run, so pure cost and no signal.
_SKIP_ROLES = frozenset({"system", "developer"})


def _rows(store: str) -> dict:
    """Everything the index needs, read out of the store in one pass."""
    con = duckdb_connect(store)
    try:
        bodies = {}
        for h, act, text in con.execute(
                "SELECT content_hash, activity, message FROM events "
                "WHERE kind = 'message' AND content_hash IS NOT NULL").fetchall():
            bodies[h] = (act.split(":", 1)[-1] if act else "unknown", text or "")

        runs = {}
        for cid, run_idx, act, text in con.execute(
                "SELECT case_id, run_index, activity, message FROM events "
                "WHERE kind = 'prompt' AND activity = 'prompt:user' "
                "ORDER BY case_id, run_index, seq").fetchall():
            runs.setdefault(f"{cid}#{run_idx}", text or "")

        contexts = {}
        for cid, run_idx, ctx in con.execute(
                "SELECT case_id, run_index, context_hashes FROM events "
                "WHERE kind = 'call_llm' AND context_hashes IS NOT NULL "
                "ORDER BY case_id, run_index, seq").fetchall():
            contexts.setdefault(f"{cid}#{run_idx}", decode_context(ctx))
        return {"bodies": bodies, "runs": runs, "contexts": contexts}
    finally:
        con.close()


def context_text(run_id: str, rows: dict, window: int = DEFAULT_WINDOW,
                 keep_tool_output: bool = False) -> str:
    """The bounded window plus the question, as one string to embed."""
    question = rows["runs"].get(run_id, "")
    hashes = rows["contexts"].get(run_id, [])
    prior: list[str] = []
    for h in hashes:
        role, text = rows["bodies"].get(h, ("unknown", ""))
        if role in _SKIP_ROLES or not text:
            continue
        if role in TOOL_ROLES and not keep_tool_output:
            continue
        if text == question:
            continue                     # the question itself comes last
        prior.append(f"{role}: {text}")
    tail = prior[-window:] if window else []
    return "\n".join([*tail, f"user: {question}"]) if question or tail else ""


def pending(store: str, vectors_path: str, window: int = DEFAULT_WINDOW) -> dict:
    """What still needs embedding. Idempotent: re-running embeds nothing twice.

    There is no watermark file, deliberately. "Which keys already have vectors"
    is derivable from the index itself, and a watermark that disagrees with the
    data it describes is a class of bug that does not need to exist.
    """
    have = {(k, kind) for k, kind in _existing(vectors_path)}
    rows = _rows(store)
    msgs = {h: t for h, (role, t) in rows["bodies"].items()
            if t and role not in _SKIP_ROLES and (h, MESSAGE) not in have}
    for run_id, q in rows["runs"].items():
        if q and (run_id, MESSAGE) not in have:
            msgs.setdefault(run_id, q)
    ctxs = {r: context_text(r, rows, window) for r in rows["runs"]
            if (r, CONTEXT) not in have}
    return {"messages": msgs, "contexts": {k: v for k, v in ctxs.items() if v},
            "rows": rows}


def _existing(vectors_path: str):
    if not os.path.exists(vectors_path):
        return []
    import pyarrow.parquet as pq
    t = pq.read_table(vectors_path, columns=["key", "kind"])
    return list(zip(t.column("key").to_pylist(), t.column("kind").to_pylist()))


def build_index(store: str, vectors_path: str, embedder,
                window: int = DEFAULT_WINDOW, batch: int = 256) -> dict:
    """Embed everything not yet embedded and append it to the index."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    todo = pending(store, vectors_path, window)
    keys, kinds, texts = [], [], []
    for kind, items in ((MESSAGE, todo["messages"]), (CONTEXT, todo["contexts"])):
        for k, t in items.items():
            keys.append(k)
            kinds.append(kind)
            texts.append(t)
    if not texts:
        return {"embedded": 0, "path": vectors_path, **vector_stamp(embedder)}

    vectors: list[list[float]] = []
    for i in range(0, len(texts), batch):
        vectors.extend(embedder.embed(texts[i:i + batch]))

    stamp = vector_stamp(embedder)
    table = pa.table({
        "key": keys, "kind": kinds,
        "embedder": [stamp["embedder"]] * len(keys),
        "embed_model": [stamp["embed_model"]] * len(keys),
        "embed_dim": pa.array([stamp["embed_dim"]] * len(keys), pa.int32()),
        "vector": pa.array(vectors, pa.list_(pa.float32())),
    })
    if os.path.exists(vectors_path):
        table = pa.concat_tables([pq.read_table(vectors_path), table])
    os.makedirs(os.path.dirname(os.path.abspath(vectors_path)) or ".", exist_ok=True)
    pq.write_table(table, vectors_path, compression="zstd")
    return {"embedded": len(texts), "path": vectors_path, **stamp}


def describe_index(vectors_path: str) -> dict:
    if not os.path.exists(vectors_path):
        return {"vectors": 0, "models": []}
    import pyarrow.parquet as pq
    t = pq.read_table(vectors_path)
    models = sorted(set(t.column("embed_model").to_pylist()))
    kinds: dict = {}
    for k in t.column("kind").to_pylist():
        kinds[k] = kinds.get(k, 0) + 1
    return {"vectors": t.num_rows, "models": models, "kinds": kinds}


class IndexMismatch(RuntimeError):
    """Raised rather than returning confident nonsense."""


#: Keep hits scoring at least this fraction of the best hit.
#:
#: A real embedding model never scores two English sentences at zero — the
#: floor is around 0.15, so "is it waterproof" is 0.14 similar to "refund my
#: order" and an unfiltered search returns the entire corpus, ranked correctly
#: and uselessly. A fixed threshold would be wrong per model; a fraction of the
#: top hit adapts, because what matters is the cliff between the answers and
#: the noise. Measured on real queries the cliff is large: 0.674 then 0.216 for
#: a single-answer question, 0.432 then 0.248 for one with five answers.
#:
#: The lexical embedder hid this by scoring unrelated text at exactly zero, so
#: `score > 0` was doing the filtering by accident.
DEFAULT_REL_CUTOFF = 0.6


def search(store: str, vectors_path: str, query: str, embedder,
           limit: int = 10, blend: float = 0.5,
           rel_cutoff: float = DEFAULT_REL_CUTOFF,
           min_score: float = 0.0) -> list[dict]:
    """Rank runs by how close their question is to `query`.

    `blend` mixes the two vectors: 0 uses the message alone, 1 the
    contextualised one. The default weighs them equally — the message vector
    keeps a literal match sharp, the context vector rescues a follow-up whose
    own words say nothing.

    `rel_cutoff` drops everything scoring below that fraction of the best hit;
    `min_score` is an absolute floor on top of it. Set `rel_cutoff=0` to see
    the full ranking, which is what you want when tuning and never what you
    want in a search box.
    """
    import pyarrow.parquet as pq

    if not os.path.exists(vectors_path):
        return []
    table = pq.read_table(vectors_path)
    models = set(table.column("embed_model").to_pylist())
    if models and embedder.model not in models:
        raise IndexMismatch(
            f"index was built with {sorted(models)} but the query would be "
            f"embedded with {embedder.model!r}. Distances between vectors from "
            f"different models are meaningless — rebuild the index.")

    (qv,) = embedder.embed([query])
    keys = table.column("key").to_pylist()
    kinds = table.column("kind").to_pylist()
    vecs = table.column("vector").to_pylist()

    msg_score: dict = {}
    ctx_score: dict = {}
    for key, kind, vec in zip(keys, kinds, vecs):
        (ctx_score if kind == CONTEXT else msg_score)[key] = cosine(qv, vec)

    rows = _rows(store)
    out = []
    for run_id, question in rows["runs"].items():
        m = msg_score.get(run_id, 0.0)
        c = ctx_score.get(run_id, 0.0)
        score = (1 - blend) * m + blend * c
        if score <= 0:
            continue
        out.append({"run": run_id, "question": question, "score": score,
                    "message_score": m, "context_score": c})
    out.sort(key=lambda r: -r["score"])
    if out:
        floor = max(min_score, out[0]["score"] * rel_cutoff)
        out = [r for r in out if r["score"] >= floor]
    return out[:limit]


def index_path_for(store: str) -> str:
    """Where the index sits beside a store, so callers need not invent one."""
    base = store[:-8] if store.endswith(".parquet") else store.rstrip("/")
    return f"{base}.vectors.parquet"


def context_preview(run_id: str, store: str, window: int = DEFAULT_WINDOW) -> str:
    """The exact text that was embedded for a run — so a surprising ranking is
    inspectable rather than mysterious."""
    return context_text(run_id, _rows(store), window)


def to_json(results: list[dict]) -> str:
    return json.dumps(results, indent=2)
