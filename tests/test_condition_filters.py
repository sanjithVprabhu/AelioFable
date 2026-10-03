"""Typed starting-condition filters: booleans, strings, unknown and intersections."""
import pytest

from aelio.services import Services


@pytest.fixture(scope="module")
def svc(tmp_path_factory):
    s = Services(str(tmp_path_factory.mktemp("cond") / "ws"), demo=True, latency_scale=0,
                 job_workers=1)
    s.send_message(None, "Recommend wireless headphones under $150")
    yield s
    s.shutdown()


def _total(svc, cond, **extra):
    return svc.analytics.runs({"condition": cond, **extra})[1]["total"]


def test_budget_known_true_matches_the_recorded_run(svc):
    assert svc.analytics.runs({})[1]["total"] == 1
    assert _total(svc, "budget_known=true") == 1
    assert _total(svc, "budget_known=false") == 0


def test_locale_string_matches(svc):
    assert _total(svc, "locale=en-US") == 1
    assert _total(svc, "locale=fr-FR") == 0


def test_typed_values_are_not_interchangeable():
    from aelio import conditions as C
    cond = {"fact": "budget_known", "op": "eq", "value": True}
    assert C.evaluate(cond, {"budget_known": True}) is True
    assert C.evaluate(cond, {"budget_known": 1}) is None
    assert C.evaluate(cond, {"budget_known": "true"}) is None
    assert C.problems({"fact": "budget_known", "op": "eq", "value": 1})
    assert C.problems({"fact": "locale", "op": "eq", "value": True})
    assert C.evaluate({"fact": "locale", "op": "ne", "value": "en-US"}, {}) is None
    assert C.evaluate({"fact": "locale", "op": "known", "value": False}, {}) is True


@pytest.mark.parametrize("bad", ["budget_known=yes", "budget_known=1", "nope=true",
                                 "locale>en", "budget_known", 'budget_known="true"'])
def test_malformed_filters_are_field_level_errors(svc, bad):
    from aelio.analytics import FilterError
    with pytest.raises(FilterError) as e:
        svc.analytics.runs({"condition": bad})
    assert e.value.args


def test_sql_compilation_agrees_with_evaluation():
    import json
    import random
    import sqlite3
    from aelio import conditions as C
    rng = random.Random(7)
    values = {"budget_known": [True, False, 1, "true", None],
              "category_known": [True, False, None, 0],
              "locale": ["en-US", "fr-FR", 3, None, True]}

    def leaf():
        f = rng.choice(list(values))
        kind = C.FACTS[f]
        op = rng.choice(["eq", "ne", "known", "in"] + (["gt", "lte"] if kind == "number"
                                                       else []))
        if op == "known":
            return {"fact": f, "op": op, "value": rng.random() < 0.5}
        pool = [True, False] if kind == "boolean" else ["en-US", "fr-FR", "de-DE"]
        if op == "in":
            return {"fact": f, "op": op, "value": rng.sample(pool, 2)}
        return {"fact": f, "op": op, "value": rng.choice(pool)}

    def tree(d=0):
        r = rng.random()
        if d < 2 and r < 0.25:
            return {"all": [tree(d + 1) for _ in range(2)]}
        if d < 2 and r < 0.45:
            return {"any": [tree(d + 1) for _ in range(2)]}
        if d < 2 and r < 0.55:
            return {"not": tree(d + 1)}
        return leaf()

    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE r (entry_facts TEXT)")
    rows = []
    for _ in range(60):
        facts = {k: v for k in values if (v := rng.choice(values[k])) is not None}
        rows.append(facts)
        db.execute("INSERT INTO r VALUES (?)", (json.dumps({"facts": facts}),))
    for _ in range(300):
        cond = tree()
        sql, params = C.to_sql(cond, "entry_facts")
        got = [bool(x[0]) for x in db.execute(f"SELECT {sql} FROM r", params)]
        want = [C.evaluate(cond, f) is True for f in rows]
        assert got == want, cond


def test_null_zero_empty_and_hostile_values():
    import json
    import sqlite3
    from aelio import conditions as C
    eq_true = {"fact": "budget_known", "op": "eq", "value": True}
    ne_true = {"fact": "budget_known", "op": "ne", "value": True}
    unknown = {"fact": "budget_known", "op": "known", "value": False}
    assert C.evaluate(eq_true, {"budget_known": None}) is None
    assert C.evaluate(ne_true, {"budget_known": None}) is None
    assert C.evaluate(unknown, {"budget_known": None}) is True
    num = {"n": "number"}
    assert C.evaluate({"fact": "n", "op": "eq", "value": 0}, {"n": 0}, schema=num) is True
    assert C.evaluate({"fact": "n", "op": "eq", "value": 0}, {"n": False}, schema=num) is None
    assert C.evaluate({"fact": "n", "op": "gt", "value": -1}, {"n": 0}, schema=num) is True
    assert C.evaluate({"fact": "n", "op": "eq", "value": 0}, {"n": "0"}, schema=num) is None
    empty = {"fact": "locale", "op": "eq", "value": ""}
    assert C.evaluate(empty, {"locale": ""}) is True
    assert C.evaluate(empty, {}) is None
    assert C.evaluate({"fact": "locale", "op": "ne", "value": "en-US"}, {"locale": ""}) is True
    with pytest.raises(C.ConditionError):
        C.parse("locale=")

    hostile = "en' OR 1=1--"
    cond = C.parse(f"locale={hostile}")
    assert cond == {"fact": "locale", "op": "eq", "value": hostile}
    sql, params = C.to_sql(cond, "entry_facts")
    assert hostile not in sql and hostile in params
    rows = [{"locale": "en-US"}, {"locale": hostile}, {"budget_known": None}, {"locale": ""}, {}]
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE r (entry_facts TEXT)")
    for f in rows:
        db.execute("INSERT INTO r VALUES (?)", (json.dumps({"facts": f}),))
    for c in (cond, eq_true, ne_true, unknown, empty):
        s, p = C.to_sql(c, "entry_facts")
        got = [bool(x[0]) for x in db.execute(f"SELECT {s} FROM r", p)]
        assert got == [C.evaluate(c, f) is True for f in rows], c
    assert db.execute("SELECT COUNT(*) FROM r").fetchone()[0] == len(rows)


def test_unknown_negation_and_intersections(svc):
    assert _total(svc, "budget_known!=true") == 0
    assert _total(svc, "budget_known=unknown") == 0
    assert _total(svc, "budget_known!=unknown") == 1
    assert _total(svc, "locale!=fr-FR") == 1
    assert _total(svc, "budget_known=true,locale=en-US") == 1
    assert _total(svc, "budget_known=true,locale=fr-FR") == 0
    assert _total(svc, "budget_known=true", family="product_recommendation") == 1
    assert _total(svc, "budget_known=true", family="order_support") == 0
    assert _total(svc, "budget_known=true", deployment="no-such-deployment") == 0


def test_api_rejects_invalid_conditions_with_field_errors(tmp_path):
    from fastapi.testclient import TestClient
    from aelio.app import create_app
    app = create_app(str(tmp_path / "ws"), demo=True, latency_scale=0.0, job_workers=1)
    with TestClient(app) as c:
        r = c.get("/api/v1/runs", params={"condition": "budget_known=1"})
        assert r.status_code == 422, r.text
        body = r.json()
        assert "condition" in str(body["error"]).lower()
        assert c.get("/api/v1/runs", params={"condition": "budget_known=true"}).status_code \
            == 200
