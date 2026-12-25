"""The git/tar-to-self floor gives each line below the same answer whatever the
length of a same-line variable's value and whatever the case of its name.

The floor walks a line twice, lowered and as written, and pairs the two walks
frame for frame. The lowered text holds each same-line variable's value; the
written text holds ``$OUT`` where the name or the value has upper case, so it is
the shorter of the two. The walk keeps a payload only while it is shorter than
the text it came from, and a command it rebuilds from the line's resolved words
(the whole-line ``xargs`` rebuild) holds the value either way. On the
written text alone such a payload fails that test once the value is long
enough, which would leave the lowered walk one frame ahead and the walks
unpaired, and an unpaired line is refused even when it runs no git and no tar.
When the frame counts differ, the written text is therefore walked again with
the length test waived for a payload that lowers to one of the lowered walk's
frames, and that walk is read only when it lines up with the lowered walk frame
for frame.

The paired controls below change only the host: the same line is refused when it
dials this host and allowed when it dials a remote one, at every value length
and in either case of the name.
"""

from __future__ import annotations

import pytest
from denied_commands_security_helpers import (  # noqa: F401
    _denied_by,
    _own_address_probe_stays_local,
)

from kiro_crew.security import argv_floor as _floor
from kiro_crew.security import is_denied

_RULE = "sandbox-escape-git-tar-self"
_S = "local" + "host"
_REMOTE = "git.example.org"

# A short value, the two lengths either side of where the rebuild outgrows the
# written line, and two long ones.
_LENGTHS = (1, 20, 21, 41, 300)


def _value(length: int) -> str:
    return ("build/out/" + "a" * length)[-length:]


# The reported shape: a leading command, an upper-case variable, a later use of
# it, and a pipe into ``xargs`` with a replace string. None runs a transport.
_LOCAL_LINES = {
    "reported": "cd /tmp; G=%s; mkdir -p $G; ls | xargs -I{} echo {}",
    "lower-i": "cd /tmp; G=%s; mkdir -p $G; ls | xargs -i{} echo {}",
    "mkdir": "cd /tmp; G=%s; mkdir $G; ls | xargs -I{} echo {}",
    "touch": "cd /tmp; G=%s; touch $G; ls | xargs -I{} echo {}",
    "braced": "cd /tmp; G=%s; mkdir -p ${G}; ls | xargs -I{} echo {}",
    "mixed-case-name": "cd /tmp; Out_Dir=%s; mkdir -p $Out_Dir; ls | xargs -I{} echo {}",
    "used-twice": "cd /tmp; G=%s; mkdir -p $G; ls $G | xargs -I{} cp {} $G/",
    "two-names": "cd /tmp; A=%s; B=x; mkdir -p $A $B; ls | xargs -I{} echo {}",
    "local-git": (
        "cd /w; G=%s; mkdir -p $G; "
        "(cd /w/src && git ls-files -z | xargs -0 -I{} cp --parents {} /w/dst/)"
    ),
    "nested-shell": "bash -c 'cd /tmp; G=%s; mkdir -p $G; ls | xargs -I{} echo {}'",
}


class TestALocalLineIsAllowedAtEveryValueLength:
    @pytest.mark.parametrize("shape", sorted(_LOCAL_LINES))
    @pytest.mark.parametrize("length", _LENGTHS)
    def test_an_upper_case_name_is_allowed(self, shape, length):
        cmd = _LOCAL_LINES[shape] % _value(length)
        assert is_denied(cmd) is None, cmd

    @pytest.mark.parametrize("shape", sorted(_LOCAL_LINES))
    @pytest.mark.parametrize("length", _LENGTHS)
    def test_an_upper_case_value_is_allowed(self, shape, length):
        cmd = _LOCAL_LINES[shape] % _value(length).upper()
        assert is_denied(cmd) is None, cmd

    @pytest.mark.parametrize("shape", sorted(_LOCAL_LINES))
    @pytest.mark.parametrize("length", _LENGTHS)
    def test_the_lower_case_spelling_is_allowed_too(self, shape, length):
        cmd = (_LOCAL_LINES[shape] % _value(length)).lower()
        assert is_denied(cmd) is None, cmd


# Paired controls. Every line carries one transport, most in the reported shape;
# the pair differs only in the host. The transports are the families the floor's own
# tests pin: an ssh URL, the scp-style ``host:path``, a tar archive on a host, a
# transport ``xargs`` builds, an option whose written case decides what runs
# (``sudo -H``, ``env -C``), a nested shell, an ssh override, a host held in a
# variable, and the reported local-git line with a transport after it.
_HEAD = "cd /tmp; G=%(v)s; mkdir -p $G; ls | xargs -I{} echo {}; "
_PAIRED_LINES = {
    "git-ssh-url": _HEAD + "git clone ssh://%(h)s/r",
    "git-ssh-url-into-var": "cd /tmp; G=%(v)s; mkdir -p $G; git clone ssh://%(h)s/r $G",
    "git-scp-style": _HEAD + "git clone %(h)s:/srv/r.git",
    "git-fetch": _HEAD + "git fetch ssh://%(h)s/r",
    "git-pull": _HEAD + "git pull ssh://%(h)s/r",
    "git-ls-remote": _HEAD + "git ls-remote ssh://%(h)s/r",
    "git-ls-remote-braced": (
        "cd /tmp; G=%(v)s; mkdir -p ${G}; ls | xargs -I{} echo {}; git ls-remote ssh://%(h)s/r"
    ),
    "git-submodule": _HEAD + "git submodule add ssh://%(h)s/r",
    "git-archive-remote": _HEAD + "git archive --remote=ssh://%(h)s/r main",
    "tar-extract": _HEAD + "tar -xf %(h)s:/x",
    "tar-create": _HEAD + "tar -cf %(h)s:/x.tar .",
    "tar-rsh-command": _HEAD + "tar --rsh-command=ssh -xf %(h)s:/x",
    "xargs-runs-git": "cd /tmp; G=%(v)s; mkdir -p $G; ls | xargs -I{} git clone %(h)s:/srv/{}",
    "xargs-runs-tar": "cd /tmp; G=%(v)s; mkdir -p $G; ls | xargs -I{} tar -cf %(h)s:/x/{}.tar {}",
    "xargs-appends-host": "cd /tmp; G=%(v)s; mkdir -p $G; echo %(h)s:/srv/r.git | xargs git clone",
    "sudo-upper-h-git": _HEAD + "sudo -H git clone %(h)s:/x",
    "sudo-upper-h-tar": _HEAD + "sudo -H tar -xf %(h)s:/x",
    "env-upper-c-git": _HEAD + "env -C /srv git clone %(h)s:/x",
    "nested-shell": _HEAD + "bash -c 'git clone %(h)s:/x'",
    "ssh-override": _HEAD + "GIT_SSH_COMMAND='ssh -o batchmode=yes' git ls-remote %(h)s:/x",
    "host-in-upper-var": "H=%(h)s; " + _HEAD + "git clone $H:/x",
    "after-local-git": (
        "cd /w; G=%(v)s; mkdir -p $G; "
        "(cd /w/src && git ls-files -z | xargs -0 -I{} cp --parents {} /w/dst/); "
        "git pull ssh://%(h)s/r"
    ),
    "mixed-case-name": (
        "cd /tmp; Out_Dir=%(v)s; mkdir -p $Out_Dir; ls | xargs -i{} echo {}; git clone %(h)s:/x"
    ),
}


# ``sudo -h`` and ``env -c`` take the next word as a value, so the all-lower-case
# spelling of these lines runs a different command and is not a spelling of them.
_WRITTEN_CASE_DECIDES = {"sudo-upper-h-git", "sudo-upper-h-tar", "env-upper-c-git"}


def _spellings(shape: str, host: str, length: int) -> "list[str]":
    """The line as written, with an upper-case value, and all in lower case."""
    template = _PAIRED_LINES[shape]
    lines = [
        template % {"v": _value(length), "h": host},
        template % {"v": _value(length).upper(), "h": host},
    ]
    if shape not in _WRITTEN_CASE_DECIDES:
        lines.append(lines[0].lower())
    return lines


class TestPairedControls:
    def test_there_are_at_least_twenty_pairs(self):
        assert len(_PAIRED_LINES) >= 20

    @pytest.mark.parametrize("shape", sorted(_PAIRED_LINES))
    @pytest.mark.parametrize("length", _LENGTHS)
    def test_a_transport_to_this_host_is_refused(self, shape, length):
        for host in (_S, "127.0.0.1"):
            for cmd in _spellings(shape, host, length):
                assert _denied_by(cmd) == _RULE, cmd

    @pytest.mark.parametrize("shape", sorted(_PAIRED_LINES))
    @pytest.mark.parametrize("length", _LENGTHS)
    def test_the_same_line_to_a_remote_host_is_allowed(self, shape, length):
        for cmd in _spellings(shape, _REMOTE, length):
            assert is_denied(cmd) is None, cmd


class TestTheWrittenWalkKeepsTheLoweredWalksFrames:
    """The mechanism: a payload the lowered walk kept is not dropped for its length."""

    @staticmethod
    def _walks(line: str) -> "tuple[list, list, list]":
        from kiro_crew.security import argv_floor_ssh as floor
        from kiro_crew.security.shell_normalizer import _shell_payload_walk

        lowered = _shell_payload_walk(floor._ssh_floor_source_text(line.lower()))
        typed = floor._ssh_floor_source_text(line)
        alone = _shell_payload_walk(typed)
        kept = _shell_payload_walk(typed, kept=frozenset(source for source, _ in lowered))
        return lowered, alone, kept

    def test_the_written_walk_alone_drops_the_rebuild_past_the_value_length(self):
        # The fact the fix rests on: the same line, one character apart.
        lowered, alone, _ = self._walks(_LOCAL_LINES["reported"] % _value(20))
        assert len(alone) == len(lowered)
        lowered, alone, _ = self._walks(_LOCAL_LINES["reported"] % _value(21))
        assert len(alone) == len(lowered) - 1

    @pytest.mark.parametrize("shape", sorted(_LOCAL_LINES))
    @pytest.mark.parametrize("length", _LENGTHS)
    def test_the_two_walks_find_the_same_frames(self, shape, length):
        # The second walk restores every frame the length test dropped.
        lowered, _, kept = self._walks(_LOCAL_LINES[shape] % _value(length))
        assert len(kept) == len(lowered)

    @pytest.mark.parametrize("length", _LENGTHS)
    def test_the_reported_line_has_the_same_words_in_both_walks(self, length):
        lowered, _, kept = self._walks(_LOCAL_LINES["reported"] % _value(length))
        assert [[w.lower() for w in words] for _, words in kept] == [w for _, w in lowered]

    def test_a_kept_frame_keeps_the_case_it_was_written_in(self):
        line = "cd /tmp; G=%s; mkdir -p $G; ls | xargs -I{} cp {} /Tmp/Out" % _value(41)
        _, alone, kept = self._walks(line)
        added = [source for source, _ in kept if source not in {s for s, _ in alone}]
        assert added and all("/Tmp/Out" in source for source in added)

    def test_a_walk_given_no_frames_is_unchanged(self):
        from kiro_crew.security.shell_normalizer import _shell_payload_walk

        for shape in sorted(_LOCAL_LINES):
            line = _LOCAL_LINES[shape] % _value(41)
            assert _shell_payload_walk(line, kept=frozenset()) == _shell_payload_walk(line)

    def test_only_a_payload_the_lowered_walk_kept_is_added(self):
        from kiro_crew.security.shell_normalizer import _shell_payload_walk

        line = _LOCAL_LINES["reported"] % _value(41)
        alone = _shell_payload_walk(line)
        # Frames of some other line name nothing this walk builds, so nothing is added.
        other = frozenset(source for source, _ in _shell_payload_walk("ls | xargs -I{} rm {}"))
        assert _shell_payload_walk(line, kept=other) == alone
        # Every frame the kept walk adds lowers to a frame it was given.
        lowered, _, kept = self._walks(line)
        given = {source for source, _ in lowered}
        seen = {source for source, _ in alone}
        assert all(s.lower() in given for s, _ in kept if s not in seen)

    def test_every_frame_past_the_length_test_lowers_to_a_given_frame(self):
        # What ends the walk: nothing but a payload the lowered walk kept is added.
        for shape in sorted(_LOCAL_LINES):
            lowered, alone, kept = self._walks(_LOCAL_LINES[shape] % _value(300))
            given = {source for source, _ in lowered}
            seen = {source for source, _ in alone}
            assert all(s.lower() in given for s, _ in kept if s not in seen)

    def test_payloads_that_differ_only_in_case_stay_one_written_frame_each(self):
        # Not a bound on the frame count: the written walk holds both spellings
        # where the lowered walk holds one, with the lowered frames or without.
        lowered, alone, kept = self._walks("bash -c 'echo A' && bash -c 'echo a'")
        assert (len(lowered), len(alone), len(kept)) == (2, 3, 3)
        assert kept == alone

    @pytest.mark.parametrize("first, second", [("Build", "build"), ("build", "Build")])
    def test_payloads_that_differ_only_in_case_beside_a_long_rebuild_are_allowed(
        self, first, second
    ):
        for length in (20, 21, 41, 300):
            line = "G=%s; mkdir -p $G; ls $G | xargs -I{} cp {} $G/; " % _value(length)
            line += "bash -c 'echo %s' && bash -c 'echo %s'" % (first, second)
            assert is_denied(line) is None, line

    def test_a_second_walk_that_does_not_line_up_is_not_read(self, monkeypatch):
        # The same frames out of order: the first written walk is read instead,
        # with the backstop, so the line keeps the answer it has without the
        # second walk.
        line = _LOCAL_LINES["local-git"] % _value(41)
        walk = _floor._shell_payload_walk

        def shifted(text: str, **kw: object) -> "list":
            frames = walk(text, **kw)
            return frames[:1] + frames[:0:-1] if kw.get("kept") else frames

        monkeypatch.setattr(_floor, "_shell_payload_walk", shifted)
        assert _denied_by(line) == _RULE

    def test_a_second_walk_that_drops_a_frame_of_the_first_is_not_read(self, monkeypatch):
        # Two written git frames only the first walk holds: the second walk lines
        # up but would leave them unread, so the first walk is read and its
        # unpaired git frames are refused, as without the second walk.
        line = _LOCAL_LINES["local-git"] % _value(41)
        walk = _floor._shell_payload_walk
        extra = [("Git ls-files", ["Git", "ls-files"]), ("Git status", ["Git", "status"])]

        def first_has_more(text: str, **kw: object) -> "list":
            frames = walk(text, **kw)
            return frames if kw.get("kept") or text == text.lower() else frames + extra

        monkeypatch.setattr(_floor, "_shell_payload_walk", first_has_more)
        assert _denied_by(line) == _RULE


class TestALineWhoseReadingsDisagreeIsStillRefused:
    """The fail-closed backstop is untouched where the two readings really differ."""

    _LONG = _HEAD % {"v": _value(41)}

    @pytest.mark.parametrize(
        "tail",
        [
            # A quoted separator and a here-document tag that closes in one case only.
            'echo "a;b"; sudo -H git clone ssh://' + _S + "/r; cat <<EOF\neof",
            'echo "a;b"; sudo -H tar -xf ' + _S + ":/x; cat <<EOF\neof",
            # A written-case option held in a variable, with a same-letters name beside it.
            "O=-H; o=-h; sudo $O git clone " + _S + ":/x",
            "O=-H; o=-h; sudo $O git clone " + _S + ":/x | cat",
            "O=-H; sudo $O git clone " + _S + ":/x",
            # Payloads that differ only in case, in both typed orders.
            f"bash -c 'sudo -h git clone {_S}:/x' && bash -c 'sudo -H git clone {_S}:/x'",
            f"bash -c 'sudo -H git clone {_S}:/x' && bash -c 'sudo -h git clone {_S}:/x'",
        ],
        ids=[
            "heredoc-git",
            "heredoc-tar",
            "two-cases",
            "two-cases-piped",
            "option",
            "payloads",
            "payloads-swapped",
        ],
    )
    def test_a_transport_to_this_host_is_refused(self, tail):
        assert _denied_by(tail) == _RULE, tail
        assert _denied_by(self._LONG + tail) == _RULE, tail

    def test_a_payload_longer_than_the_typed_line_is_refused(self):
        # ``xargs`` builds ``sudo -H git clone <host>:<value> <value>``: longer than
        # the typed line once the value is long. Refused at every length; once the
        # walks cannot line up, by the backstop.
        for length in _LENGTHS:
            line = "P=%s; echo %s:$P $P | xargs sudo -H git clone" % (_value(length), _S)
            assert _denied_by(line) == _RULE, line

    def test_a_clone_xargs_runs_into_the_variable_is_refused(self):
        # The variable is used inside the command ``xargs`` runs.
        template = "cd /tmp; G=%s; mkdir -p $G; ls $G | xargs -I{} git clone ssh://%s/{} $G/{}"
        for host in (_S, "127.0.0.1"):
            for length in _LENGTHS:
                line = template % (_value(length), host)
                for spelt in (line, template % (_value(length).upper(), host), line.lower()):
                    assert _denied_by(spelt) == _RULE, spelt

    def test_a_nested_script_that_dials_this_host_is_refused(self):
        for length in _LENGTHS:
            value = _value(length)
            local = 'S=%s; bash -c "ls $S $S | xargs -I{} echo {}"' % value
            dial = 'S=%s; bash -c "ls $S $S | xargs -I{} git clone %s:/{}"' % (value, _S)
            assert is_denied(local) is None, local
            assert _denied_by(dial) == _RULE, dial
