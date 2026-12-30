"""A short meaning for every option and value of a command the card explains.

A table per program. A word the table does not know still gets a part that says so:
no word is left looking as if it did not matter. Words the shell expands are left
to the meanings of their signs.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Sequence

from kiro_crew.security.shell_commands import ShellWord

from .source import Part

_EXTENSION = re.compile(r"\*(\.[A-Za-z0-9.]+)")
_SERVICE_ACTIONS = ("start", "stop", "restart", "reload", "status", "enable", "disable")


@dataclass(frozen=True)
class _Spec:
    #: A flag's meaning.
    flags: dict[str, str] = field(default_factory=dict)
    #: The meaning of the word after a flag that takes one.
    valued: dict[str, str] = field(default_factory=dict)
    #: The meanings of the first words that are no flag.
    first: tuple[str, ...] = ()
    #: The meaning of every later one, and of the last one when it differs.
    rest: str = "value"
    last: str = ""


def _spec(
    flags: str = "", valued: str = "", first: str = "", rest: str = "value", last: str = ""
) -> _Spec:
    """A row written as ``flag:meaning``; a flag with a word is ``flag:meaning/word``."""
    takes = dict(pair.split(":") for pair in valued.split())
    named = dict(pair.split(":") for pair in flags.split())
    return _Spec(
        {**{k: v.partition("/")[0] for k, v in takes.items()}, **named},
        {k: v.partition("/")[2] for k, v in takes.items()},
        tuple(first.split()),
        rest,
        last,
    )


_SPECS: dict[str, _Spec] = {
    "for": _spec(rest="loop_item"),
    "cd": _spec(rest="folder_go"),
    "pushd": _spec(rest="folder_go"),
    "ls": _spec(
        "-l:long -a:all -h:sizes -d:folder_itself -R:recursive -t:by_time -1:one_each",
        rest="folder_look",
    ),
    "cat": _spec("-n:numbers", rest="file_show"),
    "grep": _spec(
        "-r:search_tree -R:search_tree -n:numbers -i:any_case -v:invert -l:names_only "
        "-E:patterns -F:plain_text -o:matched_only -c:count_matches -q:quiet -h:no_names "
        "-H:with_names -w:whole_word -s:no_complaints -P:patterns",
        "-e:pattern/text_find -A:after/count -B:before/count -C:around/count "
        "-m:stop_after/count --include:only_named/name_match --exclude:skip_named/name_match "
        "--exclude-dir:skip_named/name_match",
        "text_find",
        "file_search",
    ),
    "head": _spec("-q:no_names", "-n:count_flag/count -c:bytes_flag/count", rest="file_show"),
    "tail": _spec(
        "-f:follow -F:follow -q:no_names",
        "-n:count_flag/count -c:bytes_flag/count",
        rest="file_show",
    ),
    "wc": _spec("-l:count_lines -w:count_words -c:count_bytes", rest="file_count"),
    "sed": _spec(
        "-n:only_asked -i:in_place -E:patterns -r:patterns",
        "-e:rule/sed_rule",
        "sed_rule",
        "file_change",
    ),
    "awk": _spec("", "-F:separator/separator_value -v:set_value/value", "awk_rule", "file_show"),
    "jq": _spec(
        "-r:plain_text -c:one_line -e:status_from -s:all_at_once -n:no_input",
        "",
        "jq_rule",
        "file_show",
    ),
    "sort": _spec(
        "-r:reverse -n:as_numbers -u:unique -h:as_sizes",
        "-k:by_column/column -t:separator/separator_value -o:write_to/file_write",
        rest="file_show",
    ),
    "uniq": _spec("-c:count_repeats -d:only_repeats -u:only_single", rest="file_show"),
    "echo": _spec("-n:no_newline -e:escapes -E:as_written", rest="text_show"),
    "printf": _spec(rest="text_show"),
    "mkdir": _spec("-p:parents", "-m:permissions/mode", rest="folder_make"),
    "touch": _spec(rest="file_touch"),
    "cp": _spec(
        "-r:recursive -R:recursive -a:keep_all -f:force -n:no_replace -p:keep_dates "
        "-v:each_name -u:only_newer",
        "-t:into/folder_to",
        rest="copy_from",
        last="copy_to",
    ),
    "mv": _spec(
        "-f:force -n:no_replace -v:each_name -u:only_newer",
        "-t:into/folder_to",
        rest="move_from",
        last="move_to",
    ),
    "ln": _spec(
        "-s:soft_link -f:force -n:no_follow -v:each_name",
        first="link_target",
        rest="link_name",
    ),
    "rm": _spec(
        "-r:recursive -R:recursive -f:force -v:each_name -d:empty_folders -i:ask_first",
        rest="delete_this",
    ),
    "rmdir": _spec("-p:parents_too", rest="delete_this"),
    "unlink": _spec(rest="delete_this"),
    "shred": _spec("-u:then_delete -f:force", "-n:rounds/count", rest="delete_this"),
    "truncate": _spec("", "-s:size_flag/size", rest="file_change"),
    "chmod": _spec("-R:recursive -v:each_name", first="mode", rest="file_change"),
    "chown": _spec("-R:recursive -v:each_name", first="owner", rest="file_change"),
    "unzip": _spec(
        "-o:replace_quietly -l:list_only -q:quiet -n:no_replace",
        "-d:into/folder_to",
        "pack_file",
    ),
    "kill": _spec(
        "-0:check_only -9:force_stop -KILL:force_stop -TERM:ask_stop -15:ask_stop "
        "-HUP:reload_signal",
        "-s:signal/signal_name",
        rest="process_id",
    ),
    "pkill": _spec("-9:force_stop -f:match_command", rest="process_name"),
    "killall": _spec("-9:force_stop", rest="process_name"),
    "curl": _spec(
        "-s:silent -S:still_errors -L:follow_moves -f:fail_quietly -I:headers_only "
        "-i:with_headers -v:details -O:keep_name -k:no_identity_check --fail:fail_quietly "
        "--silent:silent --location:follow_moves --compressed:compressed",
        "-o:write_to/file_write --output:write_to/file_write -X:request_kind/request "
        "--request:request_kind/request -d:send_data/data --data:send_data/data "
        "--data-binary:send_data/data --data-raw:send_data/data --json:send_data/data "
        "-H:header/header_value --header:header/header_value -u:sign_in/account "
        "-F:send_form/data -T:upload/file_send -m:time_limit/seconds "
        "--max-time:time_limit/seconds -w:print_after/format "
        "--connect-timeout:time_limit/seconds --retry:retry/count -A:agent_name/value",
        rest="address",
    ),
    "scp": _spec(
        "-r:recursive -p:keep_dates -q:quiet -C:compress",
        "-i:key_file/file_key -P:port/port_value -o:option/value",
        rest="copy_from",
        last="copy_to",
    ),
    "rsync": _spec(
        "-a:keep_all -r:recursive -v:details -z:compress -n:try_only --dry-run:try_only "
        "--delete:mirror_delete --progress:progress",
        "--exclude:skip_named/name_match --include:only_named/name_match -e:connect_with/value",
        rest="copy_from",
        last="copy_to",
    ),
    "tar": _spec(
        "-c:pack_make -x:pack_open -t:pack_list -z:compress -j:compress -J:compress "
        "-v:each_name -k:no_replace",
        "-f:pack_named/pack_file -C:in_folder_flag/folder_to --file:pack_named/pack_file "
        "--directory:in_folder_flag/folder_to --exclude:skip_named/name_match",
        rest="pack_this",
    ),
    "ssh": _spec(
        "-t:terminal -q:quiet",
        "-i:key_file/file_key -p:port/port_value -o:option/value",
        "remote_host",
        "remote_code",
    ),
    "python": _spec("-u:at_once -B:no_cache -I:isolated", "-m:module/module_name -c:inline/code"),
    "bash": _spec(
        "-e:stop_on_error -u:unset_error -x:show_steps -l:login",
        "-c:inline/code -o:option/value",
    ),
    "systemctl": _spec(
        "--user:user_services --now:now --no-pager:no_pager -q:quiet",
        first="service_action",
        rest="service_name",
    ),
    "ps": _spec(
        "-e:every_process -f:full_details -a:every_user -u:by_user -x:background_too",
        "-p:only_ids/process_id -o:columns/value",
        rest="ps_letters",
    ),
    "pgrep": _spec(
        "-f:match_command -a:with_command -l:with_names -n:newest -o:oldest",
        "-u:only_user/account -P:only_parent/process_id",
        rest="process_name",
    ),
    "df": _spec("-h:sizes -T:with_kind", "--output:columns/value", rest="folder_look"),
    "du": _spec(
        "-s:total_only -h:sizes -a:all_files -c:grand_total",
        "-d:depth_flag/count --max-depth:depth_flag/count --exclude:skip_named/name_match",
        rest="folder_look",
    ),
    "free": _spec("-h:sizes -m:in_megabytes -g:in_gigabytes"),
    "cut": _spec(
        "-s:only_separated",
        "-d:separator/separator_value -f:columns_flag/column -c:chars_flag/column",
        rest="file_show",
    ),
    "tr": _spec("-d:drop_chars -s:squeeze_chars -c:all_but", rest="char_set"),
    "diff": _spec(
        "-u:unified -r:recursive -q:names_only -w:any_space -N:missing_empty",
        rest="file_compare",
    ),
    "stat": _spec("", "-c:format_flag/format --format:format_flag/format", rest="file_show"),
    "sleep": _spec(rest="seconds"),
    "xargs": _spec(
        "-0:null_names -r:only_if_any -t:show_steps",
        "-n:per_run/count -I:placeholder/value -P:at_once_count/count "
        "-d:separator/separator_value",
    ),
    "sudo": _spec("-n:no_password -E:keep_env", "-u:as_user/account -g:as_group/account"),
    "timeout": _spec(
        "--preserve-status:keep_status",
        "-s:signal/signal_name -k:then_force/seconds",
        "seconds",
    ),
    "env": _spec("-i:empty_env", "-u:unset/value"),
    "nice": _spec("", "-n:priority/value"),
    "nohup": _spec(),
    "git": _spec("", "-C:in_folder_flag/folder_in -c:git_setting/value"),
    "git add": _spec(
        "-A:all_changes -u:tracked_changes -p:piece_by_piece -f:force -n:try_only "
        "--dry-run:try_only",
        rest="file_mark",
    ),
    "git commit": _spec(
        "-a:tracked_changes -q:quiet --amend:amend --no-verify:no_checks --no-edit:keep_note",
        "-m:message/note -F:note_from/file_show",
        rest="file_mark",
    ),
    "git push": _spec(
        "-u:remember_target --set-upstream:remember_target -q:quiet --tags:with_tags "
        "-n:try_only --dry-run:try_only -f:force_push --force:force_push "
        "--force-with-lease:force_push --delete:delete_remote",
        "",
        "remote_name",
        "branch_name",
    ),
    "git pull": _spec(
        "--rebase:redo_on_top --ff-only:only_forward -q:quiet", "", "remote_name", "branch_name"
    ),
    "git fetch": _spec(
        "-q:quiet --prune:forget_gone --tags:with_tags",
        "--depth:depth_flag/count",
        "remote_name",
        "branch_name",
    ),
    "git checkout": _spec(
        "-q:quiet -f:force",
        "-b:new_branch/branch_name -B:reset_branch/branch_name",
        rest="branch_or_file",
    ),
    "git switch": _spec(
        "-q:quiet -f:force --discard-changes:force",
        "-c:new_branch/branch_name -C:reset_branch/branch_name",
        rest="branch_name",
    ),
    "git reset": _spec("-q:quiet --soft:soft --mixed:mixed --hard:hard", rest="branch_name"),
    "git clean": _spec(
        "-f:force -d:folders_too -x:ignored_too -X:ignored_only -n:try_only -q:quiet",
        "-e:skip_named/name_match",
        rest="file_change",
    ),
    "git branch": _spec(
        "-d:delete_merged -D:force_delete -m:rename -M:rename -f:force -a:all_branches "
        "-r:server_branches -v:details",
        rest="branch_name",
    ),
    "git merge": _spec(
        "--abort:cancel_it --continue:go_on --no-edit:keep_note --ff-only:only_forward "
        "--no-ff:keep_join -q:quiet",
        "-m:message/note",
        rest="branch_name",
    ),
    "git rebase": _spec(
        "--abort:cancel_it --continue:go_on --skip:skip_one -q:quiet",
        "--onto:onto/branch_name",
        rest="branch_name",
    ),
    "git clone": _spec(
        "-q:quiet",
        "--depth:depth_flag/count --filter:partial/value -b:at_branch/branch_name "
        "--branch:at_branch/branch_name",
        "address",
        "folder_to",
    ),
    "git status": _spec(
        "-s:short --short:short -b:with_branch --porcelain:for_programs", rest="file_show"
    ),
    "git log": _spec(
        "--oneline:one_line --stat:with_stats -p:with_changes --graph:graph -q:quiet",
        "-n:count_flag/count --format:format_flag/format --pretty:format_flag/format",
        rest="branch_or_file",
    ),
    "git diff": _spec(
        "--stat:with_stats --name-only:names_only --cached:marked_only --staged:marked_only "
        "-w:any_space",
        rest="branch_or_file",
    ),
    "git show": _spec(
        "--stat:with_stats --name-only:names_only -q:quiet",
        "--format:format_flag/format",
        rest="branch_or_file",
    ),
    "git rev-parse": _spec(
        "--short:short --abbrev-ref:branch_short --show-toplevel:top_folder "
        "--verify:must_exist -q:quiet",
        rest="branch_name",
    ),
    "git merge-base": _spec("--is-ancestor:is_ancestor", rest="branch_name"),
    "git ls-remote": _spec(
        "--heads:branches_only --tags:with_tags", "", "remote_name", "branch_name"
    ),
    "git merge-tree": _spec("--write-tree:try_combine --name-only:names_only", rest="branch_name"),
    "git cherry-pick": _spec("--abort:cancel_it --continue:go_on -x:note_origin", rest="change_id"),
    "git apply": _spec("--check:check_only --stat:with_stats --3way:three_way", rest="patch_file"),
    "git stash": _spec("-u:untracked_too -q:quiet", "-m:message/note", "stash_action"),
    "git rm": _spec(
        "-r:recursive -f:force -q:quiet -n:try_only --dry-run:try_only --cached:history_only",
        rest="delete_this",
    ),
    "git restore": _spec(
        "--staged:unmark_only --worktree:files_too",
        "--source:from_ref/branch_name -s:from_ref/branch_name",
        rest="file_change",
    ),
    "npm": _spec(
        "-s:quiet --silent:quiet -D:dev_only --save-dev:dev_only -g:everywhere",
        "--prefix:in_folder_flag/folder_in",
        "package_action",
        "package_name",
    ),
    "pip": _spec(
        "-q:quiet -U:upgrade --upgrade:upgrade --user:for_user -e:editable",
        "-r:from_list/file_show",
        "package_action",
        "package_name",
    ),
    "npx": _spec("-y:yes_all --yes:yes_all --no-install:no_download", "", "tool_name"),
    "docker": _spec(
        "-f:force -a:all_unused -v:with_data --volumes:with_data --rm:remove_after "
        "-d:in_background",
        "",
        "docker_action",
    ),
    "kubectl": _spec(
        "--force:force",
        "-n:namespace/namespace_value --namespace:namespace/namespace_value "
        "-f:listed_in/file_show -l:labelled/value",
        "value",
        "cluster_name",
    ),
    "gh": _spec(
        "--web:in_browser --draft:as_draft --squash:one_change --auto:when_ready",
        "-R:repo/repo_name --repo:repo/repo_name --title:title/note -t:title/note "
        "--body:body/note -b:body/note --json:columns/value",
        "gh_thing",
    ),
    "black": _spec("--check:check_only -q:quiet", rest="file_change"),
    "isort": _spec("--check:check_only --check-only:check_only -q:quiet", rest="file_change"),
    "flake8": _spec(rest="file_show"),
    "mypy": _spec(rest="file_show"),
    "aws": _spec(
        "--recursive:recursive --dryrun:try_only --delete:mirror_delete --force:force",
        "--profile:profile/account_name --region:region/region_value "
        "--role-name:role_flag/role_value --policy-arn:policy_flag/policy_value "
        "--policy-name:policy_flag/policy_value --function-name:function_flag/function_value "
        "--instance-ids:instance_ids/server_id --table-name:table_flag/table_value "
        "--stack-name:stack_name/stack_value --query:query/value "
        "--output:output_format/format --exclude:skip_named/name_match "
        "--include:only_named/name_match --payload:send_data/data --group-id:group_id/value",
        "cloud_service",
    ),
}
_ALIASES = {
    "rg": "grep", "python3": "python", "sh": "bash", "zsh": "bash", "npm install": "npm",
    "npm ci": "npm", "npm run": "npm", "npm test": "npm", "pip install": "pip",
    "pip3 install": "pip", "pip3": "pip", "sha256sum": "cat", "md5sum": "cat",
}  # fmt: skip

_FIND = {
    "-name": "by_name", "-iname": "by_name_any_case", "-path": "by_place", "-ipath": "by_place",
    "-type": "by_kind", "-mtime": "by_age", "-mmin": "by_age", "-newer": "by_newer",
    "-size": "by_size", "-maxdepth": "depth_flag", "-mindepth": "min_depth", "-not": "leave_out",
    "!": "leave_out", "-o": "or_else", "-or": "or_else", "-a": "and_also", "-prune": "do_not_enter",
    "-print": "print_names", "-print0": "print0", "-delete": "delete_found", "-exec": "run_each",
    "-execdir": "run_each", "-empty": "empty_only", "{}": "each_found", ";": "end_run",
    "+": "end_run",
}  # fmt: skip
#: A value that is every file of one ending is worded so under these meanings.
_ENDINGS = frozenset(
    {"copy_from", "move_from", "delete_this", "file_search", "file_show", "name_match", "pack_this",
     "loop_item"}
)  # fmt: skip


def _expands(word: ShellWord) -> bool:
    """Whether *word* holds an expansion, which its sign's meaning explains."""
    raw = re.sub(r"'[^']*'", "", word.raw)
    return "$" in raw or "`" in raw


def _part(word: ShellWord, meaning: str, **args: str) -> Part:
    return Part(word.start, word.end, "", f"o.{meaning}", args or None)


def _ending(value: str) -> str:
    match = _EXTENSION.fullmatch(value.rpartition("/")[2])
    return match[1] if match else ""


def _value_part(word: ShellWord, value: str, meaning: str) -> Part:
    """*word*, a value whose plain meaning is *meaning*, worded by what it holds."""
    ending = _ending(value)
    if ending and meaning in _ENDINGS:
        return _part(word, "every_ending", ext=ending)
    return _part(word, meaning)


def _find(words: Sequence[tuple[ShellWord, str]]) -> list[Part]:
    out: list[Part] = []
    before = ""
    started = False
    for word, value in words:
        previous, before = before, value
        if _expands(word):
            continue
        if previous in ("-name", "-iname"):
            ending = _ending(value)
            out.append(
                _part(word, "name_ends", ext=ending) if ending else _part(word, "name_match")
            )
        elif previous in ("-path", "-ipath"):
            folder = value.strip("*").strip("/").rpartition("/")[2]
            whole = value.startswith("*/") and value.endswith("/*")
            if whole and not set("*?[") & set(folder):
                out.append(_part(word, "inside_folder", name=folder))
            else:
                out.append(_part(word, "place_match"))
        elif previous == "-type":
            out.append(_part(word, {"f": "files_only", "d": "folders_only"}.get(value, "value")))
        elif previous == "-mtime" and re.fullmatch(r"[+-]\d+", value):
            out.append(_part(word, "older" if value[0] == "+" else "younger", n=value[1:]))
        elif previous in ("-mmin", "-mtime", "-newer", "-size", "-maxdepth", "-mindepth"):
            out.append(_part(word, "value"))
        elif value in _FIND:
            started = True
            out.append(_part(word, _FIND[value]))
        elif value in ("(", ")", "\\(", "\\)"):
            started = True
        elif value.startswith("-"):
            started = True
            out.append(_part(word, "setting"))
        else:
            out.append(_part(word, "value" if started else "folder_search"))
    return out


def has_row(program: str) -> bool:
    return program in _SPECS


def option(word: ShellWord, meaning: str, **args: str) -> Part:
    """*word* with one of this module's meanings."""
    return _part(word, meaning, **args)


def merged(parts: list[Part]) -> list[Part]:
    """*parts* with a meaning laid over the part of the same span that has none."""
    out: dict[tuple[int, int], Part] = {}
    for part in parts:
        span = (part.start, part.end)
        held = out.get(span)
        if held is None:
            out[span] = part
        elif not held.tip and part.tip:
            out[span] = held._replace(tip=part.tip, args=part.args)
        elif part.path and not held.path:
            out[span] = held._replace(path=part.path, wrote=part.wrote)
    return list(out.values())


def chips(program: str, values: Sequence[str], words: Sequence[ShellWord]) -> list[Part]:
    """A part for each option and value *program* is given."""
    pairs = list(zip(words, values))
    if program == "find":
        return _find(pairs)
    spec = _SPECS.get(_ALIASES.get(program, program)) or _Spec()
    if program == "tar" and pairs and not pairs[0][1].startswith("-"):
        pairs[0] = (pairs[0][0], "-" + pairs[0][1])
    out: list[Part] = []
    positions: list[tuple[ShellWord, str]] = []
    wanted = ""  # the meaning the next word has, set by the flag before it
    flags_end = False
    for word, value in pairs:
        if wanted:
            if not _expands(word):
                out.append(_value_part(word, value, wanted))
            wanted = ""
            continue
        if value == "--" and not flags_end:
            flags_end = True
            out.append(_part(word, "flags_end"))
            continue
        mode = re.fullmatch(r"[ugoa]*[-+=][rwxXst]+", value) and program == "chmod"
        if flags_end or mode or value == "-" or not value.startswith("-"):
            if program == "dd" and "=" in value:
                meanings = {"if": "read_from", "of": "write_over", "bs": "block_size"}
                if not _expands(word):
                    out.append(_part(word, meanings.get(value.partition("=")[0], "value")))
                continue
            positions.append((word, value))
            continue
        name, eq, _ = value.partition("=")
        if name in spec.flags:
            out.append(_part(word, spec.flags[name]))
            if not eq:
                wanted = spec.valued.get(name, "")
            continue
        if re.fullmatch(r"-\d+", value) and program in ("head", "tail", "git log"):
            out.append(_part(word, "that_many", n=value[1:]))
            continue
        letters = [f"-{c}" for c in value[1:]] if re.fullmatch(r"-[A-Za-z0-9]{2,}", value) else []
        if (
            letters
            and all(f in spec.flags for f in letters)
            and not set(letters[:-1]) & set(spec.valued)
        ):
            keys = " ".join(f"o.{spec.flags[f]}" for f in letters)
            out.append(_part(word, "cluster", keys=keys))
            wanted = spec.valued.get(letters[-1], "")
            continue
        out.append(_part(word, "setting"))
    given = {v.partition("=")[0] for v in values}
    first, last = spec.first, spec.last
    # "-t dir" and "-e rule" say that word elsewhere, so no position holds it.
    if program in ("cp", "mv") and given & {"-t", "--target-directory"}:
        last = ""
    if _ALIASES.get(program, program) in ("sed", "grep", "awk"):
        if given & {"-e", "-f", "--expression", "--regexp", "--file"}:
            first = ()
    for index, (word, value) in enumerate(positions):
        if _expands(word):
            continue
        if index < len(first):
            meaning = first[index]
        elif index < len(spec.first):
            meaning = spec.rest
        elif last and index == len(positions) - 1 and len(positions) > 1:
            meaning = last
        else:
            meaning = spec.rest
        if meaning == "mode" and value.endswith("+x"):
            meaning = "runnable_mode"
        elif meaning == "ps_letters" and value != "aux":
            meaning = "value"
        elif meaning == "service_action":
            meaning = f"service_{value}" if value in _SERVICE_ACTIONS else "value"
        out.append(_value_part(word, value, meaning))
    return out
