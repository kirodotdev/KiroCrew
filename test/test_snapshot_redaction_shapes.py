"""Credential files the egress redaction pass must clean in an outbound copy."""

from __future__ import annotations

import json
import struct

import pytest

from conftest import assert_rejected_without_backtracking
from kiro_crew import snapshot_redact

_VALUE = "Zq8" + "dummyvalue4Rk2mN7"


def scrub_file(filename: str, text: str) -> tuple[str, int]:
    from kiro_crew.egress_files import scrub_file as real

    return real(filename, text)


_TAG = "[REDACTED: credential]"

_FILES = {
    "csv password column": ("l.csv", f"url,username,password\nhttps://x.test,bob,{_VALUE}\n"),
    "csv quoted, crlf, bom": ("l.csv", f'\ufeff"name","login_password"\r\n"a, b","{_VALUE}"\r\n'),
    "csv console export": (
        "c.csv",
        f"User name,Password,Secret access key\nbob,{_VALUE},{_VALUE}\n",
    ),
    "csv short password": ("l.csv", "username,password\nbob,hunter2\n"),
    "csv doubled quote": ("l.csv", f'user,password\nbob,"ab""{_VALUE}"\n'),
    "csv confirmation": ("l.csv", f"user,password_confirmation\nbob,{_VALUE}\n"),
    "csv last field empty": ("l.csv", f"user,password,note\na,{_VALUE},"),
    "csv no header": ("s.csv", f"password,{_VALUE}\nhost,db.test\n"),
    "csv no header, one record": ("s.csv", "password,CorrectHorseBatteryStaple\n"),
    "csv no header, bare word": ("s.csv", "password,CorrectHorse\nusername,alice\n"),
    "json numbers kept": (
        "n.json",
        '{"balance": 123456789012345.6789,\n "auths": {"r": {"auth": "%s"}}}' % _VALUE,
    ),
    "csv separator directive": ("l.csv", f"sep=,\n\nuser,password\nbob,{_VALUE}\n"),
    "csv qualified pwd path-like": ("l.csv", f"user,db_pwd\nbob,/{_VALUE}\n"),
    "csv semicolon directive": ("l.csv", f"sep=;\nurl;password\nx.test;{_VALUE}\n"),
    "csv dotted password": ("l.csv", "user,password\nbob,hunter2\n" "al,1.2.3\n"),
    "tsv api_key column": ("k.tsv", f"name\tapi_key\nsvc\t{_VALUE}\n"),
    "docker auths": ("config.json", json.dumps({"auths": {"reg.test": {"auth": _VALUE}}})),
    "json pwd": ("db.json", json.dumps({"pwd": _VALUE})),
    "json short password": ("db.json", '{"password": "hunter2"}'),
    "json escaped quote": ("db.json", json.dumps({"api_key": 'abcdefghijklm"' + _VALUE})),
    "pgpass": (".pgpass", f"# db\ndb.test:5432:app:bob:{_VALUE}\n"),
    "pgpass numeric database, spaced": ("pgpass.conf", f"h:5432:12:Some User:pass {_VALUE}\r\n"),
}


@pytest.mark.parametrize("shape", sorted(_FILES))
def test_the_file_loses_its_secret_and_a_second_pass_finds_none(shape: str) -> None:
    filename, text = _FILES[shape]
    cleaned, found = scrub_file(filename, text)
    assert found
    assert _TAG in cleaned
    for secret in (_VALUE, "hunter2", "CorrectHorse"):
        assert secret not in cleaned
    assert scrub_file(filename, cleaned) == (cleaned, 0)


@pytest.mark.parametrize(
    ("filename", "text"),
    [
        ("notes.md", f"password,{_VALUE}\ndb.test:5432:app:bob:{_VALUE}\n"),
        ("run.log", "app.py:12:5:error:msg\n10:15:30:INFO:server started\n"),
        ("a.css", ".auth:hover{color:red}\n"),
        ("session.json", '{"pwd": "/srv/project", "auth": "https://x.test/login"}'),
        (
            "s.json",
            '{"pass": 3, "token": "short", "password": null, "Access key ID": "AKID1234567890"}',
        ),
        ("broken.json", '{"password": "hunter2"'),
        ("k.csv", "Access key ID,Region\nPUBLICIDENTIFIER,us-east-1\n"),
        ("t.csv", "password,email_address\n"),
        ("package.json", '{"dependencies": {"generate-password": "^1.7.1"}}'),
        ("package.json", '{"overrides": {"generate-password": "1.7.1"}}'),
        ("npm-shrinkwrap.json", '{"dependencies": {"generate-password": "^1.7.1"}}'),
        ("a.csv", "access_key,region\nAKIAIOSFODNN7EXAMPLE,us-east-1\n"),
    ],
)
def test_other_text_keeps_its_bytes(filename: str, text: str) -> None:
    assert scrub_file(filename, text) == (text, 0)


def test_labels_and_public_key_ids_are_kept() -> None:
    table = f"password,email_address\n{_VALUE},a@b.test\n"
    assert scrub_file("t.csv", table)[0] == f"password,email_address\n{_TAG},a@b.test\n"
    keys = f"Access key ID,Secret access key\nPUBLICID,{_VALUE}\n"
    assert scrub_file("k.csv", keys)[0] == f"Access key ID,Secret access key\nPUBLICID,{_TAG}\n"


@pytest.mark.parametrize(
    "text",
    [
        '{"pwd": "/srv/project-directory"}',
        "auth = Authenticator(settings)\n",
        "pass: through_to_the_next_stage\n",
        "CREATE TABLE t (\n    token,last_activity_timestamp\n)",
    ],
)
def test_text_of_no_known_kind_is_judged_as_before(text: str) -> None:
    assert snapshot_redact._scrub(text) == (text, 0)


def test_an_embedding_holding_a_short_name_is_not_a_credential() -> None:
    # Floats in this range end in the byte for "=", so such bytes occur by chance.
    vector = b"pwd" + struct.pack("<f", 0.0625)[-1:] + struct.pack("<8f", *([0.0625] * 8))
    for raw in (vector, b"auth" + vector[3:]):
        assert snapshot_redact._scrub(raw.decode("utf-8", errors="replace"))[1] == 0


def test_only_the_found_strings_of_a_json_file_change() -> None:
    text = '{ "balance": 123456789012345.6789, "password": "hunter2" }\n'
    assert scrub_file("n.json", text)[0] == text.replace("hunter2", _TAG)


@pytest.mark.parametrize("shape", ["csv password column", "json short password", "pgpass"])
def test_the_redaction_pass_applies_the_rule_of_the_file(tmp_path, shape: str) -> None:
    filename, text = _FILES[shape]
    path = tmp_path / filename
    path.write_text(text, encoding="utf-8")
    report = snapshot_redact.RedactionReport()

    assert snapshot_redact._redact_text_file(path, report, filename)

    cleaned = path.read_text(encoding="utf-8")
    assert _VALUE not in cleaned and "hunter2" not in cleaned
    assert report.replacements[filename]


def test_a_declared_separator_keeps_the_other_cells() -> None:
    text = "sep=;\nurl;user;password\nx.test;bob;1.2.3\n"
    assert scrub_file("l.csv", text)[0] == f"sep=;\nurl;user;password\nx.test;bob;{_TAG}\n"


@pytest.mark.parametrize("blank", [" ", "\t"])
def test_many_leading_blanks_are_read_in_linear_time(blank: str) -> None:
    def read(text: str) -> None:
        assert scrub_file("l.csv", text) == (text, 0)

    assert_rejected_without_backtracking(read, lambda n: blank * n + "x")
