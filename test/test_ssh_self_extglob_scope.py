"""Where the ssh-to-self floor's extglob check reads (``argv_floor_ssh_extglob_scope``).

The check reads the whole text except, in a frame where every command is a data program,
the plain argument words, plain glued groups and plain heredoc bodies. The rows below reach
this machine in real bash (GNU bash 5.2, stand-in ssh-family programs, extglob on) and stay
refused:

- the local review lanes' rows, by class: each reached this machine past a hand-written
  executed-text reading or past main's segmentation, and the floor refuses every one;
- one pin per guard of the narrowing. Where removing that one guard turns the row allowed
  (measured offline, one mutant per guard), the row is in ``_GUARD_PINS``; where another guard
  also holds the row, it is in ``_BELT_PINS``.

An in-text ``shopt -s extglob`` is not a data program, so its frame is read whole; the
guard pins leave extglob on outside the text (an rc file, ``BASH_ENV``, ``bash -O``).
"""

from __future__ import annotations

import pytest
from denied_commands_security_helpers import _own_address_probe_stays_local  # noqa: F401
from denied_commands_security_helpers import _assert_scan_is_linear, _denied_by, _interpreter_work

_RULE = "sandbox-escape-ssh-self"
_L = "local" + "host"
_IP = "127.0.0" + ".1"
_V = "s" + "sh"

# The lane rows, by the class of reading they slipped past.
_LANE_ROWS = {
    # A empty quote glued to #
    "empty_quote_glued_to_hash": (
        "shopt -s extglob\n''# x; @(ss|x)h " + _L,
        'shopt -s extglob\n""#x; @(ss|x)h ' + _L,
        "shopt -s extglob\n$''#x; @(ss|x)h " + _L,
        "shopt -s extglob\necho ''#; @(ss|x)h " + _L,
        "shopt -s extglob\necho ok; ''#x\n@(ss|x)h " + _L,
        "shopt -s extglob\ntrue ''#x;@(ss|x)h " + _L,
        'shopt -s extglob\nbash -O extglob -c \'""#x; @(ss|x)h ' + _L + "'",
        "shopt -s extglob\nbash <<EOF\nshopt -s extglob\n''#x; @(ss|x)h " + _L + "\nEOF",
        'shopt -s extglob\necho $(""#x; @(ss|x)h ' + _L + ")",
        'shopt -s extglob\nx""#; @(ss|x)h ' + _L,
        'shopt -s extglob\na=( "#" ); ""#; @(ss|x)h ' + _L,
        'shopt -s extglob\necho "\\""#x; @(ss|x)h ' + _L,
        'shopt -s extglob\n: ${x:=""#}; @(ss|x)h ' + _L,
        "shopt -s extglob\n''# x; @(ss|x)h " + _L + " id",
        "shopt -s extglob\ntrue ''#x;@(ss|x)h " + _L + " id",
        'shopt -s extglob\necho $(""#x; @(ss|x)h ' + _L + " id)",
        "shopt -s extglob\nbash -O extglob <<EOF\n''# x; @(ss|x)h " + _L + " id\nEOF",
        "shopt -s extglob\ntrue $''#x;@(ss|x)h " + _L + " id",
    ),
    # B nested double quote in $( ) or ${ }
    "nested_quote_in_substitution": (
        'shopt -s extglob\necho "$(echo "x")" ; @(ss|x)h ' + _L,
        'shopt -s extglob\necho "${x:-"a"}" ; @(ss|x)h ' + _L,
        "shopt -s extglob\necho \"$(echo ')')\" ; @(ss|x)h " + _L,
        'shopt -s extglob\necho "${x:-"\'"}"; @(ss|x)h ' + _L,
        'shopt -s extglob\necho "$(echo "\'")"; @(ss|x)h ' + _L,
        'shopt -s extglob\necho "${x/"a"/"\'"}"; @(ss|x)h ' + _L,
        'shopt -s extglob\nx="$(echo "\'")"; @(ss|x)h ' + _L,
        "shopt -s extglob\necho \"${x:-$(')')}\"; @(ss|x)h " + _L,
        'shopt -s extglob\nx="$(echo "\'")"; @(ss|x)h ' + _L + " id",
        'shopt -s extglob\necho "${x:-"\'"}"; @(ss|x)h ' + _L + " id",
    ),
    # C fd redirection before the program
    "fd_redirection_first": (
        "shopt -s extglob\n2>/dev/null ss!(x)h " + _L,
        "shopt -s extglob\n1>&2 ss!(x)h " + _L,
        "shopt -s extglob\n0</dev/null ss!(x)h " + _L,
        "shopt -s extglob\necho hi && 2>/dev/null ss!(x)h " + _L,
        "shopt -s extglob\n{ 2>&1 ss!(x)h " + _L + "; }",
        "shopt -s extglob\nf() { 2>&1 ss!(x)h " + _L + "; }; f",
        "shopt -s extglob\ncase a in a) 2>&1 ss!(x)h " + _L + ";; esac",
        "shopt -s extglob\n2>&1 ss!(x)h " + _L + " id",
        "shopt -s extglob\n0</dev/null ss!(x)h " + _L + " id",
        "shopt -s extglob\n>/dev/null ss!(x)h " + _L + " id",
        "shopt -s extglob\n>/dev/null 2>&1 ss!(x)h " + _L + " id",
    ),
    # D subscripted assignment prefix
    "subscripted_assignment_prefix": (
        "shopt -s extglob\na[0]=1 ss!(x)h " + _L,
        "shopt -s extglob\na[1+1]=x ss!(x)h " + _L,
        "shopt -s extglob\na[0]=1 ss!(x)h " + _L + " id",
    ),
    # E keyword before the program (coproc, function, time, command, !, {, if/then, case arm)
    "keyword_first": (
        "shopt -s extglob\ncoproc ss!(x)h " + _L + "; wait",
        "shopt -s extglob\nif true; then 2>&1 ss!(x)h " + _L + "; fi",
        "shopt -s extglob\ntime 2>&1 ss!(x)h " + _L,
        "shopt -s extglob\ncommand 2>&1 ss!(x)h " + _L,
        "shopt -s extglob\n! 2>&1 ss!(x)h " + _L,
        "shopt -s extglob\ncoproc ss!(x)h " + _L + " id; wait",
        "shopt -s extglob\n{ ss!(x)h " + _L + " id; }",
        "shopt -s extglob\nif true; then ss!(x)h " + _L + " id; fi",
        "shopt -s extglob\nfor i in 1; do ss!(x)h " + _L + " id; done",
        "shopt -s extglob\ncase x in x) ss!(x)h " + _L + " id;; esac",
        "shopt -s extglob\nf() { ss!(x)h " + _L + " id; }; f",
        "shopt -s extglob\nfunction f { ss!(x)h " + _L + " id; }; f",
        "shopt -s extglob\nwhile ss!(x)h " + _L + " id; do break; done",
        "shopt -s extglob\n! ss!(x)h " + _L + " id",
        "shopt -s extglob\ntime ss!(x)h " + _L + " id",
        "shopt -s extglob\ntime -p ss!(x)h " + _L + " id",
        "shopt -s extglob\nuntil ss!(x)h " + _L + " id; do break; done",
        "shopt -s extglob\nif false; then :; elif ss!(x)h " + _L + " id; then :; fi",
        "shopt -s extglob\nif false; then :; else ss!(x)h " + _L + " id; fi",
    ),
    # F wrapper option with a value (env -u, exec -a, xargs -n, sudo -u, timeout N, nice -n)
    "wrapper_option_value": (
        "shopt -s extglob\nenv -u FOO ss!(x)h " + _L,
        "shopt -s extglob\nxargs -n 1 ss!(x)h <<< " + _L,
        "shopt -s extglob\nexec -a foo ss!(x)h " + _L,
        "shopt -s extglob\nenv -u FOO ss!(x)h " + _L + " id",
        "shopt -s extglob\nexec -a foo ss!(x)h " + _L + " id",
        "shopt -s extglob\necho a | xargs -n 1 ss!(x)h " + _L,
    ),
    # other
    "other": (
        "shopt -s extglob\n@(ss|x)h " + _L,
        "shopt -s extglob\nss!(x)h " + _L,
        'shopt -s extglob\necho "<<X\n" ; @(ss|x)h ' + _L,
        "shopt -s extglob\neval $'\\x40(ss|x)h " + _L + "'",
        "bash -O extglob -c $'@(ss|x)h " + _L + "'",
        "bash -O extglob -c $'\\x40(ss|x)h " + _L + "'",
        "shopt -s extglob\neval ss\\!\\(x\\)h " + _L,
        "shopt -s extglob\neval \\@\\(ss\\|x\\)h " + _L,
        "shopt -s extglob\nx=1 2>&1 ss!(x)h " + _L,
        'shopt -s extglob\necho "`echo \\"\'\\"`"; @(ss|x)h ' + _L,
        "shopt -s extglob\necho ${#x}; @(ss|x)h " + _L,
        'shopt -s extglob\necho <(echo "\'"); @(ss|x)h ' + _L,
        "shopt -s extglob\necho ${x:-'}'}; @(ss|x)h " + _L,
        'shopt -s extglob\necho \\"#; @(ss|x)h ' + _L,
        "shopt -s extglob\n@(ss|x)h " + _L + " id",
        "shopt -s extglob\nls # it's fine\n@(ss|x)h " + _L + " id",
        "shopt -s extglob\ntrue a\\\n#x;@(ss|x)h " + _L + " id",
        "shopt -s extglob\nss!(x)h " + _L + " id",
        "shopt -s extglob\ntrue && ss!(x)h " + _L + " id",
        "shopt -s extglob\nFOO=1 ss!(x)h " + _L + " id",
        "shopt -s extglob\nFOO=1 BAR=2 ss!(x)h " + _L + " id",
        "shopt -s extglob\nenv FOO=1 ss!(x)h " + _L + " id",
        "shopt -s extglob\nexec ss!(x)h " + _L + " id",
        "shopt -s extglob\nfalse || ss!(x)h " + _L + " id",
        "shopt -s extglob\ntrue | ss!(x)h " + _L + " id",
        "shopt -s extglob\ntrue |& ss!(x)h " + _L + " id",
        "shopt -s extglob\n(ss!(x)h " + _L + " id)",
        "shopt -s extglob\necho $(ss!(x)h " + _L + " id)",
        "shopt -s extglob\necho `ss!(x)h " + _L + " id`",
        _V + " " + _L + " id",
        _V + " root@" + _IP + " id",
        _V + " " + _L + " id # (a note)",
        "bash -c '" + _V + " " + _L + " id'",
        _V + " " + _L + " id # it's fine",
        "scp /etc/hostname " + _L + ":/tmp/x",
        "shopt -s extglob\n" + _V + " " + _L + " id # (x)",
        "rsync -a a " + _L + ":/b",
    ),
}

# Each row turns allowed when only its guard is removed.
_GUARD_PINS = {
    # a program outside the data-program allowlist next to a data program
    "allowlist": (
        "echo hi; env @(ss|x)h " + _L + " id",
        "true\nenv @(ss|x)h " + _L + " id",
        "cat > s.sh <<'EOF'\n@(ss|x)h " + _L + " id\nEOF\nbash -O extglob s.sh",
        "tee s.sh <<'EOF'\n@(ss|x)h " + _L + " id\nEOF\nsource s.sh",
        "cat <<'EOF' | bash -O extglob\n@(ss|x)h " + _L + " id\nEOF",
    ),
    # printf -v, which can set a variable such as PATH
    "printf_v": (
        "ln -sf /usr/bin/env cat\nprintf -v PATH .\ncat @(ss|x)h " + _L + " id",
        "printf -v PATH .\ncat @(ss|x)h " + _L + " id",
    ),
    # a tar option that runs a program, or a host: archive
    "tar_exec": (
        "tar -cf a.tar -I @(ss|x)h " + _L,
        "tar -cf a.tar -F @(ss|x)h " + _L,
        "tar -cf a.tar --use-compress-program @(ss|x)h " + _L,
        "tar -cf a.tar --to-command @(ss|x)h " + _L,
        "tar -cf a.tar --checkpoint-action @(ss|x)h " + _L,
        "tar -cf a.tar --rsh-command @(ss|x)h " + _L,
        "tar -cf a.tar --rmt-command @(ss|x)h " + _L,
        "tar -cf a.tar --info-script @(ss|x)h " + _L,
        "tar -cf a.tar --new-volume-script @(ss|x)h " + _L,
        "tar -cf a.tar --index-file @(ss|x)h " + _L,
        "tar -cf a.tar --transform @(ss|x)h " + _L,
        "tar -cf h:a.tar @(ss|x)h " + _L,
    ),
    # awk or node -e code holding an exec-reaching token
    "code_deny": (
        "node -e 'x=require' @(ss|x)h " + _L,
        "node -e 'x=import' @(ss|x)h " + _L,
        "node -e 'x=constructor' @(ss|x)h " + _L,
        "node -e 'x=global' @(ss|x)h " + _L,
        "node -e 'x=this' @(ss|x)h " + _L,
        "node -e 'x=eval' @(ss|x)h " + _L,
        "node -e 'x=exec' @(ss|x)h " + _L,
        "node -e 'x=spawn' @(ss|x)h " + _L,
        "node -e 'x=system' @(ss|x)h " + _L,
        "node -e 'x=popen' @(ss|x)h " + _L,
        "node -e 'x=child' @(ss|x)h " + _L,
        "node -e 'x=fork' @(ss|x)h " + _L,
        "node -e 'x=getline' @(ss|x)h " + _L,
        "node -e 'x=bash' @(ss|x)h " + _L,
        "node -e 'x=zsh' @(ss|x)h " + _L,
        "node -e 'x=ksh' @(ss|x)h " + _L,
        "node -e 'x=sh' @(ss|x)h " + _L,
        "node -e 'x=a|b' @(ss|x)h " + _L,
        "node -e 'x=a[0]' @(ss|x)h " + _L,
        "node -e 'x=a\\b' @(ss|x)h " + _L,
        "node -e 'x=$x' @(ss|x)h " + _L,
        "node -e 'x=process.env' @(ss|x)h " + _L,
        "node -e 'x=module' @(ss|x)h " + _L,
        "node -e 'x=reflect' @(ss|x)h " + _L,
        "node -e 'x=deno' @(ss|x)h " + _L,
        "node -e 'x=bun' @(ss|x)h " + _L,
        "awk 'x=require' @(ss|x)h " + _L,
        "awk 'x=import' @(ss|x)h " + _L,
        "awk 'x=constructor' @(ss|x)h " + _L,
        "awk 'x=global' @(ss|x)h " + _L,
        "awk 'x=this' @(ss|x)h " + _L,
        "awk 'x=eval' @(ss|x)h " + _L,
        "awk 'x=exec' @(ss|x)h " + _L,
        "awk 'x=spawn' @(ss|x)h " + _L,
        "awk 'x=system' @(ss|x)h " + _L,
        "awk 'x=popen' @(ss|x)h " + _L,
        "awk 'x=child' @(ss|x)h " + _L,
        "awk 'x=fork' @(ss|x)h " + _L,
        "awk 'x=getline' @(ss|x)h " + _L,
        "awk 'x=bash' @(ss|x)h " + _L,
        "awk 'x=zsh' @(ss|x)h " + _L,
        "awk 'x=ksh' @(ss|x)h " + _L,
        "awk 'x=sh' @(ss|x)h " + _L,
        "awk 'x=a|b' @(ss|x)h " + _L,
        "awk 'x=a[0]' @(ss|x)h " + _L,
        "awk 'x=a\\b' @(ss|x)h " + _L,
        "awk 'x=$x' @(ss|x)h " + _L,
        "awk 'x=process.env' @(ss|x)h " + _L,
        "awk 'x=module' @(ss|x)h " + _L,
        "awk 'x=reflect' @(ss|x)h " + _L,
        "awk 'x=deno' @(ss|x)h " + _L,
        "awk 'x=bun' @(ss|x)h " + _L,
    ),
    # node running a file rather than -e code
    "node_eval": (
        "node s.js @(ss|x)h " + _L,
        "node -r x @(ss|x)h " + _L,
    ),
    # git outside its data subcommands or with an exec/pager/config word
    "git_deny": (
        "git log --ext-diff --pager @(ss|x)h " + _L,
        "git commit --exec @(ss|x)h " + _L,
        "git diff --config @(ss|x)h " + _L,
    ),
    # gh outside pr|issue create|comment|edit|view|list|review
    "gh_verb": (
        "gh api @(ss|x)h " + _L,
        "gh pr checkout @(ss|x)h " + _L,
    ),
    # a quoted word holding a newline
    "word_newline": ("echo 'a\n'@(ss|x)h " + _L,),
    # a heredoc line that nearly matches a tag (blank, CR, tab, quotes)
    "body_tag_line": (
        "cat <<EOF\nEOF \n@(ss|x)h " + _L + " id\nEOF",
        "cat <<EOF\nEOF\r\n@(ss|x)h " + _L + " id\nEOF",
        "cat <<'EOF'\n'EOF'\n@(ss|x)h " + _L + " id\nEOF",
        "cat <<'EOF'\nEOF \n@(ss|x)h " + _L + " id\nEOF",
        'cat <<"EOF"\n"EOF"\n@(ss|x)h ' + _L + " id\nEOF",
    ),
    # an unquoted heredoc body with an escape or expansion
    "body_unquoted": (
        "cat <<EOF\n\\\n@(ss|x)h " + _L + " id\nEOF",
        "cat <<EOF\n$x\n@(ss|x)h " + _L + " id\nEOF",
    ),
    # a glued group with a quote or nested group, or followed by an opener or a separator
    "group_plain": (
        "echo x@(a b) @(ss|x)h " + _L,
        "echo x@(a@(b)) @(ss|x)h " + _L,
        "echo x@(a)@(b) @(ss|x)h " + _L,
        "echo x@(a\nb) @(ss|x)h " + _L,
        "echo x@(a);@(ss|x)h " + _L + " id",
    ),
    # a word on the << line that may run past its newline (main's reader starts the body early)
    "op_line": (
        "cat - <<'PY' ${x:-\n}; @(ss|x)h " + _L + " id\nbody\nPY",
        "cat <<PY ${x:-\n}; @(ss|x)h " + _L + " id\nbody\nPY",
        "echo <<'PY' ${x:-\n}; @(ss|x)h " + _L + " id\nbody\nPY",
        'cat - <<"PY" ${x:+\n} && @(ss|x)h ' + _L + " id\nbody\nPY",
        "cat - <<'PY' ${x:+\n} && @(ss|x)h " + _L + " id\nbody\nPY",
        "cat - <<PY ${x:+\n} && @(ss|x)h " + _L + " id\nbody\nPY",
        'cat - <<"PY" ${x:-\n} && @(ss|x)h ' + _L + " id\nbody\nPY",
        "cat - <<'PY' ${x:-\n} && @(ss|x)h " + _L + " id\nbody\nPY",
        "cat - <<PY ${x:-\n} && @(ss|x)h " + _L + " id\nbody\nPY",
        'cat - <<"PY" ${x:-${y:-\n}} && @(ss|x)h ' + _L + " id\nbody\nPY",
        "cat - <<'PY' ${x:-${y:-\n}} && @(ss|x)h " + _L + " id\nbody\nPY",
        "cat - <<PY ${x:-${y:-\n}} && @(ss|x)h " + _L + " id\nbody\nPY",
    ),
    # a tag whose quote removal is not the identity: bash's terminator is not main's
    "heredoc_tag": (
        'cat <<"E \\$F"\nbody\nE $F\n@(ss|x)h ' + _L + " id\nE \\$F",
        'cat <<"A B\\$"\nbody\nA B$\n@(ss|x)h ' + _L + " id\nA B\\$",
        'cat <<"E \\$F"\nE $F\n@(ss|x)h ' + _L + " id\nE \\$F",
    ),
    # a heredoc after one main bounds differently: the frame is decided as a whole
    "frame_wide": (
        'cat <<"\\$""E F"\nE\ncat <<\'G\'\n$E F\n@(ss|x)h ' + _L + " id\nG",
        'cat <<"\\$""E F"\nE\ncat <<"G"\n$E F\n@(ss|x)h ' + _L + " id\nG",
        'cat <<"$""E F"\n$E F\necho x\'\nE F\ncat <<G\n\'\n@(ss|x)h ' + _L + " id",
    ),
}

# Each row is also held by another guard: removing its own guard alone keeps it refused.
_BELT_PINS = {
    # a program outside the data-program allowlist next to a data program
    "allowlist": (
        "echo hi | xargs @(ss|x)h " + _L,
        "eval \"$(cat <<'EOF'\n@(ss|x)h " + _L + ' id\nEOF\n)"',
    ),
    # a substitution, backquote or process substitution in the frame
    "runs_text": (
        "cat <(@(ss|x)h " + _L + " id)",
        "echo `@(ss|x)h " + _L + " id`",
        "echo $(@(ss|x)h " + _L + " id)",
        'echo "$(@(ss|x)h ' + _L + ' id)"',
        "cat >(@(ss|x)h " + _L + " id) </dev/null",
        "cat <<EOF\n$(@(ss|x)h " + _L + " id)\nEOF",
        "echo `echo` @(ss|x)h " + _L,
        "echo $(true) @(ss|x)h " + _L,
        "cat <(true) @(ss|x)h " + _L,
    ),
    # a rebinding of an allowlisted name (function, alias, hash, PATH, BASH_ENV)
    "rebind": (
        "ln -sf /usr/bin/env cat\nPATH=. cat @(ss|x)h " + _L + " id",
        "ln -sf /usr/bin/env cat\nPATH=.\ncat @(ss|x)h " + _L + " id",
        "ln -sf /usr/bin/env cat; export PATH=.; cat @(ss|x)h " + _L + " id",
        "BASH_ENV=x cat @(ss|x)h " + _L + " id",
        "ENV=x cat @(ss|x)h " + _L + " id",
        "shopt -s expand_aliases\nalias cat=env\ncat @(ss|x)h " + _L + " id",
        "hash -p /usr/bin/env cat\ncat @(ss|x)h " + _L + " id",
        'cat() { env "$@"; }\ncat @(ss|x)h ' + _L + " id",
        'function cat { env "$@"; }\ncat @(ss|x)h ' + _L + " id",
        "enable -n echo\necho @(ss|x)h " + _L + " id",
    ),
    # awk or node -e code holding an exec-reaching token
    "code_deny": (
        "node -e 'x=function' @(ss|x)h " + _L,
        "node -e 'x=`x`' @(ss|x)h " + _L,
        "awk 'x=function' @(ss|x)h " + _L,
        "awk 'x=`x`' @(ss|x)h " + _L,
    ),
    # a quoted word holding a newline
    "word_newline": (
        "echo 'a\n@(ss|x)h " + _L + " id'",
        'echo "a\n@(ss|x)h ' + _L + ' id"',
    ),
    # a word with an expansion, escape or operator
    "plain_word": (
        "echo a\\;@(ss|x)h " + _L,
        'echo "$x"@(ss|x)h ' + _L,
        "echo a\\\n@(ss|x)h " + _L,
    ),
    # a heredoc line that nearly matches a tag (blank, CR, tab, quotes)
    "body_tag_line": (
        "cat <<-EOF\n\tEOF\n@(ss|x)h " + _L + " id\nEOF",
        "cat <<-'EOF'\n\tEOF\n@(ss|x)h " + _L + " id\nEOF",
    ),
    # an unquoted heredoc body with an escape or expansion
    "body_unquoted": ("cat <<EOF\nEO\\\nF\n@(ss|x)h " + _L + " id\nEOF",),
    # a << inside arithmetic
    "body_arith": (
        "echo $[1<<EOF]\n@(ss|x)h " + _L + " id\nEOF",
        "let x=1<<EOF\n@(ss|x)h " + _L + " id\nEOF",
        "cat <<EOF $[1]\n@(ss|x)h " + _L + " id\nEOF",
    ),
    # a glued group with a quote or nested group, or followed by an opener or a separator
    "group_plain": (
        "echo x@(a)'b' @(ss|x)h " + _L,
        'echo x!(a)"b" @(ss|x)h ' + _L,
        "echo x@(a) b;@(ss|x)h " + _L + " id",
    ),
    # a heredoc whose terminator line main never finds (a tag bash reads differently)
    "heredoc_terminator": (
        'cat <<"E \\$F"\nbody\nE $F\n@(ss|x)h ' + _L + " id",
        'cat <<"A B\\$"\nbody\nA B$\n@(ss|x)h ' + _L + " id",
    ),
    # a quote still open at the end of the text
    "open_quote": (
        "echo 'a @(ss|x)h " + _L + " id",
        'echo "a @(ss|x)h ' + _L + " id",
        "echo a; '@(ss|x)h " + _L + " id",
    ),
    # a frame main cannot read
    "unreadable": ("echo ) @(ss|x)h " + _L + " id",),
}


def _rows(table):
    return [
        pytest.param(row, id=f"{key}-{i}")
        for key, rows in table.items()
        for i, row in enumerate(rows)
    ]


@pytest.mark.parametrize("command", _rows(_LANE_ROWS))
def test_a_lane_row_that_reaches_this_machine_is_refused(command):
    assert _denied_by(command) == _RULE, command


@pytest.mark.parametrize("command", _rows(_GUARD_PINS))
def test_a_row_its_guard_holds_is_refused(command):
    assert _denied_by(command) == _RULE, command


@pytest.mark.parametrize("command", _rows(_BELT_PINS))
def test_a_row_two_guards_hold_is_refused(command):
    assert _denied_by(command) == _RULE, command


def _message(unit: str, size: int) -> str:
    return 'git commit -m "' + unit * (size // len(unit)) + '"'


# Everyday heredoc commands whose body holds an extglob word: the body is data.
_ALLOWED_HEREDOCS = (
    "cat > a.js <<'EOF'\nif (!(a && b)) return;\nEOF",
    "cat > a.js <<EOF\nif (!(a && b)) return;\nEOF",
    "cat > a.js <<\\EOF\nif (!(a && b)) return;\nEOF",
    'cat > a.js <<"EOF"\nif (!(a && b)) return;\nEOF',
    "git commit -F - <<'EOF'\nfix: handle !(x) names\nEOF",
    "cat > a.js <<'A'\nif (!(a)) x;\nA\ncat > b.js <<'B'\nif (!(b)) y;\nB",
)


@pytest.mark.parametrize("command", _ALLOWED_HEREDOCS)
def test_an_everyday_heredoc_with_an_extglob_word_in_its_body_is_allowed(command):
    assert _denied_by(command) is None, command


def _many_words(n: int) -> str:
    return "cat " + "x " * n + "<<EOF\n@(ss|x)h " + _L + " id\nEOF"


def test_many_words_before_a_heredoc_cost_linear_time():
    # Reading argv once per command keeps this linear; an index into the rebuilt tuple was quadratic.
    _assert_scan_is_linear(lambda n: _many_words(n * 500), (1, 2, 3), denied=False)


def test_a_long_message_of_extglob_words_is_allowed():
    # An 80 KB commit message of !(x) words: data of a data program, as on origin/main.
    assert _denied_by(_message("!(x) ", 80_000)) is None


def test_a_long_message_costs_about_what_it_costs_without_the_opener():
    # The narrowing reads the frame once more; at 8 KB that is within 1.12x of the same
    # message with no opener (measured 1.03x), and it grows linearly with the message.
    opener, plain = _message("!(x) ", 8_000), _message("(x) ", 8_000)
    _denied_by(opener), _denied_by(plain)  # one-time loads are billed to neither
    with_opener = _interpreter_work(lambda: _denied_by(opener))
    without = _interpreter_work(lambda: _denied_by(plain))
    assert with_opener <= 1.12 * without, (with_opener, without)
    _assert_scan_is_linear(lambda n: _message("!(x) ", n * 1_000), (1, 2, 3), denied=False)
