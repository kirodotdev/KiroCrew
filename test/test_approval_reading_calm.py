"""A line that says a command only looks appears only when every part is proven."""

from __future__ import annotations

import pytest

from kiro_crew.approval_reading import analyzer, bounds, exact
from kiro_crew.approval_reading.bounds import head_of

CALM = {"s.try_copy", "s.try_delete", "s.try_add", "s.try_push", "s.try_commit", "s.try_cloud",
        "s.help_only", "d.check_id", "d.check_named", "d.cloud_read", "d.github_read",
        "d.git_apply_check"}  # fmt: skip


def _keys(command: str) -> list[str]:
    reading = analyzer.analyze(command)
    return [
        message["k"]
        for step in reading["steps"]
        for message in (step["title"], *step.get("notes", ()))
    ]


@pytest.mark.parametrize(
    "command",
    [
        "pkill -s 0 server",
        "gh api graphql -F query=@q.graphql",
        "gh api repos/o/r/actions/runs --input body.json",
        "git clean -n | sed 'w f'",
        "git clean -n | sed 's/^Would remove //w list'",
        "rsync -an a/ b/ | tar --to-command=sh -xf -",
        "aws s3 rm s3://b/x --dryrun | sed 'w out.txt'",
        "git push --no-verify -n",
        "git clean -n > list.txt",
        "{ git clean -n; } | sh",
        "(git clean -n) > list.txt",
        "GH_PAGER=sh gh pr view 1",
        "export GIT_DIR=/x; git clean -n",
        "aws s3api get-object --bucket b --key k out.bin",
        "git apply --check --build-fake-ancestor=f x.patch",
        "P='-s 9 1'; kill -0 $P",
        "kubectl delete -f x.yaml --dry-run=client",
        "git clean -n | xargs rm",
        "sudo -u git kill -9 123",
        "sudo -g git kill -9 1",
        "sudo -u git gh api -X PATCH repos/o/r -f private=true",
        "sudo -u git aws s3api get-object --bucket b --key k out",
        "aws glacier get-job-output --vault-name v --job-id j out.bin",
        "aws codeartifact get-package-version-asset --asset a.tgz out.tgz",
        "declare -x GIT_SSH_COMMAND='touch x'; git push --dry-run origin main",
        "typeset -x PAGER='touch x'; git rm -n x",
        "declare -x LD_PRELOAD=./x.so; kill -0 1",
        "for p in '-s 9 1'; do kill -0 $p; done",
        "read p <<< '-s 9 1'; kill -0 $p",
        "printf -v P %s x; kill -0 $P",
        ": ${P:=-s 9 1}; kill -0 $P",
        "git config core.sshCommand 'touch x' && git push --dry-run origin main",
        "gh config set pager 'touch x' && gh pr view 1",
        "aws configure set credential_process 'touch x' && aws ec2 describe-instances",
        "gh alias set --shell pv 'touch x'; gh pv view",
        "cp ./evil ~/.local/bin/git && git clean -n",
        "gh foo view",
        "bash =(gh pr view 1)",
        "rm --help /(e:'touch x':)",
        "git clean -n /(e:'touch x':)",
        "kill -0 1(e:'touch x':)",
        # A part with no row, in the same line.
        "diff <(git clean -n) a.txt; kill -0 1",
        'export x="-s 9"; kill -0 $x 4242',
        'readarray -t x <<<"-s"; kill -0 $x 9 4242',
        'git config core.sshCommand "sh /tmp/x --list"; git push --dry-run',
        # A cloud operation is named whole: a "get" can write.
        "aws cognito-identity get-id --identity-pool-id us-east-1:abc",
        "aws cognito-idp get-user-attribute-verification-code --attribute-name email",
        "aws location get-map-tile --map-name m --z 0 --x 0 --y 0 out.bin",
        # The shell may hand ``uniq`` two names, and the second is written.
        "git clean -n | uniq {a,b}",
        "git clean -n | uniq -c *.txt",
    ],
)
def test_one_doubt_takes_the_calm_line_away(command: str) -> None:
    assert not CALM & set(_keys(command))


#: One command for every sentence that has a row.
ROWS = {
    "s.try_copy": "rsync -an a/ b/",
    "s.try_delete": "git clean -n",
    "s.try_add": "git add -n .",
    "s.try_push": "git push --dry-run",
    "s.try_commit": "git commit --dry-run",
    "s.try_cloud": "aws s3 rm s3://b/x --dryrun",
    "s.help_only": "rm --help",
    "d.check_id": "kill -0 4242",
    "d.check_named": "kill -0 $PID",
    "d.cloud_read": "aws ec2 describe-instances",
    "d.github_read": "gh pr view 1",
    "d.git_apply_check": "git apply --check x.patch",
}


def test_every_calm_sentence_has_its_exact_row() -> None:
    assert CALM == exact.SENTENCES == set(ROWS)
    assert {key: key in _keys(command) for key, command in ROWS.items()} == dict.fromkeys(
        ROWS, True
    )


@pytest.mark.parametrize(
    "command",
    ["gh api graphql -F query=@q.graphql", "gh api graphql --input body.json"],
)
def test_a_query_that_is_not_shown_is_no_neutral_call(command: str) -> None:
    assert "d.github_edit" in _keys(command)


@pytest.mark.parametrize("program", ["cp", "mv"])
def test_a_suffix_is_no_file(program: str) -> None:
    title = analyzer.analyze(f"{program} --suffix .bak a.txt b.txt")["steps"][0]["title"]
    assert title["a"] == {"path": "a.txt", "to": "b.txt"}


@pytest.mark.parametrize(
    "command, key",
    [
        ("git clean -n | head -5", "s.try_delete"),
        ("x=1; rsync -n --delete a/ b/", "s.try_copy"),
        ("sudo kill -0 123", "d.check_id"),
        ('pid=$!; kill -0 "$pid"', "d.check_named"),
        ("for i in 1 2 3; do kill -0 $PID; done", "d.check_named"),
        ("git config --get user.name; git clean -n", "s.try_delete"),
        ("timeout 30 gh pr view 1 -R o/r", "d.github_read"),
        ("AWS_PROFILE=dev aws s3 rm s3://b/x --dryrun", "s.try_cloud"),
        ("kill -0 $PID 2>/dev/null", "d.check_named"),
        ("gh api repos/{owner}/{repo}/pulls --jq '.[].number' | wc -l", "d.github_read"),
        ("gh api graphql -f query='query { viewer { login } }'", "d.github_read"),
        ("aws ec2 describe-instances --region us-east-1 2>&1 | grep -i state", "d.cloud_read"),
    ],
)
def test_a_proven_look_keeps_its_line(command: str, key: str) -> None:
    assert key in _keys(command)


@pytest.mark.parametrize(
    "command, key, path",
    [
        ("uniq -f 1 a", "d.unique", "a"),
        ("sort -t o data.txt", "d.order", "data.txt"),
    ],
)
def test_an_options_value_is_no_file(command: str, key: str, path: str) -> None:
    reading = analyzer.analyze(command)
    assert reading["steps"][0]["title"] == {"k": key, "a": {"path": path}}
    assert "s.write_file" not in _keys(command)


def test_a_wget_folder_is_no_address() -> None:
    reading = analyzer.analyze("wget -P downloads https://example.com/a.tgz")
    assert reading["steps"][0]["title"]["a"] == {"url": "https://example.com/a.tgz"}


#: Each looks like a listed thing by its prefix, its shape or by being on no bad list.
LOOKALIKES = [
    "aws cognito-identity get-id --identity-pool-id p",
    "aws cognito-idp get-user-attribute-verification-code --attribute-name email",
    "aws newservice list-things",
    "curl -X PURGE https://example.com/x",
    "curl -X MKCOL https://example.com/x",
    "gh pr viewer 1",
    "git clean --dry-run-later",
    "path=1; git clean -n",
    "for path in 1; do git clean -n; done",
    "http_proxy=h:1 gh pr view 1",
]


@pytest.mark.parametrize("command", LOOKALIKES)
def test_a_lookalike_is_never_said_to_be_calmer(command: str) -> None:
    reading = analyzer.analyze(command)
    assert not (CALM | {"d.download"}) & set(_keys(command))
    tips = [p.get("tip", "") for step in reading["steps"] for p in step.get("parts", ())]
    assert not [t for t in tips if t.startswith(("aws.op_", "aws.verb_"))]


def test_a_plain_wget_names_a_new_file() -> None:
    notes = analyzer.analyze("wget -q https://example.com/dl/x.sh")["steps"][0]["notes"]
    assert notes == [{"k": "d.save_download_new", "a": {"path": "x.sh"}}]


@pytest.mark.parametrize(
    "command",
    [
        "wget -O out https://example.com/x.sh",
        "wget -P dir https://example.com/x.sh",
        "wget -N https://example.com/x.sh",
        "wget -c https://example.com/x.sh",
        "wget https://example.com/x.sh https://example.com/y.sh",
        "wget https://example.com/",
        "wget https://example.com",
        "wget 'https://example.com/get?id=1'",
        "wget https://example.com/$NAME",
        "curl -O https://example.com/x.sh",
    ],
)
def test_any_other_fetch_keeps_its_replaces_note(command: str) -> None:
    assert "d.save_download_new" not in _keys(command)


@pytest.mark.parametrize(
    "command",
    ["rm !(keep)", "rm -rf build/!(keep)", "rm @(a|b).log", "rm a+(x)", "shred !(keep)"],
)
def test_a_pattern_cut_at_its_paren_names_no_target(command: str) -> None:
    step = analyzer.analyze(command)["steps"][0]
    assert step["title"] == {"k": "s.delete_files"}
    assert step["bad"]


def test_a_cut_pattern_is_not_the_file_emptied() -> None:
    title = analyzer.analyze("truncate -s 0 !(keep)")["steps"][0]["title"]
    assert "!" not in title["a"]["path"]


#: Enough to carry a command past the bound.
LONG = "a" * bounds.MAX_SHELL


@pytest.mark.parametrize("tail", [LONG, "a" * analyzer.MAX_COMMAND], ids=["shell", "whole"])
def test_past_the_bound_the_start_is_still_red_and_nothing_is_calm(tail: str) -> None:
    command = f"git clean -n; rm -rf build && echo {tail}"
    reading = analyzer.analyze(command)
    assert not CALM & set(_keys(command))
    assert [step.get("bad", False) for step in reading["steps"]] == [False, True, False]
    assert reading["steps"][-1]["title"] == {"k": "u.line_unknown"}
    assert reading["command"] == reading["raw"] == command


@pytest.mark.parametrize("unread", ["rm -rf build", "cp a b", "curl -d @f https://example.com"])
def test_what_is_not_read_leaves_no_calm_line_and_no_count(unread: str) -> None:
    command = f"rm one.txt; kill -0 1; echo {LONG}; {unread}"
    reading = analyzer.analyze(command)
    assert not CALM & set(_keys(command))
    assert reading["steps"][-1] == {**reading["steps"][-1], "warn": True}
    assert reading["steps"][-1]["title"] == {"k": "u.line_unknown"}
    assert reading["losses"] == [] and reading["unchecked"]


@pytest.mark.parametrize(
    "command",
    [
        f"for f in *; do rm $f; echo {LONG}; done",
        f"while true; do echo done; rm x; echo {LONG}; done",
        f"if true; then rm x; echo {LONG}; fi",
        f"clean() {{ rm x; echo {LONG}; }}; clean",
        f"case $x in a) rm x; echo {LONG};; esac",
        f"echo 'one; rm x; {LONG}'",
        f"cat <<'E'\nrm x;\n{LONG * 16}\nE",
        f"(rm x; echo {LONG})",
        f"echo `rm x; echo {LONG}`",
        f"[[ -f a && -f {LONG} ]]",
        "rm " + LONG,
    ],
    ids=[
        "for",
        "while",
        "if",
        "function",
        "case",
        "quote",
        "heredoc",
        "subshell",
        "backtick",
        "test",
        "one command",
    ],
)
def test_no_cut_is_made_inside_anything_open(command: str) -> None:
    assert analyzer.analyze(command) == {"v": 1, "ok": False, "raw": command}


@pytest.mark.parametrize(
    "block",
    [
        "for f in a; do rm $f; done",
        "if true; then rm x; fi",
        "cat > f <<'E'\nbody\nE\nrm x",
    ],
    ids=["for", "if", "heredoc"],
)
def test_the_cut_keeps_a_closed_block_whole(block: str) -> None:
    command = f"{block}\necho {LONG}"
    assert head_of(command) == f"{block}"


def test_a_long_here_document_is_still_read_whole() -> None:
    body = "some words\n" * 1000
    keys = _keys(f"cat > f <<'E'\n{body}E")
    assert keys and "u.line_unknown" not in keys


def test_a_remote_tracking_branch_is_deleted_without_a_merge_check() -> None:
    assert "s.delete_branch" in _keys("git branch -dr origin/old")


def test_the_unread_tail_keeps_its_blank_lines() -> None:
    tail = 'echo "a\n\nb  \nc"'
    step = analyzer.analyze("ls\necho " + LONG + "\n" + tail, {})["steps"][-1]
    drawn = ["".join(s["t"] for s in line["segs"]) for line in step["lines"]]
    assert drawn[-4:] == ['echo "a', "", "b  ", 'c"']
