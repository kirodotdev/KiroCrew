"""Commands that delete or overwrite: files, project history and cloud resources.

A line names every loss the command's words allow, not only the first one.
"""

from __future__ import annotations

import posixpath
import re
from typing import TYPE_CHECKING

from kiro_crew.security import soft_confirm
from kiro_crew.security.shell_commands import ShellCommand, ShellWord

from .calm import look_of
from .sentences import MARK, Context, cloud, describe, folder_name
from .sentences import name as said_name
from .sentences import names as said_names
from .steps import (
    _CLOUD,
    _DELETE,
    _NETWORK,
    _PROGRAM,
    _READ,
    _WRITE,
    _count,
    _counted,
    _literal_name,
    _names,
    _operands,
    _part,
    _short_flag,
    _value,
    rules,
)

if TYPE_CHECKING:
    from .source import Part
    from .steps import _Reading, _Step

_FIND_ACTIONS = frozenset({"-delete", "-exec", "-execdir", "-ok", "-okdir"})
_FIND_OPERANDS = frozenset(
    {"-name", "-iname", "-path", "-ipath", "-regex", "-iregex", "-lname", "-ilname"}
)
_FIND_OUTPUTS = frozenset({"-fprint", "-fprint0", "-fprintf", "-fls"})
_REMOVERS = ("rm", "rmdir", "shred", "unlink")
_FILE_NAME = re.compile(r"\.[A-Za-z][A-Za-z0-9]{0,7}$")
#: Cloud operations whose last bare word is a file they write here.
_SAVES_A_FILE = frozenset(
    {("location", "get-map-tile"), ("location", "get-tile"), ("location", "get-map-glyphs"),
     ("location", "get-map-sprites"), ("location", "get-map-style-descriptor"),
     ("s3api", "get-object"), ("s3api", "get-object-torrent"), ("lambda", "invoke"),
     ("apigateway", "get-export"), ("apigateway", "get-sdk"), ("apigatewayv2", "export-api"),
     ("glacier", "get-job-output")}
)  # fmt: skip
#: Flags that make a reading git subcommand run a program the command names.
_GIT_RUNS = ("--upload-pack", "--receive-pack", "--exec", "--open-files-in-pager")
_GIT_READS = frozenset(
    {"status", "log", "diff", "show", "rev-parse", "merge-base", "rev-list", "cat-file",
     "ls-files", "for-each-ref", "grep", "merge-tree", "ls-tree", "cherry"}
)  # fmt: skip
_GIT_NETWORK = frozenset({"push", "pull", "fetch", "clone", "ls-remote"})
#: A word that is one variable and nothing else, quoted or not.
_REFERENCE = re.compile(r'("?)\$(\{)?([A-Za-z_]\w*)(?(2)\})\1')
#: Operation verbs that say on their own what is done to the rest of the name.
_DOCKER_PRUNES = (
    ["system", "prune"],
    ["volume", "prune"],
    ["volume", "rm"],
    ["image", "prune"],
    ["container", "prune"],
)


def _unstage(own: list[str]) -> tuple[str, list[str]] | None:
    """The source and paths of a ``git restore`` that leaves every file as it is."""
    staged, source, paths = False, "", []
    index = 0
    while index < len(own):
        value = own[index]
        if value == "--":
            paths += own[index + 1 :]
            break
        if value == "--staged" or re.fullmatch(r"-[Sq]*S[Sq]*", value):
            staged = True
        elif value.startswith("--source="):
            source = value[9:]
        elif value in ("--source", "-s"):
            source = "".join(own[index + 1 : index + 2])
            index += 1
        elif not value.startswith("-"):
            paths.append(value)
        elif value not in ("-q", "--quiet"):
            return None  # It may write the files too.
        index += 1
    return (source, paths) if staged and paths else None


def _operation_tip(service: str, operation: str) -> tuple[str, dict[str, str]]:
    """What *operation* does, or no tip when it is not one listed by name."""
    if f"{service} {operation}" in rules()["cloud_operations"]:
        return f"aws.op_{service}_{operation}".replace("-", "_"), {}
    return "", {}


class _Destroys:
    """The readers of one shell source for commands that can lose something."""

    reading: _Reading
    parts: list[Part]

    def _takes_found(self, command: ShellCommand) -> bool:
        raise NotImplementedError

    def _describe(
        self,
        command: ShellCommand,
        ident: str,
        values: list[str],
        step: _Step,
        rank: int,
        tone: str = "",
    ) -> None:
        raise NotImplementedError

    # -- files ------------------------------------------------------------

    def _remove(
        self,
        command: ShellCommand,
        base: str,
        values: list[str],
        args: list[ShellWord],
        step: _Step,
    ) -> None:
        """``rm`` and its kin, and ``truncate``, which empties a file and keeps it."""
        reading = self.reading
        # The reader cuts a pattern such as ``!(keep)`` at its paren: what is left names nothing.
        cut = command.separator == "("
        if base == "truncate":
            self._truncate(values, step, cut)
            return
        noun = "folder" if base == "rmdir" else "files"
        if cut:
            step.say("s.delete_files", _DELETE, "bad")
            reading.lose(step, noun, 0)
            return
        options, named = _operands(base, values)
        recursive = "--recursive" in options or any(
            not v.startswith("--") and "r" in v.lower() for v in options
        )
        words = [args[i] for i in named]
        # Quoted, "build/*" is one thing of that name, not everything in "build".
        literal = [i for i in named if _literal_name(args[i])]
        targets = [values[i] for i in named if i not in literal]
        inside = [t[:-2] for t in targets if t.endswith("/*") and len(t) > 2]
        for i in literal:
            path = values[i]
            if len(path) > 60 or "\n" in path or MARK in path:
                path = f"{MARK}long"
            key = "s.delete_tree" if recursive else "s.delete_literal"
            step.say(key, _DELETE, "bad", path=path)
        if targets and _names(targets) != "?":
            if len(inside) == len(targets):
                step.say("s.delete_inside", _DELETE, "bad", path=said_names(inside))
            else:
                key = "s.delete_tree" if recursive else "s.delete_path"
                step.say(key, _DELETE, "bad", path=", ".join(map(said_name, targets)))
        elif not named and self._takes_found(command):
            step.say("s.delete_found_above", _DELETE, "bad")
        elif not literal or targets:
            step.say("s.delete_files", _DELETE, "bad")
        reading.lose(step, noun, 0 if recursive else _count(_counted(words)))

    def _truncate(self, values: list[str], step: _Step, cut: bool) -> None:
        size, targets = "", []
        index = 0
        while index < len(values):
            value = values[index]
            if value in ("-s", "--size", "-r", "--reference"):
                size = (
                    values[index + 1]
                    if value in ("-s", "--size") and index + 1 < len(values)
                    else size
                )
                index += 1
            elif value.startswith(("-s", "--size=")):
                size = value.removeprefix("--size=").removeprefix("-s")
            elif not value.startswith("-"):
                targets.append(value)
            index += 1
        said = (
            ", ".join(map(said_name, targets))
            if targets and not cut and _names(targets) != "?"
            else ""
        )
        key = "s.empty" if size == "0" else "s.resize"
        step.say(key, _DELETE, "bad", path=said or f"{MARK}unnamed")
        self.reading.lose(step, "overwrite", _count(list(targets)))

    def _copied_away(self, values: list[str], step: _Step) -> None:
        """What ``rsync`` deletes besides copying."""
        paths = [v for v in values if not v.startswith("-")]
        source = said_names(paths[:-1])
        to = said_name(paths[-1]) if paths else f"{MARK}unnamed"
        if any(v.startswith("--del") for v in values):
            # Which files go depends on both ends, so the card also says "not checked".
            self.reading.unchecked = True
            step.say("s.mirror_delete", _DELETE, "bad", path=source, to=to)
            self.reading.lose(step, "files")
        if "--remove-source-files" in values:
            step.say("s.moved_originals", _DELETE, "bad", path=source)
            self.reading.lose(step, "files")

    def _docker_prune(self, values: list[str], step: _Step) -> bool:
        words = [v for v in values if not v.startswith("-")]
        if words[:2] not in _DOCKER_PRUNES:
            return False
        every = "--all" in values or any(_short_flag(v, "a") for v in values)
        noun = "container"
        if "--volumes" in values and words[:1] == ["system"]:
            key = "s.docker_prune_everything"
        elif words[:1] == ["volume"]:
            key = "s.docker_prune_data"
        elif words[:1] == ["image"]:
            key, noun = "s.docker_prune_images_all" if every else "s.docker_prune_images", "image"
        elif words[:1] == ["container"]:
            key = "s.docker_prune_containers"
        else:
            key = "s.docker_prune_all" if every else "s.docker_prune"
        step.say(key, _DELETE, "bad")
        self.reading.lose(step, noun)
        return True

    def _find(self, values: list[str], step: _Step) -> None:
        """What ``find`` does to what it finds; a ``-name`` operand is not an action."""
        reading = self.reading
        found = describe("find", values, Context()) or []
        deletes = "-delete" in values or any(posixpath.basename(v) in _REMOVERS for v in values)
        plain = [key for key, _ in found] == ["d.find"]
        if not (deletes and plain):
            for key, args in found:
                step.say(key, _READ, **args)
        what = found[0][1]["what"] if found else f"{MARK}files"
        # Without "-maxdepth 1" the search also reaches every folder inside.
        shallow = "-maxdepth" in values and values[values.index("-maxdepth") + 1 :][:1] == ["1"]
        found_key = "s.delete_found" if shallow else "s.delete_found_deep"
        if not plain:
            found_key = "s.delete_found_search"
        where = []
        for value in values:
            if value.startswith(("-", "(", "!")):
                break
            where.append(folder_name(value))
        under = ", ".join(where) or folder_name(".")
        index = 0
        while index < len(values):
            value = values[index]
            if value in _FIND_OPERANDS:
                index += 2
                continue
            if value in _FIND_OUTPUTS:
                path = values[index + 1] if index + 1 < len(values) else "?"
                step.say("s.write_file", _WRITE, path=said_name(path))
                index += 2
                continue
            if value == "-delete":
                step.say(found_key, _DELETE, "bad", what=what, path=under)
                reading.lose(step, "files")
            elif value in _FIND_ACTIONS:
                run = values[index + 1] if index + 1 < len(values) else ""
                program = posixpath.basename(run)
                end = index + 2
                while end < len(values) and values[end] not in (";", "+"):
                    end += 1
                if program in _REMOVERS:
                    inner = values[index + 2 : end]
                    self._found_removal(program, inner, step, found_key, what, under)
                else:
                    reading.unread(step, "u.unknown", name=f"find {value} {run}".strip())
                while index < len(values) and values[index] not in (";", "+"):
                    index += 1
            index += 1

    def _found_removal(
        self, program: str, args: list[str], step: _Step, found_key: str, what: str, under: str
    ) -> None:
        """What a remover run by ``find`` deletes: what was found, what it names, or both."""
        options, named = _operands(program, args)
        operands = [args[i] for i in named]
        literal = [v for v in operands if "{}" not in v]
        if "{}" in operands:
            step.say(found_key, _DELETE, "bad", what=what, path=under)
        if literal:
            recursive = any(v == "--recursive" or _short_flag(v, "rR") for v in options)
            key = "s.delete_tree" if recursive else "s.delete_path"
            step.say(key, _DELETE, "bad", path=", ".join(map(said_name, literal)))
        # "{}.bak" is another file than the one found.
        if not operands or any("{}" in v and v != "{}" for v in operands):
            step.say("s.delete_files", _DELETE, "bad")
        self.reading.lose(step, "files")

    def _previews(self, command: ShellCommand, line: str) -> bool:
        """Whether *command* itself is the listed dry run that says *line*, so it loses
        nothing. Saying so on the card still needs the whole line proven."""
        reading = self.reading
        plain = not (reading.odd or reading.path_changed or reading.aliases)
        return plain and look_of(command) == line

    # -- project history --------------------------------------------------

    def _git(
        self, command: ShellCommand, values: list[str], step: _Step, ident: str | None
    ) -> None:
        reading = self.reading
        words = [v for v in values if not v.startswith("-")]
        flags = [v for v in values if v.startswith("-")]
        # ``git -C dir sub``: the folder is not the subcommand.
        at = values.index("-C") if "-C" in values else len(values)
        # After "branch" or "switch", "-C" is their own forced copy or create.
        if words and at + 1 < len(values) and not {"branch", "switch"} & set(values[:at]):
            words.remove(values[values.index("-C") + 1])
        sub = words[0] if words else ""
        force = any(
            f == "--force" or f.startswith("--force-with-lease") or _short_flag(f, "f")
            for f in flags
        )
        own = values[values.index(sub) + 1 :] if sub in values else []
        given = [f for f in (own[: own.index("--")] if "--" in own else own) if f.startswith("-")]
        if sub == "push" and (
            force
            or {"--delete", "-d", "--prune", "--mirror"} & set(flags)
            or any(w.startswith(("+", ":")) for w in words[1:])
        ):
            self._push_over(words, flags, step)
        elif sub == "reset" and "--hard" in flags:
            self._reset_hard(words[1:], step)
        elif sub == "restore" and (unstaged := _unstage(own)):
            source, paths = unstaged
            path = ", ".join(map(folder_name, paths))
            if source and source != "HEAD":
                step.say("s.unmark_from", _WRITE, path=path, name=said_name(source))
            else:
                step.say("s.unmark", _WRITE, path=path)
        elif sub == "restore" or (
            sub in ("checkout", "switch")
            and (force or "--" in values or "." in words or "--discard-changes" in flags)
        ):
            self._overwrite_changes(sub, own, step)
        # A listed dry run deletes nothing, whatever stands around it in the line.
        elif sub == "clean" and force and not self._previews(command, "s.try_delete"):
            short = "".join(f[1:] for f in given if not f.startswith("--"))
            key = "s.clean_untracked"
            if "x" in short:
                key = "s.clean_ignored_too"
            elif "X" in short:
                key = "s.clean_only_ignored"
            step.say(key, _DELETE, "bad")
            reading.lose(step, "untracked_files")
        elif sub == "branch" and (
            "D" in (short := "".join(re.split("[ut]", f[1:])[0] for f in flags if f[1:2] != "-"))
            or (("d" in short or "--delete" in flags) and force)
            # For a remote-tracking branch git never checks what was combined.
            or (("d" in short or "--delete" in flags) and ("r" in short or "--remotes" in flags))
        ):
            step.say("s.delete_branch", _DELETE, "bad", name=said_name(_names(words[1:])))
            reading.lose(step, "branch", len(words) - 1)
        elif sub == "branch" and ("d" in short or "--delete" in flags):
            step.say("d.git_delete_branch", _WRITE, name=said_names(words[1:]))
        elif sub == "stash" and words[1:2] in (["drop"], ["clear"]):
            key = "s.stash_drop" if words[1] == "drop" else "s.stash_clear"
            step.say(key, _DELETE, "bad")
            reading.lose(step, "local_changes")
        elif sub == "rm" and force and "--cached" not in flags:
            step.say("s.git_rm_forced", _DELETE, "bad", path=said_names(words[1:]))
            reading.lose(step, "local_changes")
        elif sub == "worktree" and words[1:2] == ["remove"] and force:
            step.say("s.worktree_remove", _DELETE, "bad", path=said_names(words[2:]))
            reading.lose(step, "local_changes")
        elif sub == "checkout" and len(words) > 1 and not {"-b", "-B", "--orphan"} & set(flags):
            # A branch and a file are written alike; only a file-like one is certain.
            files = [w for w in words[1:] if w.startswith("./") or _FILE_NAME.search(w)]
            if files:
                step.say("s.discard_in", _DELETE, "bad", path=said_names(files))
                reading.lose(step, "local_changes")
            else:
                reading.unread(step, "u.unknown", name=f"git checkout {words[1]}")
        else:
            found = rules()["programs"].get(f"git {sub}")
            if not found or any(
                f.startswith(_GIT_RUNS) or (sub == "grep" and f.startswith("-O")) for f in flags
            ):
                reading.unread(step, "u.unknown", name=f"git {sub}".strip())
                return
            rank = _NETWORK if sub in _GIT_NETWORK else _READ if sub in _GIT_READS else _WRITE
            self._describe(command, found, values, step, rank)
            moved = {"checkout": "-B", "switch": "-C", "branch": "-f"}.get(sub)
            forced = sub == "branch" and {"-f", "--force", "-M", "-C"} & set(flags)
            if moved and (moved in flags or forced):
                if sub == "branch" and {"-M", "-C"} & set(flags):
                    named = words[-1:]  # Renamed or copied over the last name.
                else:
                    named = own[own.index(moved) + 1 :][:1] if moved in own else words[1:2]
                step.say("d.git_reset_branch", _PROGRAM, "warn", name=said_names(named))

    def _push_over(self, words: list[str], flags: list[str], step: _Step) -> None:
        refs = words[2:]
        gone = [w[1:] for w in refs if w.startswith(":")]
        if {"--delete", "-d"} & set(flags):
            gone = refs
        if gone:
            step.say("s.push_delete", _DELETE, "bad", name=said_names(gone))
        elif {"--mirror", "--prune"} & set(flags):
            step.say("s.push_mirror", _DELETE, "bad")
        else:
            step.say("s.force_push", _DELETE, "bad")
        self.reading.lose(step, "remote_history")

    def _reset_hard(self, targets: list[str], step: _Step) -> None:
        target = targets[0] if targets else "HEAD"
        back = re.fullmatch(r"(?:HEAD|@)(?:~(\d+)|(\^))", target)
        if target in ("HEAD", "@"):
            step.say("s.discard_changes", _DELETE, "bad")
        elif back:
            step.say("s.reset_back", _DELETE, "bad", n=back[1] or "1")
        else:
            step.say("s.reset_to", _DELETE, "bad", name=said_name(target))
        self.reading.lose(step, "local_changes")

    def _overwrite_changes(self, sub: str, own: list[str], step: _Step) -> None:
        """``restore``, ``checkout -- file`` and their kin: files written over."""
        source = ""
        paths: list[str] = []
        before: list[str] = []
        index = 0
        dashes = own.index("--") if "--" in own else -1
        while index < len(own):
            value = own[index]
            if value.startswith("--source="):
                source = value[9:]
            elif sub == "restore" and value in ("--source", "-s") and index + 1 < len(own):
                source = own[index + 1]
                index += 1
            elif index != dashes and not value.startswith("-"):
                (paths if sub == "restore" or (dashes >= 0 and index > dashes) else before).append(
                    value
                )
            index += 1
        if sub != "restore" and dashes >= 0:
            source = before[0] if before else ""
        elif sub != "restore" and "." in before:
            paths = ["."]
        if paths and source:
            step.say(
                "s.replace_from", _DELETE, "bad", path=said_names(paths), name=said_name(source)
            )
        elif paths:
            step.say("s.discard_in", _DELETE, "bad", path=", ".join(map(folder_name, paths)))
        elif before:
            step.say("s.discard_switch", _DELETE, "bad", name=said_name(before[0]))
        else:
            step.say("s.discard_changes", _DELETE, "bad")
        self.reading.lose(step, "local_changes")

    # -- cloud ------------------------------------------------------------

    def _cloud(
        self, values: list[str], step: _Step, word_of: dict[int, ShellWord], calm: bool = False
    ) -> None:
        reading = self.reading
        valued = soft_confirm._VALUE_FLAGS["aws"]
        plain: list[tuple[int, str]] = []
        skip = False
        expanded = self._cloud_words(values, word_of)
        for i, value in expanded:
            if skip:
                skip = False
            elif value is None:
                # Not readable: never counted as the service or the operation.
                if plain[1:]:
                    plain.append((i, values[i]))
            elif value in valued:
                skip = True
            elif value.startswith("-"):
                if plain[1:]:
                    break
            else:
                plain.append((i, value))
        command = " ".join(v for _, v in plain[:2])
        row = rules()["cloud"].get(f"aws {command}")
        service = plain[0][1] if plain else ""
        for n, (i, value) in enumerate(plain[:2]):
            if i not in word_of:
                continue
            args: dict[str, str] = {}
            if n == 0:
                tip = f"aws.svc_{value}" if value in rules()["cloud_services"] else ""
            else:
                tip, args = _operation_tip(service, value)
                if row and not tip:
                    tip = "p.cloud_delete"
            # Nothing sure to say: no tip, so the word takes no button look.
            if tip:
                self.parts.append(_part(word_of[i], "del" if row and n == 1 else "kw", tip, **args))
        if row:
            self._cloud_delete(row, values, plain, step, word_of)
        elif command and len(plain) > 1:
            for key, args in cloud(service, plain[1][1], values, calm):
                step.say(key, _CLOUD, **args)
            last = values[-2:]
            if (service, plain[1][1]) in _SAVES_A_FILE and len(last) == 2:
                # The bare last word is the file; after a "--name" it is that option's value.
                if not last[1].startswith("-") and not last[0].startswith("--"):
                    step.say("s.write_file", _CLOUD, path=said_name(last[1]))
            if command == "s3 sync" and "--delete" in values:
                paths = [v for _, v in plain[2:4]]
                if len(paths) == 2:
                    step.say(
                        "s.mirror_delete",
                        _DELETE,
                        "bad",
                        path=said_name(paths[0]),
                        to=said_name(paths[1]),
                    )
                    reading.lose(step, "files")
        elif command:
            step.say("s.cloud_call", _CLOUD, name=command)
        else:
            step.say("p.aws", _CLOUD)
        given = [v for _, v in expanded if v is not None]
        for i, value in enumerate(given):
            name = value[10:] if value.startswith("--profile=") else ""
            if value == "--profile" and i + 1 < len(given):
                name = given[i + 1]
            if name:
                step.say("d.in_account", 5, name=said_name(name))

    def _cloud_delete(
        self,
        row: list[str],
        values: list[str],
        plain: list[tuple[int, str]],
        step: _Step,
        word_of: dict[int, ShellWord],
    ) -> None:
        noun, flag = row
        targets: list[str] = []
        if flag:
            for i, value in enumerate(values):
                if value != flag:
                    continue
                for j in range(i + 1, len(values)):
                    if values[j].startswith("-"):
                        break
                    targets.append(values[j])
                    if j in word_of:
                        self.parts.append(_part(word_of[j], "st"))
        else:
            targets = [v for _, v in plain[2:3]]
        known = [None if "$" in t else t for t in targets]
        many = noun == "files" and "--recursive" in values
        said = f"s.delete.{noun}_tree" if many else f"s.delete.{noun}"
        if noun == "bucket" and "--force" in values:
            said = "s.delete.bucket_all"
        step.say(said, _DELETE, "bad", path=_names(targets) or "?")
        self.reading.lose(step, noun, 0 if many else _count(known))

    def _cloud_words(
        self, values: list[str], word_of: dict[int, ShellWord]
    ) -> list[tuple[int, str | None]]:
        """Each argument, a variable the command set read by its value; None if unreadable."""
        out: list[tuple[int, str | None]] = []
        for i, value in enumerate(values):
            word = word_of.get(i)
            reference = _REFERENCE.fullmatch(word.raw) if word else None
            if reference:
                known = self.reading.values.get(reference.group(3))
                if known is None:
                    out.append((i, None))
                elif reference.group(1):
                    out.append((i, known))
                else:
                    # Unquoted, the shell splits it into words.
                    out.extend((i, part) for part in known.split())
            elif word is not None and _value(word) is None and not value.startswith("-"):
                out.append((i, None))
            else:
                out.append((i, value))
        return out
