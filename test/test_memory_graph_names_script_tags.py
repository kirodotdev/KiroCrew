"""A tag written in another script is a word, not a handle
(memory_graph_names.looks_like_handle): the no-vowel test looks for English
vowels, so it must not push a Cyrillic, Greek, kana or Han tag down to a tenth,
while a tag with no letter at all (an emoji, punctuation), and an English handle
shape however it is written, stays pushed down."""

from __future__ import annotations

import json
import unicodedata

from kiro_crew import memory_graph_layout as gl
from kiro_crew import memory_graph_names as names


def test_a_word_of_another_script_is_not_a_handle() -> None:
    # "čtvrť" (Czech) has no letter of [aeiouy] but is a word, as "für" is, and
    # so is the same word with its accents written as marks (NFD).
    words = ("развертывание", "ανάπτυξη", "デプロイ", "部署", "배포", "für", "Größe", "čtvrť")
    for term in words + ("c\u030ctvrt\u030c",):
        assert not names.looks_like_handle(term), term
    # The English shapes, a short all-caps code and a digit in any script, a known
    # name in any script, and a term with no letter at all still read as handles.
    for term in ("pmm", "cr3119", "SDO", "ЦРУ", "версия2", "\U0001f680", "…", "!!!", "«»"):
        assert names.looks_like_handle(term), term
    assert names.looks_like_handle("иван", {"иван"})
    # So does an English handle shape written with a letter of another script in
    # it (a Cyrillic "й" or "м"), in fullwidth letters, or as a lone modifier letter.
    for term in ("pmm\u0439", "pm\u043c", "\uff50\uff4d\uff4d", "\u02bb"):
        assert names.looks_like_handle(term), term
    # An @handle is held to the vowel test whatever its script, as on main, and so
    # is one written with a fullwidth at sign.
    assert names.looks_like_handle("@jürg")
    assert names.looks_like_handle("\uff20jürg")
    assert not names.looks_like_handle("@ray")


def _named(tag: str) -> str:
    """The name the build gives topic 0 of four topics of 20 memories, where 15
    of topic 0's memories carry *tag* and the other 5 carry "staging", each tag
    read the way the build reads a memory's tags (row_tokens)."""
    others = {1: "rebase", 2: "playwright", 3: "billing"}
    tags = {
        f"c{c}r{i}": [(tag if i < 15 else "staging") if c == 0 else others[c]]
        for c in range(4)
        for i in range(20)
    }
    tokens = {r: gl.row_tokens(r, "episode", json.dumps(t)) for r, t in tags.items()}
    nodes = {r: gl.Placed("episode", 0.0, 0.0, int(r[1]), "vector", t) for r, t in tokens.items()}
    clusters = [gl.Cluster(c, 0.0, 0.0, 1.0, 20) for c in range(4)]
    gl._label_clusters(clusters, nodes, gl.usable_tokens(tokens))
    return clusters[0].label or ""


def test_a_topic_is_named_by_the_tag_most_of_its_memories_carry_in_any_script() -> None:
    assert _named("deployment") == "Deployment"
    # On main each of these topics is named "Staging", the tag of a quarter of it.
    assert _named("развертывание") == "Развертывание"
    assert _named("デプロイ") == "デプロイ"
    assert _named("ανάπτυξη") == "Ανάπτυξη"
    assert _named("部署") == "部署"
    assert _named("čtvrť") == "Čtvrť"
    # The same word with its accents written as marks (NFD) names its topic too.
    assert unicodedata.normalize("NFC", _named("c\u030ctvrt\u030c")) == "Čtvrť"
    # A tag with no letter is still no subject, as on main.
    assert _named("\U0001f680") == "Staging"
    assert _named("…") == "Staging"
