"""Each loss a command allows is said, and each option and value it gives has a meaning.

The commands are only read; none of them is run.
"""

from __future__ import annotations

import re

import pytest

from kiro_crew.approval_reading import analyzer

# Words inside the commands being read.
OPT = "/opt"
TMP = "/tmp"

_M = "\x01"


def _steps(command: str) -> list[dict]:
    reading = analyzer.analyze(command)
    assert reading["ok"], command
    return reading["steps"]


def _lines(command: str) -> list[tuple[str, dict[str, str]]]:
    return [
        (note["k"], note.get("a", {}))
        for step in _steps(command)
        for note in [step["title"], *step.get("notes", [])]
    ]


@pytest.mark.parametrize(
    ("command", "key", "args", "noun"),
    [
        ("git reset --hard origin/main", "s.reset_to", {"name": "origin/main"}, "local_changes"),
        ("git reset --hard HEAD~3", "s.reset_back", {"n": "3"}, "local_changes"),
        ("git reset --hard", "s.discard_changes", {}, "local_changes"),
        ("git checkout -- a.py", "s.discard_in", {"path": "a.py"}, "local_changes"),
        (
            "git checkout main -- a.py",
            "s.replace_from",
            {"path": "a.py", "name": "main"},
            "local_changes",
        ),
        (
            "git restore --source=main a.py",
            "s.replace_from",
            {"path": "a.py", "name": "main"},
            "local_changes",
        ),
        ("git checkout -f dev", "s.discard_switch", {"name": "dev"}, "local_changes"),
        ("git push --force origin main", "s.force_push", {}, "remote_history"),
        ("git push origin --delete old", "s.push_delete", {"name": "old"}, "remote_history"),
        ("git push --mirror origin", "s.push_mirror", {}, "remote_history"),
        ("git stash drop", "s.stash_drop", {}, "local_changes"),
        ("git stash clear", "s.stash_clear", {}, "local_changes"),
        ("git clean -fdx", "s.clean_ignored_too", {}, "untracked_files"),
        ("git clean -fX", "s.clean_only_ignored", {}, "untracked_files"),
        ("git branch -D old", "s.delete_branch", {"name": "old"}, "branch"),
        ("git rm -f a.py", "s.git_rm_forced", {"path": "a.py"}, "local_changes"),
        (
            "git worktree remove --force ../x",
            "s.worktree_remove",
            {"path": "../x"},
            "local_changes",
        ),
        (
            "rsync -a --delete src/ host:/app",
            "s.mirror_delete",
            {"path": "src/", "to": "host:/app"},
            "files",
        ),
        ("rsync --remove-source-files a b", "s.moved_originals", {"path": "a"}, "files"),
        (
            "aws s3 sync out s3://b/x --delete",
            "s.mirror_delete",
            {"path": "out", "to": "s3://b/x"},
            "files",
        ),
        ("aws s3 rb s3://b --force", "s.delete.bucket_all", {"path": "s3://b"}, "bucket"),
        ("truncate -s 0 app.log", "s.empty", {"path": "app.log"}, "overwrite"),
        ("truncate -s 10 app.log", "s.resize", {"path": "app.log"}, "overwrite"),
        ("dd if=a of=b.img", "s.overwrite", {"path": "b.img"}, "overwrite"),
        ("docker system prune", "s.docker_prune", {}, "container"),
        ("docker system prune -a", "s.docker_prune_all", {}, "container"),
        ("docker volume prune", "s.docker_prune_data", {}, "container"),
    ],
)
def test_every_loss_is_said(command: str, key: str, args: dict[str, str], noun: str) -> None:
    reading = analyzer.analyze(command)

    assert (key, args) in _lines(command)
    assert noun in [loss["noun"] for loss in reading["losses"]]


@pytest.mark.parametrize(
    ("command", "key", "args"),
    [
        (
            'for f in *.csv; do mv "$f" "$f.bak"; done',
            "d.move_each",
            {"path": f"{_M}ext .csv", "suffix": ".bak"},
        ),
        ('rm "$TARGET_DIR"/*', "s.delete_inside", {"path": '"$TARGET_DIR"'}),
        ("D=/tmp/x; rm -r $D", "s.delete_tree", {"path": "$D"}),
        ('P="--profile prod"; aws $P s3 ls', "d.in_account", {"name": "prod"}),
        ("sudo systemctl restart nginx", "d.service_restart", {"name": "nginx"}),
        ("ps aux", "d.processes", {}),
        ("git rev-parse HEAD", "d.git_rev_parse", {}),
        ("npm ci", "d.install_clean", {}),
    ],
)
def test_a_line_says_the_thing(command: str, key: str, args: dict[str, str]) -> None:
    assert (key, args) in _lines(command)


@pytest.mark.parametrize(
    "command",
    [
        "git grep -O vi needle",
        "git ls-remote --upload-pack=./x origin",
    ],
)
def test_a_reading_git_command_that_runs_a_program_is_not_checked(command: str) -> None:
    assert "u.unknown" in [key for key, _ in _lines(command)]


_EXPLAINED = [
    "find /tmp/d -type f -name '*.log' -mtime +7 -not -path '*/keep/*' -print0 | xargs -0 tar -czf old.tar.gz",
    'for f in *.csv; do mv "$f" "$f.bak"; done',
    "cd /tmp/demo && ls -la && mkdir -p build && cp notes.txt build/ && git status --short",
    "python3 --version && tar -czf build.tgz build",
    "curl -sS -X POST -d @s.json https://example.com/u -o out.txt",
    "grep -rn --include=*.py TODO src | head -20 | wc -l",
    "sudo systemctl restart nginx",
    "pip install -q requests boto3",
    "aws s3 rm s3://b/tmp --recursive --profile prod",
    "git log --oneline -5 && git push -u origin main",
    "chmod +x run.sh && kill -9 4123 && ps aux | grep server",
    "ls --no-such-flag somewhere",
]
_PLAIN = re.compile(r"\$\{?\w+\}?|\b(?:do|done|then|fi|for|in)\b|[\"';&|(){}<>\\\s/]|\.bak")


@pytest.mark.parametrize("command", _EXPLAINED)
def test_every_option_and_value_has_a_meaning(command: str) -> None:
    bare = [
        segment["t"]
        for step in _steps(command)
        for line in step["lines"]
        for segment in line["segs"]
        if "k" not in segment and "p" not in segment and _PLAIN.sub("", segment["t"])
    ]

    assert not bare


@pytest.mark.parametrize(
    ("command", "key", "args"),
    [
        ('echo "a b" | sudo tee /etc/x.conf', "s.write_text", {"text": "a b"}),
        ("echo a | tee -a x", "s.append_text", {"text": "a"}),
        ("printf 'hi\\n' > x", "s.write_text", {"text": "hi"}),
        ("printf '%s' a >> x", "s.append_some_text", {}),
    ],
)
def test_text_written_into_a_file_names_the_file(command: str, key: str, args: dict) -> None:
    title = analyzer.analyze(command)["steps"][0]["title"]

    assert title["k"] == key
    assert args.items() <= title["a"].items()


@pytest.mark.parametrize(
    ("command", "found", "warns"),
    [
        # Language tools and package managers a person installed.
        ("python3 -V", "/home/u/.local/share/mise/shims/python3", False),
        ("node -v", "/home/u/.nvm/versions/node/v22/bin/node", False),
        ("pip list", "/home/u/miniconda3/envs/x/bin/pip", False),
        # Linuxbrew and Nix copies of the basic commands.
        ("ls", "/home/linuxbrew/.linuxbrew/bin/ls", False),
        ("rm a", "/nix/store/abc-coreutils/bin/rm", False),
        # Any other folder still warns.
        ("rm a", "/home/u/shim/rm", True),
        ("rm a", "/home/u/.local/bin/rm", True),
        ("grep x y", "/home/u/bin/grep", True),
        ("python3 -V", f"{TMP}/x/python3", True),
    ],
)
def test_the_own_version_warning_is_kept_for_odd_copies(command, found, warns) -> None:
    reading = analyzer.analyze(command, locate=lambda name: found)

    said = [m["k"] for s in reading["steps"] for m in (s["title"], *s.get("notes", []))]
    assert ("u.local_program" in said) is warns


@pytest.mark.parametrize("command", ["./deploy.sh", f"{OPT}/x/rm a"])
def test_a_script_or_program_named_by_path_still_warns(command: str) -> None:
    reading = analyzer.analyze(command)

    assert reading["unchecked"]


def test_a_local_version_of_a_program_still_has_chips_and_says_usually() -> None:
    reading = analyzer.analyze("rm -rf /tmp/x", locate=lambda name: f"/home/u/shim/{name}")

    segs = reading["steps"][0]["lines"][0]["segs"]
    assert [s["k"] for s in segs if s["t"] in ("rm", "-rf")] == ["o.usually", "o.usually"]
