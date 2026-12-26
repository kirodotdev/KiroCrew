"""On the allow side, no tool or server name folds onto another one's ASCII spelling.

A Unicode-wide fold makes a non-ASCII look-alike the same name as the one an
allow or a grant lists: KELVIN SIGN lowers to ``k`` and ``ß`` casefolds to
``ss``. An allow and a grant keep such a character as written and fold every
other one as before (``Ü`` still matches ``ü``); a deny keeps the wide fold, so
a look-alike is still denied.
"""

from __future__ import annotations

from kiro_crew.platform import governance as gov
from kiro_crew.platform.governance_parts.matching import _MATCHERS
from kiro_crew.trust_patterns import canonical_non_shell_trust_key

KELVIN = "\u212a"
SHARP_S = "\u00df"


def _allow(entry: str, matcher: str) -> gov.ScopedRuleset:
    return gov.ScopedRuleset(mode=gov.MODE_ALLOW, allow=(entry,), matcher=matcher)


def _deny(entry: str, matcher: str) -> gov.ScopedRuleset:
    return gov.ScopedRuleset(mode=gov.MODE_DENY, deny=(entry,), matcher=matcher)


# -- bad cases: a look-alike does not share the name --------------------------


def test_kelvin_sign_tool_gets_a_grant_key_of_its_own():
    look_alike = canonical_non_shell_trust_key("github", f"{KELVIN}ill_session")
    assert look_alike != canonical_non_shell_trust_key("github", "kill_session")


def test_sharp_s_tool_is_not_admitted_by_an_ascii_mcp_allow():
    assert not _MATCHERS["mcp"](f"@files/cla{SHARP_S}ify_text", "@files/classify_text")
    assert (
        not _allow("@files/classify_text", "mcp").permits(f"@files/cla{SHARP_S}ify_text").permitted
    )


def test_kelvin_sign_tool_is_not_admitted_by_an_identifier_allow():
    assert not _allow("kill_session", "identifier").permits(f"{KELVIN}ill_session").permitted


# -- legit uses: ASCII case and spaces fold as before; denies stay wide --------


def test_ascii_upper_case_tool_keeps_the_same_grant_key():
    assert canonical_non_shell_trust_key("GitHub", "Kill_Session") == (
        canonical_non_shell_trust_key("github", "kill_session")
    )


def test_ascii_mcp_allow_still_admits_upper_case_spelling():
    assert _allow("@files/classify_text", "mcp").permits("@FILES/Classify_Text").permitted
    assert _allow("@files", "mcp").permits("@FILES/Classify_Text").permitted


def test_identifier_allow_still_admits_upper_case_and_strips_spaces():
    assert _allow("kill_session", "identifier").permits("  KILL_Session ").permitted
    assert _allow(" kill_* ", "identifier").permits("Kill_Session").permitted


def test_a_non_ascii_name_keeps_its_grant_key_and_its_allow():
    # A grant stored on main for ``Ünicode/Tööl`` keys as it did, and an allow of
    # the lower-case spelling still admits the capitalised one.
    assert canonical_non_shell_trust_key("\u00dcnicode", "T\u00d6\u00d6l") == (
        canonical_non_shell_trust_key("\u00fcnicode", "t\u00f6\u00f6l")
    )
    assert _allow("\u00e4rger", "identifier").permits("\u00c4RGER").permitted
    assert _allow("@\u00fcber/t\u00f6\u00f6l", "mcp").permits("@\u00dcBER/T\u00d6\u00d6L").permitted


def test_a_greek_name_keys_as_it_did_on_main():
    # The whole run is lowered together, so a final sigma keys as ``lower()`` keys it.
    name = "\u039f\u0394\u039f\u03a3"
    assert canonical_non_shell_trust_key("s", name) == canonical_non_shell_trust_key(
        "s", name.lower()
    )


def test_mcp_deny_still_refuses_a_sharp_s_look_alike():
    decision = _deny("@files/classify_text", "mcp").permits(f"@files/cla{SHARP_S}ify_text")
    assert not decision.permitted and decision.explicit_deny


def test_mcp_server_deny_still_refuses_a_look_alike_server():
    assert not _deny("@kit", "mcp").permits(f"@{KELVIN}it/run").permitted


def test_identifier_deny_still_refuses_a_kelvin_look_alike():
    assert not _deny("kill_session", "identifier").permits(f"{KELVIN}ill_session").permitted


def test_identifier_deny_still_refuses_upper_case():
    assert not _deny("kill_session", "identifier").permits("KILL_SESSION").permitted


def test_translation_keeps_entries_the_matcher_separates():
    from kiro_crew.platform.enterprise_policy_translate import _DEFAULT_ROW, _key, _sorted_unique

    pair = ["@files/classify_text", f"@files/cla{SHARP_S}ify_text"]
    assert _key(pair[0]) != _key(pair[1])
    assert len(_sorted_unique(pair, _DEFAULT_ROW)) == 2
    assert _key(" Kill_Session ") == _key("kill_session")


def test_a_windows_fold_does_not_turn_a_kept_kelvin_into_k(monkeypatch):
    # ``fnmatch.fnmatch`` lowers both sides again on Windows (``os.path.normcase``).
    import os.path

    monkeypatch.setattr(os.path, "normcase", lambda s: s.lower())
    assert not _allow("kill_session", "identifier").permits(f"{KELVIN}ill_session").permitted
    assert _allow("kill_session", "identifier").permits("KILL_Session").permitted


def test_translation_subtracts_a_deny_the_deny_matcher_reads_wider():
    from kiro_crew.platform.enterprise_policy_translate import (
        _DEFAULT_ROW,
        Managed,
        _without_denied,
    )

    look_alike = f"@files/cla{SHARP_S}ify_text"
    mcp_row = Managed(path=("mcp",), matcher="mcp")
    assert _without_denied([look_alike], ["@files/classify_text"], "mcp", mcp_row) == []
    host_row = Managed(path=("network",), matcher="host")
    assert _without_denied(["example.test."], ["example.test"], "egress", host_row) == []
    # An unrelated allow stays.
    assert _without_denied(["kill_session"], ["other"], "tools", _DEFAULT_ROW) == ["kill_session"]


def test_the_translation_revision_moved_so_cached_copies_are_rebuilt():
    from kiro_crew.platform import enterprise_policy_fetch as epf

    assert epf.TRANSLATION_REVISION != "t7"
