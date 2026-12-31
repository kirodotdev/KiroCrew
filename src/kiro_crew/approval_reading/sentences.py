"""What each part of a step does, in plain words with the real names.

A line states only what the words of the command prove. A name that cannot be said
is replaced by a marker the screen words ("a long name"), never by a guess. The
messages are ids plus arguments, like the rest of the reading.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable, Mapping, Sequence

from kiro_crew.security.shell_commands import SUBST

#: Starts a marker the screen words. Command text holding it is never passed on.
MARK = "\x01"
#: A longer name or text is not quoted in a line; the code below shows it.
_LONG = 60
_MANY = 3
_GLOB = frozenset("*?[{")
_EXTENSION = re.compile(r"\*(\.[A-Za-z0-9.]+)")
Say = tuple[str, dict[str, str]]


@dataclass(frozen=True)
class Context:
    """What the command around a part proves about it."""

    #: It runs on the files a ``find`` before it listed.
    found: bool = False
    #: Its result goes into a file, which the redirect's line words.
    saved: bool = False
    #: Every part is proven, so a line may say that it only looks.
    calm: bool = False
    #: It reads text written in the command.
    fed: bool = False
    #: What it prints goes into the next command.
    piped: bool = False
    #: Folders the command itself created.
    made: frozenset[str] = frozenset()
    #: What each ``for`` variable stands for, as a line says it.
    loops: Mapping[str, str] = field(default_factory=dict)


def name(value: str) -> str:
    """*value* as a line may say it."""
    if SUBST in value or "`" in value:
        return "$"
    if MARK in value or len(value) > _LONG or "\n" in value:
        return f"{MARK}long"
    extension = _EXTENSION.fullmatch(value)
    if extension:
        return f"{MARK}ext {extension[1]}"
    if _GLOB & set(value) and "$" not in value:
        folder, _, last = value.rpartition("/")
        extension = _EXTENSION.fullmatch(last)
        if folder and extension and not _GLOB & set(folder):
            return f"{MARK}ext_in {extension[1]} {folder}"
        return f"{MARK}pattern"
    return value


def names(values: Sequence[str]) -> str:
    """Each of *values*, or their number when there are too many to list."""
    if not values:
        return f"{MARK}unnamed"
    if len(values) > _MANY:
        return f"{MARK}many {len(values)}"
    return ", ".join(name(v) for v in values)


def folder_name(value: str) -> str:
    return f"{MARK}here" if value in (".", "./") else name(value)


def _split(values: Sequence[str], valued: Sequence[str] = ()) -> tuple[dict[str, str], list[str]]:
    """The flags (with the value of those in *valued*) and the other words."""
    flags: dict[str, str] = {}
    rest: list[str] = []
    index = 0
    while index < len(values):
        value = values[index]
        if value == "--":
            rest += values[index + 1 :]
            break
        if value.startswith("-") and value != "-":
            key, eq, given = value.partition("=")
            if not eq and key in valued and index + 1 < len(values):
                given = values[index + 1]
                index += 1
            flags[key] = given
        else:
            rest.append(value)
        index += 1
    return flags, rest


def _has(flags: dict[str, str], short: str, *long: str) -> bool:
    return any(k in long for k in flags) or any(
        len(k) > 1 and k[1] != "-" and any(c in k[1:] for c in short) for k in flags
    )


def _one(key: str, **args: str) -> list[Say]:
    return [(key, args)]


def _source(files: Sequence[str], context: Context, key: str, **args: str) -> list[Say]:
    """*key* said of a file, or of what came before when no file is named."""
    if files:
        return _one(key, path=names(files), **args)
    if context.fed:
        return []
    return _one(f"{key}_that", **args)


def _ls(values: list[str], context: Context) -> list[Say]:
    _, files = _split(values)
    return _one("d.list", path=", ".join(map(folder_name, files)) if files else f"{MARK}here")


def _cat(values: list[str], context: Context) -> list[Say]:
    _, files = _split(values)
    return _one("d.show", path=names(files)) if files else []


def _grep(values: list[str], context: Context) -> list[Say]:
    valued = ("-e", "-f", "-m", "-A", "-B", "-C", "--include", "--exclude", "--exclude-dir")
    flags, rest = _split(values, valued)
    if "-f" in flags:
        text = f"{MARK}unnamed"
    elif "-e" in flags:
        text = name(flags["-e"])
    else:
        text, rest = (name(rest[0]), rest[1:]) if rest else (f"{MARK}unnamed", [])
    without = "_without" if _has(flags, "v", "--invert-match") else ""
    if _has(flags, "rR", "--recursive"):
        where = ", ".join(map(folder_name, rest or ["."]))
        return _one(f"d.search_tree{without}", path=where, text=text)
    return _source(rest, context, f"d.search{without}", text=text)


def _find(values: list[str], context: Context) -> list[Say]:
    where: list[str] = []
    index = 0
    while index < len(values) and not values[index].startswith(("-", "(", "!")):
        where.append(values[index])
        index += 1
    what = older = newer = ""
    skip: list[str] = []
    other = negate = False
    while index < len(values):
        value = values[index]
        given = values[index + 1] if index + 1 < len(values) else ""
        index += 1
        if value in ("!", "-not"):
            negate = True
            continue
        pruned = values[index + 1 : index + 2] == ["-prune"]
        if value in ("-path", "-ipath", "-name", "-iname") and (negate or pruned):
            folder = given.strip("*").strip("/").rpartition("/")[2]
            if folder and not _GLOB & set(folder):
                skip.append(folder)
            else:
                other = True
            index += 1
            if values[index : index + 1] == ["-prune"]:
                index += 1
                if values[index : index + 1] in (["-o"], ["-or"]):
                    index += 1
        elif value in ("-name", "-iname") and not what and not negate:
            what = name(given)
            index += 1
        elif value == "-type" and given in ("f", "d") and not negate:
            if given == "d":
                what = what or f"{MARK}folders"
            index += 1
        elif value == "-mtime" and re.fullmatch(r"[+-]\d+", given) and not negate:
            older, newer = (given[1:], newer) if given[0] == "+" else (older, given[1:])
            index += 1
        elif value in ("-print", "-print0", "-delete", "-depth") and not negate:
            pass
        elif value in ("-maxdepth", "-mindepth"):
            index += 1
        elif value in ("-exec", "-execdir", "-ok", "-okdir"):
            while index < len(values) and values[index] not in (";", "+"):
                index += 1
            index += 1
        else:
            other = True
        negate = False
    args = {
        "what": what or f"{MARK}files",
        "path": ", ".join(map(folder_name, where or ["."])),
    }
    if other:
        return _one("d.find_some", **args)
    key = "d.find"
    if older or newer:
        key += "_older" if older else "_newer"
        args["days"] = older or newer
    if skip:
        key += "_skip"
        args["skip"] = names(skip)
    return _one(key, **args)


def _ends(end: str) -> Callable[[list[str], Context], list[Say]]:
    def say(values: list[str], context: Context) -> list[Say]:
        flags, rest = _split(values, ("-n", "-c"))
        count = "10"
        for key, given in flags.items():
            if re.fullmatch(r"-\d+", key):
                count = key[1:]
            elif key == "-n":
                count = given
        if end == "last" and _has(flags, "fF", "--follow"):
            return _source(rest, context, "d.follow")
        if not count.isdigit() or "-c" in flags:
            return _source(rest, context, "d.part")
        return _source(rest, context, f"d.{end}", n=count)

    return say


def _wc(values: list[str], context: Context) -> list[Say]:
    flags, files = _split(values)
    return _source(files, context, "d.count_lines" if _has(flags, "l", "--lines") else "d.count")


def _sed(values: list[str], context: Context) -> list[Say]:
    flags, rest = _split(values, ("-e", "-f"))
    if "-e" not in flags and "-f" not in flags:
        script, rest = (rest[0], rest[1:]) if rest else ("", [])
    else:
        script = flags.get("-e", "")
    lines = re.fullmatch(r"(\d+)(?:,(\d+))?p", script)
    if lines and _has(flags, "n", "--quiet"):
        return _source(rest, context, "d.lines", n=lines[1], to=lines[2] or lines[1])
    return _source(rest, context, "d.reword")


def _simple(key: str) -> Callable[[list[str], Context], list[Say]]:
    def say(values: list[str], context: Context) -> list[Say]:
        _, files = _split(values)
        return _source(files, context, key)

    return say


def _sort(values: list[str], context: Context) -> list[Say]:
    _, files = _split(values, ("-t", "-k", "-o", "-S", "-T", "--output", "--field-separator"))
    return _source(files, context, "d.order")


#: ``uniq`` options whose next word is a number, not a file.
UNIQ_VALUED = ("-f", "-s", "-w", "--skip-fields", "--skip-chars", "--check-chars")


def _uniq(values: list[str], context: Context) -> list[Say]:
    flags, files = _split(values, UNIQ_VALUED)
    counted = _has(flags, "c", "--count")
    return _source(files[:1], context, "d.unique_counted" if counted else "d.unique")


def _filter(values: list[str], context: Context) -> list[Say]:
    """A program whose first word is its own little program."""
    _, rest = _split(values, ("-F", "-v", "-f", "--arg", "--argjson"))
    return _source(rest[1:], context, "d.pick")


def _echo_options(args: Sequence[str]) -> int:
    """How many leading words ``echo`` reads as options; later ones it prints."""
    count = 0
    while count < len(args) and re.fullmatch(r"-[neE]+", args[count]):
        count += 1
    return count


def _echo(values: list[str], context: Context) -> list[Say]:
    if context.saved:
        return []
    text = " ".join(values[_echo_options(values) :])
    key = "d.text_in" if context.piped else "d.say"
    return _one(key, text=name(text)) if text else []


def _mkdir(values: list[str], context: Context) -> list[Say]:
    flags, folders = _split(values, ("-m",))
    key = "d.make_folder_missing" if _has(flags, "p", "--parents") else "d.make_folder"
    return _one(key, path=names(folders))


def _touch(values: list[str], context: Context) -> list[Say]:
    _, files = _split(values, ("-d", "-t", "-r"))
    return _one("d.touch", path=names(files))


def _renamed(verb: str, sources: list[str], to: str, context: Context) -> list[Say]:
    """``mv "$f" "$f.bak"`` in a loop over ``f``: what happens to every name."""
    to = to.strip('"')
    source = sources[0].strip('"') if len(sources) == 1 else ""
    loop = re.fullmatch(r"\$\{?(\w+)\}?", source)
    if not loop or loop[1] not in context.loops:
        return []
    added = re.fullmatch(r"\$(?:\{%s\}|%s)([\w.-]+)" % (loop[1], loop[1]), to)
    if not added:
        return []
    return _one(f"d.{verb}_each", path=context.loops[loop[1]], suffix=added[1])


def _pairs(verb: str) -> Callable[[list[str], Context], list[Say]]:
    def say(values: list[str], context: Context) -> list[Say]:
        flags, rest = _split(values, ("-t", "--target-directory", "-S", "--suffix"))
        into = flags.get("-t") or flags.get("--target-directory")
        if into:
            sources, to = list(rest), into
        elif len(rest) > 1:
            sources, to = rest[:-1], rest[-1]
        else:
            return _one(f"d.{verb}_some")
        if renamed := _renamed(verb, sources, to, context):
            return renamed
        folder = bool(into) or len(sources) > 1 or to.endswith("/") or to in (".", "..")
        folder = folder or to.rstrip("/") in context.made
        key = f"d.{verb}_into" if folder else f"d.{verb}_to"
        if verb == "copy" and _has(flags, "rRa", "--recursive", "--archive"):
            key = f"d.copy_tree_{'into' if folder else 'to'}"
        if not _has(flags, "n", "--no-clobber"):
            key += "_replace"
        return _one(key, path=names(sources), to=folder_name(to.rstrip("/") or "/"))

    return say


def _ln(values: list[str], context: Context) -> list[Say]:
    flags, rest = _split(values)
    # With "-t" the folder comes first, so two words are not "this to that".
    if len(rest) != 2 or _has(flags, "t", "--target-directory"):
        return _one("d.link_some")
    key = "d.link_replace" if _has(flags, "f", "--force") else "d.link"
    return _one(key, path=name(rest[0]), to=name(rest[1]))


def flags_of(values: Sequence[str]) -> dict[str, str]:
    return _split(values)[0]


def _chmod(values: list[str], context: Context) -> list[Say]:
    # A mode such as "-x" reads like a flag, so it is taken before the flags are.
    mode = next((v for v in values if re.fullmatch(r"[0-7]{3,4}|[ugoa]*[-+=][rwxXst]+", v)), "")
    _, files = _split([v for v in values if v != mode])
    key = "d.runnable" if re.fullmatch(r"[ua]*\+x", mode) else "d.permissions"
    if re.fullmatch(r"0?[0-7]{2}[2367]|[ugoa]*[oa][ugoa]*[+=][rxXst]*w[rwxXst]*", mode):
        key = (
            "d.open_to_all_tree" if _has(flags_of(values), "R", "--recursive") else "d.open_to_all"
        )
    return _one(key, path=names(files))


def _chown(values: list[str], context: Context) -> list[Say]:
    _, rest = _split(values)
    if len(rest) < 2:
        return _one("d.owner_some")
    return _one("d.owner", owner=name(rest[0]), path=names(rest[1:]))


def _tar(mode: str) -> Callable[[list[str], Context], list[Say]]:
    def say(values: list[str], context: Context) -> list[Say]:
        words = list(values)
        if words and not words[0].startswith("-"):
            words[0] = "-" + words[0]
        archive, folder, rest = "", "", []
        index = 0
        while index < len(words):
            word = words[index]
            following = words[index + 1] if index + 1 < len(words) else ""
            if word.startswith("--file="):
                archive = word[7:]
            elif word.startswith("--directory="):
                folder = word[12:]
            elif word in ("--file", "--directory", "--exclude", "-C"):
                archive = following if word == "--file" else archive
                folder = following if word in ("--directory", "-C") else folder
                index += 1
            elif re.fullmatch(r"-[a-zA-Z]+", word):
                if word.endswith("f"):
                    archive = following
                    index += 1
            elif not word.startswith("-"):
                rest.append(word)
            index += 1
        to = name(archive) if archive and archive != "-" else f"{MARK}unnamed"
        if mode == "tar_create":
            if context.found:
                return _one("d.pack_found", to=to)
            return _one("d.pack", path=names(rest), to=to)
        if mode == "tar_extract":
            return _one("d.unpack", path=to, to=folder_name(folder or "."))
        return _one("d.pack_list", path=to)

    return say


def _unzip(values: list[str], context: Context) -> list[Say]:
    flags, rest = _split(values, ("-d",))
    if not rest:
        return _one("d.pack_list", path=f"{MARK}unnamed")
    if _has(flags, "lvtZ"):
        return _one("d.pack_list", path=name(rest[0]))
    return _one("d.unpack", path=name(rest[0]), to=folder_name(flags.get("-d") or "."))


def _kill(values: list[str], context: Context) -> list[Say]:
    _, rest = _split(values, ("-s", "--signal"))
    # ``context.calm``: signal 0, proven for this program, is only a check.
    if context.calm:
        skip = 1 if values[0] in ("-0", "--signal=0") else 2
        asked = [v for v in values[skip:] if v not in ("-f", "-x")]
        key = "d.check_id" if all(v.isdigit() for v in asked) else "d.check_named"
        return _one(key, name=names(asked))
    if not rest:
        return _one("d.stop_some")
    key = "d.stop_id" if all(v.isdigit() for v in rest) else "d.stop_named"
    return _one(key, name=names(rest))


_SENT = (
    "-T", "--upload-file", "-d", "--data", "--data-ascii", "--data-binary", "--data-raw",
    "--data-urlencode", "--json", "-F", "--form", "--post-file", "--post-data", "--body-file",
    "--body-data", "--form-string",
)  # fmt: skip
#: Stands before the file a plain ``wget`` saves; no typed word can hold the mark.
WGET_KEEPS = f"--{MARK}keeps"
_CURL_VALUED = (
    *_SENT, "-o", "--output", "-X", "--request", "-H", "--header", "-u", "--user", "-A", "-b",
    "-c", "-e", "-m", "--max-time", "-w", "--connect-timeout", "--retry", "-K", "--config",
    "--method", "--url-query", "--variable", "--form-string", "-D", "--dump-header",
    "--cookie-jar", "--trace", "--trace-ascii", "--stderr", "--etag-save", "--expand-data",
    WGET_KEEPS,
)  # fmt: skip
#: How a value names a file whose text is sent; other values are sent as written.
_FILE_VALUE = {
    **dict.fromkeys(("-T", "--upload-file", "--post-file", "--body-file"), r"(.+)"),
    **dict.fromkeys(("-d", "--data", "--data-ascii", "--data-binary", "--json", "-H",
                     "--header"), r"@(.+)"),
    **dict.fromkeys(("--data-urlencode", "--url-query", "--variable"), r"[^=@]*@(.+)"),
    **dict.fromkeys(("-F", "--form"), r"[^=]*=[@<]([^;]+)(?:;.*)?"),
}  # fmt: skip


def _curl(values: list[str], context: Context) -> list[Say]:
    # A valued short flag may end a cluster or hold its value: "-sSo", "-d@file".
    words: list[str] = []
    for value in values:
        cluster = re.fullmatch(r"-([sSLfkIviGOJ]*)([oXdFTHucDK])(.*)", value)
        if cluster:
            words += [f"-{c}" for c in cluster[1]] + [f"-{cluster[2]}"]
            words += [cluster[3]] if cluster[3] else []
        elif re.fullmatch(r"-[sSLfkIviGOJ]{2,}", value):
            words += [f"-{c}" for c in value[1:]]
        else:
            words.append(value)
    # Every value, in order: a later "-d" adds to an earlier one and hides nothing.
    given: list[tuple[str, str]] = []
    for index, word in enumerate(words):
        flag, eq, value = word.partition("=") if word.startswith("--") else (word, "", "")
        if flag in _CURL_VALUED:
            given.append((flag, value if eq else "".join(words[index + 1 : index + 2])))
    flags, rest = _split(words, _CURL_VALUED)
    url = names(rest)
    # The last one counts, whichever spelling it has.
    methods = [v for f, v in given if f in ("-X", "--request", "--method")]
    method = methods[-1].upper() if methods else ""
    sent = any(flag in _SENT for flag, _ in given)
    # "--url-query" and "--variable" send only when they name a file.
    files: list[str] = []
    for flag, value in given:
        found = re.fullmatch(_FILE_VALUE.get(flag, r"(?!)"), value)
        if found and found[1] != "-" and found[1] not in files:
            files.append(found[1])
    out = _one("d.web_delete", to=url) if method == "DELETE" else []
    if files:
        out += [("d.send_file", {"path": name(path), "to": url}) for path in files]
    elif sent:
        out += _one("d.send", to=url)
    elif not out:  # a delete with nothing sent has its line already
        read = method in ("", "GET", "HEAD")
        out = _one("d.download", url=url) if read else _one("d.web_change", to=url)
    saved = flags.get("-o", flags.get("--output"))
    if WGET_KEEPS in flags:
        out += _one("d.save_download_new", path=name(flags[WGET_KEEPS]))
    elif saved and saved != "/dev/null":
        out += _one("d.save_download", path=name(saved))
    elif {"-O", "--remote-name", "--remote-name-all"} & set(flags):
        out += _one("d.save_download", path=f"{MARK}unnamed")
    return out


def _scp(values: list[str], context: Context) -> list[Say]:
    _, rest = _split(values, ("-i", "-P", "-o", "-e", "--exclude"))
    if len(rest) < 2:
        return _one("d.transfer_some")
    return _one("d.transfer", path=names(rest[:-1]), to=name(rest[-1]))


#: Subcommands whose line needs no name.
_GIT_PLAIN = frozenset(
    {"rev-parse", "merge-base", "ls-remote", "rev-list", "cat-file", "ls-files", "for-each-ref",
     "grep", "merge-tree", "ls-tree", "cherry", "cherry-pick", "bundle", "format-patch",
     "archive", "remote", "init"}
)  # fmt: skip


def _git(ident: str) -> Callable[[list[str], Context], list[Say]]:
    sub = ident.replace("_", "-")

    def say(values: list[str], context: Context) -> list[Say]:
        words = list(values)
        folder = ""
        if "-C" in words[:-1] and sub not in words[: words.index("-C")]:
            at = words.index("-C")
            folder = words[at + 1]
            del words[at : at + 2]
        if sub not in words:
            return []
        if sub in _GIT_PLAIN:
            plain = _one(f"d.git_{sub.replace('-', '_')}")
            return [*plain, ("d.in_folder", {"path": folder_name(folder)})] if folder else plain
        flags, rest = _split(words[words.index(sub) + 1 :], ("-m", "--message", "-b", "-B", "-c"))
        first = name(rest[0]) if rest else ""
        out: list[Say] = []
        if sub == "add":
            every = not rest or "." in rest or _has(flags, "Au", "--all", "--update")
            out = _one("d.git_add_all") if every else _one("d.git_add", path=names(rest))
        elif sub == "commit":
            text = flags.get("-m", flags.get("--message", ""))
            out = _one("d.git_commit_text", text=name(text)) if text else _one("d.git_commit")
            if "--amend" in flags:
                out = _one("d.git_amend")
        elif sub == "push":
            out = _one("d.git_push_to", to=names(rest)) if rest else _one("d.git_push")
        elif sub in ("checkout", "switch"):
            made = (
                flags.get("-b") or flags.get("-B") or (flags.get("-c") if sub == "switch" else "")
            )
            if made:
                out = _one("d.git_new_branch", name=name(made))
            elif first:
                out = _one("d.git_switch", name=first)
        elif sub == "clone" and rest:
            to = name(rest[1]) if len(rest) > 1 else f"{MARK}here"
            out = _one("d.git_clone", url=first, to=to)
        elif sub in ("merge", "rebase"):
            if {"--abort", "--continue", "--skip"} & set(flags):
                out = _one(f"d.git_{sub}_step")
            else:
                out = _one(f"d.git_{sub}", name=first or f"{MARK}unnamed")
        elif sub == "branch":
            if _has(flags, "mM", "--move"):
                out = _one("d.git_rename_branch")
            else:
                # A copy names its new branch last.
                copied = {"-c", "-C", "--copy"} & set(flags)
                made = rest[-1] if copied and rest else first
                out = _one("d.git_make_branch", name=made) if made else _one("d.git_branches")
        elif sub == "rm":
            key = "d.git_untrack" if "--cached" in flags else "d.git_remove"
            out = _one(key, path=names(rest))
        elif sub == "reset":
            out = _one("d.git_reset")
        elif sub == "stash":
            action = rest[0] if rest else "push"
            said = {"push": "d.git_stash", "save": "d.git_stash", "pop": "d.git_stash_back",
                    "apply": "d.git_stash_back", "branch": "d.git_stash_back"}  # fmt: skip
            out = _one(said.get(action, "d.git_stash_list"))
            if action == "branch" and rest[1:]:
                out = _one("d.git_new_branch", name=name(rest[1])) + out
        elif sub == "apply" and rest:
            # "--apply" changes the files even beside a check.
            checks = {"--check", "--stat"} & set(flags) and "--apply" not in flags
            key = "d.git_apply_check" if checks and context.calm else "d.git_apply"
            out = _one(key, path=names(rest))
        if out and folder:
            out = [*out, ("d.in_folder", {"path": folder_name(folder)})]
        return out

    return say


def _packages(values: list[str], context: Context) -> list[Say]:
    if values[:1] == ["ci"]:
        return _one("d.install_clean")
    flags, rest = _split(values, ("-r", "--requirement", "--prefix", "-C"))
    listed = flags.get("-r", flags.get("--requirement"))
    if listed:
        return _one("d.install_from", path=name(listed))
    if rest[1:]:
        return _one("d.install", name=names(rest[1:]))
    return _one("d.install_project")


def _npm_run(values: list[str], context: Context) -> list[Say]:
    _, rest = _split(values)
    task = rest[1] if rest[:1] == ["run"] and rest[1:] else rest[0] if rest else ""
    return _one("d.project_task", name=name(task)) if task else []


def _docker_rm(values: list[str], context: Context) -> list[Say]:
    _, rest = _split(values)
    key = "d.delete_image" if rest[:1] == ["rmi"] else "d.delete_container"
    return _one(key, name=names(rest[1:]))


def _kubectl_delete(values: list[str], context: Context) -> list[Say]:
    flags, rest = _split(values, ("-n", "--namespace", "-f", "--filename", "-l", "--selector"))
    from_file = flags.get("-f", flags.get("--filename"))
    if from_file:
        return _one("d.delete_listed", path=name(from_file))
    what = rest[rest.index("delete") + 1 :] if "delete" in rest else []
    return _one("d.delete_cluster", name=name(" ".join(what)) if what else f"{MARK}unnamed")


def _gh(values: list[str], context: Context) -> list[Say]:
    _, rest = _split(values, ("-R", "--repo", "--title", "--body", "-t", "-b", "-F", "--json"))
    from .also import gh_changes, gh_deletes

    if rest[:1] == ["api"]:
        if gh_deletes(values):
            return _one("d.github_delete")
        if context.calm:
            return _one("d.github_read")
        return _one("d.github_edit" if gh_changes(values) else "d.github")
    verb = rest[1] if len(rest) > 1 else ""
    if verb == "archive":
        verb = "edit"
    if verb in ("view", "list", "status", "diff", "checks"):
        return _one("d.github_read" if context.calm else "d.github")
    if verb in ("create", "merge", "close", "delete", "comment", "edit", "review", "reopen"):
        return _one(f"d.github_{verb}")
    return _one("d.github")


def _systemctl(values: list[str], context: Context) -> list[Say]:
    _, rest = _split(values)
    action = rest[0] if rest else ""
    if action in ("start", "stop", "restart", "reload", "status", "enable", "disable"):
        return _one(f"d.service_{action}", name=names(rest[1:]))
    return _one("d.service")


def _plainly(key: str) -> Callable[[list[str], Context], list[Say]]:
    def say(values: list[str], context: Context) -> list[Say]:
        return _one(key)

    return say


def _named(key: str, valued: Sequence[str] = ()) -> Callable[[list[str], Context], list[Say]]:
    def say(values: list[str], context: Context) -> list[Say]:
        _, rest = _split(values, valued)
        return _one(key, path=names(rest))

    return say


def _cut(values: list[str], context: Context) -> list[Say]:
    _, files = _split(values, ("-d", "-f", "-c"))
    return _source(files, context, "d.columns")


def _du(values: list[str], context: Context) -> list[Say]:
    _, files = _split(values, ("-d", "--max-depth", "--exclude"))
    return _one("d.space", path=", ".join(map(folder_name, files or ["."])))


def _npx(values: list[str], context: Context) -> list[Say]:
    _, rest = _split(values)
    return _one("d.tool", name=name(rest[0])) if rest else []


_BY_PROGRAM: dict[str, Callable[[list[str], Context], list[Say]]] = {
    "systemctl": _systemctl,
    "ps": _plainly("d.processes"),
    "pgrep": _named("d.find_processes", ("-u", "-P")),
    "df": _plainly("d.disks"),
    "du": _du,
    "free": _plainly("d.memory"),
    "uptime": _plainly("d.uptime"),
    "cut": _cut,
    "tr": _plainly("d.swap_characters"),
    "diff": _named("d.compare"),
    "comm": _named("d.compare"),
    "sha256sum": _named("d.fingerprint"),
    "md5sum": _named("d.fingerprint"),
    "seq": _plainly("d.count_up"),
    "nproc": _plainly("d.processors"),
    "whoami": _plainly("d.who"),
    "id": _plainly("d.who"),
    "uname": _plainly("d.system"),
    "stat": _named("d.details", ("-c", "--format")),
    "file": _named("d.file_kind"),
    "basename": _plainly("d.name_part"),
    "dirname": _plainly("d.folder_part"),
    "realpath": _named("d.full_path"),
    "break": _plainly("d.leave_loop"),
    "continue": _plainly("d.next_turn"),
    "npx": _npx,
    "black": _named("d.tidy"),
    "isort": _named("d.tidy"),
    "flake8": _named("d.check_code"),
    "mypy": _named("d.check_code"),
    "ls": _ls,
    "cat": _cat,
    "grep": _grep,
    "find": _find,
    "head": _ends("first"),
    "tail": _ends("last"),
    "wc": _wc,
    "sed": _sed,
    "awk": _filter,
    "jq": _filter,
    "sort": _sort,
    "uniq": _uniq,
    "echo": _echo,
    "mkdir": _mkdir,
    "touch": _touch,
    "cp": _pairs("copy"),
    "mv": _pairs("move"),
    "ln": _ln,
    "chmod": _chmod,
    "chown": _chown,
    "tar_create": _tar("tar_create"),
    "tar_extract": _tar("tar_extract"),
    "tar": _tar("tar"),
    "unzip": _unzip,
    "kill": _kill,
    "curl": _curl,
    "scp": _scp,
    "npm_install": _packages,
    "pip_install": _packages,
    "npm_run": _npm_run,
    "docker_rm": _docker_rm,
    "kubectl_delete": _kubectl_delete,
    "gh": _gh,
    **{
        f"git_{sub}": _git(sub)
        for sub in ("add", "commit", "push", "checkout", "switch", "clone", "merge", "rebase",
                    "branch", "rm", "reset", "stash", "apply",
                    *(p.replace("-", "_") for p in _GIT_PLAIN))
    },
}  # fmt: skip


_CLOUD_VALUED = (
    "--role-name", "--policy-arn", "--policy-name", "--function-name", "--instance-ids",
    "--profile", "--region", "--exclude", "--include", "--output", "--query", "--payload",
    "--policy-document", "--assume-role-policy-document", "--acl", "--content-type",
)  # fmt: skip


def cloud(service: str, operation: str, values: Sequence[str], calm: bool = False) -> list[Say]:
    """The line for one cloud operation that is not a deletion; *calm* allows "look up"."""
    flags, rest = _split(values, _CLOUD_VALUED)
    paths = rest[rest.index(operation) + 1 :] if operation in rest else []

    def given(flag: str) -> str:
        return name(flags[flag].rpartition("/")[2]) if flags.get(flag) else f"{MARK}unnamed"

    if service == "s3" and operation in ("cp", "sync", "mv") and len(paths) > 1:
        source, to = paths[0], paths[1]
        if to.startswith("s3://"):
            key = "d.cloud_copy" if source.startswith("s3://") else "d.cloud_upload"
        else:
            key = "d.cloud_download"
        out = _one(key, path=name(source), to=folder_name(to))
        return out + _one("d.cloud_moved", path=name(source)) if operation == "mv" else out
    if service == "s3" and operation in ("ls", "mb"):
        key = "d.cloud_list" if operation == "ls" else "d.cloud_make"
        return _one(key, path=name(paths[0]) if paths else f"{MARK}unnamed")
    if service == "iam" and operation in ("attach-role-policy", "detach-role-policy"):
        key = "d.role_add" if operation.startswith("attach") else "d.role_remove"
        return _one(key, name=given("--policy-arn"), to=given("--role-name"))
    if service == "iam" and operation in ("put-role-policy", "delete-role-policy"):
        key = "d.role_write" if operation.startswith("put") else "d.role_erase"
        return _one(key, name=given("--policy-name"), to=given("--role-name"))
    if service == "iam" and operation == "create-role":
        return _one("d.role_make", to=given("--role-name"))
    if service == "ec2" and operation in ("stop-instances", "start-instances"):
        ids = [v for v in values if v.startswith("i-")]
        key = "d.server_stop" if operation.startswith("stop") else "d.server_start"
        return _one(key, name=names(ids))
    if service == "lambda" and operation == "invoke":
        return _one("d.cloud_run", name=given("--function-name"))
    if service == "sts" and operation == "get-caller-identity":
        return _one("d.cloud_who")
    verb, _, thing = operation.partition("-")
    if verb in ("list", "describe", "get") and thing and calm:
        return _one("d.cloud_read", name=name(f"{service} {thing.replace('-', ' ')}"))
    return _one("d.cloud_other", name=name(service), text=name(operation.replace("-", " ")))


def describe(ident: str, values: Sequence[str], context: Context) -> list[Say] | None:
    """The lines for *ident* run with *values*; None when its general line is all there is."""
    if ident == "which":
        return _one("d.which", name=names(_split(values)[1]))
    if ident == "sleep":
        return _one("d.wait", n=values[0]) if values and values[0].isdigit() else None
    say = _BY_PROGRAM.get(ident)
    return None if say is None else say(list(values), context)
