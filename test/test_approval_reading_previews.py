"""Lines that said less, or something else, than the command does."""

from __future__ import annotations

import pytest

from kiro_crew.approval_reading.analyzer import analyze


def _keys(reading: dict) -> list[str]:
    return [m["k"] for step in reading["steps"] for m in (step["title"], *step.get("notes", ()))]


@pytest.mark.parametrize(
    "command",
    [
        "git clean -fdx --dry-run | tee report.txt",
        "git clean -nfd > report.txt",
        "git clean -fd --dry-run && echo done",
        "rsync -an --delete a/ b/ | tee report.txt",
    ],
)
def test_a_dry_run_is_not_shown_as_a_deletion(command):
    reading = analyze(command)
    assert not reading["losses"]
    assert not any(step.get("bad") for step in reading["steps"])
    # "Nothing changes" still needs every part of the line proven.
    assert not {"s.try_delete", "s.try_copy"} & set(_keys(reading))


@pytest.mark.parametrize(
    "command",
    [
        "git clean -fd -e -n",
        "git clean -fd --dry-run --no-dry-run",
        "git clean -fd -- -n",
        'git clean -fd "$MODE" -n',
        "rsync -a --delete a/ b/",
        "rsync -a --delete -e -n a/ b/",
    ],
)
def test_what_only_looks_like_a_dry_run_keeps_the_red_line(command):
    assert analyze(command)["losses"]


@pytest.mark.parametrize(
    "command",
    [
        "curl -X GET --request DELETE https://api.example.com/items/1",
        "curl --request GET -X DELETE https://api.example.com/items/1",
    ],
)
def test_the_last_method_counts(command):
    assert "d.web_delete" in _keys(analyze(command))


@pytest.mark.parametrize(
    "command",
    ["gh api graphql -F query=@change.graphql", "gh api graphql --input body.json"],
)
def test_a_query_taken_from_a_file_is_not_checked(command):
    assert analyze(command)["unchecked"]


def test_a_query_written_out_is_checked():
    assert not analyze("gh api graphql -f query='query{viewer{login}}'")["unchecked"]


@pytest.mark.parametrize(
    "command",
    [
        "aws s3api get-object-torrent --bucket b --key k out.bin",
        "aws apigateway get-export --rest-api-id a --stage-name s --export-type swagger out.bin",
        "aws glacier get-job-output --account-id - --vault-name v --job-id j out.bin",
    ],
)
def test_a_cloud_read_that_writes_a_file_says_so(command):
    assert "s.write_file" in _keys(analyze(command))
