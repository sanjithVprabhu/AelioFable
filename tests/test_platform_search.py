"""Platform content index and search.

A fixed-vector provider stands in for a semantic model: its neighbours are
specified independently of the words (paraphrases share a vector, not a
token), so these tests establish retrieval, filtering, provenance and
lifecycle mechanics — not the semantic quality of any real model.
"""
import json
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from aelio.app import create_app
from aelio.embed import HashingEmbedder, OpenAIEmbedder
from test_durability import body, spans_for

H = {"Content-Type": "application/json"}
TOPICS = {"refund": [1.0, 0, 0, 0], "money back": [1.0, 0, 0, 0],
          "parcel": [0, 1.0, 0, 0], "shipping": [0, 1.0, 0, 0],
          "password": [0, 0, 1.0, 0], "log in": [0, 0, 1.0, 0]}


class FixedEmbedder:
    name, model = "fixed", "fixed-paraphrase-v1"

    def __init__(self, dim=4, calls=None, bad=(), gate=None):
        self.dim, self.calls, self.bad, self.gate = dim, calls if calls is not None else [], \
            bad, gate

    def embed(self, texts):
        out = []
        for t in texts:
            self.calls.append(t)
            if self.gate is not None:
                self.gate.wait(10)
            low = t.lower()
            if any(b in low for b in self.bad):
                out.append([float("nan")] * self.dim)
                continue
            vec = next((v for k, v in TOPICS.items() if k in low), [0, 0, 0, 1.0])
            out.append((list(vec) + [0.0] * self.dim)[:self.dim])
        return out


def _csrf(c):
    c.headers.update({"X-Aelio-CSRF": c.get("/api/v1/config").json()["data"]["csrf_token"]})
    return c


def _profile(c, p):
    assert c.patch("/api/v1/settings", json={"changes": {"retention.profile": p}}
                   ).status_code == 200


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = create_app(str(tmp_path / "ws"), job_workers=1)
    with TestClient(app) as c:
        c.svc = app.state.svc
        c.calls = []
        c.svc.search.register("semantic", lambda: FixedEmbedder(calls=c.calls))
        _csrf(c)
        _profile(c, "messages")
        yield c


def add(c, run, text, agent="agent-a", t=0):
    sp = spans_for(run, t0=1_700_000_000_000_000_000 + t * 10**9)
    for s in sp:
        s["attributes"].append({"key": "aelio.agent.id", "value": {"stringValue": agent}})
    chat = next(s for s in sp if s["name"].startswith("chat"))
    chat["attributes"].append({"key": "gen_ai.input.messages", "value": {"stringValue":
                               json.dumps([{"role": "user", "content": text}])}})
    c.post("/v1/traces", content=body(sp), headers=H).raise_for_status()


def build(c, backend="semantic", **kw):
    r = c.post("/api/v1/search/indexes", json={"backend": backend, **kw})
    assert r.status_code == 202, r.text
    d = r.json()["data"]
    wait_job(c, d["job"]["job_id"])
    return c.get(f"/api/v1/search/indexes/{d['index']['index_id']}").json()["data"]


def wait_job(c, jid, until=("succeeded", "failed", "cancelled", "interrupted")):
    deadline = time.time() + 30
    while c.svc.jobs.get(jid)["status"] not in until:
        assert time.time() < deadline
        time.sleep(0.05)
    return c.svc.jobs.get(jid)


def search(c, q, backend="semantic", **kw):
    r = c.post("/api/v1/search", json={"q": q, "backend": backend, **kw})
    assert r.status_code == 200, r.text
    return r.json()


def seed(c):
    add(c, "r-refund", "Please refund order 1001, it arrived broken", t=1)
    add(c, "r-ship", "Where is my parcel? tracking shows nothing", t=2)
    add(c, "r-pass", "I cannot log in after the reset", t=3)


def test_nothing_is_indexed_or_embedded_without_an_explicit_action(client):
    seed(client)
    for path in ("/api/v1/runs", "/api/v1/search/backends", "/api/v1/search/indexes",
                 "/api/v1/overview"):
        assert client.get(path).status_code == 200
    r = client.get("/api/v1/search", params={"q": "refund"})
    assert r.json()["meta"]["state"] == "unindexed"
    assert client.get("/api/v1/search", params={"q": "x", "backend": "semantic"}
                      ).status_code == 405, "a GET can never send a query to a provider"
    assert client.calls == [], "no text was sent to the embedding provider"
    assert client.get("/api/v1/search/indexes").json()["data"] == []


def test_semantic_retrieval_through_the_real_query_path(client):
    seed(client)
    idx = build(client)
    assert idx["status"] == "published" and idx["docs"] == 3
    assert (idx["provider"], idx["model"], idx["dim"]) == ("fixed", "fixed-paraphrase-v1", 4)
    res = search(client, "I want my money back")
    top = res["data"][0]
    assert top["run_id"] == "otlp:r-refund", "paraphrase neighbour found with no shared word"
    assert res["meta"]["query_sent_to_provider"] is True
    assert res["meta"]["label"].startswith("semantic")
    prov = top["provenance"]
    assert prov["model"] == "fixed-paraphrase-v1" and prov["dim"] == 4
    assert prov["content_hash"] and prov["run_revision"] >= 1
    assert prov["retention_profile"] == "messages" and prov["redaction_version"]
    assert top["snippet_availability"] == "retained" and "refund" in top["snippet"]
    assert client.get(top["links"]["api"]).status_code == 200
    assert res["meta"]["coverage"]["indexed"] == 3


def test_lexical_backend_is_labelled_lexical_and_is_lexical(client):
    seed(client)
    idx = build(client, "lexical")
    assert idx["provider"] == HashingEmbedder.name
    assert idx["label"].startswith("lexical") and "semantic" not in idx["label"].split("(")[0]
    hit = client.get("/api/v1/search", params={"q": "refund broken"}).json()
    assert hit["data"][0]["run_id"] == "otlp:r-refund"
    assert hit["meta"]["label"].startswith("lexical") and not hit["meta"]["query_sent_to_provider"]
    para = client.get("/api/v1/search", params={"q": "money back"}).json()
    assert all(x["score"] <= 0.0 + 1e-9 or x["run_id"] != "otlp:r-refund"
               for x in para["data"]), "lexical search does not invent paraphrase matches"
    assert client.calls == []


def test_filters_apply_before_ranking(client):
    for i in range(8):
        add(client, f"a{i}", f"refund request number {i}", agent="agent-a", t=i)
    add(client, "b0", "where is the shipping update", agent="agent-b", t=20)
    build(client)
    res = search(client, "refund", filters={"agent": "agent-b"}, limit=1)
    assert [x["run_id"] for x in res["data"]] == ["otlp:b0"], \
        "the filtered top-k is not a filter over a global top-k"
    assert res["meta"]["candidates"] == 1
    assert isinstance(res["data"][0]["score"], float)
    src = client.svc.catalog.q1("SELECT source_id FROM runs WHERE run_id='otlp:a0'")["source_id"]
    assert src
    got = search(client, "refund", filters={"source": src}, limit=20)["data"]
    assert len(got) == 9 and all(isinstance(x["score"], float) for x in got)
    assert [x["score"] for x in got] == sorted((x["score"] for x in got), reverse=True)
    none = search(client, "refund", filters={"source": "no-such-source"})
    assert none["data"] == [] and none["meta"]["candidates"] == 0
    bad = client.post("/api/v1/search", json={"q": "x", "filters": {"bogus": 1}})
    assert bad.status_code == 422


def test_dimension_mismatch_and_invalid_vectors(client):
    seed(client)
    client.svc.search.register("semantic", lambda: FixedEmbedder(calls=client.calls,
                                                                bad=("parcel",)))
    idx = build(client)
    assert idx["stats"]["invalid_vectors"] == 1 and idx["docs"] == 2
    client.svc.search.register("semantic", lambda: FixedEmbedder(dim=5))
    r = client.post("/api/v1/search", json={"q": "refund", "backend": "semantic"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "index_mismatch"


def test_changed_and_deleted_content_leave_the_index(client):
    seed(client)
    build(client)
    # late span with new retained content: a new revision with a different hash
    sp = spans_for("r-refund", t0=1_700_000_001_000_000_000)
    late = dict(sp[-1])
    late["spanId"] = "ffffffffffffffff"
    late["attributes"] = late["attributes"] + [{"key": "gen_ai.input.messages", "value": {
        "stringValue": json.dumps([{"role": "user", "content": "actually never mind"}])}}]
    client.post("/v1/traces", content=body([late]), headers=H).raise_for_status()
    res = search(client, "refund")
    assert "otlp:r-refund" not in [x["run_id"] for x in res["data"]]
    assert res["meta"]["coverage"]["indexed_now"] == 2
    svc = client.svc
    with svc.catalog.tx() as c:
        c.execute("PRAGMA defer_foreign_keys=ON")
        for t in ("run_revisions", "evaluations", "gate_decisions"):
            c.execute(f"DELETE FROM {t} WHERE run_id='otlp:r-ship'")
        c.execute("DELETE FROM runs WHERE run_id='otlp:r-ship'")
    res = search(client, "parcel")
    assert "otlp:r-ship" not in [x["run_id"] for x in res["data"]]


def test_retention_is_enforced_on_derived_documents(client):
    _profile(client, "redacted")
    add(client, "r-red", "refund this order please", t=1)      # content dropped at intake
    _profile(client, "messages")
    add(client, "r-msg", "refund that one too", t=2)
    idx = build(client)
    assert idx["docs"] == 1 and idx["stats"]["skipped_redacted"] == 1
    assert not any("refund this order" in t for t in client.calls), \
        "redacted-only content is never sent for embedding"
    _profile(client, "redacted")
    res = search(client, "refund")
    assert res["data"] == [], "stricter retention removes snippets and vectors"


def test_budget_stops_before_dispatch_and_publishes_nothing(client):
    for i in range(5):
        add(client, f"x{i}", f"refund {i}", t=i)
    idx = build(client, max_texts=2)
    assert idx["status"] == "failed" and "budget" in idx["error"]
    assert len(client.calls) <= 2
    assert search(client, "refund")["meta"]["state"] == "unindexed"


def test_cancellation_publishes_nothing(client):
    for i in range(70):                       # more than one batch
        add(client, f"c{i:02d}", f"refund {i}", t=i)
    gate = threading.Event()
    client.svc.search.register("semantic", lambda: FixedEmbedder(calls=client.calls,
                                                                gate=gate))
    r = client.post("/api/v1/search/indexes", json={"backend": "semantic"})
    d = r.json()["data"]
    jid = d["job"]["job_id"]
    deadline = time.time() + 10
    while not client.calls:
        assert time.time() < deadline
        time.sleep(0.02)
    assert client.post(f"/api/v1/jobs/{jid}/cancel").status_code in (200, 202)
    gate.set()
    wait_job(client, jid)
    idx = client.get(f"/api/v1/search/indexes/{d['index']['index_id']}").json()["data"]
    assert idx["status"] == "cancelled"
    assert client.svc.catalog.q1("SELECT COUNT(*) n FROM search_documents")["n"] == 0


def test_build_job_reports_progress(client):
    for i in range(70):                       # two batches
        add(client, f"g{i:02d}", f"refund {i}", t=i)
    seen = []
    svc = client.svc

    class Watching(FixedEmbedder):
        def embed(self, texts):
            job = svc.catalog.q1("SELECT progress_done d, progress_total t FROM jobs "
                                 "WHERE kind LIKE '%search%' ORDER BY created_ns DESC LIMIT 1")
            seen.append((job["d"], job["t"]))
            return super().embed(texts)
    svc.search.register("semantic", lambda: Watching(calls=client.calls))
    r = client.post("/api/v1/search/indexes", json={"backend": "semantic"})
    jid = r.json()["data"]["job"]["job_id"]
    job = wait_job(client, jid)
    assert job["status"] == "succeeded"
    assert len(seen) == 2 and seen[1][0] == 64 and seen[1][1] == 70, seen
    assert job["progress"] == {"done": 70, "total": 70}
    assert client.get(f"/api/v1/jobs/{jid}").json()["data"]["progress"]["done"] == 70


def test_restart_keeps_published_and_discards_interrupted(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    root = str(tmp_path / "ws")
    app = create_app(root, job_workers=1)
    with TestClient(app) as c:
        c.svc = app.state.svc
        _csrf(c)
        _profile(c, "messages")
        c.svc.search.register("semantic", lambda: FixedEmbedder())
        seed(c)
        build(c)
        stuck = c.svc.search.start("lexical")            # a build that never ran
    app = create_app(root, job_workers=1)
    with TestClient(app) as c:
        c.svc = app.state.svc
        _csrf(c)
        c.svc.search.register("semantic", lambda: FixedEmbedder())
        res = search(c, "money back")
        assert res["data"][0]["run_id"] == "otlp:r-refund"
        st = c.get(f"/api/v1/search/indexes/{stuck['index_id']}").json()["data"]
        assert st["status"] == "interrupted"


def test_semantic_unavailable_without_configuration(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = create_app(str(tmp_path / "ws"), job_workers=1)
    with TestClient(app) as c:
        _csrf(c)
        b = c.get("/api/v1/search/backends").json()["data"]
        assert b["semantic"]["available"] is False and "OPENAI_API_KEY" in b["semantic"]["reason"]
        assert b["lexical"]["available"] is True and b["semantic"]["egress"] is True
        r = c.post("/api/v1/search/indexes", json={"backend": "semantic"})
        assert r.status_code == 409 and r.json()["error"]["code"] == "provider_unavailable"
        r = c.post("/api/v1/search", json={"q": "refund", "backend": "semantic"})
        assert r.json()["meta"]["state"] == "provider_unavailable"


def test_existing_openai_adapter_contract_with_injected_client(client):
    """The real adapter class, with its HTTP client replaced: ordering, model, dims."""
    sent = []

    class Emb:
        def create(self, model, input):
            sent.append((model, list(input)))
            data = [SimpleNamespace(index=i, embedding=(
                [1.0] + [0.0] * 1535 if "refund" in t.lower() or "money" in t.lower()
                else [0.0, 1.0] + [0.0] * 1534)) for i, t in enumerate(input)]
            return SimpleNamespace(data=list(reversed(data)))     # out of order on purpose

    fake = SimpleNamespace(embeddings=Emb())
    client.svc.search.register("semantic", lambda: OpenAIEmbedder(
        model="text-embedding-3-small", client=fake))
    seed(client)
    idx = build(client)
    assert (idx["provider"], idx["model"], idx["dim"]) == ("openai", "text-embedding-3-small",
                                                           1536)
    res = search(client, "money back please")
    assert res["data"][0]["run_id"] == "otlp:r-refund"
    assert res["meta"]["label"].startswith("semantic") and res["meta"]["query_sent_to_provider"]
    assert all(m == "text-embedding-3-small" for m, _ in sent)
    assert not any("[redacted]" == t for _, batch in sent for t in batch)
