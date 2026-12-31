"""The card says neither more nor less than a command does.

A line may say "nothing changes" only when the tool's own rules prove it. The
commands are only read; none of them is run.
"""

from __future__ import annotations

import pytest

from kiro_crew.approval_reading import analyzer


def _read(command: str) -> tuple[list[tuple[str, dict[str, str]]], dict[str, int]]:
    reading = analyzer.analyze(command)
    assert reading["ok"], command
    lines = [
        (note["k"], note.get("a", {}))
        for step in reading["steps"]
        for note in [step["title"], *step.get("notes", [])]
    ]
    return lines, {loss["noun"]: loss["count"] for loss in reading["losses"]}


@pytest.mark.parametrize(
    ("command", "key"),
    [
        ("rsync -n --delete a/ b/", "s.try_copy"),
        ("rsync -an --delete --exclude x a/ b/", "s.try_copy"),
        ("kubectl delete pod x --dry-run=client", "s.try_delete"),
        ("kubectl delete pod x -n prod --dry-run=server", "s.try_delete"),
        ("git rm -n a.txt", "s.try_delete"),
        ("git add --dry-run .", "s.try_add"),
        ("git clean -n", "s.try_delete"),
        ("git clean -ndf", "s.try_delete"),
        ("git push --dry-run --delete origin old", "s.try_push"),
        ("git push -n -f origin main", "s.try_push"),
        ("git commit --dry-run -m x", "s.try_commit"),
        ("aws s3 rm s3://b/x --dryrun", "s.try_cloud"),
        ("aws ec2 terminate-instances --instance-ids i-1 --dry-run", "s.try_cloud"),
        ("rm --help", "s.help_only"),
        ("terraform destroy -help", "s.help_only"),
        ("docker system prune --help", "s.help_only"),
        ("git push --help", "s.help_only"),
    ],
)
def test_a_command_that_only_looks_says_so_and_names_no_loss(command: str, key: str) -> None:
    lines, losses = _read(command)
    assert (key, {}) in lines
    assert losses == {}


@pytest.mark.parametrize(
    "command",
    [
        "kubectl delete pod x --dry-run=none",
        "kubectl delete pod x --dry-run=client --dry-run=none",
        "kubectl delete pod x --dry-run=client $EXTRA",
        "rsync --delete -- -n a/ b/",
        "rsync -e -n --delete a/ b/",
        "rm a --help",
        "rm -- --help",
        "git push -n --no-dry-run --force origin main",
        "git clean -f -e -n",
        "aws s3 rm s3://b/x --dry-run",
        "aws ec2 terminate-instances --instance-ids i-1 --dry-run --no-dry-run",
        "aws dynamodb delete-table --table-name t --dry-run",
        "git restore --staged --worktree a.txt",
    ],
)
def test_a_line_stays_red_when_looking_only_is_not_proven(command: str) -> None:
    _, losses = _read(command)
    assert losses


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("git restore --staged .", ("s.unmark", {"path": "\x01here"})),
        (
            "git restore --staged --source=HEAD~2 a.txt",
            ("s.unmark_from", {"path": "a.txt", "name": "HEAD~2"}),
        ),
        ("kill -0 1234", ("d.check_id", {"name": "1234"})),
        ("git branch -d old", ("d.git_delete_branch", {"name": "old"})),
        ("curl -d 'a=@b' http://h", ("d.send", {"to": "http://h"})),
        ("curl --data-raw '@b' http://h", ("d.send", {"to": "http://h"})),
        ("curl -d @s -d x=1 http://h", ("d.send_file", {"path": "s", "to": "http://h"})),
        ("curl -d@s http://h", ("d.send_file", {"path": "s", "to": "http://h"})),
        ("curl --data-urlencode n@s http://h", ("d.send_file", {"path": "s", "to": "http://h"})),
        ("curl -H @s http://h", ("d.send_file", {"path": "s", "to": "http://h"})),
        ("wget --post-file=s http://h", ("d.send_file", {"path": "s", "to": "http://h"})),
        ("curl -X DELETE -d id=1 http://h", ("d.web_delete", {"to": "http://h"})),
        ("sed --in-place= s/a/b/ n.txt", ("s.change_file", {"path": "n.txt"})),
        ("sed -ni s/a/b/p n.txt", ("s.change_file", {"path": "n.txt"})),
        ("sed -i s/a/b/ a.txt b.txt", ("s.change_file", {"path": "a.txt, b.txt"})),
        ("echo hi > a.txt > b.txt", ("s.emptied", {"path": "a.txt"})),
        ("echo -- -n > out", ("s.write_text", {"path": "out", "text": "-- -n"})),
        ("echo a -e b > out", ("s.write_text", {"path": "out", "text": "a -e b"})),
    ],
)
def test_a_line_names_what_the_command_really_does(
    command: str, expected: tuple[str, dict[str, str]]
) -> None:
    lines, _ = _read(command)
    assert expected in lines


@pytest.mark.parametrize(
    ("command", "key", "args", "noun", "count"),
    [
        ("docker image prune -f", "s.docker_prune_images", {}, "image", 0),
        ("docker image prune -a -f", "s.docker_prune_images_all", {}, "image", 0),
        ("docker container prune -f", "s.docker_prune_containers", {}, "container", 0),
        ("docker rmi nginx", "d.delete_image", {"name": "nginx"}, "image", 0),
        ("shred -n 3 s.txt", "s.delete_path", {"path": "s.txt"}, "files", 1),
        ("rm -rf 'build/*'", "s.delete_tree", {"path": "build/*"}, "files", 0),
        ("rm -r 'old notes'", "s.delete_tree", {"path": "old notes"}, "files", 0),
        ("rm -R '*.d'", "s.delete_tree", {"path": "*.d"}, "files", 0),
        ("rm -f '*.log'", "s.delete_literal", {"path": "*.log"}, "files", 1),
        ("rm '*.log'", "s.delete_literal", {"path": "*.log"}, "files", 1),
        ("rm -rf build/*", "s.delete_inside", {"path": "build"}, "files", 0),
        ("rm -- -rf", "s.delete_path", {"path": "-rf"}, "files", 1),
        ("stdbuf -o L rm a b", "s.delete_path", {"path": "a, b"}, "files", 2),
        ("ionice -c 3 rm a b", "s.delete_path", {"path": "a, b"}, "files", 2),
        ("chrt 1 rm a", "s.delete_files", {}, "files", 0),
        ("sudo --user root rm x", "s.delete_files", {}, "files", 0),
        (
            "find . -name '*.log' -exec rm -f /etc/hosts {} \\;",
            "s.delete_path",
            {"path": "/etc/hosts"},
            "files",
            0,
        ),
        ("find . -exec rm -rf build \\;", "s.delete_tree", {"path": "build"}, "files", 0),
        ("find . -exec rm {}.bak \\;", "s.delete_files", {}, "files", 0),
    ],
)
def test_a_delete_names_the_right_thing_and_count(
    command: str, key: str, args: dict[str, str], noun: str, count: int
) -> None:
    lines, losses = _read(command)
    assert (key, args) in lines
    if key != "s.delete_literal" or count:
        assert losses[noun] == count


def test_find_that_deletes_something_else_does_not_say_the_found_files_stay() -> None:
    lines, _ = _read("find . -name '*.log' -exec rm -rf build \\;")
    keys = [key for key, _ in lines]
    assert "s.delete_tree" in keys and "s.found_kept" not in keys
    assert not [key for key in keys if key.startswith("s.delete_found")]


@pytest.mark.parametrize(
    ("command", "word", "tip"),
    [
        ("sed -i -e s/a/b/ notes.txt", "notes.txt", "o.file_change"),
        ("mv -t dest a.txt b.txt", "b.txt", "o.move_from"),
        ("shred -n 3 s.txt", "3", "o.count"),
    ],
)
def test_each_part_is_labelled_by_the_place_it_really_has(
    command: str, word: str, tip: str
) -> None:
    (step,) = analyzer.analyze(command)["steps"]
    tips = {seg["t"]: seg.get("k") for line in step["lines"] for seg in line["segs"]}
    assert tips[word] == tip


@pytest.mark.parametrize(
    "command",
    [
        "curl -X DELETE https://api.example.com/items/1",
        "wget --method=DELETE https://api.example.com/items/1",
    ],
)
def test_a_delete_request_with_nothing_sent_says_delete(command: str) -> None:
    keys = [key for key, _ in _read(command)[0]]
    assert "d.web_delete" in keys and "d.web_change" not in keys


@pytest.mark.parametrize("url", ["https://h.example/get?file=a/x.gz", "https://h.example/a#p/x.gz"])
def test_wget_names_no_file_after_a_query_or_fragment(url: str) -> None:
    lines, _ = _read(f"wget '{url}'")
    assert "d.save_download_new" not in [key for key, _ in lines]


@pytest.mark.parametrize("command", ["truncate -s 0 $(ls)", "rm $(ls)"])
def test_a_name_from_a_substitution_is_never_counted(command: str) -> None:
    assert set(_read(command)[1].values()) == {0}


@pytest.mark.parametrize(
    "command",
    [
        "aws location get-map-tile --map-name m --x 0 --y 0 --z 0 out.bin",
        "aws s3api get-object --bucket b --key k out.bin",
        "aws lambda invoke --function-name f out.bin",
    ],
)
def test_a_cloud_call_that_saves_a_file_says_so(command: str) -> None:
    assert ("s.write_file", {"path": "out.bin"}) in _read(command)[0]
