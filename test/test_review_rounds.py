"""Unit tests for the review-round scripts: a later round's blocking list only shrinks."""

from __future__ import annotations

import importlib.util
import io
import json
import re
import sys
from contextlib import redirect_stdout
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest import mock

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / ".github" / "scripts"
PROMPTS = ROOT / ".github" / "review-prompts"
SCRIPT = SCRIPTS / "review_rounds.py"
MARKER = "<!-- codex-ai-review -->"
OLD_HEAD = "a" * 40
FORK = "c" * 40
HEAD = "b" * 40


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("review_rounds", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


rr = _load()


def _patch(*hunks: tuple[int, list[str]], path: str = "src/a.py") -> str:
    """A one-file patch; each hunk is its first new line number and its body lines."""
    out = [f"diff --git a/{path} b/{path}", "index 1..2 100644", f"--- a/{path}", f"+++ b/{path}"]
    for start, body in hunks:
        out.append(f"@@ -{start},9 +{start},9 @@")
        out += body
    return "\n".join(out) + "\n"


def _item(
    where: str, title: str, anchor: str = "defect", outcome: str = "the second save is lost"
) -> str:
    return (
        f"BLOCKING -- {where} -- {title}\n"
        f"Trigger: the user saves twice\nOutcome: {outcome}\nAnchor: {anchor}\n"
    )


def _review(*items: str) -> str:
    end = f"[GPT-REVIEWED] {HEAD}\n" + (f"[BLOCK-MERGE] {HEAD}\n" if items else "")
    return ("\n".join(items) if items else "No findings.\n") + "\n" + end


def run_rounds(*args: str, stdin: str = "") -> str:
    """One command of the script for the GPT lane, in this process; returns what it prints."""
    out = io.StringIO()
    with mock.patch.object(sys, "stdin", io.StringIO(stdin)), redirect_stdout(out):
        assert rr.main([args[0], "--lane", "gpt", *args[1:]]) == 0
    return out.getvalue()


class Lane:
    """One pull request's lane: runs the commands the workflow runs, in its order."""

    def __init__(self, tmp_path: Path) -> None:
        self.dir = tmp_path
        self.out = tmp_path / "round"
        self.out.mkdir()
        self.comments = tmp_path / "comments.json"
        self.comments.write_text("[]", encoding="utf-8")
        self.old = ""
        self.shown = ""

    def plan(
        self, patch: str, head: str = HEAD, intent: str = "title", delta: str | None = None
    ) -> dict[str, str]:
        """*delta* is what git says the author changed; ``FIX`` when the patch is another one."""
        if delta is None:
            delta = "" if patch == self.old else FIX
        for stale in self.out.iterdir():
            stale.unlink()
        self.current, self.head = patch, head
        (self.dir / "new.patch").write_bytes(patch.encode())
        (self.dir / "delta.patch").write_bytes(delta.encode())
        (self.dir / "intent.txt").write_text(intent, encoding="utf-8")
        text = run_rounds(
            *("plan", "--marker", MARKER, "--comments", str(self.comments), "--head", head),
            *("--fork", FORK, "--patch", str(self.dir / "new.patch"), "--out", str(self.out)),
            *("--delta", str(self.dir / "delta.patch") if self.old else ""),
            *("--intent", str(self.dir / "intent.txt")),
        )
        return dict(line.split("=", 1) for line in text.splitlines())

    def finish(self, review: str, outcome: str = "", cleared: str = "") -> str:
        """Classify, record and post; returns the review text the gate then reads."""
        path = self.dir / "review.md"
        path.write_text(review, encoding="utf-8")
        run_rounds("classify", "--review", str(path), "--out", str(self.out))
        text = path.read_text(encoding="utf-8")
        outcome = outcome or ("blocked" if "[BLOCK-MERGE]" in text else "clear")
        line = self.record(outcome, cleared)
        self.shown = run_rounds("footer", "--out", str(self.out), stdin=line)
        self.old = self.current
        return text

    def release(self, patch: str, *cases: tuple[str, str], **plan: Any) -> str:
        """A run whose findings, ``(place, title)``, the adjudicator all released as extreme."""
        self.plan(patch, **plan)
        rows = [f"FLAG F{n} {at} -- {what} is extreme\n" for n, (at, what) in enumerate(cases, 1)]
        (self.out / "released.md").write_text("".join(rows), encoding="utf-8")
        found = [_item(at, what, "backend-security-controls") for at, what in cases]
        self.finish(_review(*found), "cleared" if cases else "clear")
        return self.shown

    def record(self, outcome: str, cleared: str = "") -> str:
        line = run_rounds(
            *("record", "--marker", MARKER, "--comments", str(self.comments)),
            *("--head", self.head, "--review", str(self.dir / "review.md")),
            *("--out", str(self.out), "--outcome", outcome, "--cleared", cleared),
        )
        self.post(f"{MARKER}\n{line}## GPT 6.2 Review\n")
        return line

    def post(self, body: str, login: str = "github-actions[bot]") -> None:
        page = [{"user": {"login": login}, "body": body}]
        self.comments.write_text(json.dumps([page]), encoding="utf-8")

    @property
    def state(self) -> dict[str, Any]:
        found = rr.read_state(rr._load_comments(str(self.comments)), MARKER, "gpt")
        assert found is not None
        return found


V1 = _patch((10, ["+one", "+two"]), (200, ["+far"]))
V2 = _patch((10, ["+one", "+two fixed"]), (200, ["+far"]))
FIX = _patch((10, [" one", "-two", "+two fixed"]))


@pytest.fixture
def lane(tmp_path: Path) -> Lane:
    return Lane(tmp_path)


def _blocked_first_round(lane: Lane) -> None:
    assert lane.plan(V1, OLD_HEAD)["mode"] == "first"
    lane.finish(_review(_item("src/a.py:11", "the second save is dropped")))


class TestTheListOnlyShrinks:
    def test_first_review_sets_the_list_and_reads_wide(self, lane: Lane) -> None:
        plan = lane.plan(V1, OLD_HEAD)
        assert (plan["mode"], plan["wide"]) == ("first", "true")
        text = lane.finish(_review(_item("src/a.py:200", "far line loses data")))
        assert "[BLOCK-MERGE]" in text
        assert [i["id"] for i in lane.state["open"]] == ["R1-1"]

    def test_new_item_on_unchanged_code_moves_to_later_and_stops_blocking(self, lane: Lane) -> None:
        _blocked_first_round(lane)
        assert lane.plan(V2)["mode"] == "delta"
        text = lane.finish(_review(_item("src/a.py:200", "far line loses a row")))
        assert "[BLOCK-MERGE]" not in text and "BLOCKING" not in text
        assert f"[GPT-REVIEWED] {HEAD}" in text
        assert "- LATER src/a.py:200 -- far line loses a row" in lane.shown
        assert lane.state["open"] == []

    def test_a_later_item_shows_its_path_as_written(self, lane: Lane) -> None:
        _blocked_first_round(lane)
        lane.plan(V2.replace("src/a.py", ".x/a.py"), delta=FIX.replace("src/a.py", ".x/a.py"))
        lane.finish(_review(_item("`.x/a.py:200`", "far line loses a row")))
        assert "- LATER `.x/a.py:200` -- far line loses a row" in lane.shown

    def test_new_item_on_changed_code_blocks(self, lane: Lane) -> None:
        _blocked_first_round(lane)
        lane.plan(V2)
        text = lane.finish(_review(_item("src/a.py:12", "the fix drops the first save")))
        assert "[BLOCK-MERGE]" in text
        assert [i["id"] for i in lane.state["open"]] == ["R2-1"]

    @pytest.mark.parametrize(
        "anchor", ["residual/crash-data-loss-corruption", "backend-security-controls"]
    )
    def test_sensitive_item_on_unchanged_code_still_blocks(self, lane: Lane, anchor: str) -> None:
        _blocked_first_round(lane)
        lane.plan(V2)
        text = lane.finish(_review(_item("src/a.py:200", "far line leaks a key", anchor)))
        assert "[BLOCK-MERGE]" in text

    def test_a_dangerous_outcome_blocks_under_any_anchor(self, lane: Lane) -> None:
        _blocked_first_round(lane)
        lane.plan(V2)
        found = _item("src/a.py:200", "far write", "persist-before-you-publish", "data loss")
        assert "[BLOCK-MERGE]" in lane.finish(_review(found))

    @pytest.mark.parametrize("workflow", ["codex-review.yml", "fork-gpt-review.yml"])
    def test_the_dangerous_items_are_the_ones_the_adjudication_fence_withholds(
        self, workflow: str
    ) -> None:
        text = (ROOT / ".github" / "workflows" / workflow).read_text(encoding="utf-8")
        words = re.search(r"^ +SECURITY_RE: (.+)$", text, re.M)
        chain = re.search(r"^ +CHAIN_RE: (.+)$", text, re.M)
        anchors = re.search(r'"\$SECURITY_RE\|([^"]+)"', text)
        assert words and chain and anchors
        assert rr.FENCE_WORDS == yaml.safe_load(words.group(1))
        assert rr.FENCE_CHAIN == yaml.safe_load(chain.group(1)).replace("[[:space:]]", r"\s")
        assert rr.FENCE_ANCHORS == anchors.group(1)

    @pytest.mark.parametrize("label", ["trigger", "**TRIGGER"])
    def test_the_fence_reads_a_label_in_any_case(self, lane: Lane, label: str) -> None:
        """The check that a block states its consequence accepts one in any case too."""
        _blocked_first_round(lane)
        lane.plan(V2)
        found = _item("src/a.py:200", "far line loses a row", "residual/crash-data-loss-corruption")
        found = found.replace("Trigger", label).replace("Outcome", "outcome")
        assert "[BLOCK-MERGE]" in lane.finish(_review(found))

    def test_every_later_comment_says_what_was_released_at_which_commit(self, lane: Lane) -> None:
        full, clock = ("src/a.py:11", "a full disk"), ("Dockerfile:7", "a clock that runs back")
        first = f"- {OLD_HEAD[:11]}, `Dockerfile:7`: a clock that runs back is extreme"
        assert first in lane.release(V1, full, clock, head=OLD_HEAD)
        same = lane.release(V1)
        assert "the author changed nothing since" in same and same.count("is extreme") == 2
        more = lane.release(V2, ("src/a.py:12", "a dead disk"), intent="another goal")
        assert f"- {HEAD[:11]}, `src/a.py:12`: a dead disk" in more and first in more
        again = lane.release(V1, ("src/a.py:14", "a slow disk"), delta=FIX)
        assert "a slow disk" in again and "a dead disk" in again and first in again
        (lane.out / "plan.json").unlink()
        override = run_rounds("footer", "--out", str(lane.out), stdin=lane.record("override"))
        assert first in override and "_Review round" not in override

    def test_open_item_keeps_blocking_on_a_push_that_does_not_touch_it(self, lane: Lane) -> None:
        lane.plan(V1, OLD_HEAD)
        lane.finish(_review(_item("src/a.py:200", "far line loses a row")))
        lane.plan(V2)
        assert "[R1-1]" in (lane.out / "open.md").read_text(encoding="utf-8")
        text = lane.finish(_review(_item("src/a.py:203", "[R1-1] far line loses a row")))
        assert "[BLOCK-MERGE]" in text
        assert [i["id"] for i in lane.state["open"]] == ["R1-1"]

    @pytest.mark.parametrize(
        ("told", "other"),
        [
            (("src/a.py:200", "[R1-1] export skips page 1"), (200, "export skips page 1 of 2")),
            (("src/a.py:204", "export skips page 1"), (200, "export skips the last page")),
            (("src/a.py:204", "export skips page 1"), (200, "export skips page 2")),
            (("src/a.py:204", "export skips page 1"), (200, "page 1 skips export")),
            (("src/a.py:204", "export skips page 1"), (200, "export skips page -1")),
            (("`src/a.py:204`", "export skips page 1"), (200, "export skips page 2")),
        ],
        ids=["id", "closer-title", "number", "word-order", "sign", "markup"],
    )
    @pytest.mark.parametrize("turn", [1, -1])
    def test_an_open_item_vouches_for_one_item_only(
        self, lane: Lane, told: tuple[str, str], other: tuple[int, str], turn: int
    ) -> None:
        lane.plan(V1, OLD_HEAD)
        lane.finish(_review(_item("src/a.py:200", "export skips page 1")))
        lane.plan(V2)
        text = lane.finish(
            _review(*[_item(*told), _item(f"src/a.py:{other[0]}", other[1])][::turn])
        )
        assert f"{told[0]} -- {told[1]}\n" in text and "[BLOCK-MERGE]" in text
        assert f"- LATER src/a.py:{other[0]} -- {other[1]}" in lane.shown

    @pytest.mark.parametrize(
        "title",
        [
            "BLOCKING -- src/a.py:2 -- -v drops *.py",
            "BLOCKING -- `src/a.py:14` -- [R2-1] -v drops *.py",
            "**BLOCKING — src/a.py:2 — -v drops *.py**",
            "- **BLOCKING: `src/a.py`: -v  drops *.py**",
            "BLOCKING -- -v drops *.py src/a.py:14",
        ],
    )
    def test_the_claim_of_a_title_is_read_without_its_frame(self, title: str) -> None:
        assert rr.title_text({"title": title}) == "-v drops *.py"

    @pytest.mark.parametrize(
        "title",
        [
            "**BLOCKING — src/a.py:{}** (origin: validation)",
            "**BLOCKING — src/a.py:{} (origin: validation)**",
            "BLOCKING -- `src/a.py:{}` **(origin: validation)**",
        ],
    )
    def test_the_mark_of_an_added_finding_is_no_claim(self, title: str) -> None:
        """Two findings that validation added in one file read as one, whatever they said."""
        told = [
            rr.split_findings(f"{title.format(line)}\nTrigger: {trigger}\nAnchor: defect")[1][0]
            for line, trigger in ((5, "two saves race"), (300, "an empty name arrives"))
        ]
        assert [rr.title_text(item) for item in told] == ["two saves race", "an empty name arrives"]
        assert not rr.same_item(*told)

    @pytest.mark.parametrize("claim", ["it skips `__init__`", "it rejects refs/heads/*"])
    def test_the_mark_is_shown_and_the_claim_stays_whole(self, claim: str) -> None:
        title = f"BLOCKING -- src/a.py:5 -- {claim} (origin: validation)"
        found = rr.split_findings(f"{title}\nAnchor: defect")[1]
        assert found[0]["title"] == title and rr.title_text(found[0]) == claim

    def test_a_long_path_does_not_make_two_claims_alike_or_different(self) -> None:
        place = "src/client/vendors/github/errors.py:10"
        told = {"title": f"BLOCKING: {place}: Retry on HTTP 401"}
        again = {"title": f"BLOCKING -- `{place}` -- Retry on HTTP 401"}
        assert rr.title_match(told, again) == 1.0
        assert 0 < rr.title_match(told, {"title": f"BLOCKING: {place}: Retry on HTTP 403"}) < 1
        assert rr.title_match(told, {"title": f"BLOCKING: {place}: Rows are lost"}) == 0

    def test_only_the_moved_item_leaves_a_mixed_review(self, lane: Lane) -> None:
        _blocked_first_round(lane)
        lane.plan(V2)
        text = lane.finish(
            _review(
                _item("src/a.py:200", "far line loses a row"),
                _item("src/a.py:12", "the fix drops the first save"),
            )
        )
        assert "far line" not in text and "drops the first save" in text
        assert text.count("Trigger:") == 1 and "[BLOCK-MERGE]" in text

    def test_a_shortened_path_still_names_the_changed_file(self, lane: Lane) -> None:
        _blocked_first_round(lane)
        lane.plan(V2)
        assert "[BLOCK-MERGE]" in lane.finish(_review(_item("a.py:12", "the fix loses a save")))

    def test_an_open_item_named_by_a_shortened_path_stays_open(self, lane: Lane) -> None:
        lane.plan(V1, OLD_HEAD)
        lane.finish(_review(_item("src/a.py:200", "far line loses a row")))
        lane.plan(V2)
        text = lane.finish(_review(_item("a.py:200", "far line loses a row")))
        assert "[BLOCK-MERGE]" in text and [i["id"] for i in lane.state["open"]] == ["R1-1"]

    def test_a_path_that_starts_with_a_dot_is_read_whole(self, lane: Lane) -> None:
        where = ".github/workflows/ci.yml"
        fix = FIX.replace("src/a.py", where)
        for text, head in ((V1, OLD_HEAD), (V2, HEAD)):
            lane.plan(text.replace("src/a.py", where), head, delta=fix)
            shown = lane.finish(_review(_item(f"{where}:11", "the second save is dropped")))
            assert "[BLOCK-MERGE]" in shown
            lane.record("clear")
        assert rr.split_findings(shown)[1][0]["file"] == where

    @pytest.mark.parametrize("where", ["src/reader.py:5", "src/a.py:120"])
    def test_an_item_outside_the_patch_is_not_assumed_old(self, lane: Lane, where: str) -> None:
        _blocked_first_round(lane)
        lane.plan(V2)
        found = _review(_item(where, "a reader does not know the new value"))
        assert "[BLOCK-MERGE]" in lane.finish(found)

    def test_item_without_a_path_is_not_assumed_old(self, lane: Lane) -> None:
        _blocked_first_round(lane)
        lane.plan(V2)
        item = "BLOCKING -- the description promises a retry\nTrigger: x\nOutcome: y\n"
        assert "[BLOCK-MERGE]" in lane.finish(_review(item))

    def test_two_items_with_one_title_keep_two_ids(self, lane: Lane) -> None:
        items = [_item(f"src/a.py:{n}", "the last page is dropped") for n in (11, 200)]
        lane.plan(V1, OLD_HEAD)
        lane.finish(_review(*items))
        lane.plan(V2)
        lane.finish(_review(*reversed(items)))
        assert [(i["id"], i["line"]) for i in lane.state["open"]] == [("R1-2", 200), ("R1-1", 11)]

    def test_an_item_in_a_passing_review_is_not_left_open(self, lane: Lane) -> None:
        lane.plan(V1, OLD_HEAD)
        lane.finish(_review(_item("src/a.py:11", "no outcome given")), outcome="clear")
        assert lane.state["open"] == [] and lane.plan(V1)["mode"] == "carry"


class TestRebasesAndReruns:
    def test_a_rebase_with_nothing_open_carries_over(self, lane: Lane) -> None:
        lane.plan(V1, OLD_HEAD)
        lane.finish(_review())
        moved = V1.replace("@@ -10,9 +10,9", "@@ -50,9 +50,9").replace("index 1..2", "index 3..4")
        assert lane.plan(moved, delta="")["mode"] == "carry"
        text = run_rounds("carry", "--head", HEAD, "--out", str(lane.out))
        assert text.startswith("No findings.") and f"[GPT-REVIEWED] {HEAD}" in text
        lane.finish(text)
        assert lane.state["head"] == HEAD and lane.state["round"] == 1, "a carry is no review"

    def test_a_rebase_with_an_open_item_settles_it(self, lane: Lane) -> None:
        _blocked_first_round(lane)
        assert lane.plan(V1)["mode"] == "delta"

    def test_a_new_goal_is_read_in_full_and_a_new_approach_text_is_not(self, lane: Lane) -> None:
        lane.plan(V1, OLD_HEAD, intent="title\n\n## Problem\n\nA row is lost.\n")
        lane.finish(_review())
        told = "title\n\n## Problem\n\nA row is lost.\n\n## What changed\n\nOne more fix.\n"
        assert lane.plan(V1, intent=told)["mode"] == "carry"
        assert lane.plan(V1, intent=told.replace("A row", "Every row"))["mode"] == "first"

    def test_a_new_goal_waits_until_the_list_is_empty(self, lane: Lane) -> None:
        _blocked_first_round(lane)
        assert lane.plan(V2, intent="another goal")["mode"] == "delta"
        lane.finish(_review())
        assert lane.plan(V2, intent="another goal")["mode"] == "first"

    def test_a_block_with_no_list_item_is_not_remembered_as_clean(self, lane: Lane) -> None:
        lane.plan(V1, OLD_HEAD)
        lane.finish(f"Something is wrong.\n[GPT-REVIEWED] {HEAD}\n[BLOCK-MERGE] {HEAD}\n")
        assert lane.plan(V1)["mode"] == "first"

    def test_a_run_without_a_verdict_keeps_the_memory(self, lane: Lane) -> None:
        _blocked_first_round(lane)
        before = lane.state
        lane.plan(V2)
        lane.record("none")
        assert lane.state == before

    def test_a_large_push_is_read_wide(self, lane: Lane) -> None:
        _blocked_first_round(lane)
        big = _patch((200, [f"+new {n}" for n in range(400)]))
        plan = lane.plan(V1 + big, delta=big)
        assert (plan["mode"], plan["wide"]) == ("delta", "true")
        assert lane.plan(V2)["wide"] == "false"

    def test_an_unreadable_earlier_patch_means_a_first_review(self, lane: Lane) -> None:
        _blocked_first_round(lane)
        lane.old = ""
        assert lane.plan(V2)["mode"] == "first"


class TestRulings:
    def test_an_override_closes_the_open_items(self, lane: Lane) -> None:
        _blocked_first_round(lane)
        lane.record("override")
        assert lane.state["open"] == []
        assert [i["id"] for i in lane.state["ruled"]] == ["R1-1"]
        assert lane.state["head"] == OLD_HEAD

    def test_an_override_of_another_head_leaves_the_list_open(self, lane: Lane) -> None:
        _blocked_first_round(lane)
        lane.plan(V2)
        lane.record("override")
        assert [i["id"] for i in lane.state["open"]] == ["R1-1"]

    def test_a_downgraded_item_does_not_stay_open(self, lane: Lane) -> None:
        lane.plan(V1, OLD_HEAD)
        lane.finish(
            _review(_item("src/a.py:11", "first one"), _item("src/a.py:200", "another thing")),
            cleared="F2",
        )
        assert [i["line"] for i in lane.state["open"]] == [11]
        assert [i["line"] for i in lane.state["ruled"]] == [200]


class TestTheMemoryLine:
    def _line(self, lane: Lane) -> str:
        _blocked_first_round(lane)
        return rr._load_comments(str(lane.comments))[0]["body"].split("\n")[1]

    def test_only_the_bot_is_trusted(self, lane: Lane) -> None:
        line = self._line(lane)
        lane.post(f"{MARKER}\n{line}\n", login="someone")
        assert lane.plan(V2)["mode"] == "first"

    def test_only_the_second_line_is_read(self, lane: Lane) -> None:
        line = self._line(lane)
        lane.post(f"{MARKER}\n## GPT 6.2 Review\n{line}\n")
        assert lane.plan(V2)["mode"] == "first"

    def test_another_lanes_line_is_not_read(self, lane: Lane) -> None:
        line = self._line(lane).replace("lane=gpt", "lane=opus")
        lane.post(f"{MARKER}\n{line}\n")
        assert lane.plan(V2)["mode"] == "first"

    @pytest.mark.parametrize("data", ["", "AAAA", "not base64 !"])
    def test_a_broken_line_is_no_memory(self, data: str) -> None:
        assert rr.decode_state(f"<!-- ai-review-round v=1 lane=gpt data={data} -->", "gpt") is None

    def test_a_long_list_still_fits_the_comment(self) -> None:
        import random

        noise = random.Random(7)
        items = [
            {"id": f"R1-{n}", "file": f"src/{n}.py", "line": n, "anchor": "defect"}
            | {"title": f"item {n} " + "%x" % noise.getrandbits(400)}
            | {"text": "%x" % noise.getrandbits(6000)}
            for n in range(40)
        ]
        state = {
            "round": 3,
            "head": HEAD,
            "fork": FORK,
            "open": items,
            "later": items,
            "ruled": items,
            "extreme": [[HEAD, "src/a.py:1", items[0]["text"][:900]]],
        }
        line = rr.encode_state("gpt", state)
        assert len(line) <= rr.MAX_STATE_CHARS
        back = rr.decode_state(line, "gpt")
        assert back and [i["id"] for i in back["open"]] == [i["id"] for i in items]
        assert back["extreme"] == state["extreme"], "other detail goes first"
        state["extreme"] = [[HEAD, f"src/{n}.py:1", i["text"]] for n, i in enumerate(items)]
        back = rr.decode_state(rr.encode_state("gpt", state), "gpt")
        assert back and len(back["extreme"]) == len(items)
        assert all(why.endswith(" [cut to fit]") for *_, why in back["extreme"])


class TestTheRoundLimit:
    @pytest.fixture
    def late(self, lane: Lane) -> Lane:
        """A lane with one open item, about to finish the round after the last one."""
        for number in range(1, rr.ROUND_LIMIT + 1):
            lane.plan(V1.replace("+one", f"+one {number}"), f"{number}" * 40)
            lane.finish(_review(_item("src/a.py:11", "the second save is dropped")))
        assert lane.state["round"] == lane.state["reviews"] == rr.ROUND_LIMIT
        return lane

    def test_an_ordinary_item_no_longer_blocks(self, late: Lane) -> None:
        more = _patch((3, ["+more"]), path="src/new.py")
        late.plan(V1 + more, delta=FIX + more)
        still, new = _item("src/a.py:11", "[R1-1] still open"), _item("src/new.py:3", "a row")
        assert "[BLOCK-MERGE]" not in late.finish(_review(still, new))
        assert f"after round {rr.ROUND_LIMIT}" in late.shown and late.shown.count("- LATER") == 2

    def test_every_item_this_run_moved_is_shown(self, late: Lane) -> None:
        late.plan(V2)
        moved = [_item("src/a.py:12", f"row {chr(65 + n) * 5} is lost") for n in range(45)]
        assert "[BLOCK-MERGE]" not in late.finish(_review(*moved))
        assert all(f"row {chr(65 + n) * 5} is lost" in late.shown for n in range(45))
        late.plan(V1, OLD_HEAD)
        late.finish(f"No findings.\n[GPT-REVIEWED] {OLD_HEAD}\n")
        assert late.shown.count("- LATER") == rr.LATER_SHOWN, "the older ones are cut"

    def test_a_crash_loop_blocks_in_any_round(self, late: Lane) -> None:
        late.plan(V2)
        found = _item("src/a.py:12", "the loop waits", "persist-before-you-publish", "a crash loop")
        assert "[BLOCK-MERGE]" in late.finish(_review(found))

    def test_a_memory_line_that_counted_carried_verdicts_starts_at_one(self, late: Lane) -> None:
        old = {k: v for k, v in late.state.items() if k != "reviews"}
        late.post(f"{MARKER}\n{rr.encode_state('gpt', old)}\n## GPT 6.2 Review\n")
        late.plan(V2)
        late.finish(_review(), "none")
        assert "_Review round 1:" in late.shown, "a run without a verdict keeps the line"
        late.plan(V2, delta=FIX)
        found = _item("src/a.py:12", "export skips page 1")
        assert "[BLOCK-MERGE]" in late.finish(_review(found))
        assert "_Review round 2:" in late.shown
        assert [i["id"] for i in late.state["open"]] == [f"R{rr.ROUND_LIMIT + 1}-1"]

    def test_an_open_item_whose_file_the_author_left_alone_still_blocks(self, late: Lane) -> None:
        more = _patch((3, ["+more"]), path="src/new.py")
        late.plan(late.old + more, delta=more)
        text = late.finish(_review(_item("src/a.py:11", "[R1-1] the second save is dropped")))
        assert "[BLOCK-MERGE]" in text

    def test_a_dangerous_item_blocks_in_any_round(self, late: Lane) -> None:
        late.plan(V2)
        text = late.finish(_review(_item("src/a.py:11", "a key leaks", "residual/security")))
        assert "[BLOCK-MERGE]" in text


class TestWhenABlockingRuleIsWeighed:
    def _line(self, lane: Lane) -> str:
        return run_rounds("weigh", "--out", str(lane.out))

    def test_the_flag_decides_until_the_third_review(self, lane: Lane) -> None:
        lines = []
        for number in range(1, rr.WEIGH_RULES_FROM + 1):
            lane.plan(V1.replace("+one", f"+one {number}"), f"{number}" * 40)
            lines.append(self._line(lane))
            lane.finish(_review(_item("src/a.py:11", "the second save is dropped")))
        assert not any(lines[:-1])
        assert f"RULE FLAGS: WEIGH (review {rr.WEIGH_RULES_FROM} " in lines[-1]

    def test_a_rebase_uses_up_no_review(self, lane: Lane) -> None:
        for number in range(1, rr.WEIGH_RULES_FROM + 3):
            lane.plan(V1, f"{number}" * 40)
            lane.finish(f"No findings.\n[GPT-REVIEWED] {lane.head}\n")
        lane.plan(V2)
        assert self._line(lane) == "", "this is the second review that reads code"

    def test_the_contract_waits_for_the_line_the_script_writes(self) -> None:
        contract = (PROMPTS / "gpt-block-adjudication.md").read_text(encoding="utf-8")
        assert "`RULE FLAGS: WEIGH`" in contract
        assert "reason=security-class" in contract.partition("RULE FLAGS: WEIGH")[2]


class TestThePlacesInAPatch:
    def test_each_line_is_placed_in_the_new_file(self) -> None:
        patch = _patch((10, [" a", "+b", "-c", " d", "-e"]), (90, ["+f"]))
        assert rr.changed_lines(patch) == {"src/a.py": [11, 12, 13, 90]}

    def test_a_removed_line_that_reads_like_a_header_is_a_line(self) -> None:
        assert rr.changed_lines(_patch((5, ["--- a/x", "+++ b/y"]))) == {"src/a.py": [5, 5]}

    @pytest.mark.parametrize(
        "body",
        [
            "old mode 100644\nnew mode 100755\n",
            "index 1111..3333 100644\nBinary files a/x.png and b/x.png differ\n",
            "similarity index 100%\nrename from y.png\nrename to x.png\n",
            "deleted file mode 100644\nindex 1..0\n--- a/x.png\n+++ /dev/null\n@@ -1 +0,0 @@\n-a\n",
        ],
        ids=["mode", "binary", "rename", "deleted"],
    )
    def test_a_change_without_a_place_is_somewhere_in_the_file(self, body: str) -> None:
        assert set(rr.changed_lines(f"diff --git a/x.png b/x.png\n{body}")["x.png"]) == {0}


class TestTheWideDiscovery:
    def _staged(self, lane: Lane) -> None:
        lane.plan(V1, OLD_HEAD)
        for name in ("gpt-review-lenses", "gpt-first-review", "gpt-re-review"):
            (lane.out / f"{name}.md").write_bytes((PROMPTS / f"{name}.md").read_bytes())

    def test_four_different_lenses(self, lane: Lane) -> None:
        self._staged(lane)
        asks = {
            run_rounds("lens", "--out", str(lane.out), "--lens", str(n), "--wave", "1")
            for n in range(1, 5)
        }
        assert len(asks) == 4 and all("DISCOVERY PASS" in ask for ask in asks)

    def test_the_second_wave_sees_what_the_first_found(self, lane: Lane) -> None:
        self._staged(lane)
        (lane.out / "pass-2.md").write_text(_review(_item("src/a.py:1", "t")), encoding="utf-8")
        ask = run_rounds("lens", "--out", str(lane.out), "--lens", "1", "--wave", "2")
        assert "BLOCKING -- src/a.py:1 -- t" in ask and "Trigger:" not in ask

    def test_candidates_are_merged_and_bounded(self, lane: Lane) -> None:
        for n in range(1, 9):
            items = [_item("src/a.py:1", "the same defect again")]
            items += [_item(f"src/{n}{k}.py:1", f"d{n}{k} " + "word " * 900) for k in range(6)]
            (lane.out / f"pass-{n}.md").write_text(_review(*items), encoding="utf-8")
        text = run_rounds("candidates", "--out", str(lane.out))
        assert text.count("the same defect again") == 1
        assert len(text.encode()) < 50_000

    def test_similar_reports_at_one_place_all_reach_falsification(self, lane: Lane) -> None:
        for n, (line, cause) in enumerate(((10, "Retry"), (18, "Shutdown")), 1):
            item = _item(f"src/queue.py:{line}", f"{cause} drops pending writes")
            (lane.out / f"pass-{n}.md").write_text(_review(item), encoding="utf-8")
        text = run_rounds("candidates", "--out", str(lane.out))
        assert "Retry drops" in text and "Shutdown drops" in text

    def test_a_full_prompt_leaves_out_similar_reports_first(self, lane: Lane) -> None:
        for n in range(1, 9):
            items = [
                _item(f"src/a.py:{k}", "one defect many times " + "x" * 1400 + f" {n}{k}")
                for k in range(1, 7)
            ]
            items.append(_item(f"src/only{n}.py:1", f"unique{n}"))
            (lane.out / f"pass-{n}.md").write_text(_review(*items), encoding="utf-8")
        text = run_rounds("candidates", "--out", str(lane.out))
        assert all(f"unique{n}" in text for n in range(1, 9))

    def test_one_title_at_two_places_stays_two_candidates(self, lane: Lane) -> None:
        for n, line in ((1, 10), (2, 200)):
            text = _review(_item(f"src/a.py:{line}", "the last page is dropped"))
            (lane.out / f"pass-{n}.md").write_text(text, encoding="utf-8")
        assert run_rounds("candidates", "--out", str(lane.out)).count("BLOCKING") == 2

    def test_no_candidate_is_said_plainly(self, lane: Lane) -> None:
        (lane.out / "pass-1.md").write_text(_review(), encoding="utf-8")
        assert run_rounds("candidates", "--out", str(lane.out)) == "No findings.\n"

    def test_model_lines_are_folded(self, lane: Lane) -> None:
        used = lane.dir / "used"
        used.write_text("preflight: `m`\npass 1.1: `m`\npass 1.2: `m`\npass 1.3: `n`\n", "utf-8")
        run_rounds("models", "--file", str(used))
        assert used.read_text(encoding="utf-8").splitlines() == [
            "preflight: `m`",
            "pass 1 (2 calls): `m`",
            "pass 1 (1 calls): `n`",
        ]

    def test_the_re_review_prompt_names_the_delta_and_fences_the_items(self, lane: Lane) -> None:
        _blocked_first_round(lane)
        lane.plan(V2)
        for name in ("gpt-first-review", "gpt-re-review"):
            (lane.out / f"{name}.md").write_bytes((PROMPTS / f"{name}.md").read_bytes())
        text = run_rounds("prompt", "--out", str(lane.out), "--delta", "/x/delta.diff")
        assert "`/x/delta.diff`" in text and "__DELTA_FILE__" not in text
        head = json.loads((lane.out / "plan.json").read_text(encoding="utf-8"))["head"]
        assert f"git show {head}:<path>" in text, "a fork's checkout is the base"
        begin, end = text.index("OPEN_BEGIN::"), text.index("OPEN_END::")
        assert "the second save is dropped" in text[begin:end]
