"""Whether a call deletes, uploads, sends or ends something, and nothing wider.

``calls_that_ask`` keeps a sub-agent's call from the engine's word, so it leans to a yes: a form of
``git`` that it does not know, code it cannot read and every address on another machine ask. In
a chat's first message only these four kinds of call keep their card
(``dashboard.typed_commands``), so this reads a call by what is known to do one of them. A
program it does not know, and what only changes, gets or runs something, is a no: the engine's
check decides it.

- A client of a cloud, a cluster, a code host or another machine is read the other way
  (``client_operations``): the table there names its operations that do none of it, and any
  other one is a yes.
- What changes something on a code host or puts it there is sent (``gh pr create``), and so is
  what an address, a header or a form carries when the shell fills in what can be a secret
  (``curl x/$KEY``), but not the date or the kind of machine (``curl x/$(uname -m)``).
- A command that only makes or changes something in a cloud account is a no
  (``aws ec2 run-instances``, ``kubectl apply``).
- What a script does once it runs is not read, nor is a page piped into a shell.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable, Iterator
from functools import partial
from itertools import islice
from typing import Any

from kiro_crew.security import argv_rules as _argv_rules
from kiro_crew.security import shell_commands as _shell_commands
from kiro_crew.security import shell_normalizer as _shell
from kiro_crew.security.readonly_bash import is_read_only_bash
from kiro_crew.security.shell_outer_words import SPAN, outer_readings
from kiro_crew.security.soft_confirm import event_command, matching_rows
from kiro_crew.subagent_manager import calls_that_ask as _calls
from kiro_crew.subagent_manager import client_operations as _clients
from kiro_crew.subagent_manager import tool_calls as _tools
from kiro_crew.subagent_manager.line_values import filled
from kiro_crew.subagent_manager.plain_answers import (
    is_plain_cut,
    is_plain_source,
    without_plain_answers,
)

logger = logging.getLogger(__name__)

_DELETES_OR_ENDS = frozenset(
    "rm rmdir unlink shred srm rimraf trash del erase rd ri remove-item dropdb dropuser lvremove"
    " pvremove vgremove wipefs"
    " diskpart kill pkill killall taskkill kill-port fkill stop-process stop-service shutdown reboot"
    " halt poweroff wipe".split()
)
#: Those that count wherever they stand before another word (``busybox rm -rf old``).
_ANYWHERE = frozenset(
    "rm rmdir unlink shred rimraf pkill killall remove-item stop-process stop-service".split()
)
#: Programs that send what they are given.
_SENDS = frozenset(
    "ftp gh-pages lftp surge tftp socat telnet mail mailx mutt sendmail msmtp swaks wscat websocat grpcurl".split()
)
#: What a program's own subcommand is called when it does one of these (``docker rm``).
_VERBS = frozenset(
    "delete destroy terminate remove rm rmi uninstall purge prune drop wipe publish unpublish"
    " upload push send deploy stop restart down kill kill-pane kill-server kill-session kill-window"
    " drain".split()
)
#: The same right behind a program (``vagrant halt``).
_FIRST = frozenset("halt poweroff reboot shutdown".split())
#: Subcommands that do none of it. What comes after one is a name (``rails g model upload``).
_NAMES_FOLLOW = frozenset(
    "add build completion create describe diff download explain g generate get help history info"
    " init inspect install list logs ls new search seed show status test version view watch"
    " why".split()
)
#: Programs whose words are targets, each of which runs, and options with a value of some programs.
_TARGETS = frozenset("ant gradle gradlew invoke just make gmake mvn mvnw nox rake task".split())
#: Those whose targets have a path of their own (``rake db:drop``, ``gradlew :lib:publish``).
_BY_COLON = frozenset("gradle gradlew mvn mvnw rails rake".split())
_VALUES = {
    name: frozenset(options.split())
    for name, options in {
        **dict.fromkeys(
            ("npm", "pnpm", "yarn", "bun"),
            "-C -F -w --cwd --dir --filter --prefix --registry --tag --workspace",
        ),
        **dict.fromkeys(("gradle", "gradlew"), "-p -x --exclude-task --project-dir --tests"),
        **dict.fromkeys(("make", "gmake"), "-C -f --directory --file"),
        "ctest": "-E -L -R --test-dir",
        "tox": "-e -k -m",
    }.items()
}
_ALSO_NAMES = {
    "dotnet": frozenset({"publish"}),  # into a folder here
    "drizzle-kit": frozenset({"push"}),  # as ``prisma db push``
    "go": frozenset({"run"}),
    "prisma": frozenset({"db", "migrate"}),
}
#: Options without a value that stand before what a program is told to do.
_TAKE_NO_VALUE = _clients.FLAGS | {"-s", "--silent", "--json", "--offline", "--locked"}
#: More words of one program that do one of these.
_ALSO = {
    "apt": re.compile(r"autoremove"),
    "apt-get": re.compile(r"autoremove"),
    "etcdctl": re.compile(r"del"),
    "fastlane": re.compile(r"deliver|pilot|upload_\w+"),
    "fuser": re.compile(r"-k\w*|--kill"),
    "gio": re.compile(r"trash"),
    "goreleaser": re.compile(r"release"),
    "hub": re.compile(r"pull-request"),
    "launchctl": re.compile(r"bootout|unload"),
    "loginctl": re.compile(r"(?:kill|terminate)-\w+"),
    "npm": re.compile(r"deprecate|dist-tag"),
    "rabbitmqctl": re.compile(r"(?:clear|delete|purge)_\w+"),
    "railway": re.compile(r"up"),
    "screen": re.compile(r"quit"),
    "virsh": re.compile(r"undefine"),
    "wrangler": re.compile(r"put"),
    **dict.fromkeys(
        ("firebase", "heroku", "netlify"),
        re.compile(
            r"[\w:]+:(?:delete|destroy|disable|kill|promote|push|release|remove|reset|restart|stop"
            r"|unset)"
        ),
    ),
    **dict.fromkeys(("kafka-topics", "kafka-topics.sh"), re.compile(r"--delete")),
    "zip": re.compile(r"-\w*m\w*|--move"),
    "tar": re.compile(r"--remove-files"),
    "dd": re.compile(r"of=/dev/(?!null$).+"),
}
_UNIT_VERBS = frozenset(
    "halt isolate kill poweroff reboot reload-or-restart restart stop try-restart".split()
)
_UNIT_NAMES_FOLLOW = frozenset(
    "cat disable edit enable is-active is-enabled is-failed list-units mask reload show start status"
    " unmask".split()
)
#: What a ``git`` subcommand is told when it deletes or sends; ``None`` where it always does.
_GIT: dict[str, "re.Pattern[str] | None"] = {
    **dict.fromkeys("filter-branch filter-repo http-push prune send-email send-pack".split(), None),
    "annex": re.compile(r"drop"),
    "branch": re.compile(r"-[dDrfq]*[dD][rfq]*|--delete"),
    "clean": re.compile(r"-[dfqxX]*f[dfqxX]*|--force"),
    "gc": re.compile(r"--prune=(?:now|all)"),
    "lfs": re.compile(r"push|prune"),
    "notes": re.compile(r"remove|prune"),
    "reflog": re.compile(r"delete|expire"),
    "remote": re.compile(r"prune|remove|rm"),
    "replace": re.compile(r"-d|--delete"),
    "reset": re.compile(r"--hard|--merge"),
    "stash": re.compile(r"clear|drop"),
    "submodule": re.compile(r"deinit"),
    "subtree": re.compile(r"push"),
    "svn": re.compile(r"dcommit"),
    "switch": re.compile(r"-f|--force|--discard-changes"),
    "tag": re.compile(r"-d|--delete"),
    "update-ref": re.compile(r"-d|--stdin"),
    "worktree": re.compile(r"prune|remove"),
}
_GIT_FORCED = re.compile(r"-f|--force")
#: Options of a ``git checkout`` that goes to a commit or a branch.
_GIT_GOES = re.compile(r"-[bBdtq]+|--(?:detach|orphan|track|no-track|quiet)")
#: A ``git checkout`` of one name, which can be a branch or a file.
_GIT_ONE_NAME = re.compile(
    r"(?P<before>\bgit\b[^\n;&|()]{0,200}?\s)checkout"
    r"(?P<after>(?:\s+(?:-q|--(?:quiet|progress|no-progress|guess|no-guess|recurse-submodules)))*"
    r"\s+[\"']?(?P<name>\w[\w@+,./~^-]{0,2000})[\"']{0,2}(?=\s*(?:[;&|)#\n]|\d?>|\Z)))"
)

#: A setting of ``git`` that holds a command.
_GIT_HOLDS = re.compile(r"(?i)alias\..*|.*(?:pager|editor|command|helper|program|cmd)")
#: Programs with an ``rm`` of their own, which their reader knows.
_READ_BY_VERB = frozenset("git aws azcopy gsutil s3cmd s5cmd".split())
#: Commands that ``--dry-run`` makes a trial of. Others may not know the option and run.
_TRIES = re.compile(
    r"(?:npm|pnpm|bun|cargo|poetry|uv) publish|(?:kubectl|helm|docker|apt|apt-get|wrangler) .*"
    r"|docker-compose .*"
)
_A_TRIAL = re.compile(r"--dry-run(?:=(?:true|client|server))?")
#: The step of ``sed`` that runs a command (``1e rm x``).
_SED_RUNS = re.compile(r"(?:^|[\n;{]|(?<=[\d$/}]))[^\S\n]{0,20}e[^\S\n]+([^\n]+)")

#: Programs that run the lines of their input.
_SHELLS = _calls._SHELLS | {"ash", "at", "batch", "csh", "eval", "mksh", "tcsh"}
#: Programs that run a line they are given in one word (``su -c 'x y'``, ``ssh box 'x y'``).
_RUNS_LINES = re.compile(
    r"su|sudo|doas|runuser|ssh|mosh|tmux|screen|watch|script|flock|trap|alias|at|batch|parallel|entr"
    r"|nodemon|concurrently|npx|bunx|systemd-run|docker|podman|kubectl|cmd|powershell|pwsh|xargs"
)
#: Settings that hold a command (``GIT_PAGER='rm x' git log``).
_HOLDS_COMMAND = re.compile(r"(?i)\w*(?:pager|editor|command|cmd|wrapper|browser|askpass|ssh)")
#: What stands before a line in the same word (``rebase -x'rm x'``).
_GLUED = re.compile(r"^(?:-\w|--[\w-]+=|[!:+]+)")
_TO_A_MACHINE = re.compile(r"[<>]&?\s*/dev/(?:tcp|udp)/")
#: What the shell fills in. The reader ends a word at ``$(``.
_FILLED = re.compile(rf"\$(?:[\w{{(@*]|\Z)|`|{SPAN}")
#: Where ``parallel`` reads a list that the line does not say. A ``:::`` list can stand beside it.
_LISTED_IN = re.compile(r"::::\+?|-a.*|--arg-file.*")
_LOCAL = r"(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\]|::1)"
#: An address on this machine. It can hold all the values of a loop: several ports or pages, but
#: no other address (``http://localhost:3000,https://x``).
_THIS_MACHINE = re.compile(
    rf"(?i)(?:https?://)?{_LOCAL}(?::[^/@,]*(?:,\d*)*)?"
    r"(?:[/?#](?:(?!,(?:[a-z][\w+.-]*://|[\w-]+(?:\.[\w-]+)+(?:[:/?#,]|\Z)|[\w.-]*@)).)*)?",
    re.DOTALL,
)

#: What the value of an option of ``curl`` or ``wget`` is: sent, a header, where the request
#: goes, or anything else. By letter, and by name.
_SHORT = {
    name: {letter: kind for kind, letters in kinds.items() for letter in letters}
    for name, kinds in {
        "curl": {"sends": "dFTKQ", "header": "HAbeu", "goes": "x", "other": "mowcrCzEyYtPUXD"},
        "wget": {"header": "U", "goes": "e", "other": "OoPtTwQlADRIXBai"},
    }.items()
}
_LONG = {
    "sends": r"--(?:data[\w-]*|form[\w-]*|json|upload-file|config|quote|mail-from|post-data"
    r"|post-file|body-data|body-file|url-query)",
    "header": r"--(?:header|user-agent|cookie|referer|user|oauth2-bearer|password|http-password)",
    "goes": r"--(?:proxy|preproxy|connect-to|resolve|socks\w+|url|base|execute)",
    "other": r"--(?:output|output-dir|output-document|directory-prefix|max-time|write-out"
    r"|connect-timeout|retry|retry-delay|retry-max-time|max-redirs|range|cookie-jar|cacert|cert"
    r"|key|proto|proto-redir|tls-max|ciphers|limit-rate|interface|request|method|timeout|tries"
    r"|wait|quota|level|accept|reject|time-cond|continue-at|noproxy|dns-servers|stderr|trace"
    r"|trace-ascii|dump-header|unix-socket|domains|exclude-directories|input-file)",
}
_MAX_NAMED = 10
#: The version behind the name of a package that is run (``npx vercel@latest``).
_VERSION = re.compile(r"(?<=\w)(?:@[^@/\s]*|==.*)\Z")
#: Programs that run the command after them, and the options of some with a value there. After the
#: first word of a few comes a name (``aws-vault exec prod``).
_RUNNERS = frozenset(
    "bunx caffeinate cross-env dotenv entr flock npx parallel pnpx proxychains proxychains4 sshpass"
    " uvx watch xvfb-run".split()
)
_BEFORE_COMMAND = {
    name: frozenset(options.split())
    for name, options in {
        **dict.fromkeys(("npx", "bunx", "npm", "pnpm", "pnpx", "yarn", "bun"), "-p --package"),
        **dict.fromkeys(
            ("uv", "uvx", "pipx"),
            "-p --directory --env-file --extra --from --group --project --python --spec --with",
        ),
        **dict.fromkeys(("conda", "mamba", "micromamba"), "-n -p --cwd --name --prefix"),
        "dotenv": "-e -f",
        "parallel": "-a -j -N -n -P -S --arg-file --colsep --delay --jobs --joblog --results --retries --timeout",
    }.items()
}
_NAME_FIRST = frozenset("aws-vault chamber direnv".split())
#: Those that hand what stands behind a ``--`` to the script or the program they run.
_HANDS_ON = frozenset("bun cargo go npm pnpm poetry uv yarn".split())
#: Clients that run from an image of their own, by the last part of its name.
_IMAGES = {
    "aws-cli": "aws",
    "curl": "curl",
    "gh": "gh",
    "git": "git",
    "helm": "helm",
    "kubectl": "kubectl",
    "opentofu": "tofu",
    "rclone": "rclone",
    "terraform": "terraform",
}
_IMAGE = re.compile(r"\w[\w.:-]*/(?:[\w.-]+/)*([\w.-]+?)(?::[\w.-]+)?(?:@sha256:\w+)?")
#: Letters of ``sudo`` in one word, of which the last takes its value from the next (``-iu bob``).
_SUDO_LETTERS = re.compile(r"-[AbEHiKklnPSsVv]+([ugpCDhRrtTU])\Z")
#: A command with more words than this that could be a program keeps its card.
_MAX_PROGRAMS = 100
#: Options of ``ssh`` with a value in the next word.
_SSH_VALUE = frozenset("-" + letter for letter in "BbcDEeFIiJLlmOoPpQRSWw")
_PORT_ANSWERS = re.compile(r"-[46nuvw]*z[46nuvw]*\d*")

#: What inline code calls to delete or end something, and what it tells a database.
_CODE_ENDS = re.compile(
    r"\b(?:rmtree|rmdirSync|rmSync|unlinkSync|removedirs|killpg|rm_rf|rm_r|removeSync|rimraf)\b"
    r"|\b(?:os|fs|fsp|promises|fsPromises|shutil|FileUtils|File|Dir|Deno|process|Process)\s*\.\s*"
    r"(?:rm|rmdir|remove|unlink|kill|delete)\b"
    r"|\.(?:unlink|rmdir)\(|(?<![\w.'\"/-])unlink\b|\)\s*\.rm\(|(?<![\w.'\"/-])rm\(\s*(?=[\"'`])"
    r"|\.(?:dropDatabase|drop_database|drop_collection|delete(?:Many|One|_many|_one))\("
)
_SQL_ENDS = re.compile(
    r"(?i)\b(?:drop\s+(?:table|database|schema|view|user|role|index)|delete\s+from"
    r"|truncate\s+table)\b"
)
#: The text of the code's own strings: a call named there is not made. One that is not closed
#: matches too, with an empty group, so that a long text stays cheap.
_QUOTED = re.compile(
    r"\"\"\".*?\"\"\"|'''.*?'''|\"(?:[^\"\\\n]|\\.)*(\"?)|'(?:[^'\\\n]|\\.)*('?)", re.DOTALL
)
#: A string that is run as code.
_RUNS_A_STRING = re.compile(r"(?i)\b(?:eval|exec|execute|prepare)\b")
#: What a database client calls it, on top. ``select stop, drop from x`` reads columns, and
#: ``truncate(a, 2)`` is a sum. A comment can stand between ``delete`` and ``from``.
_CLIENT_ENDS = re.compile(
    r"(?i)\b(?:flushall|flushdb|(?:drop|shutdown|truncate)(?!\s*(?:[(,\])=<>]|(?:as|from|is)\b)))\b"
    r"|^(?:del|unlink)(?!\S)|\bdelete\s*(?:/[*/]|--|#)|\.(?:drop\w*|delete\w*|remove)\("
)
#: How it runs a command.
_CLIENT_RUNS = re.compile(r"(?:\\!|^\.(?:sh\w*|sy\w*)\s)\s*([^\n]+)", re.MULTILINE)
#: One argument of a call, with no comma of its own.
_ARGUMENT = (
    r"(?:[^,()\"']|\"[^\"\n]{0,300}\"|'[^'\n]{0,300}'|\((?:[^()]|\([^()]{0,300}\)){0,300}\)){0,300}"
)
#: What it calls to send something: with the library named, with a cloud's, and with a socket.
_CODE_POSTS = re.compile(
    r"\b(?:requests|httpx|axios|got|ky)\.(?:post|put|patch|delete)\s*\("
    r"|\bmethod\s*[:=]\s*[\"'](?i:post|put|patch|delete)[\"']"
    # The body of ``urlopen`` and ``Request``: the second argument, or by its name.
    rf"|\burlopen\({_ARGUMENT},(?!\s*(?:\w+\s*=|\)))"
    rf"|\bRequest\({_ARGUMENT},\s*(?:b[\"']|open\(|(?:data|body|payload)\b(?!\s*=))"
    rf"|\b(?:urlopen|Request)\((?:{_ARGUMENT},){{1,6}}\s*data\s*="
    r"|\b(?:requests|httpx)\.request\(\s*[\"'](?i:post|put|patch|delete)"
    r"|\b(?:requests\.get|httpx\.get|axios\.get|urlopen|fetch)\([^;\n]{0,300}?"
    r"(?:\bopen\(|environ|getenv|process\.env|readFile)"
    r"|\b(?:smtplib|ftplib|sendmail)\b|\.(?:sendall|sendto)\("
)
#: The same by a name of its own, which counts beside an address on another machine. A map has a
#: ``delete`` and a cache a ``put``, so what these two are given must look like an address.
_CODE_MAY_POST = re.compile(
    r"[\w)]\.(?:post|patch|send)\s*\(|(?<!def )(?<![\w.])post\s*\("
    r"|[\w)]\.(?:put|delete)\s*\(\s*(?:[bfru]?[\"'`](?:https?:|/|\$?\{)|\w*(?i:url|uri|endpoint|api)\w*)"
)
_KILL_ZERO = re.compile(r"\bkill\([^,()\n]+,\s*0\)")
_CODE_CLOUD = re.compile(
    r"\.(?:delete|put|send|upload|terminate|publish|stop)_[a-z_]+\s*\("
    r"|\b(?:Delete|Put|Send|Upload|Terminate|Stop|Publish)\w*Command\b"
)
_A_CLOUD = re.compile(r"\b(?:boto3|aws-sdk|google\.cloud|@google-cloud|azure)\b")
_ELSEWHERE = re.compile(
    rf"(?i)https?://(?!{_LOCAL}\b)|(?:connect|connection|smtp|ftp)\(\s*\(?\s*[\"'](?!{_LOCAL}\b)"
)
_HERE = re.compile(rf"(?i)(?<![\w.]){_LOCAL}")
#: Options of an interpreter with a value of their own, before the code.
_BEFORE_CODE = frozenset("-W -X -r -I --require --import".split())
#: How inline code runs a command.
_CODE_RUNS = re.compile(r"\b(?:subprocess|system|popen|exec\w*|spawn\w*|child_process|check_\w+)\b")
_LISTED = re.compile(r"[\"']\s*,\s*[\"']")
_A_STRING = re.compile(r"\"([^\"\n]+)\"|'([^'\n]+)'|`([^`\n]+)`")


def call_ends(event: Any, runs_in: str) -> bool:
    """Whether *event* deletes, uploads, sends or ends something, for a chat that works in the
    folder *runs_in*. Looks for a file that ``git checkout x`` may name, so it runs off the event
    loop. A call it fails to read does."""
    try:
        return _call_ends(event, runs_in)
    except Exception:
        logger.warning("could not read a call; it keeps its card", exc_info=True)
        return True


def _call_ends(event: Any, runs_in: str) -> bool:
    tool = str(getattr(event, "tool_name", "") or getattr(event, "harness_tool_id", "") or "")
    if getattr(event, "mcp_server_name", ""):
        words = [w.lower() for w in _calls._NAME_WORD.findall(tool.rsplit("/", 1)[-1])]
        call = _calls.arguments_of(event) or {}
        given, folder = _tools.carried(words, call), _calls.folder_of(event, runs_in)
        if (
            any(command_ends(line, folder) for line in given.lines)
            or any(_line_ends(text, 1) for text in given.scripts)
            or any(_code_ends(text, 0) for text in given.code)
            or any(map(_sql_ends, given.sql))
        ):
            return True
        if str(call.get("method") or "").upper() == "DELETE":
            return True  # on this machine too
        if words[:1] and words[0] in _calls._READS:
            return False  # ``get_share``, ``list_push_events``
        return not given.lines if _tools.runs_a_line(words) else _tools.name_ends(words)
    if command := event_command(event):
        return command_ends(command, _calls.folder_of(event, runs_in))
    kind = str(getattr(event, "tool_kind", "") or "")
    return kind == "delete" or tool == "delete_file" or bool(getattr(event, "is_shell", False))


def command_ends(command: str, folder: str = "") -> bool:
    """Whether the shell line *command*, run in *folder*, deletes, uploads, sends or ends
    something."""
    if len(command) > _calls.MAX_COMMAND_CHARS:
        return True
    if is_read_only_bash(command):
        return False
    lines = dict.fromkeys(_to_branches(line, folder) for line in _readings(command))
    return bool(matching_rows(command)) or any(_reads_as_an_end(line, 0) for line in lines)


def _to_branches(command: str, folder: str) -> str:
    """*command*, run in *folder*, with ``git checkout x`` written as ``git switch x`` but where a
    file named ``x`` is there: git puts that back. In a folder that is not there yet
    (``git clone x && cd x && git checkout v2``) it is a branch or a tag."""
    if "checkout" not in command:
        return command
    places = {folder} if os.path.isabs(folder) else set()
    for target in _calls._GOES_TO.findall(command)[:_MAX_NAMED]:
        to = os.path.expanduser(target.strip("\"'"))
        places |= {p for p in (os.path.join(place, to) for place in places) if os.path.isdir(p)}
    return _GIT_ONE_NAME.sub(
        lambda m: (
            m[0]
            if any(
                os.path.lexists(os.path.join(place, name))
                for place in places
                for name in (m["name"], *m["name"].split(",")[:_MAX_NAMED])  # a loop: ``filled``
            )
            else f"{m['before']}switch{m['after']}"
        ),
        command,
    )


def _readings(line: str) -> list[str]:
    """*line* in one piece, with each name that it gives a plain value replaced by that value: where
    the name is sure to have it, and once more where it can have it (``if x; then C=rm; fi; $C a``).
    """
    text = without_plain_answers(in_one_piece(line))
    return list(dict.fromkeys((filled(text), filled(text, sure=False))))


def in_one_piece(line: str) -> str:
    """*line* without the ``\\`` that puts a command on more lines. One in a comment or in the text
    of a ``<<`` is a letter of it, and what comes after that is a command of its own."""
    if "\\\n" not in line:
        return line
    out, done = [], 0
    for cmd in _shell_commands.read_commands(line, heredocs=True):
        for step in cmd.steps:
            if step.text == "\\\n" and step.start >= done:
                out.append(line[done : step.start])
                done = step.end
    return "".join([*out, line[done:]])


def _line_ends(line: str, depth: int) -> bool:
    return any(_reads_as_an_end(text, depth) for text in _readings(line))


def _reads_as_an_end(text: str, depth: int) -> bool:
    """Whether the shell line *text* does, read as it is and with each word that the shell fills
    in kept in its command (``find $(pwd) -name x -delete``)."""
    if depth > _calls._MAX_NESTING or len(text) > 2 * _calls.MAX_COMMAND_CHARS:
        return True
    if _TO_A_MACHINE.search(text):
        return True
    text = _clients.docker_told(text)
    outer = outer_readings(text)
    if outer is None and not depth:
        return True  # further in, it may be a text that is no shell line
    return any(_reading_ends(t, depth) for t in dict.fromkeys((text, *(outer or ()))))


def _reading_ends(text: str, depth: int) -> bool:
    said, piped, before, planned, plain = "", False, "", False, False
    made: set[str] = set()
    cases, pattern = 0, False  # in a ``case``, and where the next word is a pattern of it
    for cmd in _shell_commands.read_commands(text, heredocs=True):
        words = [w for word in cmd.argv for w in _shell._shell_tokens(text[word.start : word.end])]
        given = [doc.body for doc in cmd.heredocs]
        fed = piped
        for word, to in cmd.redirects:
            sign, value = text[word.start : word.end], text[to.start : to.end] if to else ""
            if sign.lstrip("0123456789").startswith("<<<"):
                given += _shell._shell_tokens(value or sign.partition("<<<")[2])
            elif "<" in sign and "/dev/null" not in sign + value:
                fed = True
        if piped and said:
            given.append(said)
        if words[:1] == ["case"]:
            pattern = words[-1] == "in" or cmd.separator == "|"
            cases += 1
        elif words[:1] == ["esac"]:
            pattern, cases = False, cases - 1
        elif words and pattern:
            words, pattern = [], cmd.separator == "|"
        elif not words and cases > 0 and before == cmd.separator == ";":
            pattern = True  # after ``;;``
        if not words and before == ")" and cmd.separator == "|":
            plain, said = False, said + " $_"  # ``(cat x; echo y) |``: the last one is not all
        before = cmd.separator
        if words and cmd.separator == "`":
            words.append("`")  # the reader ends ``curl x/`cat y` `` at the first mark
        words = _clients.to_folders_made(words, made)
        if words and _ends(words, given, fed or bool(given), depth):
            return True
        if not {"terraform", "tofu"}.isdisjoint(words):
            # ``plan -destroy -out p && apply p``
            does = _clients.terraform_does(words)
            planned = planned or does == "plan" and _clients.terraform_destroys(words)
            if planned and does == "apply":
                return True
        if words or cmd.separator == "|":  # ``|&`` reads as a pipe and an empty command
            if words:
                own = text[cmd.steps[0].start : cmd.steps[-1].end] if cmd.steps else ""
                says = words[0] in ("echo", "printf") and _FILLED.search(own) is None
                plain = plain and is_plain_cut(own) if piped else says or is_plain_source(own)
            piped = cmd.separator == "|"
            echoed = words[1:] if words and words[0] in ("echo", "printf") else []
            said = " ".join(w for w in echoed if not re.fullmatch(r"-[neE]+", w))
            said = "\n".join(given) if words == ["cat"] else said or "0" * plain
    return False


def _ends(words: list[str], given: list[str], fed: bool, depth: int) -> bool:
    """Whether one command does. *given* is the text of its input that the line holds, *fed*
    whether it has any input."""
    if depth > _calls._MAX_NESTING:
        return True
    if words[0] == "function" and "{" in words[:-1]:
        words = words[words.index("{") + 1 :]  # ``function f { rm -rf old; }``
    if words[0] in ("case", "function") or words[0] == "for" and "do" not in words:
        return False  # what it runs is read on its own
    at = _argv_rules._program_index([_SUDO_LETTERS.sub(r"-\1", word) for word in words])
    if at is not None and (words[at][:1] == "-" or " " in words[at]):
        return _lines(words[at:], depth)  # ``flock a -c 'rm x'``, ``env -S 'rm x'``
    if at is None:
        # ``xargs`` with no program, or only settings.
        return any(_told(w, depth) for w in words if "=" in w)
    name, rest = _name(words[at]), words[at + 1 :]
    if _calls._only_names(words, at, fed):
        return False
    if any(_told(w, depth) for w in words[:at] + (rest if name == "export" else []) if "=" in w):
        return True
    if name in ("echo", "printf"):
        return False
    for option, word in zip(["", *rest], rest):
        given_to = option if "=" not in word else word.partition("=")[0]
        holds = given_to in _calls._HOLDS_PROGRAM
        holds = holds or given_to in ("-c", "--call") and name in ("npm", "npx", "pnpm")
        if holds and _line_ends(word.rpartition("=")[2], depth + 1):
            return True
    if name in _calls._TAKES_NAMES - {"sed", "awk"}:
        return False
    if _calls._RUNS_TESTS.match(" ".join([name, *rest[:7], ""])):
        return False
    if name not in _READ_BY_VERB and any(
        w.lower() in _ANYWHERE and words[i + 1 :] for i, w in enumerate(words)
    ):
        return True
    programs = list(islice(_programs(words, at), _MAX_PROGRAMS))
    return len(programs) == _MAX_PROGRAMS or any(
        _program_ends(called or _name(line[i]), line[i + 1 :], given, fed, depth)
        for line in _with_its_list(words, at, given)
        for i, called in programs
    )


def _name(word: str) -> str:
    """The name of the program *word*, in small letters and without its folder and version."""
    return _calls._name(_VERSION.sub("", word))


def _can_be_a_program(word: str) -> bool:
    return word[:1] == "@" or _calls._can_be_a_program(word)  # ``npx @scope/name``


def _with_its_list(words: list[str], at: int, given: list[str]) -> Iterator[list[str]]:
    """*words*, and once more with what ``xargs`` or ``parallel`` puts in as a value that the shell
    fills in, where the line does not say what it is (``cat .env | xargs curl x``)."""
    yield words
    by_xargs = "xargs" in map(_name, words[:at])
    if not by_xargs and _name(words[at]) != "parallel":
        return
    from_a_file = any(re.fullmatch(r"-a.*|--arg-file(?:=.*)?", w) for w in words[:at])
    plain = given and not from_a_file and not any(map(_FILLED.search, given))
    if by_xargs and plain or ":::" in words and not any(map(_LISTED_IN.fullmatch, words)):
        return
    mark = _calls._xargs_mark(words[:at]) if by_xargs else "{}"
    if mark and any(mark in w for w in words[at:]):
        yield [*words[:at], *(w.replace(mark, "$_") for w in words[at:])]
    else:
        yield [*words, "$_"]


def _programs(words: list[str], at: int) -> Iterator[tuple[int, str]]:
    """Where a program of *words* stands: at *at*, and where that one runs another
    (``docker exec web rm x``, ``uv run x``). With its name where the word is not it, but an image
    of it (``docker run amazon/aws-cli s3 rm x``)."""
    yield at, ""
    name = _name(words[at])
    if name == "git" or name in _READS:
        return
    far = name in ("docker", "podman", "kubectl", "docker-compose", "flock", "sshpass")
    runs, found, skips = name in _RUNNERS, False, name in _NAME_FIRST
    takes, before = _BEFORE_COMMAND.get(name, frozenset()), ""
    for i, word in enumerate(words[at + 1 :], at + 1):
        is_value, before = before in takes, word
        if word == "--" and not (found and name in _HANDS_ON):
            runs, found, skips = True, False, False
        elif found or is_value:
            continue
        elif word in ("exec", "run", "dlx", "-m") or word == "x" and name in ("npm", "bun"):
            runs = True
        elif runs and skips:
            skips = word[:1] == "-"
        elif runs and word[:1] != "-" and "=" not in word and _can_be_a_program(word):
            yield i, ""
            found = not far and _name(word) not in _RUNNERS
        elif runs and far and (image := _IMAGE.fullmatch(word)) and image[1] in _IMAGES:
            yield i, _IMAGES[image[1]]


def _told(setting: str, depth: int) -> bool:
    """Whether *setting* (``GIT_PAGER=rm x``) holds a command that does."""
    key, _, value = setting.partition("=")
    return _HOLDS_COMMAND.fullmatch(key) is not None and _value_ends(value, depth)


def _value_ends(value: str, depth: int) -> bool:
    return bool(value) and _line_ends(value.lstrip("!"), depth + 1)


def _program_ends(name: str, rest: list[str], given: list[str], fed: bool, depth: int) -> bool:
    if name in _DELETES_OR_ENDS:
        return not (name == "kill" and rest[:1] in (["-0"], ["-l"]))
    if name in _SENDS or name.startswith("mkfs"):
        return True
    if name in ("az", "gcloud"):  # ``gcloud compute ssh box --command 'rm x'``, ``… box -- rm x``
        there = [w for before, w in zip(rest, rest[1:]) if before == "--command"]
        there += [w.partition("=")[2] for w in rest if w.startswith("--command=")]
        there += [" ".join(rest[rest.index("--") + 1 :])] if "--" in rest else []
        if _lines(rest, depth) or any(_line_ends(line, depth + 1) for line in there):
            return True
    if name in _READS:
        return _READS[name](rest)
    if name in ("nc", "ncat", "netcat"):
        return not any(_PORT_ANSWERS.fullmatch(w) for w in rest)
    if name == "sftp":
        return fed or "-b" in rest
    if name == "ssh":
        host = next(
            (
                i
                for i, w in enumerate(rest)
                if w[:1] != "-" and not (i and rest[i - 1] in _SSH_VALUE)
            ),
            len(rest),
        )
        # Input goes to the other machine, and so does a host that the shell fills in.
        if fed or "`" in rest or any(_FILLED.search(w) for w in rest[host : host + 1]):
            return True
        return _line_ends(" ".join(rest[host + 1 :]), depth + 1) or _lines(rest, depth)
    if name == "git":
        return _git_ends(rest, depth)
    if name in ("find", "fd", "fdfind"):
        return _find_ends(_calls._FIND_RUNS if name == "find" else _calls._FD_RUNS, rest, depth)
    if name == "sed":
        return any(_line_ends(m[1], depth + 1) for w in rest for m in _SED_RUNS.finditer(w))
    if name in _SHELLS:
        lines = [" ".join(rest)] if name == "eval" else []
        if any(_calls._SHELL_C.fullmatch(w) for w in rest):
            lines += [rest[i] for i in _calls._operands(rest)[0]]
            lines += [w.partition("=")[2] for w in rest if w.startswith("--") and "=" in w]
        return any(_line_ends(line, depth + 1) for line in [*lines, *given])
    if name.endswith("awk"):
        return any(_code_ends(w, depth) for w in rest if "system(" in w or "|" in w)
    if name in _calls._TAKES_CODE - _calls._WINDOWS_SHELLS:
        code = [*rest, *given]
        ran = (m[1] for c in code for m in _CLIENT_RUNS.finditer(c))
        texts = code if name == "redis-cli" else [_no_strings(c) for c in code]
        return any(_CODE_ENDS.search(c) or _sql_ends(c) for c in texts) or any(
            _line_ends(line, depth + 1) for line in ran
        )
    if _calls._INTERPRETER.fullmatch(name):
        code = [*given]
        for i, word in enumerate(rest):
            if word == "-m":
                break  # read as a program of its own
            if _calls._CODE_OPTION.fullmatch(word):
                code += rest[i : i + 2]
            elif word[:1] != "-" and not (i and rest[i - 1] in _BEFORE_CODE):
                break
        if code or name not in ("bun", "deno"):
            return any(_code_ends(c, depth) for c in code)
    if _RUNS_LINES.fullmatch(name) and _lines(rest, depth):
        return True
    if name in ("npx", "bunx", "pnpx", "uvx") and any(
        _can_be_a_program(w) for w in rest if w[:1] != "-"
    ):
        return False  # the package it runs is read as a program of its own
    if name in _calls._WINDOWS_SHELLS and any(_calls._name(w) in _DELETES_OR_ENDS for w in rest):
        return True
    if _is_a_trial(name, rest):
        return False
    if name == "kubectl":
        return _clients.kubectl_ends(rest, fed)
    if name in ("terraform", "tofu"):
        return _clients.terraform_ends(name, rest)
    if name in ("docker", "docker-compose", "podman"):
        return _clients.docker_ends(name, rest)
    if name == "helm":
        return _clients.helm_ends(rest)
    if name in _clients.CLIENTS:
        return _clients.operation_ends(name, rest)
    also = _ALSO.get(name)
    if also is not None and any(
        also.fullmatch(w) and after not in ("list", "ls") for w, after in zip(rest, [*rest[1:], ""])
    ):
        return True
    own = next((i for i, w in enumerate(rest) if w[:1] != "-"), 0)
    if name in ("bun", "pnpm", "yarn") and rest[own:] and rest[own] in _ALSO_NAMES:
        return _acts(rest[own], rest[own + 1 :])  # ``pnpm prisma db push``
    return _acts(name, rest)


def _is_a_trial(name: str, rest: list[str]) -> bool:
    """Whether ``--dry-run`` keeps the command from doing anything (``npm publish --dry-run``)."""
    words = _calls._before_dashes(rest)
    options = _clients.split(name, words)[0] if name in _clients.CLIENTS else words
    told = [w for w in options if "dry-run" in w]
    if not told or not all(map(_A_TRIAL.fullmatch, told)) or "false" in words:
        return False
    values, before = _VALUES.get(name, frozenset()), ""
    for word in words:
        if word[:1] != "-" and before not in values:
            return _TRIES.fullmatch(f"{name} {word}") is not None
        known = word in told or word in values or "=" in word or word in _TAKE_NO_VALUE
        if word[:1] == "-" and not known and _TRIES.fullmatch(f"{name} ?") is None:
            return False  # the next word could be its value, and not what it does
        before = word
    return False


def _acts(name: str, rest: list[str], verbs: "frozenset[str]" = _VERBS) -> bool:
    """Whether *name*, a program that is not read by its table (``client_operations``), is told one
    of *verbs*. What stands after a word that only reads, builds, tests or makes something is a
    name, but for a program whose words are all targets (``make build deploy``)."""
    if _clients.asks_help(rest):
        return False
    if not _FIRST.isdisjoint(rest[:1]) and name != "last":
        return True
    names = frozenset() if name in _TARGETS else _NAMES_FOLLOW
    values = _VALUES.get(name, frozenset())
    for before, word in zip(["", *rest], rest):
        if before in values:
            continue
        if word in _ALSO_NAMES.get(name, ()):
            return False
        parts = word.split(":") if name in _BY_COLON else [word]
        if not verbs.isdisjoint(parts[-1:] if name.startswith("gradle") else parts):
            return True
        # Right after an option it can be that option's value (``npm --prefix list publish``).
        if word in names and not (before[:1] == "-" and "=" not in before):
            return False
    return False


def _lines(words: list[str], depth: int) -> bool:
    return any(_line_ends(_GLUED.sub("", w), depth + 1) for w in words if " " in w)


def _page_ends(name: str, rest: list[str]) -> bool:
    """Whether ``curl`` or ``wget`` sends something: a body, a file, or what the shell fills in.
    Not when every address is on this machine, but for a ``DELETE``."""
    sends, kinds = False, _SHORT[name]
    in_address = name == "curl" and not {"-G", "--get"}.isdisjoint(rest)
    addresses: list[str] = []
    words = iter(rest)
    for word in words:
        if word[:1] != "-" or word == "-":
            addresses.append(word)
            continue
        if word[:2] == "--":
            option, glued, value = word.partition("=")
            kind = next((k for k, known in _LONG.items() if re.fullmatch(known, option)), "")
        else:  # ``-sXPOST``: the first letter that takes a value ends the option
            at = next((i for i, letter in enumerate(word) if i and letter in kinds), len(word))
            option, kind = "-" + word[at : at + 1], kinds.get(word[at : at + 1], "")
            glued = value = word[at + 1 :]
        if kind and not glued:
            value = next(words, "")
        if name + option in ("curl-X", "curl--request", "wget--method"):
            if value.upper() == "DELETE":
                return True
            sends = sends or value.upper() not in ("GET", "HEAD", "OPTIONS")
        elif kind == "sends" and in_address and (option == "-d" or option[:6] == "--data"):
            sends = sends or "@" in value or _FILLED.search(value) is not None
        elif kind == "sends":
            sends = True
        elif kind == "header":
            sends = sends or value[:1] == "@" or _FILLED.search(value) is not None
        elif kind == "goes":
            addresses.append(value)
    if addresses and all(map(_THIS_MACHINE.fullmatch, addresses)):
        return False
    return sends or any(
        _FILLED.search(a) or re.match(r"(?!https?:|file:)[\w+.-]+://", a)
        for a in addresses
        if not _THIS_MACHINE.fullmatch(a)
    )


def _bq_ends(rest: list[str]) -> bool:
    return _acts("bq", rest, frozenset({"rm", "load", "insert"})) or any(
        _SQL_ENDS.search(_no_strings(w)) for w in rest
    )


def _unit_ends(rest: list[str]) -> bool:
    """``systemctl``: ``enable --now`` starts a unit, and only the two others stop it."""
    now = "--now" in rest and not {"disable", "mask"}.isdisjoint(rest)
    for before, word in zip(["", *rest], rest):
        if word in _UNIT_VERBS:
            return True
        if word in _UNIT_NAMES_FOLLOW and before[:1] != "-":
            break
    return now


def _httpie_ends(rest: list[str]) -> bool:
    methods = {w.upper() for w in rest}
    here = any(_THIS_MACHINE.fullmatch(w) or re.match(r":\d*(?:/|\Z)", w) for w in rest)
    sends = not methods.isdisjoint(("POST", "PUT", "PATCH")) or any(
        re.match(r"[\w-]+(?:=(?!=)|:=|@)", w) for w in rest
    )
    return "DELETE" in methods or not here and (sends or _has_filled(rest))


def _has_filled(rest: list[str]) -> bool:
    return any(_FILLED.search(w) for w in rest)


#: How a program that can send something is read, where not all it does is that.
_READS: dict[str, Callable[[list[str]], bool]] = {
    "aws": _clients.aws_ends,
    "az": _clients.az_ends,
    "bq": _bq_ends,
    "gcloud": _clients.gcloud_ends,
    "gh": partial(_clients.host_ends, "gh"),
    "glab": partial(_clients.host_ends, "glab"),
    "curl": lambda rest: _page_ends("curl", rest),
    "wget": lambda rest: _page_ends("wget", rest),
    "scp": _clients.scp_ends,
    "rsync": _clients.rsync_ends,
    "rclone": _clients.rclone_ends,
    "svn": lambda rest: _acts(
        "svn", rest, frozenset("ci commit del delete import remove revert rm".split())
    ),
    "systemctl": _unit_ends,
    "vercel": _clients.site_ends,
    "crontab": lambda rest: any(re.fullmatch(r"-\w*r\w*", w) for w in rest),
    **{
        name: partial(_clients.bucket_ends, name) for name in ("azcopy", "gsutil", "s3cmd", "s5cmd")
    },
    **dict.fromkeys(("http", "https", "xh"), _httpie_ends),
    **dict.fromkeys("aria2c dig drill host lynx nslookup ping w3m whois".split(), _has_filled),
    **dict.fromkeys(
        ("invoke-webrequest", "invoke-restmethod", "iwr", "irm"),
        lambda rest: re.search(r"(?i)-(?:body|infile)\b|-method\s+(?!get|head)", " ".join(rest))
        is not None,
    ),
}


def _find_ends(runs_one: "re.Pattern[str]", rest: list[str], depth: int) -> bool:
    if "-delete" in rest:
        return True
    for i, word in enumerate(rest):
        if runs := runs_one.fullmatch(word):
            glued = [g for g in runs.groups() if g]
            words = [*glued, *rest[i + 1 :]]
            filled_in = [w.replace("{}", "$_") for w in words]  # the names of the files
            if words and any(_ends(w, [], False, depth + 1) for w in (words, filled_in)):
                return True
    return False


def _git_ends(rest: list[str], depth: int) -> bool:
    while rest and rest[0][:1] == "-":
        takes = rest[0] in _calls._GIT_BEFORE_VALUE or rest[0] == "--attr-source"
        told = rest[1] if rest[0] == "-c" and rest[1:] else ""
        key, _, value = told.partition("=")
        if _GIT_HOLDS.fullmatch(key) and _value_ends(value, depth):
            return True
        if not takes and not _calls._GIT_BEFORE.fullmatch(rest[0]):
            return True  # its value could be read as the subcommand
        rest = rest[1 + takes :]
    words = _calls._before_dashes(rest[1:])
    if not rest or words[:1] == ["--help"] or _clients.asks_help(words) or words == ["-h"]:
        return False
    does, rest = rest[0], rest[1:]
    if does in ("clean", "prune", "push", "remote", "rm", "worktree") and _clients.tries(
        _clients.split("git", words)[0], "-n", "--dry-run"
    ):
        return False
    if does == "push":
        return True
    if does == "rm":
        return "--cached" not in words
    if does == "restore":
        return {"-S", "--staged"}.isdisjoint(words) or not {"-W", "--worktree"}.isdisjoint(words)
    if does == "config":
        return any(w[:1] == "!" and _value_ends(w, depth) for w in rest)
    if (does, *rest[:1]) in (("bisect", "run"), ("submodule", "foreach")):
        runs = rest[1 + (rest[1:2] in (["--recursive"], ["--quiet"])) :]
        return bool(runs) and (_ends(runs, [], False, depth + 1) or _lines(runs, depth))
    if does in ("rebase", "submodule", "difftool", "mergetool", "clone") and _lines(rest, depth):
        return True
    if does == "checkout":
        # A branch is a ``switch`` here (``_to_branches``): what is left puts files back.
        to = [w for w in rest if w[:1] not in ("-", "$", SPAN)]
        if "--" in rest or any(map(_GIT_FORCED.fullmatch, words)):
            return True
        if any(_GIT_GOES.fullmatch(w) for w in words if w not in ("-q", "--quiet")):
            return False
        return len(to) > 1 or any(_calls._GIT_A_COMMIT.fullmatch(w) is None for w in to)
    if does not in _GIT:
        return False
    told_to = _GIT[does]
    if told_to is None:
        return True
    own = next((w for w in words if w[:1] != "-"), "")
    return any(told_to.fullmatch(w) for w in [own, *(w for w in words if w[:1] == "-")])


def _no_strings(text: str) -> str:
    """Code without the text of its strings, but where a string is run as code."""
    if _RUNS_A_STRING.search(text):
        return text
    return _QUOTED.sub(lambda m: m[0] if "" in m.groups() else "''", text)


def _sql_ends(text: str) -> bool:
    """Whether what a database is told does, by its client or by a tool."""
    return _SQL_ENDS.search(text) is not None or _CLIENT_ENDS.search(text) is not None


def _code_ends(text: str, depth: int) -> bool:
    """Whether inline code does. An import, a name in a comment or a string, or a list's own
    ``remove`` does not."""
    if _CODE_ENDS.search(_no_strings(_KILL_ZERO.sub(" ", text))) or _SQL_ENDS.search(text):
        return True
    if "psutil" in text and re.search(r"\.(?:kill|terminate)\(", text):
        return True
    if _ELSEWHERE.search(text):
        if _CODE_POSTS.search(text) or _CODE_MAY_POST.search(text):
            return True
    elif _CODE_POSTS.search(text) and not _HERE.search(text):
        return True
    if _A_CLOUD.search(text) and _CODE_CLOUD.search(text):
        return True
    if not _CODE_RUNS.search(text):
        return False
    strings = _A_STRING.finditer(_LISTED.sub(" ", text))
    return any(_line_ends(m[1] or m[2] or m[3], depth + 1) for m in strings)
