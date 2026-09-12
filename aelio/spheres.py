"""Persisted, operator-named ask spheres.

Hybrid model (product vision):

  * query-time kNN finds similar turns;
  * an operator can **save** a named sphere from exemplars (centroid + radius);
  * new turns auto-join by message-embedding distance to the centroid;
  * conversational state never splits a sphere — membership uses the
    **message** vector only;
  * automatic clustering only **suggests** new spheres (never silently creates
    or renames them).

Sidecar files live beside the event store, same convention as the vector index.
"""
from __future__ import annotations

import json
import os
import time
import uuid
from dataclasses import asdict, dataclass, field

from .embed import cosine


def spheres_path_for(store: str) -> str:
    base = store[:-8] if store.endswith(".parquet") else store.rstrip("/")
    return f"{base}.spheres.json"


def members_path_for(store: str) -> str:
    base = store[:-8] if store.endswith(".parquet") else store.rstrip("/")
    return f"{base}.sphere_members.json"


@dataclass
class AskSphere:
    sphere_id: str
    label: str
    embed_model: str
    centroid: list[float]
    radius: float
    exemplar_keys: list[str] = field(default_factory=list)
    notes: str = ""
    created_at: float = 0.0
    updated_at: float = 0.0

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "AskSphere":
        return cls(
            sphere_id=str(d["sphere_id"]),
            label=str(d.get("label") or ""),
            embed_model=str(d.get("embed_model") or ""),
            centroid=[float(x) for x in (d.get("centroid") or [])],
            radius=float(d.get("radius") or 0.0),
            exemplar_keys=[str(k) for k in (d.get("exemplar_keys") or [])],
            notes=str(d.get("notes") or ""),
            created_at=float(d.get("created_at") or 0.0),
            updated_at=float(d.get("updated_at") or 0.0),
        )


def _load_json(path: str, default):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _atomic_write(path: str, payload) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def load_spheres(store: str) -> list[AskSphere]:
    raw = _load_json(spheres_path_for(store), {"spheres": []})
    return [AskSphere.from_dict(s) for s in raw.get("spheres", [])]


def save_spheres(store: str, spheres: list[AskSphere]) -> None:
    _atomic_write(spheres_path_for(store), {
        "version": 1,
        "spheres": [s.to_dict() for s in spheres],
    })


def load_members(store: str) -> list[dict]:
    raw = _load_json(members_path_for(store), {"members": []})
    return list(raw.get("members") or [])


def save_members(store: str, members: list[dict]) -> None:
    _atomic_write(members_path_for(store), {"version": 1, "members": members})


def distance(a, b) -> float:
    """Dissimilarity in [0, 2] for unit-ish vectors; 0 means identical."""
    return 1.0 - cosine(a, b)


def centroid_of(vectors: list[list[float]]) -> list[float]:
    if not vectors:
        raise ValueError("cannot build a sphere with no exemplar vectors")
    dim = len(vectors[0])
    if any(len(v) != dim for v in vectors):
        raise ValueError("exemplar vectors have mixed dimensions")
    acc = [0.0] * dim
    for v in vectors:
        for i, x in enumerate(v):
            acc[i] += x
    n = float(len(vectors))
    acc = [x / n for x in acc]
    norm = sum(x * x for x in acc) ** 0.5
    return [x / norm for x in acc] if norm else acc


def calibrate_radius(centroid: list[float], vectors: list[list[float]],
                     pad: float = 1.05, floor: float = 0.15) -> float:
    """Tightest ball covering exemplars, slightly padded; never below `floor`."""
    if not vectors:
        return floor
    farthest = max(distance(centroid, v) for v in vectors)
    return max(floor, farthest * pad)


def message_vectors(vectors_path: str) -> dict[str, list[float]]:
    """turn_key / content-hash → message embedding. Context vectors ignored."""
    if not os.path.exists(vectors_path):
        return {}
    import pyarrow.parquet as pq
    t = pq.read_table(vectors_path)
    keys = t.column("key").to_pylist()
    kinds = t.column("kind").to_pylist()
    vecs = t.column("vector").to_pylist()
    out: dict[str, list[float]] = {}
    for key, kind, vec in zip(keys, kinds, vecs):
        if kind == "message":
            out[str(key)] = list(vec)
    return out


def _turn_message_vec(turn_key: str, msg_vecs: dict[str, list[float]],
                      store: str | None = None) -> list[float] | None:
    """Prefer the run-keyed message vector; fall back to content-hash key."""
    if turn_key in msg_vecs:
        return msg_vecs[turn_key]
    if store is None:
        return None
    from .store import duckdb_connect
    con = duckdb_connect(store)
    try:
        if "#" in turn_key:
            cid, ri = turn_key.rsplit("#", 1)
            row = con.execute(
                "SELECT content_hash FROM events "
                "WHERE kind = 'prompt' AND activity = 'prompt:user' "
                "AND case_id = ? AND run_index = ? "
                "ORDER BY seq LIMIT 1",
                [cid, int(ri)]).fetchone()
        else:
            row = None
        if row and row[0] and row[0] in msg_vecs:
            return msg_vecs[row[0]]
    finally:
        con.close()
    return None


def resolve_exemplar_vectors(exemplar_keys: list[str], vectors_path: str,
                             store: str | None = None) -> list[list[float]]:
    msg_vecs = message_vectors(vectors_path)
    out = []
    missing = []
    for key in exemplar_keys:
        vec = _turn_message_vec(key, msg_vecs, store)
        if vec is None:
            missing.append(key)
        else:
            out.append(vec)
    if missing:
        raise ValueError(
            f"no message embedding for exemplar(s): {missing}. "
            f"Run `aelio index` and pass turn keys like case_id#run_index.")
    return out


def create_sphere(store: str, vectors_path: str, label: str,
                  exemplar_keys: list[str], notes: str = "",
                  pad: float = 1.05,
                  embed_model: str | None = None) -> AskSphere:
    """Save a named sphere from exemplars and seed membership."""
    if not label.strip():
        raise ValueError("sphere label is required")
    if not exemplar_keys:
        raise ValueError("at least one exemplar_key is required")
    keys = list(dict.fromkeys(str(k) for k in exemplar_keys))
    vecs = resolve_exemplar_vectors(keys, vectors_path, store)
    if embed_model is None and os.path.exists(vectors_path):
        import pyarrow.parquet as pq
        models = pq.read_table(vectors_path, columns=["embed_model"]).column(
            "embed_model").to_pylist()
        embed_model = models[0] if models else ""
    centroid = centroid_of(vecs)
    radius = calibrate_radius(centroid, vecs, pad=pad)
    now = time.time()
    sphere = AskSphere(
        sphere_id=f"sph_{uuid.uuid4().hex[:12]}",
        label=label.strip(),
        embed_model=embed_model or "",
        centroid=centroid,
        radius=radius,
        exemplar_keys=keys,
        notes=notes or "",
        created_at=now,
        updated_at=now,
    )
    spheres = load_spheres(store)
    spheres.append(sphere)
    save_spheres(store, spheres)

    members = [m for m in load_members(store) if m.get("sphere_id") != sphere.sphere_id]
    now_s = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))
    for key in keys:
        members.append({
            "sphere_id": sphere.sphere_id,
            "turn_key": key,
            "score": round(1.0 - distance(centroid,
                                          _turn_message_vec(key, message_vectors(vectors_path), store)
                                          or centroid), 4),
            "assigned_at": now_s,
            "source": "manual",
        })
    save_members(store, members)
    assign_membership(store, vectors_path, sphere_ids=[sphere.sphere_id])
    return sphere


def get_sphere(store: str, sphere_id: str) -> AskSphere | None:
    return next((s for s in load_spheres(store) if s.sphere_id == sphere_id), None)


def members_of(store: str, sphere_id: str) -> list[dict]:
    return [m for m in load_members(store) if m.get("sphere_id") == sphere_id]


def assign_membership(store: str, vectors_path: str,
                      sphere_ids: list[str] | None = None) -> int:
    """Assign every turn whose message vector falls inside a sphere's radius.

    Existing manual members are kept. Centroid/knn assignments for the
    selected spheres are recomputed.
    """
    spheres = load_spheres(store)
    if sphere_ids is not None:
        wanted = set(sphere_ids)
        spheres = [s for s in spheres if s.sphere_id in wanted]
    if not spheres:
        return 0

    msg_vecs = message_vectors(vectors_path)
    # Prefer run-keyed vectors (case#run); skip bare content hashes for assignment
    turn_vecs = {k: v for k, v in msg_vecs.items() if "#" in k}
    if not turn_vecs and store:
        # Index may only have content-hash keys; map via store prompts.
        from .index import _rows
        rows = _rows(store)
        for run_id, question in rows["runs"].items():
            vec = msg_vecs.get(run_id)
            if vec is None:
                # try matching any message vector by re-using run id already
                continue
            turn_vecs[run_id] = vec

    keep = [m for m in load_members(store)
            if m.get("sphere_id") not in {s.sphere_id for s in spheres}
            or m.get("source") == "manual"]
    manual = {(m["sphere_id"], m["turn_key"]) for m in keep
              if m.get("source") == "manual"}
    now_s = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    added = 0
    for sphere in spheres:
        for turn_key, vec in turn_vecs.items():
            if (sphere.sphere_id, turn_key) in manual:
                continue
            d = distance(sphere.centroid, vec)
            if d <= sphere.radius:
                keep.append({
                    "sphere_id": sphere.sphere_id,
                    "turn_key": turn_key,
                    "score": round(1.0 - d, 4),
                    "assigned_at": now_s,
                    "source": "centroid",
                })
                added += 1
    save_members(store, keep)
    return added


def score_spheres(query_vec: list[float], spheres: list[AskSphere],
                  rel_cutoff: float = 0.6) -> list[dict]:
    """Rank named spheres by query↔centroid similarity (message space)."""
    scored = []
    for s in spheres:
        if not s.centroid:
            continue
        sim = cosine(query_vec, s.centroid)
        scored.append({
            "sphere_id": s.sphere_id,
            "label": s.label,
            "score": sim,
            "radius": s.radius,
            "exemplar_keys": list(s.exemplar_keys),
            "notes": s.notes,
            "within_radius": distance(query_vec, s.centroid) <= s.radius,
        })
    scored.sort(key=lambda r: -r["score"])
    if scored:
        floor = scored[0]["score"] * rel_cutoff
        scored = [r for r in scored if r["score"] >= floor]
    for r in scored:
        r["score"] = round(r["score"], 4)
    return scored


def soft_cluster_hits(hits: list[dict], vectors_path: str,
                      sim_threshold: float = 0.75) -> list[dict]:
    """Agglomerate kNN hits into unnamed neighbourhoods by message similarity.

    These are ephemeral search groupings — not persisted spheres.
    """
    if not hits:
        return []
    msg_vecs = message_vectors(vectors_path)
    n = len(hits)
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i, j):
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[rj] = ri

    vecs = []
    for h in hits:
        vecs.append(msg_vecs.get(h["run"]) or msg_vecs.get(h.get("run", "")))

    for i in range(n):
        if vecs[i] is None:
            continue
        for j in range(i + 1, n):
            if vecs[j] is None:
                continue
            if cosine(vecs[i], vecs[j]) >= sim_threshold:
                union(i, j)

    groups: dict[int, list[int]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)

    clusters = []
    for idx, members in enumerate(groups.values()):
        member_hits = [hits[i] for i in members]
        questions = [h.get("question") or "" for h in member_hits]
        label = next((q for q in questions if q), f"cluster-{idx + 1}")
        if len(label) > 72:
            label = label[:69] + "…"
        clusters.append({
            "cluster_id": f"soft_{idx + 1}",
            "label": label,
            "n": len(member_hits),
            "score": round(max(h.get("score", 0.0) for h in member_hits), 4),
            "turns": [{"turn": h["run"], "question": h.get("question", ""),
                       "score": round(h.get("score", 0.0), 4)} for h in member_hits],
        })
    clusters.sort(key=lambda c: (-c["score"], -c["n"]))
    return clusters


def member_turn_keys(store: str, sphere_id: str) -> set[str]:
    return {m["turn_key"] for m in members_of(store, sphere_id)}


def suggest_spheres(store: str, vectors_path: str, min_size: int = 3,
                    sim_threshold: float = 0.8,
                    max_suggestions: int = 10) -> list[dict]:
    """P2: propose new spheres from message-vector agglomeration.

    Never writes. Skips neighbourhoods already covered by a named sphere's
    membership (majority overlap).
    """
    msg_vecs = {k: v for k, v in message_vectors(vectors_path).items() if "#" in k}
    if len(msg_vecs) < min_size:
        return []

    keys = list(msg_vecs.keys())
    parent = list(range(len(keys)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i, j):
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[rj] = ri

    for i, ki in enumerate(keys):
        for j in range(i + 1, len(keys)):
            if cosine(msg_vecs[ki], msg_vecs[keys[j]]) >= sim_threshold:
                union(i, j)

    groups: dict[int, list[str]] = {}
    for i, k in enumerate(keys):
        groups.setdefault(find(i), []).append(k)

    covered: set[str] = set()
    for m in load_members(store):
        covered.add(m["turn_key"])

    from .index import _rows
    questions = _rows(store)["runs"]

    suggestions = []
    for members in groups.values():
        if len(members) < min_size:
            continue
        overlap = sum(1 for m in members if m in covered) / len(members)
        if overlap >= 0.5:
            continue
        vecs = [msg_vecs[m] for m in members]
        c = centroid_of(vecs)
        qs = [questions.get(m, m) for m in members]
        label = next((q for q in qs if q), members[0])
        if len(label) > 72:
            label = label[:69] + "…"
        suggestions.append({
            "label": label,
            "n": len(members),
            "exemplar_keys": members[:8],
            "radius": round(calibrate_radius(c, vecs), 4),
            "sample_questions": qs[:5],
        })
    suggestions.sort(key=lambda s: -s["n"])
    return suggestions[:max_suggestions]


def sphere_trends(store: str, sphere_id: str, cases: list) -> dict:
    """P2: volume, variant share, and spend for members of one sphere."""
    keys = member_turn_keys(store, sphere_id)
    members = [c for c in cases if c.case_id in keys]
    if not members:
        return {"sphere_id": sphere_id, "n": 0, "variants": [], "spend": None}

    by_path: dict[tuple, list] = {}
    for c in members:
        by_path.setdefault(c.path, []).append(c)

    total_w = sum(c.weight for c in members) or 1.0
    variants = []
    spend_vals = []
    for path, group in sorted(by_path.items(), key=lambda kv: -len(kv[1])):
        w = sum(c.weight for c in group)
        priced = [c.cost for c in group if c.cost is not None]
        spend = sum(priced) if len(priced) == len(group) else None
        if spend is not None:
            spend_vals.append(spend)
        variants.append({
            "path": list(path),
            "n": len(group),
            "share": round(w / total_w, 4),
            "spend": None if spend is None else round(spend, 4),
            "sample_turns": [c.case_id for c in group[:5]],
        })
    spend_known = len(spend_vals) == len(by_path) and bool(by_path)
    return {
        "sphere_id": sphere_id,
        "n": len(members),
        "population": round(total_w, 2),
        "variant_count": len(variants),
        "variants": variants,
        "spend": round(sum(spend_vals), 4) if spend_known and spend_vals else None,
    }
