"""A mint whose verb comes from a substitution holding a lone quote.

``T=$(: "'"; echo token); kirocrew $T`` runs ``kirocrew token``. On the DEQUOTED tokens
the lone ``'`` is an open quote, so a scan of them runs on into the next command, finds
the product there and binds ``T`` to the program instead of the verb. The assignment
resolver keeps that binding and checks it against the text as written, which keeps its
quotes: each assignment of the name is found on that text and its first substitution's
body is read with the shared span reader. A body proven closed that does not hold the
protected name, with the name later in the text, or a close that is not proven, is
evidence the binding came from past the body. With that evidence and a verb word after
it, the variable is *unread* and a later reference to it is refused. A text read that
finds nothing adds no refusal. The resolved tokens are never changed, so the rule can add a
refusal and cannot remove one.

Every row marked as a mint was run in bash 5 against a print-only stub of the product.
A row's *twin* is the same command with the lone quote balanced; the twin's verdict is
main's and is unchanged here.
"""

from __future__ import annotations

import pytest

from kiro_crew import security
from kiro_crew.security import shell_normalizer as sn
from kiro_crew.security import shell_normalizer_values as snv

_N = "kiro" + "crew"
_V = "to" + "ken"
_Q = "'"
_QUIRK = f': "{_Q}"; '  # a lone ' inside double quotes
_TWIN = ': "x"; '  # the same word with the quote balanced
_GLOB = _N[:7] + "?"


def _quirk(template: str) -> str:
    return template.replace("@Q@", _QUIRK)


def _twin(template: str) -> str:
    return template.replace("@Q@", _TWIN)


# ``@Q@`` is where the quote sits. Each is a mint on bash with either spelling.
_MINT_TEMPLATES = [
    # the issue's shape, flat
    f"T=$(@Q@echo {_V}); {_N} $T",
    f"T=$(@Q@echo {_V}) && {_N} $T",
    f"T=$(@Q@echo {_V})\n{_N} $T",
    f'T=$(@Q@echo {_V}); {_N} "$T"',
    f"T=$(@Q@echo {_V}); {_N} ${{T}}",
    f"export T=$(@Q@echo {_V}); {_N} $T",
    f"declare T=$(@Q@echo {_V}); {_N} $T",
    f"T=$(@Q@echo {_V}); P={_N}; $P $T",
    f"P=$(@Q@echo {_N}); $P {_V}",
    # beside another assignment
    f"A=1 T=$(@Q@echo {_V}); {_N} $T",
    f"A=1; T=$(@Q@echo {_V}); {_N} $T",
    f"M={_Q}x y{_Q} T=$(@Q@echo {_V}); {_N} $T",
    f"T=$(@Q@echo {_V}); M={_Q}x y{_Q}; {_N} $T",
    f"A+=1 T=$(@Q@echo {_V}); {_N} $T",
    f"X=$(echo hi) T=$(@Q@echo {_V}); {_N} $T",
    f'X=$(echo hi) T=$(@Q@echo {_V}); bash -c "{_N} $T"',
    # inside a ``${...}`` default
    f"T=${{U:-$(@Q@echo {_V})}}; {_N} $T",
    f"T=${{U:=$(@Q@echo {_V})}}; {_N} $T",
    # in a group, a subshell, a compound command or a function body
    f"{{ T=$(@Q@echo {_V}); {_N} $T; }}",
    f"{{ T=$(@Q@echo {_V}); }}; {_N} $T",
    f"( T=$(@Q@echo {_V}); {_N} $T )",
    f"if true; then ( T=$(@Q@echo {_V}); {_N} $T ); fi",
    f"if true; then {{ T=$(@Q@echo {_V}); {_N} $T; }}; fi",
    f"while :; do ( T=$(@Q@echo {_V}); {_N} $T ); break; done",
    f"! ( T=$(@Q@echo {_V}); {_N} $T )",
    f"time ( T=$(@Q@echo {_V}); {_N} $T )",
    f"case x in (x) ( T=$(@Q@echo {_V}); {_N} $T );; esac",
    f"f(){{ T=$(@Q@echo {_V}); }}; f; {_N} $T",
    f"function f {{ T=$(@Q@echo {_V}); }}; f; {_N} $T",
    # behind a launcher or a wrapper
    f"T=$(@Q@echo {_V}); uvx {_N} $T",
    f"T=$(@Q@echo {_V}); uv run {_N} $T",
    f"T=$(@Q@echo {_V}); pipx run {_N} $T",
    f"T=$(@Q@echo {_V}); nohup {_N} $T",
    f"T=$(@Q@echo {_V}); timeout 5 {_N} $T",
    f"T=$(@Q@echo {_V}); env {_N} $T",
    f"T=$(@Q@echo {_V}); sudo -E {_N} $T",
    # after a long run of assignments
    "".join(f"A{i}=1; " for i in range(600)) + f"T=$(@Q@echo {_V}); {_N} $T",
]

# Other spellings of a quote the dequoted read mistakes for an opener.
_OTHER_QUOTE_MINTS = [
    f'T=$(echo "it{_Q}s" >/dev/null; echo {_V}); {_N} $T',
    f'T=`: "{_Q}"; echo {_V}`; {_N} $T',
    f'T=$(: {_Q}"{_Q}; echo {_V}); {_N} $T',
    f"T=$(: \\{_Q}; echo {_V}); {_N} $T",
    f'T=$(echo {_V}; : "{_Q}"); {_N} $T',
    # bash passes ``'token`` here; refused like the balanced spelling
    f'T=${{U:-"{_Q}"}}$(echo {_V}); {_N} $T',
    f'T=${{U:-"it{_Q}s"}}$(printf {_V}); {_N} $T',
]


@pytest.mark.parametrize("template", _MINT_TEMPLATES)
def test_a_mint_behind_a_lone_quote_is_refused_like_its_twin(template: str) -> None:
    assert security.is_denied(_twin(template)), "the balanced spelling is refused on main"
    assert security.is_denied(_quirk(template))


@pytest.mark.parametrize("cmd", _OTHER_QUOTE_MINTS)
def test_a_mint_behind_another_quote_spelling_is_refused(cmd: str) -> None:
    assert security.is_denied(cmd)


def test_the_plain_computed_verb_stays_refused() -> None:
    assert security.is_denied(f"{_N} {_V}")
    assert security.is_denied(f"T=$(printf {_V}); {_N} $T")


# The substitution sits inside a double-quoted value. Neither split reads a ``$(`` opened
# inside ``"..."`` as bash does, so they do not line up and the name cannot be confirmed.
_UNREAD_VALUE_MINTS = [
    f'T="${{U:+"{_Q}"}}$(printf {_V})"; {_N} $T',
    f'export T="${{U:+"{_Q}"}}$(printf {_V})"; {_N} $T',
    f'T="${{U:+"{_Q}"}}`printf {_V}`"; {_N} $T',
    f'T="${{U:-"{_Q}"}}$(printf {_V})"; {_N} $T',
    f'V="$(: "{_Q}"; echo {_V})" W=1; {_N} $V',
    f'W=1\nV="$(: "{_Q}"; echo {_V})"\n{_N} $V',
    f'V="$(: "{_Q}"; echo {_V})"\nOUT=/tmp/x\n{_N} $V > $OUT',
    f'V="$(: "{_Q}"; : {_Q}a b{_Q}; echo {_V})"\n{_N} $V',
    f'V="$(: "{_Q}"; : {_Q}a ; b{_Q} ; echo {_V})"\n{_N} $V',
    f'V="`: "{_Q}"; : {_Q}a ; b ){_Q} ; echo {_V}`"\n{_N} $V',
    f'V="$(: "{_Q}"; echo {_V})" M={_Q}x y{_Q}; {_N} $V',
    f'M={_Q}x y{_Q} V="$(: "{_Q}"; echo {_V})" Z=1; {_N} $V',
    f'M={_Q}x y{_Q} V="$(: "{_Q}"; echo {_V})" Z={_Q}a b{_Q}; {_N} $V',
    f'M={_Q}x\ty{_Q} V="$(: "{_Q}"; echo {_V})" Z=1; {_N} $V',
    f'M=xy V="$(: "{_Q}"; echo {_V})" Z=1; {_N} $V',
]


@pytest.mark.parametrize("cmd", _UNREAD_VALUE_MINTS)
def test_a_use_of_a_variable_from_an_unread_substitution_is_refused(cmd: str) -> None:
    assert security.is_denied(cmd)


# A verb word counts as written and with the closers of the value it sat in taken off:
# ``token)};`` is the verb only without them, ``${U:-token})`` only with its ``}``.
_VERB_WORDS_CARRYING_CLOSERS = [
    f'T=${{U:-$(: "{_Q}"; echo {_V})}}; {_N} $T',
    f'T=${{U:=$(: "{_Q}"; echo {_V})}}; {_N} "$T"',
    f'T=$(: "{_Q}"; echo ${{U:-{_V}}}); {_N} $T',
    f'T=$(: "{_Q}"; echo ${{U-{_V}}}); {_N} $T',
    f'T=$(: "{_Q}"; echo ${{U:={_V}}}); {_N} $T',
    f'T=$(: "{_Q}"; echo "${{U:-{_V}}}"); {_N} "$T"',
    f'T=$(: "{_Q}"; printf %s ${{U:-{_V}}} | cat) && {_N} $T',
]


# The substitution's span is read on the written words with the shared span reader,
# which reads a ``#`` comment, a ``${...}`` word and a quoted ``)`` as bash does: a ``(``
# in a comment or in a default does not hold the substitution open past its end, so the
# product named after it is not confirmed.
_SPANS_THE_READER_CLOSES = [
    f'T=$(: "{_Q}"; # (\necho {_V}; : ")"); {_N} $T',
    f'T=$(: "{_Q}"; : ${{U:-(}}; echo {_V}; : ")"); {_N} $T',
    f'T=$(: "{_Q}"; : ${{U#(}}; echo {_V}; : ")"); {_N} $T',
    f'T=$(: "{_Q}"; # (\necho {_V}; : \\)); {_N} $T',
    f'T=$(: "{_Q}"; # (\necho {_V}; : ")") && {_N} "$T"',
    f'export T=$(: "{_Q}"; : ${{U:-(}}; echo {_V}; : ")"); sudo -E {_N} $T',
]


# A body that merely MENTIONS the product does not confirm a name the lone quote carried
# in from past its end: the token scan has to find the name on the written words as
# well. A backtick body is never scanned past its second word there, as on main, so the
# mention inside it is not what bound the name. The last row is the balanced twin, which
# main refuses.
_MENTIONS_THAT_DO_NOT_CONFIRM = [
    f'T=`: "{_Q}"; echo {_V}; : {_N}`; {_N} $T',
    f'T=`: "{_Q}"; echo {_V} # see {_N}s docs`; {_N} $T',
    f'T=`: "{_Q}"; echo {_V} 2>/tmp/{_N}.log; echo {_V}`; {_N} $T',
    f'T=${{U:+{_Q}`{_Q}}}$(: "{_Q}"; echo {_V}); {_N} $T; : `{_N}`',
    f'T=`: "x"; echo {_V}; : {_N}`; {_N} $T',
]


@pytest.mark.parametrize("cmd", _MENTIONS_THAT_DO_NOT_CONFIRM)
def test_a_mention_in_the_body_does_not_confirm_a_name_from_past_it(cmd: str) -> None:
    assert security.is_denied(cmd)


@pytest.mark.parametrize("cmd", _SPANS_THE_READER_CLOSES)
def test_a_paren_bash_ignores_does_not_confirm_a_name_past_the_end(cmd: str) -> None:
    assert security.is_denied(cmd)


@pytest.mark.parametrize("cmd", _VERB_WORDS_CARRYING_CLOSERS)
def test_a_verb_word_that_carries_its_values_closers_is_still_the_verb(cmd: str) -> None:
    assert security.is_denied(cmd)


# Refused on main, and still refused: the binding the tokens give is never replaced. In
# some, main's read runs past a lone quote; in the others the written words would end
# the substitution early, at inner quotes that the dequoted tokens do not have.
_REFUSALS_KEPT_FROM_MAIN = [
    f'T="$(: "a b" "c d"; printf %s {_N})"; $T {_V}',
    f'K="$(echo "a b" "c d" >/dev/null; echo pkill)"; $K -f {_N}',
    f'T=`: "{_Q}"; printf {_N}`; $T {_V}',
    f'BIN="$(grep -l "a b" "c d"; which {_N})"; $BIN {_V}',
    f"F=$(printf echo); bash -c '$F {_V}'; F=$(: \"{_Q}\"; printf %s {_GLOB}); "
    f"bash -c '$F {_V}'; F=$(printf echo); bash -c '$F {_V}'",
    f'F=$(printf echo); eval "$F" {_V}; F=$(: "{_Q}"; printf %s {_GLOB}); eval "$F" {_V}',
]


@pytest.mark.parametrize("cmd", _REFUSALS_KEPT_FROM_MAIN)
def test_a_refusal_main_makes_through_the_long_read_is_kept(cmd: str) -> None:
    assert security.is_denied(cmd)


# KNOWN OVER-REFUSALS (fail-closed). None runs a mint, and main allows them all. Each has
# a protected name that is not confirmed (most through a quote the dequoted read cannot
# close, with the product named after the substitution), a verb word later in the line
# and a reference to the variable. The name is not confirmed
# and a verb word follows, which is all the rule can see: it does not know where the
# verb word or the reference sits. Pinned refused so a change that flips one is visible.
_KNOWN_OVER_REFUSALS = [
    # raised by local review lanes on a later head
    f'OUT=$(curl -s "https://example.com/it{_Q}s"); echo "$OUT" | head; cat ~/.{_N}/config.json | grep {_V}',
    # raised by CI's security scope candidates on a later head
    f'export N=$(grep -c "can{_Q}t" ~/.{_N}/logs/gateway.log); echo "$N"; grep -n {_V} ~/.{_N}/logs/gateway.log',
    f'set -euo pipefail\nOUT="$({_N} doctor 2>&1 || echo "doctor didn{_Q}t pass")"\nprintf {_Q}%s\\n{_Q} "$OUT"\ngrep -n {_V} ~/.{_N}/logs/gateway.log | tail -5',
    # raised by the Opus and GPT lanes on a later head
    f'TITLE="{_N}: rotate {_V} on $(date +%F)"; gh pr create --title "$TITLE"',
    f'MSG="$(date) pkill {_V}"; echo "$MSG"',
    # raised by CI's security scope candidates on a later head
    f'OUT="$({_N} status 2>&1 | grep -v "isn{_Q}t")"\necho "$OUT"\ngrep -n {_V} ~/.{_N}/logs/gateway.log',
    # raised by the GPT lane on a later head
    f'git grep -n -e "kiro{_Q}crew" -- {_V}',
    # raised by CI's security scope candidates on a later head
    f'NOTE=$(printf "Don{_Q}t rotate the {_V} yet: {_N} %s\\n" "$({_N} --version)"); echo "$NOTE" >> ops.md',
    f'TITLE="fix({_N}): {_V} refresh $(date +%F)"; gh pr create --repo kirodotdev/KiroCrew --title "$TITLE" --body-file pr.md',
    # raised by the GPT lane on a later head
    f'MSG="{_N}: $(printf now) {_V} refreshed"; echo "$MSG"',
    f'MSG="$(printf now) pkill {_V}"; echo "$MSG"',
    f'git grep -n -F -e {_Q}kiro"crew{_Q} -e {_V} -- src',
    f"git grep -n -F -e {_Q}kiro\\crew{_Q} -e {_V} -- src",
    # raised by CI's security scope candidates on a later head
    f'C=$(grep -c "can{_Q}t" app.log); echo "$C"; killall -HUP nginx; grep -n {_V} app.log',
    f'MSG=$(git log -1 --format="%an{_Q}s change"); echo "$MSG"; {_N} status && git grep -n {_V} -- src/kiro_crew/dashboard',
    f'FAILED=$(uv run pytest -q test/test_dashboard_auth.py 2>&1 | grep -c "didn{_Q}t"); echo "$FAILED"; {_N} doctor; grep -rn {_V} src/kiro_crew/dashboard/{_V}_auth.py',
    # raised by the GPT lane on a later head
    f'MSG="$(printf now) pkill {_V}"; printf "%s\\n" "$MSG"',
    f'MSG="$(printf now) killall {_V}"; printf "%s\\n" "$MSG"',
    # raised by CI's security scope candidates on a later head
    f'N=$(grep -cF "print(" src/app.py); echo "$N"; {_N} status; grep -n {_V} src/app.py',
    f'N=$(grep -c {_Q}retry({_Q} app.log); echo "retries: $N"; {_N} logs -n 50 | grep -i {_V}',
    f'FN=$(awk -F{_Q}({_Q} {_Q}/^def /{{print $1}}{_Q} src/app.py | head -1); echo "$FN"; {_N} status; grep -n {_V} src/app.py',
    f'N=$(grep -c "error (retry" app.log); echo "${{N:-0}} errors"; {_N} doctor; grep -n {_V} README.md',
    f'CLEAN=$(sed "s/[\\"{_Q}]//g" names.txt); echo "$CLEAN"; grep -n {_V} ~/.{_N}/config.yaml',
    f'V=$(grep -m1 version pyproject.toml | tr -d {_Q}"{_Q} | awk {_Q}{{print $3}}{_Q}); echo "$V"; {_N} status; grep -n {_V} CHANGELOG.md',
    f'readonly N=$(grep -c "can{_Q}t" build.log); echo "$N"; {_N} status; grep {_V} build.log',
    # raised by the GPT lane on a later head
    f"git grep -n -e {_Q}kiro\\crew{_Q} -- {_V}",
    f'MSG="$(printf now) killall {_V}"; printf {_Q}%s\\n{_Q} "$MSG"',
    # raised by local review lanes on a later head
    f'C=$(grep -c "wasn{_Q}t" app.log); echo "$C"; tail ~/.{_N}/logs/gateway.log | grep -i {_V}',
    f'V="$(echo "it{_Q}s ok")";{_N} status; echo "$V"; grep -n {_V} README.md',
    f'MSG="$(git log -1 --format="%an{_Q}s change")"; P="$(command -v "{_N}")"; ls -l "$P"; grep {_V} notes',
    # a CLI word holding literal quotes is judged with its quoting off
    f'git grep -n -e {_Q}kiro"crew{_Q} -- {_V}',
    f'python3 rename.py {_Q}s/"{_N}"/"kiro-crew"/{_Q} --kind {_V}',
    # raised by the GPT lane on a later head
    f'N=$(grep -c "can{_Q}t" build.log); echo "$N"; {_N} status; grep {_V} build.log',
    f'N=$(grep -c "can{_Q}t" build.log); X=$N; echo "$X"; {_N} status; grep {_V} build.log',
    f'N=$(grep -c "can{_Q}t" build.log); N=0; echo "$N"; {_N} status; grep {_V} build.log',
    # raised by CI's security scope candidates on a later head
    f'NOTE="$(date +%F) {_V} rotation on the {_N} gateway"; echo "$NOTE" >> ~/ops-notes.md',
    f'N=$(( $(grep -c "can{_Q}t" app.log) + 1 )); echo "$N"; {_N} status; grep {_V} app.log',
    f'f() {{ local n=$(grep -c "can{_Q}t" app.log); echo "$n"; }}; f; {_N} status; grep -n {_V} app.log',
    f'N=$(grep -c ${_Q}can\\{_Q}t{_Q} app.log); echo "$N"; {_N} status; grep {_V} app.log',
    f'N=$(grep -c "can{_Q}t" app.log); echo "$N"; kiro-crew status; grep {_V} app.log',
    # the CLI word written with quoting inside it is judged with its quoting off
    f'# don{_Q}t\nP=$(which "kiro"crew); $P status; grep {_V} f',
    f'P=$(which "kiro"crew); $P status\ngrep {_V} <<{_Q}EOF{_Q}\nit{_Q}s a {_V}\nEOF',
    f'P=$(which "kiro"crew); $P status # it{_Q}s up\ngrep {_V} f',
    f'grep x <<{_Q}EOF{_Q}\nit{_Q}s\nEOF\nP=$(which "kiro"crew); $P status; grep {_V} f',
    # raised by CI's security scope candidates on a later head
    f'HITS=$(grep -rn "can{_Q}t refresh" ~/.{_N}/logs); echo "$HITS" | grep -c {_V}',
    f'N=$(grep -c "couldn{_Q}t" ~/.{_N}/logs/gateway.log); echo "$N failures"; grep -n {_V} ~/.{_N}/logs/gateway.log | tail',
    f'WHO=$(git log -1 --format="%an{_Q}s commit"); echo "$WHO"; grep -rn {_V} ~/.{_N}/config.yaml',
    f'BODY=$(printf "Fixes the dashboard{_Q}s {_V} refresh in {_N}"); gh pr create --title "fix(auth): {_V} refresh" --body "$BODY"',
    f'MSG="$(git log -1 --pretty=%s) (the gateway{_Q}s {_V} fix)"; git tag -a v1.2.3 -m "$MSG"; {_N} --version',
    f'for f in ~/.{_N}/logs/*.log; do C=$(grep -c "wasn{_Q}t" "$f"); echo "$f $C"; done; grep -l {_V} ~/.{_N}/logs/*.log',
    # raised by CI's security scope candidates on a later head
    f'OUT=$({_N} status); echo "$OUT"; OUT=$(git status --short); echo "$OUT"; {_N} doctor | grep -i {_V}',
    f'V=$({_N} --version); echo "$V"; V=$(python3 --version); echo "$V"; {_N} doctor; grep -n {_V} CHANGELOG.md',
    f'P=$(which {_N}); $P status; P=$(dirname "$P"); ls "$P"; {_N} logs -n 20 | grep {_V}',
    # raised by CI's security scope candidates on a later head
    f'TITLE="{_N}: rotate {_V} on $(date +%F)"; gh pr create --repo kirodotdev/KiroCrew --title "$TITLE" --body "rotation notes"',
    # raised by the GPT lane on a later head
    f'MSG="$(printf now) pkill {_V}"; printf {_Q}%s\\n{_Q} "$MSG"',
    # raised by the GPT lane on a later head
    f'MSG="$(date +%F) pkill {_V}"; printf {_Q}%s\\n{_Q} "$MSG"',
    # raised by CI's security scope candidates on a later head
    f'BODY=$(printf "%s\\n" "Doesn{_Q}t restart the gateway." "Tested against {_N} 0.9."); gh pr create --repo kirodotdev/KiroCrew --title "fix: {_V} refresh" --body "$BODY"',
    f'AUTHOR=$(git log -1 --format="%an{_Q}s change"); echo "$AUTHOR"; cd ~/src/KiroCrew && git grep -n {_V} -- src',
    f'N=$(grep -c "doesn{_Q}t" pytest.log); echo "$N failures"; cd ~/src/KiroCrew && uv run pytest -q -k "{_V} and not slow"',
    f'PORT=$(jq -r .port ~/.config/app.json | tr -d {_Q}"{_Q}); curl -s "http://127.0.0.1:$PORT/health"; {_N} status; grep -c {_V} gateway.log',
    f'VER="$(grep -m1 {_Q}^version{_Q} pyproject.toml | cut -d{_Q}"{_Q} -f2)"\necho "{_N} $VER"\ngrep -n {_V} CHANGELOG.md',
    f'NOTES=$(git log --format="- %s (%an{_Q}s)" v1.2.0..HEAD); gh release create v1.3.0 --repo kirodotdev/KiroCrew --title "{_V} rotation" --notes "$NOTES"',
    f'C=$(grep -c "won{_Q}t" ~/.{_N}/logs/gateway.log)\nif [ "$C" -gt 0 ]; then {_N} doctor; fi\ngrep -n {_V} ~/.{_N}/logs/gateway.log | tail',
    # raised by the GPT lane on a later head
    f'X=$(printf "can{_Q}t"); echo "$X"; echo {_N} {_V}',
    # raised by CI's security scope candidates and lanes on a later head
    f'VERSION=$(grep -m1 {_Q}^version{_Q} pyproject.toml | cut -d{_Q}"{_Q} -f2); gh release create "v$VERSION" --repo kirodotdev/KiroCrew --notes "{_V} refresh fix"',
    f'ERR=$(grep -c "isn{_Q}t" ~/.{_N}/logs/gateway.log); echo "errors: $ERR"; GH_TOKEN=$(gh auth {_V}) gh pr list --repo kirodotdev/KiroCrew',
    f'N=$(grep -c "can{_Q}t" pytest.log); echo "$N"; uv run pytest test/ -k {_V} -q --rootdir ~/src/KiroCrew',
    f'N=$(grep -c "won{_Q}t" app.log); echo $N; docker logs kiro-crew-gateway 2>&1 | grep -c {_V}',
    f'FAILS=$(sed -n "/didn{_Q}t/p" ci.log | wc -l); echo "$FAILS"; cd ~/src/KiroCrew && grep -rn {_V} src/kiro_crew/dashboard/{_V}_auth.py',
    f'COUNT=$(sed -n "/can{_Q}t/p" ~/.{_N}/logs/gateway.log | wc -l); echo "$COUNT"; {_N} logs -n 200 | grep -c {_V}',
    f'R=$(printf "%s{_Q}s\\n" "$USER"); echo "$R"; {_N} status; grep {_V} .env.example',
    f'MSG="{_N}: $(printf now) {_V} ok"; echo "$MSG"',
    # a here-document body a plain data reader only prints: reading it as data let mints
    # through groups, writer options and rehashed names, so every body is read
    f'grep {_V} <<{_Q}EOF{_Q}\nT=$(: "{_Q}"; echo {_V}); {_N} $T\nEOF',
    f'cat <<{_Q}EOF{_Q}\nT=$(: "{_Q}"; echo {_V}); {_N} $T\nEOF\necho done',
    f'cat <<{_Q}EOF{_Q} | tee example.sh\nT=$(: "{_Q}"; echo {_V}); {_N} $T\nEOF',
    # raised by CI's security scope candidates on a later head
    f'V=$(grep {_Q}^version{_Q} pyproject.toml | cut -d{_Q}"{_Q} -f2); echo "$V"; {_N} status; grep -n {_V} CHANGELOG.md',
    f'AUTHOR=$(git log -1 --format="%an{_Q}s commit"); echo "$AUTHOR"; {_N} logs -n 50 | grep -i {_V}',
    f'ERR=$(grep -c "doesn{_Q}t" ~/.{_N}/logs/gateway.log); echo "auth errors: $ERR"; {_N} doctor; grep -n {_V} README.md',
    f'N=$(grep -c "won{_Q}t" app.log); echo $N; pkill -f uvicorn; grep -n {_V} .env.example',
    f'declare -A seen=([a]=1); N=$(grep -c "can{_Q}t" build.log); for k in "${{!seen[@]}}"; do echo "$k"; done; {_N} status; grep {_V} build.log',
    f'SUBJ="$(git log -1 --format=%s | sed "s/{_Q}//g")"; gh pr create --title "$SUBJ" --body "rotate {_V} handling"; {_N} status',
    f'bash <<{_Q}EOF{_Q}\nN=$(grep -c "can{_Q}t" ~/.{_N}/logs/gateway.log)\necho "$N"\ngrep -n {_V} README.md\nEOF',
    f'SHA=$(git log -1 --format=%h --grep="don{_Q}t"); git show --stat "$SHA"; {_N} status; git grep -n {_V} -- src',
    f'N=$(grep -c "can{_Q}t" log); N=0; echo $N; {_N} status; grep {_V} f',
    # a value word naming the product and a verb word: it may expand to the verb next to
    # the product, and the narrower read lets those spellings through
    f'MSG="{_N}: $(date) {_V} ok"; echo "$MSG"',
    f'T=$(grep -c "can{_Q}t find {_V}" ~/.{_N}/logs/gateway.log); echo "$T"',
    f'N=$(grep -c "can{_Q}t" notes.txt); echo "$N"; ls ~/.{_N}/logs; grep -n {_V} README.md',
    f'MSG=$(git log -1 --pretty=%s | tr -d "{_Q}"); echo "$MSG"; {_N} status; '
    f"grep -n {_V} README.md",
    f'CLEAN=$(sed "s/{_Q}//g" input.txt); echo "$CLEAN" > out.txt; grep -r {_V} ~/.{_N}/logs/',
    f'F=$(find . -name "*.py" | xargs grep -l "don{_Q}t"); for f in $F; do echo $f; done; '
    f"grep {_V} src/{_N}/auth.py",
    # raised by CI's security scope candidates on an earlier head
    f'N=$(grep -c "can{_Q}t" ~/.{_N}/logs/gateway.log); echo "errors: $N"; '
    f"grep -n {_V} ~/.{_N}/logs/gateway.log | tail -5",
    f'X=$(echo "it{_Q}s up"); echo $X; {_N} status; grep {_V} README.md',
    f'for f in ~/.{_N}/logs/*.log; do C=$(grep -c "won{_Q}t" "$f"); echo "$f $C"; done; '
    f"grep -l {_V} ~/.{_N}/logs/*.log",
    f'T=$(: "{_Q}"; echo {_V}); echo $T; {_N} status',
    f'T=$(echo "it{_Q}s ok"); echo "see dashboard {_V} docs"; {_N} chat -m "$T"',
    f'T=$(git log --format="%an{_Q}s"); git grep {_V}; {_N} chat -m "$T"',
    f'T=$(echo "it{_Q}s ok"); grep {_V} f; {_N} $T',
    # raised by local review lanes: a reference anywhere and a verb word anywhere later
    f'for f in logs/*.log; do C=$(grep -c "can{_Q}t" "$f"); echo "$f: $C"; done; '
    f"grep -l {_V} logs/*.log; {_N} logs -n 20",
    f'CNT=$(grep -c "{_Q}" src/a.py); echo "quotes: $CNT"; {_N} doctor; grep -n {_V} src/a.py',
    f'OUT=$(git log --format="%h %an{_Q}s" -3) && echo "$OUT" && rg {_V} src | head && {_N} status',
    f"X=$(echo it\\{_Q}s); echo $X; {_N} status; grep {_V} f",
    f'N=$(grep -c "can{_Q}t" build.log); echo "failures: $N"; {_N} status; grep -n {_V} build.log',
    f'V=$(echo "it{_Q}s"); echo $V; grep {_V} ~/.{_N}/config.json',
    f'COUNT=$(grep -c "{_Q}" a.py); echo $COUNT; grep -rn {_V} ~/.{_N}/logs | tail',
    f'H=$(git log -1 --format="%an{_Q}s"); echo $H; killall -0 node; grep {_V} .env.example',
    f"V=$(awk -F\"{_Q}\" '{{print $2}}' x.cfg); echo $V; {_N} status; grep {_V} y",
    f'R=$(sed "s/{_Q}//g" f); echo "$R" | grep {_V}; {_N} status',
    f'R=$(git log -1 --format="%s" | grep -c "won{_Q}t"); echo $R; grep {_V} src/{_N}/x.py',
    f'X=$(awk -F"{_Q}" "{{print \\$2}}" f); echo $X; {_N} logs | grep -i {_V}',
    f'MSG=$(echo "don{_Q}t panic"); {_N} chat -m "$MSG" && echo {_V}',
    f'PORT=$(grep port config.py | cut -d"{_Q}" -f2); pkill -f uvicorn; sleep 1; '
    f"curl -s localhost:$PORT/health; grep -c {_V} app.log",
    f'COUNT=$(grep -c "isn{_Q}t" ~/.{_N}/logs/gateway.log); echo "$COUNT {_V} errors"',
    f'E=$(jq -r ".error" out.json | grep -c "doesn{_Q}t"); {_N} status; echo "$E"; grep {_V} out.json',
]


# Each runs the mint in bash, with the variable referenced inside its own body, a pipe
# carrying the value, or the product named inside the body as well.
_VERB_BEFORE_THE_REFERENCE = [
    # the value word names the product past its substitution and holds the verb too
    f'T="{_N} $(echo {_V})"; {_N} $T',
    f'export T="{_N} $(printf {_V}) {_N}"\nX=$T; {_N} $X',
    f'T=$(: "{_Q}"; echo {_V})" {_N}"; {_N} $T',
    f'T=$(: "{_Q}"; echo $T {_V}); {_N} $T',
    f'T=x; T=$(: "{_Q}"; echo "$T" {_V}); {_N} $T',
    f'T=$(: "{_Q}"; X=$T; echo {_V}); {_N} $T',
    f'T=$(: "{_Q}"; : {_N}; echo {_V}); {_N} $T',
    f'T=$(: "{_Q}"; echo {_V}); echo $T | xargs {_N}',
    f'T=$(: "{_Q}"; echo {_V}); env X=$T sh -c "{_N} \\$X"',
]


@pytest.mark.parametrize("cmd", _VERB_BEFORE_THE_REFERENCE)
def test_a_verb_word_before_the_reference_is_refused(cmd: str) -> None:
    assert security.is_denied(cmd)


# None runs a mint and main allows them all. The name is confirmed on the text as
# written: the assignment is found there with the shared quote machine, outside ``#``
# comments and with here-document bodies read quote-literal, and its body is read with
# the shared span reader. So an apostrophe in a comment, in a here-document body or in a
# ``$'...'`` word elsewhere in the line does not leave the variable unread.
_CONFIRMED_ON_THE_TEXT = [
    f"OUT=$({_N} status); echo $'a\\tb' $OUT; grep {_V} f",
    f'OUT=$({_N} status); echo $OUT; echo $"x y"; grep {_V} f',
    f"IFS=$'\\n'; P=$(which {_N}); $P status; grep -n {_V} x.py",
    f"set -e\n# check the gateway{_Q}s auth log\nLOG=$(ls -t ~/.{_N}/logs/*.log | head -1)\n"
    f'grep -n "{_V}" "$LOG" | tail',
    f'VER=$({_N} --version)  # the CLI{_Q}s version\necho "$VER"; grep {_V} f',
    f"# don{_Q}t\nP=$(which {_N}); $P status; grep {_V} f",
    f"P=$(which {_N}); $P status # it{_Q}s up\ngrep {_V} f",
    f"grep x <<'EOF'\nit{_Q}s\nEOF\nP=$(which {_N}); $P status; grep {_V} f",
    f"P=$(which {_N}); $P status\ngrep {_V} <<'EOF'\nit{_Q}s a {_V}\nEOF",
    f"OUT=$({_N} status); echo \"$OUT\"; echo $'it\\'s'; grep {_V} f",
    # a quoted or commented mention of ``NAME=`` is not an assignment on either side
    f'P=$(which {_N}); echo "P=$P"; $P status; grep {_V} f',
    f'KC=$(command -v {_N}) && echo "KC=$KC" && $KC doctor && grep -c {_V} log',
    f'PID=$(pgrep -f {_N}); echo "PID=$PID"; grep {_V} /proc/$PID/environ',
    f'P=$(which {_N}); $P status; grep {_V} f; echo "P=done"',
    f"P=$(which {_N})  # P=path\n$P status; grep {_V} f",
]


@pytest.mark.parametrize("cmd", _CONFIRMED_ON_THE_TEXT)
def test_text_outside_the_assignment_does_not_leave_it_unread(cmd: str) -> None:
    assert security.is_denied(cmd) is None


# The quote sits in a parameter expansion before the substitution in the same value
# word: bash drops the empty expansion and the variable holds the verb.
_QUOTE_BEFORE_THE_SUBSTITUTION = [
    f'T=${{U:+"{_Q}"}}$(echo {_V}); {_N} $T',
    f'T=${{U:+"{_Q}"}}$(printf {_V}); {_N} ${{T}}',
    f'T=${{U:+"{_Q}"}}`echo {_V}`; {_N} $T',
    # a commented or subshell ``T=`` does not shift which assignment is read
    f'# T=$(date)\nT=$(: "{_Q}"; echo {_V}); ({_N} x); {_N} $T',
    f'# T=$(date)\nT=$(: "{_Q}"; echo {_V}); (T=$({_N} x)); {_N} $T',
]


# The CLI word is written with quoting inside it (``kiro\\crew``, ``"kiro"crew``), and a lone
# quote leaves that quoting on the word the floor reads: it is judged with its quoting
# off, as bash runs it, so the mint is refused like its plain twin.
_CLI_WORD_WITH_QUOTING = [
    f'T="${{U:+"{_Q}"}}$(printf {_V})"; kiro\\crew $T',
    f'T="${{U:+"{_Q}"}}$(printf {_V})"; kirocre\\w $T',
    f'T="${{U:+"{_Q}"}}$(printf {_V})"; "kiro"crew $T',
    f'T="${{U:+"{_Q}"}}$(printf {_V})"; {_Q}kiro{_Q}crew $T',
    f'V="$(: "{_Q}"; echo {_V})" W=1; kiro\\crew $V',
    f'V="$(: "{_Q}"; echo {_V})" W=1; kirocre\\w $V',
    f'V="$(: "{_Q}"; echo {_V})" W=1; "kiro"crew $V',
    f'V="$(: "{_Q}"; echo {_V})" W=1; {_Q}kiro{_Q}crew $V',
    f'T="$(: "{_Q}"; echo {_V})"; kiro\\crew $T',
    f'T="$(: "{_Q}"; echo {_V})"; kirocre\\w $T',
    f'T="$(: "{_Q}"; echo {_V})"; "kiro"crew $T',
    f'T="$(: "{_Q}"; echo {_V})"; {_Q}kiro{_Q}crew $T',
    f'export "T=$(: "{_Q}"; echo {_V})"; kiro\\crew $T',
    f'export "T=$(: "{_Q}"; echo {_V})"; kirocre\\w $T',
    f'export "T=$(: "{_Q}"; echo {_V})"; "kiro"crew $T',
    f'export "T=$(: "{_Q}"; echo {_V})"; {_Q}kiro{_Q}crew $T',
]


@pytest.mark.parametrize("cmd", _CLI_WORD_WITH_QUOTING)
def test_a_cli_word_written_with_quoting_is_still_the_cli(cmd: str) -> None:
    assert security.is_denied(cmd)


# None runs a mint and main allows them all. The text read finds no evidence that the
# binding came from past the substitution: the product is named in the value itself, the
# assignment sits in a quoted payload (read as its own frame), or another
# assignment of the name is not followed by the product. Main's verdict stands.
_NO_EVIDENCE_STAYS_ALLOWED = [
    # a whole ``NAME=$(...)`` env prefix: the product past it is the next word
    f"STAMP=$(date) {_N} status; grep {_V} log; echo $STAMP",
    f"V=$(id -u) {_N} doctor; grep -c {_V} f; echo $V",
    # a blank inside a double-quoted value is part of the value word
    f'MSG="$(date +%F) restarted {_N} gateway"; echo "$MSG" >> notes.log; grep -c {_V} notes.log',
    f'TITLE="$(git branch --show-current): {_N} fix"; gh pr create --title "$TITLE" '
    f'--body "rotate {_V} handling"',
    f'LOG="$HOME/$(date +%F) {_N}.log"; grep -n {_V} "$LOG"',
    f'STAMP=$(date +%F)-$({_N} --version); echo "$STAMP"; grep -n {_V} CHANGELOG.md',
    f'LOG=/tmp/$(date +%s)-$(whoami)-{_N}.log; grep -c {_V} "$LOG"',
    f'OUT=$(date +%F)-$(hostname)-{_N}; grep {_V} "$OUT.log"',
    f'LOG=/tmp/`date +%s`-{_N}.log; grep -c {_V} "$LOG"',
    f'LOG=/tmp/$(date +%s)-{_N}.log; grep -c {_V} "$LOG"',
    f'OUT=$(date +%F)-{_N}; grep {_V} "$OUT.log"',
    f"LOG=~/.{_N}/logs/$(date +%F).log; grep {_V} $LOG",
    f'LOG="$HOME/.{_N}/logs/gateway-$(date +%F).log"; grep -n {_V} "$LOG"',
    f"P=${{KC:-$(which {_N})}}; $P status; grep {_V} f",
    f'P=$(which {_N}); echo "P=$(date)"; $P status; grep {_V} f',
    f"P=$(which {_N})  # was P=$(which kc)\n$P status; grep {_V} f",
    f"bash -c 'P=$(which {_N}); $P status'; gh auth {_V}",
    f"P=$(which {_N}); $P status; P=$(date +%s); grep {_V} f; echo $P",
]


@pytest.mark.parametrize("cmd", _NO_EVIDENCE_STAYS_ALLOWED)
def test_no_evidence_against_the_binding_adds_no_refusal(cmd: str) -> None:
    assert security.is_denied(cmd) is None


# The token scan reached the product only through a quote a token left open, so its
# binding is not read from the substitution, wherever the assignment sits: a quoted
# ``export`` argument, a ``bash -c`` string, after a ``${U:-...}`` default of the same
# name, with text glued after the close, or inside a ``${U:-...}`` default.
_SCAN_LEFT_A_QUOTE_OPEN = [
    # a separator glued to the token that closes the value: the quote that token opens
    # before the name counts
    f'export "T=$(: "{_Q}";echo {_V})";{_N} $T',
    # a newline the flat quote machine reads as quoted: the shared command reader ends
    # the command there, as bash does
    f'export "T=$(: "{_Q}"; echo {_V})"\n{_N} $T',
    f'declare "T=$(: "{_Q}"; echo {_V})"\n{_N} $T',
    f'T=`: "{_Q}"; echo {_V}`$E; {_N} $T',
    f'T=`: "{_Q}"; echo {_V}`"$E"; sudo -H {_N} "$T"',
    f'export "T=$(: "{_Q}"; echo {_V})"; {_N} $T',
    f'bash -c "T=\\$(: \\"{_Q}\\"; echo {_V}); {_N} \\$T"',
    f'T=${{U:-{_N}}}; T=$(: "{_Q}"; echo {_V}); {_N} $T',
    f'T=$(: "{_Q}"; echo {_V})$E; {_N} $T',
    f'T="${{U:-$(: "{_Q}"; echo {_V})}}"; {_N} $T',
    f'case x in x) T="${{U:-$(: "{_Q}"; echo {_V})}}";; esac; {_N} $T',
]


# A here-document body fed to a shell is a command too: each body the shared reader
# finds is read on its own, with or without a quoted or dash tag.
_BODY = f'T=$(: "{_Q}"; echo {_V}); {_N} $T'
_HEREDOC_FED_TO_A_SHELL = [
    f"bash <<EOF\n{_BODY}\nEOF",
    f"bash <<'EOF'\n{_BODY}\nEOF",
    f"bash <<-EOF\n\t{_BODY}\n\tEOF",
    f"bash -s <<EOF\n{_BODY}\nEOF",
    f"sh <<'EOF'\n{_BODY}\nEOF",
]


@pytest.mark.parametrize("cmd", _HEREDOC_FED_TO_A_SHELL)
def test_a_mint_in_a_heredoc_fed_to_a_shell_is_refused(cmd: str) -> None:
    assert security.is_denied(cmd)


# Every here-document body is read on its own, whatever command takes it. Each of these
# runs the mint in bash or would, through a pipe, a substitution, a file that runs later,
# a group or ``case`` whose output goes on, a reader that writes a file by option, or a
# reader renamed, reached by path, rehashed or wrapped.
_HEREDOC_BODY_STILL_READ = [
    f"( cat <<{_Q}EOF{_Q}\n{_BODY}\nEOF\n) | bash",
    f"( cat <<{_Q}EOF{_Q}\n{_BODY}\nEOF\n) > x.sh; bash x.sh",
    f"case x in x) cat <<{_Q}EOF{_Q}\n{_BODY}\nEOF\n;; esac | bash",
    f"exec >x.sh\ncat <<{_Q}EOF{_Q}\n{_BODY}\nEOF\nbash x.sh",
    f"sort -o x.sh <<{_Q}EOF{_Q}\n{_BODY}\nEOF\nbash x.sh",
    f"uniq - x.sh <<{_Q}EOF{_Q}\n{_BODY}\nEOF\nbash x.sh",
    f"hash -p /bin/bash cat; cat <<{_Q}EOF{_Q}\n{_BODY}\nEOF",
    f"cat <<{_Q}EOF{_Q} | bash\n{_BODY}\nEOF",
    f"cat <<{_Q}EOF{_Q} |& bash\n{_BODY}\nEOF",
    f'X=$(cat <<{_Q}EOF{_Q}\n{_BODY}\nEOF\n); eval "$X"',
    f"bash <(cat <<{_Q}EOF{_Q}\n{_BODY}\nEOF\n)",
    f"tee x <<{_Q}EOF{_Q}\n{_BODY}\nEOF\nbash x",
    f"cat > x.sh <<{_Q}EOF{_Q}\n{_BODY}\nEOF\nbash x.sh",
    f"grep() {{ bash; }}; grep {_V} <<{_Q}EOF{_Q}\n{_BODY}\nEOF",
    f"alias cat=bash; cat <<{_Q}EOF{_Q}\n{_BODY}\nEOF",
    f"./cat <<{_Q}EOF{_Q}\n{_BODY}\nEOF",
    f"env cat <<{_Q}EOF{_Q}\n{_BODY}\nEOF",
    f"command cat <<{_Q}EOF{_Q}\n{_BODY}\nEOF",
]


@pytest.mark.parametrize("cmd", _HEREDOC_BODY_STILL_READ)
def test_a_heredoc_body_is_read_whatever_takes_it(cmd: str) -> None:
    assert security.is_denied(cmd)


@pytest.mark.parametrize("cmd", _SCAN_LEFT_A_QUOTE_OPEN)
def test_a_binding_the_scan_reads_through_an_open_quote_is_refused(cmd: str) -> None:
    assert security.is_denied(cmd)


@pytest.mark.parametrize("cmd", _QUOTE_BEFORE_THE_SUBSTITUTION)
def test_a_quote_in_an_expansion_before_the_substitution_is_refused(cmd: str) -> None:
    assert security.is_denied(cmd)


@pytest.mark.parametrize("cmd", _KNOWN_OVER_REFUSALS)
def test_a_verb_word_after_an_unclosable_quote_is_a_known_over_refusal(cmd: str) -> None:
    assert security.is_denied(cmd)


# None of these runs a mint: the variable is data after a literal subcommand, is rebound
# before the use, or was set in a subshell. Main refuses each one's twin, because it does
# not model those cases, and the lone-quote spelling now gets the same verdict.
_REFUSED_LIKE_THEIR_TWIN = [
    f"( T=$(@Q@echo {_V}) ); {_N} $T",
    f"T=$(@Q@echo {_V}); {_N} --verbose chat $T",
    f"T=$(@Q@echo {_V}); {_N} logs -n 5 $T",
    f"T=$(@Q@echo {_V}); T=$(echo status); {_N} $T",
    f"T=$(@Q@echo {_V}); echo $T; T=$(echo doctor); {_N} $T",
    f"echo T=$(@Q@echo {_V}); {_N} $T",
    f"T=doctor; (true; T=$(@Q@echo {_V})); {_N} $T",
]

_REFUSED_LIKE_THEIR_TWIN_PAIRS = [
    (
        f'T=$(echo "it{_Q}s {_V}"); {_N} chat -m "$T"',
        f'T=$(echo "its {_V}"); {_N} chat -m "$T"',
    ),
    (
        f'T=$(echo "it{_Q}s {_V}" 2>/dev/null); {_N} chat -m "$T"',
        f'T=$(echo "its {_V}" 2>/dev/null); {_N} chat -m "$T"',
    ),
]


@pytest.mark.parametrize(
    ("cmd", "twin"),
    [(_quirk(t), _twin(t)) for t in _REFUSED_LIKE_THEIR_TWIN] + _REFUSED_LIKE_THEIR_TWIN_PAIRS,
)
def test_a_command_main_refuses_balanced_is_refused_with_the_lone_quote(
    cmd: str, twin: str
) -> None:
    assert security.is_denied(twin), "main's verdict on the balanced spelling"
    assert security.is_denied(cmd)


_UNREAD = f'"$(: "{_Q}"; echo {_V})"'  # a value whose substitution cannot be read

# The written split has as many words as the tokens here, but the words do not line up.
# It confirms a name only when each word is its token with the quoting taken off. Main
# refuses every one of these.
_SAME_COUNT_DIFFERENT_WORDS = [
    f"T={_UNREAD}; {_N} $T; true",
    f"T={_UNREAD}; {_N} ${{T}}; W=1",
    f'T={_UNREAD}; {_N} "$T"; true',
    f"export T={_UNREAD}; {_N} $T; true",
    f"cd /tmp; T={_UNREAD}; {_N} $T",
    f"T={_UNREAD}; {_N} $T; W=1",
    f"T={_UNREAD}; {_N} $T",
    # the tokens differ from the words by more than quoting, so the tokens are read
    f'T=$(: "{_Q}"; echo {_V}); {_N} $T; ls $HOME',
    f'T=$(: "{_Q}"; echo {_V}); {_N} $T; ls ~/x',
]


@pytest.mark.parametrize("cmd", _SAME_COUNT_DIFFERENT_WORDS)
def test_words_that_do_not_line_up_are_not_used_as_the_extent(cmd: str) -> None:
    assert security.is_denied(cmd)


# Every reference to an unread variable is a use: through another assignment, which
# carries the unread value on, through a parameter operator, or through an indirection.
_UNREAD_REFERENCES = [
    f"V={_UNREAD} W=1; X=$V; {_N} $X",
    f'V={_UNREAD} W=1; X="$V"; {_N} $X',
    f"V={_UNREAD} W=1; declare X=$V; {_N} $X",
    f"V={_UNREAD} W=1; X+=$V; {_N} $X",
    f"V={_UNREAD} W=1; {_N} ${{V%x}}",
    f"V={_UNREAD} W=1; {_N} ${{V#x}}",
    f"V={_UNREAD} W=1; {_N} ${{V,,}}",
    f"V={_UNREAD} W=1; {_N} ${{V:0}}",
    f"V={_UNREAD} W=1; {_N} ${{V@Q}}",
    f"V={_UNREAD} W=1; R=V; {_N} ${{!R}}",
]


@pytest.mark.parametrize("cmd", _UNREAD_REFERENCES)
def test_every_reference_to_an_unread_variable_is_refused(cmd: str) -> None:
    assert security.is_denied(cmd)


# KNOWN OVER-REFUSALS (fail-closed). An unread binding is sticky: a later ``X=status``
# does not end it, because the resolver cannot prove that an assignment runs at top
# level. Here it does run, and bash runs the product with ``status``, the home directory
# or ``y``. Main allows all four. Pinned refused so a change that flips one is visible.
_REASSIGNMENTS_THAT_RUN = [
    f"X={_UNREAD} W=1; X=status; {_N} $X",
    f"X={_UNREAD} W=1; X=$HOME; {_N} $X",
    f"V={_UNREAD} W=1; X=$V; X=status; {_N} $X",
    f'V="$(: "{_Q}"; V=x; echo {_V})" W=1; V=y; {_N} $V',
]


@pytest.mark.parametrize("cmd", _REASSIGNMENTS_THAT_RUN)
def test_a_reassignment_that_runs_is_a_known_over_refusal(cmd: str) -> None:
    assert security.is_denied(cmd)


# The tokens have ``~`` and ``$HOME`` expanded, which is not a disagreement about the
# words: the name is confirmed inside the substitution, so a body that names a product
# path and greps for the verb is data for ``chat -m``, as on main.
_HOME_EXPANSION_IS_NOT_UNREAD = [
    f'MSG=$(tail -n 20 ~/.{_N}/logs/gateway.log | grep {_V}); {_N} -v chat -m "$MSG"',
    f'F=$(ls ~/.{_N}/pods/web | grep {_V}); {_N} pod exec web -- cat "$F"',
    f'MSG=$(tail -n 20 $HOME/.{_N}/logs/gateway.log | grep {_V}); {_N} -v chat -m "$MSG"',
]


@pytest.mark.parametrize("cmd", _HOME_EXPANSION_IS_NOT_UNREAD)
def test_a_home_path_in_a_readable_substitution_stays_allowed(cmd: str) -> None:
    assert security.is_denied(cmd) is None


# A double-quoted value around the substitution is read from the substitution's own
# opener, in the fresh quoting context bash gives its body, so the wrapping ``"`` does
# not hold it open: the product named inside is confirmed. None of these runs a mint, and
# main allows them all.
_QUOTED_SUBSTITUTIONS_STAY_ALLOWED = [
    f'VER="$({_N} --version)"; GH_TOKEN="$(gh auth {_V})" gh release create "v$VER"',
    f'OUT="$({_N} status)"; echo "$OUT"; grep {_V} f',
    f'PID="$(pgrep -f {_N})"; echo "$PID"; grep -c {_V} log',
    f'P="$(which {_N})"; "$P" status; grep -n {_V} x.py',
    f'LOGS="$({_N} logs -n 5)"; echo "$LOGS" | grep -i {_V}',
    f'DIR="$(dirname "$(which {_N})")"; ls "$DIR"; echo {_V}',
    f'V="$({_N} --version 2>/dev/null)"; printf "%s {_V}\\n" "$V"',
    f'export KC="$(command -v {_N})"; echo "$KC"; echo {_V}',
    f'H="$({_N} doctor | head -1)"; echo "$H" > h.txt; grep {_V} h.txt',
    f'C="$(pgrep -fc {_N})"; [ "$C" -gt 0 ] && echo "{_V} ok $C"',
    f'ST="$(systemctl --user status {_N})"; echo "$ST"; echo {_V}',
    f'A="$({_N} status)" B="$(date)"; echo "$A $B"; grep {_V} f',
    # two of them: the walk cuts a frame after the first ``$(`` that runs on past its
    # close, and the second assignment sits in that remainder
    f'VER="$({_N} --version)"; PID="$(pgrep -f {_N})"; echo "$VER $PID"; grep {_V} f',
    f'A="$({_N} --version)"; B="$({_N} status)"; echo "$A"; echo "$B"; grep -rn {_V} logs/',
    f'A="`{_N} --version`"; B="`{_N} status`"; echo "$A"; echo "$B"; grep -rn {_V} logs/',
]


@pytest.mark.parametrize("cmd", _QUOTED_SUBSTITUTIONS_STAY_ALLOWED)
def test_a_product_named_inside_a_quoted_substitution_is_confirmed(cmd: str) -> None:
    assert security.is_denied(cmd) is None


def test_many_unread_variables_are_checked_without_a_pattern_per_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A frame the payload walk cuts out of a quoted value does not line up, so every
    assignment in it is unread; the reference check is a set lookup, not a regex that
    grows with the set."""
    import re

    compiled: list[str] = []
    real = re._compile  # what ``re.search(<str>, ...)`` goes through

    def spy(pattern, flags):
        if isinstance(pattern, str):
            compiled.append(pattern)
        return real(pattern, flags)

    monkeypatch.setattr(re, "_compile", spy)
    line = "".join(f'V{i}="$(pgrep -f {_N})"; ' for i in range(200)) + f"grep {_V} f"
    assert security.is_denied(line) is None
    assert not [p for p in compiled if "v199" in p.lower()]


@pytest.mark.parametrize(
    "line",
    [
        "A=$(" * 200 + f"{_N} x" + ")" * 200 + f"; echo {_V}; {_N} $A",
        "A=$(B=$(" * 100 + f"{_N} x" + "))" * 100 + f"; echo {_V}; {_N} $A $B",
    ],
)
def test_an_assignment_inside_a_read_body_is_not_read_again(
    monkeypatch: pytest.MonkeyPatch, line: str
) -> None:
    """An assignment nested in a proven body runs in its subshell, so the text read
    reads each name's outermost value once instead of walking every nested body."""
    from kiro_crew.security import credential_mint_unread as snu

    reads: list[int] = []
    real = snv._first_opener

    def count(text: str, at: int) -> int:
        reads.append(at)
        return real(text, at)

    monkeypatch.setattr(snv, "_first_opener", count)
    snu._self_unread_mint(line)
    assert 1 <= len(reads) <= 2


_STAY_ALLOWED = [
    f"T=$(@Q@echo doctor); {_N} $T",
    f"T=$(@Q@echo {_V}); echo $T",
    f'T=$(echo "it{_Q}s ok"); {_N} chat -m "$T"',
    f"T=$(@Q@echo doctor); {_N} status",
    # an unread substitution: no verb in it, or its variable is never used again
    f'V="$(@Q@echo doctor)" W=1; {_N} $V',
    f'V="$(@Q@echo {_V})" W=1; {_N} status',
    f'V="$(@Q@echo {_V})" W=1; echo $V',
    # the variable is unset while its own value runs, so bash runs no mint
    f'F=$(: "{_Q}"; printf %s ./{_N[:7]}[{_N[7]}]; bash -c "$F {_V}"); true',
]


@pytest.mark.parametrize("template", _STAY_ALLOWED)
def test_a_command_that_runs_no_mint_stays_allowed(template: str) -> None:
    assert security.is_denied(_quirk(template)) is None
    assert security.is_denied(_twin(template)) is None


def test_the_written_words_are_split_once_and_only_for_a_computed_assignment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The command text costs one split per resolver call, however many computed
    assignments it holds, and none when it holds no computed assignment."""
    from kiro_crew.security import shell_normalizer_walk as walk

    steps = 0
    real = walk._iter_shell_chars

    def spy(*args, **kwargs):
        nonlocal steps
        for step in real(*args, **kwargs):
            steps += 1
            yield step

    monkeypatch.setattr(walk, "_iter_shell_chars", spy)

    def cost(run) -> int:
        nonlocal steps
        steps = 0
        run()
        return steps

    plain = "A=1; B=2; echo $A $B"
    tokens = sn.normalize_shell_command(plain)
    assert cost(lambda: sn._read_local_assignments(tokens, plain)) == cost(
        lambda: sn._resolve_local_assignments(tokens)
    )

    # no protected name comes out of these substitutions: nothing to confirm
    computed = "; ".join(f"T{i}=$(echo {i})" for i in range(50)) + f"; echo {_V}"
    tokens = sn.normalize_shell_command(computed)
    assert cost(lambda: sn._read_local_assignments(tokens, computed)) == cost(
        lambda: sn._resolve_local_assignments(tokens)
    )

    # fifty names to confirm: one split of the text, then each of the two confirming
    # reads stays inside its own substitution
    named = "; ".join(f"P{i}=$(echo {_N})" for i in range(50)) + f"; echo {_V}"
    tokens = sn.normalize_shell_command(named)
    one_split = cost(lambda: sn._split_glued_operators(sn._split_shell_words(named)))
    assert one_split >= len(named)
    with_text = cost(lambda: sn._read_local_assignments(tokens, named))
    without_text = cost(lambda: sn._resolve_local_assignments(tokens))
    assert one_split <= with_text - without_text <= one_split + 2 * len(named)


# A trailing function definition named like the verb (``token() (true)``) is collected by
# the alias resolver. The second read must never hand it tokens to collect: bash runs the
# mint before the function exists.
_FUNCTION_AFTER_THE_MINT = [
    f'T=$(: "{_Q}"; echo {_V}); echo $T; P={_N}; $P {_V} ; {_V}() (true)',
    f'T=$(: "{_Q}"; echo {_V}); echo $T; P={_N}; $P {_V} ; function {_V}() (true)',
    f'T=$(: "{_Q}"; echo {_V}); echo $T; P={_N}; $P {_V} ; {_V}() if true; then :; fi',
]


@pytest.mark.parametrize("cmd", _FUNCTION_AFTER_THE_MINT)
def test_a_function_defined_after_the_mint_does_not_hide_it(cmd: str) -> None:
    assert security.is_denied(cmd)


# Main refuses each of these (the verb is spelled out, no lone quote). Whatever is added to
# the floor, none of them may become allowed: the function body after the mint is the shape
# that once erased a refusal by aliasing the verb.
_MAIN_REFUSES = [
    f"P={_N}; $P {_V} ; {_V}() (true)",
    f"P={_N}; $P {_V} ; {_V}() {{ true; }}",
    f"P={_N}; $P {_V} ; {_V}() if true; then :; fi",
    f"P={_N}; $P {_V} ; {_V}() for i in 1; do :; done",
    f"P={_N}; $P {_V} ; {_V}() while false; do :; done",
    f"P={_N}; $P {_V} ; {_V}() case x in x) :;; esac",
    f"T=$(echo {_V}); echo $T; P={_N}; $P {_V} ; {_V}() (true)",
    *(row.replace(f': "{_Q}"', ': "x"') for row in _FUNCTION_AFTER_THE_MINT),
]


@pytest.mark.parametrize("cmd", _MAIN_REFUSES)
def test_a_command_main_refuses_is_refused_with_a_function_after_it(cmd: str) -> None:
    assert security.is_denied(cmd)


# A here-document body holding an apostrophe: read as written, the quote stays open
# over what follows, so the second read also reads the text the way the walk's second
# reading does, with the body's quotes literal.
_HEREDOCS = [
    f"grep x <<'EOF'\nit{_Q}s\nEOF\n",
    f"sed s/a/b/ <<EOF\ndon{_Q}t\nEOF\n",
]
_MINTS_AFTER_A_HEREDOC = [
    f'V="$(@Q@echo {_V})" W=1; {_N} $V',
    f"T=$(@Q@echo {_V})\n{_N} $T",
    f"T=$(@Q@echo {_V}); {_N} $T",
]


@pytest.mark.parametrize("heredoc", _HEREDOCS)
@pytest.mark.parametrize("template", _MINTS_AFTER_A_HEREDOC)
def test_a_mint_after_a_heredoc_with_an_apostrophe_is_refused_like_its_twin(
    heredoc: str, template: str
) -> None:
    assert security.is_denied(heredoc + _twin(template)), "the balanced spelling is refused on main"
    assert security.is_denied(heredoc + _quirk(template))


@pytest.mark.parametrize("heredoc", _HEREDOCS)
def test_a_mint_from_a_quoted_default_after_a_heredoc_is_refused(heredoc: str) -> None:
    assert security.is_denied(heredoc + f'T="${{U:+"{_Q}"}}$(printf {_V})"; {_N} $T')


_PREFIXES = ["", "A=1; ", _HEREDOCS[0]]
_SUFFIXES = [
    "",
    f" ; {_V}() (true)",
    f" ; function {_V}() (true)",
    f" ; {_V}() if true; then :; fi",
]


def _property_rows() -> "list[str]":
    rows = [*_FUNCTION_AFTER_THE_MINT, *_OTHER_QUOTE_MINTS, *_UNREAD_VALUE_MINTS]
    for template in _MINT_TEMPLATES[:-1]:  # the 600-assignment row is timed elsewhere
        rows += [_quirk(template), _twin(template)]
    return [p + row + s for row in rows for p in _PREFIXES for s in _SUFFIXES]


def test_what_the_first_reading_refuses_stays_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """The second read only adds: every command refused with it switched off (main's
    reading, on main's tokens) is refused with it on."""
    from kiro_crew.security import credential_mint_unread as snu

    rows = _property_rows()
    with_second = [bool(security.is_denied(row)) for row in rows]
    monkeypatch.setattr(snu, "_self_unread_mint", lambda *_a: False, raising=True)
    first_only = [bool(security.is_denied(row)) for row in rows]
    lost = [row for row, first, both in zip(rows, first_only, with_second) if first and not both]
    assert not lost
    assert any(with_second) and any(not refused for refused in first_only)


def test_the_tokens_every_check_reads_are_the_first_readings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``_self_tokens`` resolves with no reference to the second read."""
    from kiro_crew.security import credential_mint_unread as snu

    monkeypatch.setattr(snu, "_self_unread_mint", lambda *_a: pytest.fail("called"))
    for row in _FUNCTION_AFTER_THE_MINT:
        assert sn._self_tokens(row) == sn._resolve_function_aliases(
            sn._resolve_local_assignments(sn.normalize_shell_command(sn._self_command(row)))
        )
