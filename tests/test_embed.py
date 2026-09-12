"""Embedding providers.

No test here touches the network or needs a key: the OpenAI provider is driven
through an injected fake client, and everything else uses the offline embedder.
A test suite that needs a paid API to run is a test suite that stops being run.
"""
import math

import pytest

from aelio.embed import (DEFAULT_OPENAI_MODEL, EmbeddingError, HashingEmbedder,
                         OpenAIEmbedder, cosine, get_embedder, vector_stamp)


# ------------------------------------------------------------ the contract

def test_both_providers_satisfy_the_same_shape():
    for emb in (HashingEmbedder(dim=64), OpenAIEmbedder(client=_FakeClient())):
        assert isinstance(emb.name, str) and isinstance(emb.model, str)
        assert isinstance(emb.dim, int) and emb.dim > 0
        vecs = emb.embed(["hello", "world"])
        assert len(vecs) == 2 and all(len(v) == emb.dim for v in vecs)


def test_every_vector_carries_the_model_that_made_it():
    """Two models in one index produce confident nonsense — every distance is
    valid and every distance is meaningless. The stamp makes that detectable."""
    stamp = vector_stamp(HashingEmbedder(dim=32))
    assert stamp == {"embedder": "hashing", "embed_model": "hashing-32",
                     "embed_dim": 32}


def test_cosine_refuses_to_compare_different_dimensions():
    with pytest.raises(ValueError, match="dimension mismatch"):
        cosine([1.0, 0.0], [1.0, 0.0, 0.0])


# ------------------------------------------------------- offline embedder

def test_hashing_is_deterministic_across_instances():
    a = HashingEmbedder(dim=128).embed(["refund my order"])[0]
    b = HashingEmbedder(dim=128).embed(["refund my order"])[0]
    assert a == b


def test_hashing_vectors_are_normalised():
    (v,) = HashingEmbedder(dim=128).embed(["where is my package"])
    assert math.isclose(math.sqrt(sum(x * x for x in v)), 1.0, rel_tol=1e-9)


def test_hashing_matches_shared_words_and_says_nothing_about_meaning():
    """The limitation, pinned as a test so nobody mistakes it for semantics.

    Stated as a comparison rather than a threshold: the absolute number drifts
    with dimension and with incidental shared words ("my" appears in both
    phrases below), but the ordering is the property that matters — and it is
    the wrong ordering for a search box, which is the whole point.
    """
    emb = HashingEmbedder(dim=256)
    query, paraphrase, reworded = emb.embed([
        "refund my order please",
        "I want my money back",          # same intent, almost no shared words
        "refund my order now",           # same words, trivially reworded
    ])
    assert cosine(query, reworded) > 0.5, "shared words score high"
    assert cosine(query, paraphrase) < cosine(query, reworded) / 2, \
        "a paraphrase scores far lower — lexical overlap is not meaning"


def test_empty_text_does_not_explode():
    (v,) = HashingEmbedder(dim=32).embed([""])
    assert len(v) == 32 and all(x == 0.0 for x in v)


# --------------------------------------------------------- openai provider

class _Item:
    def __init__(self, index, embedding):
        self.index = index
        self.embedding = embedding


class _Resp:
    def __init__(self, data):
        self.data = data


class _Embeddings:
    def __init__(self, parent):
        self.parent = parent

    def create(self, model, input):
        self.parent.calls.append({"model": model, "input": list(input)})
        if self.parent.fail:
            raise RuntimeError("upstream said no")
        n = self.parent.dim
        # Return them out of order on purpose — see the ordering test.
        items = [_Item(i, [float(i)] * n) for i in range(len(input))]
        return _Resp(list(reversed(items)))


class _FakeClient:
    def __init__(self, dim=1536, fail=False):
        self.dim = dim
        self.fail = fail
        self.calls = []
        self.embeddings = _Embeddings(self)


def test_vectors_are_reordered_by_index_not_arrival():
    """The API returns items carrying an `index`. Trusting arrival order is the
    difference between a correct index and one where every vector belongs to
    the wrong message — and it would look completely fine."""
    emb = OpenAIEmbedder(client=_FakeClient(dim=3))
    emb.dim = 3
    vecs = emb.embed(["a", "b", "c"])
    assert vecs == [[0.0] * 3, [1.0] * 3, [2.0] * 3]


def test_batching_splits_large_inputs():
    client = _FakeClient(dim=2)
    emb = OpenAIEmbedder(client=client, batch_size=2)
    emb.dim = 2
    emb.embed(["a", "b", "c", "d", "e"])
    assert [len(c["input"]) for c in client.calls] == [2, 2, 1]


def test_the_configured_model_is_the_one_requested():
    client = _FakeClient(dim=2)
    emb = OpenAIEmbedder(model="text-embedding-3-large", client=client)
    emb.dim = 2
    emb.embed(["x"])
    assert client.calls[0]["model"] == "text-embedding-3-large"
    assert OpenAIEmbedder(client=client).model == DEFAULT_OPENAI_MODEL


def test_known_models_carry_their_published_dimension():
    assert OpenAIEmbedder(model="text-embedding-3-small",
                          client=_FakeClient()).dim == 1536
    assert OpenAIEmbedder(model="text-embedding-3-large",
                          client=_FakeClient()).dim == 3072


def test_empty_input_is_replaced_because_the_api_rejects_it():
    client = _FakeClient(dim=2)
    emb = OpenAIEmbedder(client=client)
    emb.dim = 2
    emb.embed([""])
    assert client.calls[0]["input"] == [" "]


def test_over_long_text_is_truncated_and_counted():
    """Silently embedding half a message is impossible to notice later."""
    client = _FakeClient(dim=2)
    emb = OpenAIEmbedder(client=client)
    emb.dim = 2
    emb.embed(["word " * 40_000])
    assert emb.truncated == 1
    assert len(client.calls[0]["input"][0]) < len("word " * 40_000)


def test_an_upstream_failure_is_actionable_not_a_bare_stack():
    emb = OpenAIEmbedder(client=_FakeClient(fail=True))
    with pytest.raises(EmbeddingError, match="embedding request failed"):
        emb.embed(["x"])


def test_a_missing_key_fails_at_construction_not_mid_batch(monkeypatch):
    """A background worker that dies halfway leaves a silently partial index."""
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(EmbeddingError, match="OPENAI_API_KEY is not set"):
        OpenAIEmbedder()


# ------------------------------------------------------------- selection

def test_the_embedder_is_chosen_explicitly_not_inferred(monkeypatch):
    """Selecting by 'a key happens to be present' turns someone else's export
    into message text leaving the building."""
    monkeypatch.setenv("AELIO_EMBEDDER", "hashing")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-should-be-ignored")
    assert get_embedder().name == "hashing"


def test_openai_is_the_default_selection(monkeypatch):
    monkeypatch.delenv("AELIO_EMBEDDER", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(EmbeddingError, match="OPENAI_API_KEY"):
        get_embedder()


def test_an_unknown_embedder_is_refused_by_name(monkeypatch):
    monkeypatch.setenv("AELIO_EMBEDDER", "word2vec")
    with pytest.raises(EmbeddingError, match="unknown embedder"):
        get_embedder()


# --------------------------------------------------------------- stopwords

def test_a_single_shared_function_word_no_longer_creates_a_false_positive():
    """Measured before this: "refund my money back" scored "where is my
    parcel" at 0.250 — above a genuine refund request — on the strength of the
    word "my" alone."""
    emb = HashingEmbedder(dim=512)
    (q,) = emb.embed(["refund my money back"])
    (wrong,) = emb.embed(["where is my parcel"])
    (right,) = emb.embed(["can I get my money back"])
    assert cosine(q, wrong) == 0.0
    assert cosine(q, right) > 0.5


def test_stopword_removal_does_not_invent_meaning():
    """It removes wrong answers; it cannot add right ones. "money back" still
    scores zero against "refund", and only a real model fixes that."""
    emb = HashingEmbedder(dim=512)
    (a,) = emb.embed(["refund"])
    (b,) = emb.embed(["money back"])
    assert cosine(a, b) == 0.0


def test_a_message_that_is_only_function_words_still_embeds():
    """"are you sure?" is every stopword. Dropping them all would leave the
    zero vector, which matches nothing — so the words are kept in that case
    and the context vector does the disambiguating."""
    emb = HashingEmbedder(dim=256)
    (v,) = emb.embed(["are you sure?"])
    assert any(v), "must not be the zero vector"
    (again,) = emb.embed(["are you sure?"])
    assert v == again
