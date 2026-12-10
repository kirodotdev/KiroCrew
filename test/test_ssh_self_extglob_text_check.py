"""The refuse-only extglob check refuses every word that could name an ssh program.

``argv_floor_ssh_extglob.extglob_could_name_ssh_verb`` reads the submitted text before every
other ssh reading, with no tokenizer, no position test and no host test. The rows here reach
this machine in real bash (GNU bash 5.2, stand-in ssh-family programs) and were allowed by an
earlier reading of the floor, which read the group through the tokenized walk. The known
over-refusals are words the check cannot tell from an ssh name; each has a spelling that passes.
"""

from __future__ import annotations

import pytest
from denied_commands_security_helpers import _own_address_probe_stays_local  # noqa: F401
from denied_commands_security_helpers import _denied_by

_RULE = "sandbox-escape-ssh-self"
_L = "local" + "host"

# Rows the tokenized walk let through: a group cut by a blank, a separator, a line break or a
# ``#``; a name glued after ``$(..)``, ``${..}``, ``$((..))``, a backquote or ``( )``; a quoted
# ``case``; an assignment the walk does not step over; a redirect glued to the group.
_WALK_HOLES = (
    "shopt -s extglob\n'case' x in y; @(ss|x ;y)h -p 22 %s id" % _L,
    "shopt -s extglob\necho $(true);@(ss|x ;y)h -p 22 %s id" % _L,
    "shopt -s extglob\na+=b @(ss| |y)h -p 22 %s id" % _L,
    "shopt -s extglob\n@(ss|x)h>ou@(t) -p 22 %s id" % _L,
    "shopt -s extglob\n/usr/bin/@(ss|x)h>ou@(t) -p 22 %s id" % _L,
    "shopt -s extglob\n?(x)ssh>ou@(t) -p 22 %s id" % _L,
    "shopt -s extglob\n${u:-}@(ssh) -p 22 %s id" % _L,
    "shopt -s extglob\n@(ssh)>ou@(t) -p 22 %s id" % _L,
    "shopt -s extglob\necho $((1+2));ss@(h|x y) -p 22 %s id" % _L,
    "shopt -s extglob\necho ${x};@(ss|x ;y)h -p 22 %s id" % _L,
    "shopt -s extglob\nfalse ${x}||@(ss|x ;y)h -p 22 %s id" % _L,
    "shopt -s extglob\ncd $(true);@(ss|x ;y)h -p 22 %s id" % _L,
    "shopt -s extglob\n( : );@(ss|x ;y)h -p 22 %s id" % _L,
    "shopt -s extglob\necho x&/usr/bin/@(ss|x ;y)h -p 22 %s id" % _L,
    "bash -O extglob <<'EOF'\necho ${x};@(ss|x ;y)h -p 22 %s id\nEOF" % _L,
    "shopt -s extglob\nmkdir -p $(dirname out/f);@(ss|x ;y)h -p 22 %s id" % _L,
    "shopt -s extglob\n@(ss|@(x) ;y)h -p 22 %s id" % _L,
)

# Rows a part-level ``$((`` skip let through: a glued name after an arithmetic word.
_GLUED_AFTER_ARITHMETIC = (
    "shopt -s extglob\n`true x`@(ss|x)h -p 22 %s id" % _L,
    "shopt -s extglob\ntrue # c\\\n@(ss|x)h -p 22 %s id" % _L,
    "shopt -s extglob\necho $((1+2));/usr/bin/@(ss|x)h -p 22 %s id" % _L,
    "shopt -s extglob\necho $((1+2));*(s)h -p 22 %s id" % _L,
    "shopt -s extglob\necho $((1+2));+(s)h -p 22 %s id" % _L,
    "shopt -s extglob\n`true x`?(x)ssh -p 22 %s id" % _L,
    "shopt -s extglob\necho $((1+2));?(x)ssh -p 22 %s id" % _L,
    "shopt -s extglob\n`true x`@(ssh) -p 22 %s id" % _L,
    "shopt -s extglob\necho $((1+2));@(ssh) -p 22 %s id" % _L,
    "shopt -s extglob\necho $((1+2));@(ss|x)h -p 22 %s id" % _L,
    "shopt -s extglob\nfalse $((1+2))||@(ss|x)h -p 22 %s id" % _L,
    "shopt -s extglob\ncd $((1+2));@(ss|x)h -p 22 %s id" % _L,
    "shopt -s extglob\necho ${a[$((0))]};@(ss|x)h -p 22 %s id" % _L,
    "shopt -s extglob\nfalse $((1+2))||/usr/bin/@(ss|x)h -p 22 %s id" % _L,
    "shopt -s extglob\ncd $((1+2));/usr/bin/@(ss|x)h -p 22 %s id" % _L,
    "shopt -s extglob\necho ${a[$((0))]};/usr/bin/@(ss|x)h -p 22 %s id" % _L,
    "shopt -s extglob\nfalse $((1+2))||*(s)h -p 22 %s id" % _L,
    "shopt -s extglob\ncd $((1+2));*(s)h -p 22 %s id" % _L,
    "shopt -s extglob\necho ${a[$((0))]};*(s)h -p 22 %s id" % _L,
    "shopt -s extglob\nfalse $((1+2))||@(ssh) -p 22 %s id" % _L,
    "shopt -s extglob\ncd $((1+2));@(ssh) -p 22 %s id" % _L,
    "shopt -s extglob\necho ${a[$((0))]};@(ssh) -p 22 %s id" % _L,
)

# Rows built from an expansion around the group.
_EXPANSION_MUTATIONS = (
    "shopt -s extglob\n@(ss|x)h$u -p 22 %s id" % _L,
    "shopt -s extglob\n@(ss|x)${u}h -p 22 %s id" % _L,
    "shopt -s extglob\n@(ss)h$u -p 22 %s id" % _L,
    "shopt -s extglob\n@(ss)${u}h -p 22 %s id" % _L,
    "shopt -s extglob\n@(x|ss)h$u -p 22 %s id" % _L,
    "shopt -s extglob\n@(x|ss)${u}h -p 22 %s id" % _L,
    "shopt -s extglob\n@(ss|\\|)h$u -p 22 %s id" % _L,
    "shopt -s extglob\n@(s\\s)h$u -p 22 %s id" % _L,
    "shopt -s extglob\n@(s\\s)${u}h -p 22 %s id" % _L,
    "shopt -s extglob\n@(ss|$u)h$u -p 22 %s id" % _L,
    "shopt -s extglob\n@(ss|)h$u -p 22 %s id" % _L,
    "shopt -s extglob\n@(ss|)${u}h -p 22 %s id" % _L,
)

_OTHER_SPELLINGS = (
    "shopt -s extglob\ns?h>ou@(t) -p 22 %s id" % _L,
    "shopt -s extglob\nx=$'/usr/bin/\\x40(ss|x)h'; $x %s id" % _L,
    "shopt -s extglob\nx=@; y=$x'(ss|x)h'; $y -p 22 %s id" % _L,
    "ksh93 -c '@(ss|x)h -p 22 %s id'" % _L,
    "xargs -a o.txt -I{} bash -O {} -c '@(ss|x)h -p 22 %s id'" % _L,
    "shopt -s extglob\n@(ss|x\\)y)h -p 22 %s id" % _L,
    "shopt -s extglob\n@(ss|x')'y)h -p 22 %s id" % _L,
    "shopt -s extglob\n@(sc|x\\)y)p /etc/passwd 0:/p",
    "f='!(true|ssh -p 22 0 id)'; eval \"$f\"",
)

# An escaped or quoted ``)``, ``|`` or ``(`` inside a group: the check reads the group only
# when its text from the opener to the ``)`` holds no quote or backslash, so a ``)`` that may
# not end the group makes the rest of the word anything.
_ESCAPED_IN_GROUP = (
    "shopt -s extglob\n@(ss|x\\)y)h$u -p 22 %s id" % _L,
    "shopt -s extglob\n@(ss|x\\)y)${u}h -p 22 %s id" % _L,
    "shopt -s extglob\n@(x\\)y|ss)h$u -p 22 %s id" % _L,
    "shopt -s extglob\n@(x\\)y|ss)${u}h -p 22 %s id" % _L,
    "shopt -s extglob\n@(ss|\\))h$u -p 22 %s id" % _L,
    "shopt -s extglob\n@(ss|\\))${u}h -p 22 %s id" % _L,
    "shopt -s extglob\n@(\\)|ss)h$u -p 22 %s id" % _L,
    "shopt -s extglob\n@(\\)|ss)${u}h -p 22 %s id" % _L,
    "shopt -s extglob\n@(s\\)s|ss)h$u -p 22 %s id" % _L,
    "shopt -s extglob\n@(s\\)s|ss)${u}h -p 22 %s id" % _L,
    "shopt -s extglob\n@(ss|x\\))h$u -p 22 %s id" % _L,
    "shopt -s extglob\n@(ss|x\\))${u}h -p 22 %s id" % _L,
)

# Known over-refusals: the check cannot tell these words from an ssh name, so the line is
# refused whatever host it names. ``!(..)`` matches any name, so a ``!(`` group a shell may
# run refuses; write ``! (cmd)`` with a blank for a negated subshell. A group in an argument
# or in quoted code is read too when the frame runs a program outside the data-program
# allowlist (``bash -c``, ``ruby``, ``python3``, ``sed``, ``rg``), and so is a ``*(`` after an
# expansion or a subscript; write the words out, or put the code in a file.
_KNOWN_OVER_REFUSED = (
    "bash -O extglob -c 'ls @(ss|x)h 0'",
    "arr[i*(j+1)]=x",
    "awk '{print $1*(2+3)}' data.txt",
    "!(true); echo done",
    "if !(grep -q foo file); then echo missing; fi",
    "shopt -s extglob\nrm -f -- !(keep.txt|README.md)",
    "shopt -s extglob\ncp -r !(node_modules|.git) /tmp/build/",
    "shopt -s extglob\nrsync -av ./!(node_modules|.git) deploy@web-01.example.com:/srv/app/",
    "git commit -m 'fix(ssh): handle @(ss|x)h patterns in docs'",
    "ruby -e 'puts \"ssh\".match?(/s*(sh)/)'",
    "d=`(cd /tmp && pwd)`; echo $d",
    "func }(){ echo hi; }",
    "python3 - <<'EOF'\nimport re\nprint(re.sub(r'@(\\w+)', r'\\1', '@(ss)'))\nEOF",
    "shopt -s extglob\n@(ss|x)h -p 22 example.com id",
    # A [ that starts no plain class (a subscript, a regex class) before a *( or ?( makes the
    # word anything: the opener may sit inside a class.
    "arr[$((i*(j+1)))]=x",
    "a[n+(1)]=x",
    "echo ${arr[$((i*(j+1)))]}",
    "\\b(?:curl|wget)\\b[^#]*\\|\\s*(?:ba|z)?sh\\b",
    # The CI lanes' spellings on 30f79c079e: a !(..) word, a ( after } or a backquote, and a
    # *( whose body the check does not model, in code text, data and heredoc bodies.
    "cat > main.go <<'EOF'\nfunc main() { defer func(){ println(1) }() }\nEOF",
    'python3 -c "print(*(map(str, xs)))"',
    # A backslash inside a group makes its span unclean: printf, echo -e and %b can decode
    # it into a | or ) before bash reads the group, so the group is anything. Put the
    # regex in a file.
    "perl -pe 's/\\s+(\\S+)/$1/' f",
    "python3 -c \"import re; print(re.findall(r'\\s+(\\d+)', 'a 1'))\"",
    "sed -E 's/\\s+(\\w+)/\\1/' file",
    # An opener whose ( is backslash-escaped still reads as one: eval re-reads s+\(h\) as
    # s+(h). After a range class that can hold s, a regex such as [a-z_]+\( refuses when a
    # program outside the allowlist (rg) is given it.
    "rg -n '[a-z_]+\\(' src/hooks.py",
    # A quoted "${arr[@]}" before a later group keeps the word unsure.
    'for f in "${files[@]}"; do grep -E \'error.*(timeout|refused)\' "$f"; done',
    "ls \"${dirs[@]}\" && sed -E 's/a+(b)/c/' f",
    # A group whose alternatives the check does not model (a $ or a nested ( inside) is
    # anything: a PowerShell @(..) array, a *( or @( before an expression in code text.
    'powershell -NoProfile -Command "$x = @($a, $b)"',
    'powershell -NoProfile -Command "$files = @(Get-ChildItem $dir)"',
    'python3 -c "print(*(f(x) for x in y))"',
    'echo "Built $pkg($arch)"',
    # A regex group after a range class that can hold s, or after a [ that starts no plain
    # class (a POSIX class), reads as a group the check cannot read: anything (sed).
    "sed -E 's/[[:space:]]+(#.*)?$//' config.ini",
    # A quote after a [ that starts no plain class keeps the word unsure to the end of the
    # text, so a later group refuses outside the allowlist. Run the later command on its own.
    "python3 -c 'd={}; print(d[\"k\"])'; python3 -c 'print(2*(3))'",
    "python3 -c \"import requests; print(requests.get('http://localhost:8000/n').json()['n']*(1 + 1))\"",
)

# A bracket range beside or inside a group names every character between its ends.
_BRACKET_RANGES = (
    "shopt -s extglob\n/usr/bin/s[r-t]@(h) %s true" % _L,
    "shopt -s extglob\n@(s)[r-t]h %s true" % _L,
    "shopt -s extglob\ns@(s)[g-i] %s true" % _L,
    "shopt -s extglob\n@(s[r-t])h %s true" % _L,
    "shopt -s extglob\ns@([a-z])h %s true" % _L,
    "shopt -s extglob\ns+([r-t])h %s true" % _L,
    "bash -O extglob -c '/usr/bin/s[r-t]@(h) %s true'" % _L,
    # A mixed-case range names letters below its lowered low end.
    "shopt -s extglob\n/usr/bin/s[T-z]@(h) -p 22 %s id" % _L,
    "shopt -s extglob\n@(s)[T-z]h -p 22 %s id" % _L,
    "shopt -s extglob\ns@([H-z])p %s:/etc/hostname ." % _L,
    "shopt -s extglob\n/usr/bin/s[D-z]@(p) %s:/etc/hostname ." % _L,
    # A negated class excludes only what it excludes in every case its lowered text could have.
    "shopt -s extglob\n/usr/bin/s[!S]@(h) -p 22 %s id" % _L,
    "shopt -s extglob\n/usr/bin/s[!A-C]@(h) -p 22 %s id" % _L,
    "shopt -s extglob\n@(s)[!a-c]h -p 22 %s id" % _L,
    "shopt -s extglob\ns@([!R-T])h %s true" % _L,
    # Bash matches a name that ends at a * before a !(..) group, whatever follows the group.
    "shopt -s extglob\nssh*!(x)q %s id" % _L,
    "shopt -s extglob\n/usr/bin/ssh*!(x)q -p 22 %s id" % _L,
    "shopt -s extglob\n@(ss)h*!(x)q %s id" % _L,
    "shopt -s extglob\nssh*?(q)!(x)z %s id" % _L,
    "shopt -s extglob\nscp*!(a|b).bak %s:/etc/hostname ." % _L,
    "bash -O extglob -c 'ssh!(x)*!(x)q %s id'" % _L,
    # A quoted or escaped character in a class makes the word anything from its [.
    "shopt -s extglob\nss[h\\-.]*(x) %s id" % _L,
    "shopt -s extglob\nss[h'-'.]?(x) -p 22 %s id" % _L,
    'shopt -s extglob\nss["h-0"]@(|x) %s id' % _L,
    "shopt -s extglob\nsc[p\\-.]?(x) %s:/etc/hostname /tmp/x" % _L,
    "shopt -s extglob\n@(s)s[h\\-.] %s id" % _L,
    "shopt -s extglob\nss[h\\-.]>ou@(t) %s id" % _L,
    # A range is read only between two letters or two digits in order.
    "shopt -s extglob\nss[_-c]@(|x) %s id" % _L,
    "shopt -s extglob\ns@([--z])h %s id" % _L,
    "shopt -s extglob\nss[z-a]@(|x) %s id" % _L,
    # An opener after a [ that starts no plain class makes the whole word anything.
    "shopt -s extglob\ns[s@(q|z)]h -p 22 %s id" % _L,
    # A separator inside an expansion does not end that word.
    "shopt -s extglob\ns[s$(:;)@(q|z)]h -p 22 %s id" % _L,
    "shopt -s extglob\ns[s$(: )@(q|z)]h -p 22 %s id" % _L,
    "shopt -s extglob\ns[s$((0|0))@(q|z)]h -p 22 %s id" % _L,
    "shopt -s extglob\ns[s`:;`@(q|z)]h -p 22 %s id" % _L,
    "shopt -s extglob\ns[s${x:-;}@(q|z)]h -p 22 %s id" % _L,
    "shopt -s extglob\ns[s$(</dev/null)@(q|z)]h -p 22 %s id" % _L,
    "shopt -s extglob\nrsyn[c$(:;)@(q|z)] -a /etc/hostname %s:/tmp/x" % _L,
    "shopt -s extglob\ns[s$(:};:)@(q|z)]h -p 22 %s id" % _L,
    "shopt -s extglob\ns[s${x+) }@(q|z)]h -p 22 %s id" % _L,
    "shopt -s extglob\ns[s$(case x in x) :;; esac)@(q|z)]h -p 22 %s id" % _L,
    # bash reads a name[..] subscript to its matching ], so no separator inside it ends the
    # word, and after one of its in-word constructs no separator is trusted to.
    "shopt -s extglob\ns[s;@(q|z)]h -p 22 %s id" % _L,
    "shopt -s extglob\ns[s @(q|z)]h -p 22 %s id" % _L,
    "shopt -s extglob\ns[s\t@(q|z)]h -p 22 %s id" % _L,
    "shopt -s extglob\ns[s|@(q|z)]h -p 22 %s id" % _L,
    "shopt -s extglob\ns[s&@(q|z)]h -p 22 %s id" % _L,
    "shopt -s extglob\ns[s<x;@(q|z)]h -p 22 %s id" % _L,
    "shopt -s extglob\ns[s>x;@(q|z)]h -p 22 %s id" % _L,
    "shopt -s extglob\ns[s\n@(q|z)]h -p 22 %s id" % _L,
    "shopt -s extglob\ns[s$x(:;)@(q|z)]h -p 22 %s id" % _L,
    "shopt -s extglob\ns[s;$[1];@(q|z)]h -p 22 %s id" % _L,
    "shopt -s extglob\ns[s;<(:]);@(q|z)]h -p 22 %s id" % _L,
    "shopt -s extglob\ncase x in x)s[s;@(q|z)]h -p 22 %s id;; esac" % _L,
    "shopt -s extglob\necho `s[s;@(q|z)]h -p 22 %s id`" % _L,
    "shopt -s extglob\necho $(s[s;@(q|z)]h -p 22 %s id)" % _L,
    "shopt -s extglob\ntrue && s[s;@(q|z)]h -p 22 %s id" % _L,
    "shopt -s extglob\nbash <<E\ns[s;@(q|z)]h -p 22 %s id\nE" % _L,
    # A ) inside a class in a group is a class member, not the group's end.
    "shopt -s extglob\nss@(h|[|)a@([q]) %s id" % _L,
    "shopt -s extglob\n@(ssh|[q]q[|)z+(a[-s]) %s id" % _L,
    "shopt -s extglob\nsft+([|)a@([!q]&|;|p) %s id" % _L,
)


@pytest.mark.parametrize("command", _BRACKET_RANGES)
def test_a_bracket_range_next_to_a_group_is_refused(command):
    assert _denied_by(command) == _RULE, command


_ALLOWED = (
    # A [ at a token start, after $, or after a non-name word opens no subscript.
    "shopt -s extglob\n[[ $x == @(a|b) ]] && echo y",
    "shopt -s extglob\narr[$i]=1; ls @(a|b)",
    "echo $[ 2*(3+4) ]",
    "shopt -s extglob\n./s[s;@(q|z)]h -p 22 %s id" % _L,
    "shopt -s extglob\ns[s;] ; @(q|z)h -p 22 %s id" % _L,
    "if ! (grep -q foo file); then echo missing; fi",
    "! (true); echo done",
    "ls ssh xh 0",
    "shopt -s extglob\nls @(src|test)/*.py",
    "python3 -c 'print(2*(3+4))'",
    'case "$1" in +([0-9])) echo num;; esac',
    "echo $((2*(3 + 4)))",
)


@pytest.mark.parametrize(
    "command",
    _WALK_HOLES
    + _GLUED_AFTER_ARITHMETIC
    + _EXPANSION_MUTATIONS
    + _OTHER_SPELLINGS
    + _ESCAPED_IN_GROUP,
)
def test_a_reaching_extglob_word_is_refused(command):
    assert _denied_by(command) == _RULE, command


# Data words of data programs (``argv_floor_ssh_extglob_scope``): in a frame where every
# command is a program that runs nothing it is given, a plain argument word, a plain glued
# group and a plain heredoc body are not read, as on origin/main. Each was refused by the
# whole-text read alone (f9c7fe1e8e).
_DATA_WORDS_ALLOWED = (
    "cat <<'EOF' > notes.md\nUse shopt -s extglob then !(x) to match everything but x.\nEOF",
    "echo '!(foo)'",
    "test -x /usr/bin/@(ss|x)h || echo no",
    "echo @(ss|x)h",
    "grep -c '!(' README.md",
    "node -e 'if(!(1===2)) console.log(42)'",
    "awk '!(NR%2)' /dev/null",
    "printf '%s\\n' '!(foo)'",
    "grep -P '\\r?(\\n)' f",
    "ls !(node_modules)",
    "cat > a.js <<'EOF'\nif(!(x)) process.exit(1)\nEOF",
    "grep -nE '[a-z_]+\\(\\) *\\{' scripts/*.sh",
    "grep -oE '[a-z]+(\\.[a-z]+)*' hosts.txt",
    "grep -rnE 'import [a-z_]+(\\.[a-z_]+)*' src/pkg",
    "grep -oE 'https?://[a-z0-9.-]+(/[^ ]*)?' build.log",
    "jq '.a[\"b\"]' x.json && ls ~/pics/*(1).jpg",
    # The Design Review's rows.
    "cat > a.js <<'EOF'\nif (!(a && b)) return;\nEOF",
    'git commit -m "guard: if (!(x)) bail"',
    'gh pr create --body "use !(y)"',
    'grep -rn "!(" src',
)


@pytest.mark.parametrize("command", _DATA_WORDS_ALLOWED)
def test_a_data_word_of_a_data_program_is_allowed(command):
    assert _denied_by(command) is None, command


@pytest.mark.parametrize("command", _KNOWN_OVER_REFUSED)
def test_a_known_over_refusal_stays_refused(command):
    assert _denied_by(command) == _RULE, command


@pytest.mark.parametrize("command", _ALLOWED)
def test_a_word_that_cannot_name_ssh_is_left_to_the_floor(command):
    assert _denied_by(command) is None, command


# An opener supplied by an expansion right before a ``(`` (``${x}(``, ``$x(``, a backquote)
# and re-read by eval, ``bash -c``, ``source <(..)`` or a pipe into bash: refused.
_EXPANSION_SUPPLIED_OPENER = (
    'shopt -s extglob\nbash -O extglob -c "${x:-@}(ss)h -p 22 %s id"' % _L,
    'shopt -s extglob\nbash -O extglob -c "${y:-@}(ss)h -p 22 %s id"' % _L,
    'shopt -s extglob\nbash -O extglob -c "`echo @`(ss)h -p 22 %s id"' % _L,
    'shopt -s extglob\necho "${x:-@}(ss)h -p 22 %s id" | bash -O extglob' % _L,
    'shopt -s extglob\necho "${y:-@}(ss)h -p 22 %s id" | bash -O extglob' % _L,
    'shopt -s extglob\necho "`echo @`(ss)h -p 22 %s id" | bash -O extglob' % _L,
    'shopt -s extglob\neval "${x:-@}(ss)h -p 22 %s id"' % _L,
    'shopt -s extglob\neval "${y:-@}(ss)h -p 22 %s id"' % _L,
    'shopt -s extglob\neval "`echo @`(ss)h -p 22 %s id"' % _L,
    'shopt -s extglob\nexport x=@; bash -O extglob -c "$x(ss)h -p 22 %s id"' % _L,
    'shopt -s extglob\nexport x=@; bash -O extglob -c "${x#}(ss)h -p 22 %s id"' % _L,
    'shopt -s extglob\nexport x=@; bash -O extglob -c "${x}(ss)h -p 22 %s id"' % _L,
    'shopt -s extglob\nexport x=@; echo "$x(ss)h -p 22 %s id" | bash -O extglob' % _L,
    'shopt -s extglob\nexport x=@; echo "${x#}(ss)h -p 22 %s id" | bash -O extglob' % _L,
    'shopt -s extglob\nexport x=@; echo "${x}(ss)h -p 22 %s id" | bash -O extglob' % _L,
    'shopt -s extglob\nexport x=@; eval "$x(ss)h -p 22 %s id"' % _L,
    'shopt -s extglob\nexport x=@; eval "${x#}(ss)h -p 22 %s id"' % _L,
    'shopt -s extglob\nexport x=@; eval "${x}(ss)h -p 22 %s id"' % _L,
)


@pytest.mark.parametrize("command", _EXPANSION_SUPPLIED_OPENER)
def test_an_expansion_supplied_opener_is_refused(command):
    assert _denied_by(command) == _RULE, command


# A printf, echo -e or %b escape in a group decodes before bash reads the group.
_DECODED_ESCAPE_IN_GROUP = (
    "printf '@(\\x73s)h -p 22 %s id\\n' | bash -O extglob" % _L,
    "printf '@(\\163s)h -p 22 %s id\\n' | bash -O extglob" % _L,
    "printf '@(ss\\x29h -p 22 %s id #|q)\\n' | bash -O extglob" % _L,
    "echo -e '@(q\\x7css)h -p 22 %s id' | bash -O extglob" % _L,
    "printf %%b '@(\\x73s)h -p 22 %s id' | bash -O extglob" % _L,
    "bash -O extglob -c \"$(printf '@(\\x73s)h -p 22 %s id')\"" % _L,
)


@pytest.mark.parametrize("command", _DECODED_ESCAPE_IN_GROUP)
def test_a_decoded_escape_in_a_group_is_refused(command):
    assert _denied_by(command) == _RULE, command


# eval strips the backslashes of an escaped ( and reads the group.
_ESCAPED_PAREN_UNDER_EVAL = (
    "shopt -s extglob\neval ss+\\(h\\) -p 22 %s id" % _L,
    "shopt -s extglob\neval s[a-z_]+\\(h\\) -p 22 %s id" % _L,
    "bash -O extglob -c 'eval ss+\\(h\\) -p 22 %s id'" % _L,
)


@pytest.mark.parametrize("command", _ESCAPED_PAREN_UNDER_EVAL)
def test_an_escaped_paren_read_again_by_eval_is_refused(command):
    assert _denied_by(command) == _RULE, command
