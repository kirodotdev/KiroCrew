"""``local_review.py`` briefs each lane on a model the account is served.

A review subagent spawned on a model the account is not served runs on the
account's default instead, and its verdict is read as the pinned model's. So the
script checks each profile pin against the account's model listing, moves an
unserved pin to the first served model in its ``model_tier``, and exits 2 when the
tier has none, refusing only that lane's brief. An operator may name a weaker
served model for such a lane with ``--lane-model``, and its brief then says so.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
import test_prepare_pr_local_review as _lr

PROFILE_MODELS = _lr.PROFILE_MODELS
local_review = _lr.local_review
# The shared repo fixtures, bound under their own names so pytest finds them here.
_parity_repo_template = _lr._parity_repo_template
parity_repo = _lr.parity_repo
no_gh = _lr.no_gh


def test_model_drift_is_reported_not_swallowed():
    notes = local_review._model_note("openai.gpt-9.9-nova", "gpt-5.6-sol")
    assert notes and "MODEL DRIFT" in notes[0]


def test_model_drift_warns_on_a_truncated_local_pin():
    """CI ids gain provider prefixes, never trailing characters - so a prefix-
    tolerant test must still reject a local pin that stops short."""
    assert local_review._model_note("us.anthropic.claude-opus-4-8", "claude-opus-4.8") == []
    assert local_review._model_note("openai.gpt-5.6-sol", "gpt-5.6-sol") == []
    truncated = local_review._model_note("us.anthropic.claude-opus-4-8", "claude-opus-4")
    assert truncated and "MODEL DRIFT" in truncated[0]


@pytest.mark.parametrize(
    ("pin", "tier", "served", "expected", "note"),
    [
        ("gpt-6.1-sol", "gpt-6.x", ["claude-opus-5.5", "gpt-6.1-sol"], "gpt-6.1-sol", None),
        (
            "gpt-6.1-sol",
            "gpt-6.x",
            ["gpt-60-max", "gpt-6.2-astra", "gpt-6.0"],
            "gpt-6.2-astra",
            "MODEL FALLBACK",
        ),
        (
            "claude-opus-5.5",
            "claude-sonnet-5.5",
            ["claude-sonnet-5.5"],
            "claude-sonnet-5.5",
            "MODEL FALLBACK",
        ),
        ("gpt-6.1-sol", "gpt-6.x", None, "gpt-6.1-sol", "SERVED MODEL UNVERIFIED"),
    ],
    ids=["pin-served", "first-in-tier", "exact-tier", "no-listing"],
)
def test_a_lane_runs_on_its_pin_or_the_first_served_model_in_its_tier(
    pin, tier, served, expected, note
):
    model, notes = local_review.resolve_served_model("gpt", pin, tier, served)
    assert model == expected
    if note is None:
        assert notes == []
    else:
        assert len(notes) == 1 and notes[0].startswith(note)
        assert pin in notes[0]


def test_a_tier_with_no_served_model_fails_loudly_naming_what_was_served():
    with pytest.raises(local_review.UnservedModel) as exc:
        local_review.resolve_served_model(
            "gpt", "gpt-6.1-sol", "gpt-6.x", ["claude-opus-5.5", "gpt-5.6-sol"]
        )
    message = str(exc.value)
    for part in ("gpt-6.1-sol", "gpt-6.x", "gpt-5.6-sol"):
        assert part in message


def _listing(monkeypatch, *, rc=0, stdout="", raises=None):
    monkeypatch.setattr(local_review._tool_argv, "resolve", lambda args: (list(args), None))

    def fake_run(argv, **kwargs):
        assert argv[:3] == ["kiro-cli", "chat", "--list-models"]
        assert kwargs["timeout"] == local_review._LIST_MODELS_TIMEOUT_SECS
        if raises is not None:
            raise raises
        return subprocess.CompletedProcess(argv, rc, stdout, "")

    monkeypatch.setattr(local_review.subprocess, "run", fake_run)


def test_the_listing_reads_kiro_cli_ids_in_order_without_auto(monkeypatch):
    rows = [{"model_id": m} for m in ("auto", "claude-opus-5.5", "gpt-5.6-sol")]
    _listing(monkeypatch, stdout=json.dumps({"models": rows + ["junk"]}))
    assert local_review.list_served_models() == ["claude-opus-5.5", "gpt-5.6-sol"]


@pytest.mark.parametrize(
    "kw",
    [
        {"rc": 1},
        {"stdout": "not json"},
        {"stdout": json.dumps({"models": "x"})},
        {"stdout": json.dumps([1])},
        {"raises": subprocess.TimeoutExpired("kiro-cli", 60)},
        {"raises": OSError("gone")},
    ],
    ids=["exit", "bad-json", "bad-shape", "not-an-object", "timeout", "oserror"],
)
def test_an_unreadable_listing_is_none_never_a_guess(monkeypatch, kw):
    _listing(monkeypatch, **kw)
    assert local_review.list_served_models() is None


def test_a_missing_kiro_cli_is_an_unreadable_listing(monkeypatch):
    monkeypatch.setattr(
        local_review._tool_argv, "resolve", lambda args: (None, (127, "", "not found"))
    )
    assert local_review.list_served_models() is None


def _cli(parity_repo, tmp_path, served, *extra):
    return local_review.main(
        [
            "--worktree",
            str(parity_repo),
            "--base",
            "main",
            "--out-dir",
            str(tmp_path / "out"),
            "--stage-dir",
            str(tmp_path / "stage"),
            "--served-models",
            served,
            "--json",
            *extra,
        ]
    )


#: The opus pin and gpt-5.6-sol: no model in the gpt lane's tier.
SERVED_WITHOUT_GPT_TIER = "{},gpt-5.6-sol".format(PROFILE_MODELS["opus"]["model"])


def test_cli_briefs_a_lane_on_the_served_tier_model_and_says_so(parity_repo, tmp_path, capsys):
    capsys.readouterr()
    # The profile pins Astra and names Sol, CI's own fallback, as its tier.
    assert _cli(parity_repo, tmp_path, "claude-opus-5.5,gpt-6.2-sol") == 0
    summary = json.loads(capsys.readouterr().out)
    gpt = next(lane for lane in summary["lanes"] if lane["name"] == "gpt")
    assert gpt["profile_model"] == PROFILE_MODELS["gpt"]["model"]
    assert gpt["local_model"] == "gpt-6.2-sol"
    assert any(w.startswith("MODEL FALLBACK") for w in gpt["warnings"])
    brief = Path(summary["tasks"]["gpt"]).read_text(encoding="utf-8")
    assert "- Model: `gpt-6.2-sol`" in brief
    assert "drop to" not in brief


def test_cli_exits_2_refusing_only_the_lane_with_no_served_model(
    parity_repo, tmp_path, capsys, no_gh
):
    capsys.readouterr()
    assert _cli(parity_repo, tmp_path, SERVED_WITHOUT_GPT_TIER) == local_review.EXIT_ENV
    captured = capsys.readouterr()
    assert PROFILE_MODELS["gpt"]["model"] in captured.err and "gpt-5.6-sol" in captured.err
    assert "--lane-model gpt=MODEL" in captured.err
    summary = json.loads(captured.out)
    assert (
        sorted(summary["tasks"]) == ["design", "opus"] and Path(summary["tasks"]["opus"]).is_file()
    )
    assert len(summary["refused"]) == 1 and PROFILE_MODELS["gpt"]["model"] in summary["refused"][0]
    assert not (tmp_path / "out" / "local-review-gpt.md").exists()


def test_cli_runs_a_lane_on_the_operators_model_and_says_it_is_weaker(
    parity_repo, tmp_path, capsys
):
    capsys.readouterr()
    rc = _cli(parity_repo, tmp_path, SERVED_WITHOUT_GPT_TIER, "--lane-model", "gpt=gpt-5.6-sol")
    assert rc == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["refused"] == []
    lanes = {lane["name"]: lane for lane in summary["lanes"]}
    gpt, opus = lanes["gpt"], lanes["opus"]
    assert gpt["local_model"] == "gpt-5.6-sol" and gpt["model_override"] is True
    assert opus["local_model"] == PROFILE_MODELS["opus"]["model"]
    assert opus["model_override"] is False
    (note,) = [w for w in gpt["warnings"] if w.startswith("MODEL OVERRIDE")]
    for part in ("gpt-5.6-sol", PROFILE_MODELS["gpt"]["model"], gpt["ci_model"], "weaker"):
        assert part in note
    brief = Path(summary["tasks"]["gpt"]).read_text(encoding="utf-8")
    assert "- Model: `gpt-5.6-sol`, the operator's override" in brief
    assert "CI pins `{}`".format(gpt["ci_model"]) in brief
    assert "weaker model than CI's lane runs" in brief


def test_cli_refuses_an_override_the_account_is_not_served(parity_repo, tmp_path, capsys, no_gh):
    capsys.readouterr()
    rc = _cli(parity_repo, tmp_path, SERVED_WITHOUT_GPT_TIER, "--lane-model", "gpt=gpt-9.9-nova")
    assert rc == local_review.EXIT_ENV
    captured = capsys.readouterr()
    assert "gpt-9.9-nova" in captured.err
    assert sorted(json.loads(captured.out)["tasks"]) == ["design", "opus"]


def test_cli_refuses_an_override_for_a_lane_the_profile_lacks(parity_repo, tmp_path, capsys):
    capsys.readouterr()
    rc = _cli(parity_repo, tmp_path, _lr.SERVED_PINS, "--lane-model", "sonnet=gpt-5.6-sol")
    assert rc == local_review.EXIT_ENV
    assert "sonnet" in capsys.readouterr().err
    assert not (tmp_path / "out").exists() or not any((tmp_path / "out").iterdir())


def test_an_override_equal_to_the_pin_is_just_the_pin(parity_repo, tmp_path, capsys):
    capsys.readouterr()
    pin = PROFILE_MODELS["gpt"]["model"]
    assert _cli(parity_repo, tmp_path, _lr.SERVED_PINS, "--lane-model", "gpt=" + pin) == 0
    summary = json.loads(capsys.readouterr().out)
    brief = Path(summary["tasks"]["gpt"]).read_text(encoding="utf-8")
    assert "capacity or throttling" in brief and "drop to `gpt-6.2-sol`" in brief
    gpt = next(lane for lane in summary["lanes"] if lane["name"] == "gpt")
    assert gpt["local_model"] == pin and gpt["model_override"] is False
    assert not any(w.startswith("MODEL OVERRIDE") for w in gpt["warnings"])


def test_an_override_with_no_listing_is_passed_on_and_marked_unverified():
    notes = local_review._models.resolve_lane_override(
        "gpt", "gpt-5.6-sol", "gpt-6.1-sol", "gpt-6.x", "openai.gpt-6.1-sol", None
    )
    assert [note.split(":")[0] for note in notes] == ["MODEL OVERRIDE", "SERVED MODEL UNVERIFIED"]


@pytest.mark.parametrize(
    "values",
    [["gpt"], ["=gpt-5.6-sol"], ["gpt="], ["gpt=gpt-5.6-sol", "gpt=gpt-5"]],
    ids=["no-equals", "no-name", "no-model", "twice"],
)
def test_lane_model_takes_one_name_equals_model_per_lane(values):
    with pytest.raises(SystemExit) as exc:
        local_review.main([arg for value in values for arg in ("--lane-model", value)])
    assert exc.value.code == local_review.EXIT_ENV


def test_lane_model_cannot_be_combined_with_model_inherited():
    with pytest.raises(SystemExit) as exc:
        local_review.main(["--model-inherited", "--lane-model", "gpt=gpt-5.6-sol"])
    assert exc.value.code == local_review.EXIT_ENV


def test_cli_briefs_every_lane_on_the_chats_model_when_the_dispatch_cannot_pin(
    parity_repo, tmp_path, capsys
):
    """An engine sub-agent takes no model, so no pin is checked and none can stop the run."""
    capsys.readouterr()
    args = ["--worktree", str(parity_repo), "--base", "main", "--model-inherited", "--json"]
    args += ["--out-dir", str(tmp_path / "out"), "--stage-dir", str(tmp_path / "stage")]
    assert local_review.main(args) == 0
    summary = json.loads(capsys.readouterr().out)
    for lane in summary["lanes"]:
        assert lane["model_inherited"] is True
        assert any(w.startswith("MODEL INHERITED") for w in lane["warnings"])
        brief = Path(summary["tasks"][lane["name"]]).read_text(encoding="utf-8")
        assert "- Model: the dispatching chat's own" in brief


def test_the_two_model_sources_cannot_be_combined(parity_repo, capsys):
    with pytest.raises(SystemExit):
        local_review.main(["--model-inherited", "--served-models", "gpt-6.1-sol"])
