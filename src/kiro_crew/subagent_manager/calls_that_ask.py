"""Which calls of a sub-agent still ask a person while it follows the chat's approve for me.

Kiro Agent's check is a model, and no person wrote a sub-agent's task, so a task, a file or
a page can talk the check into a call nobody asked for. A call that deletes, uploads, sends
or terminates therefore keeps the card that every call of a sub-agent had before the mode
reached it. :func:`asks_a_person` tells such a call by what it runs, never by the task.

It only holds the mode's answer back, and the card comes in its place. So a wrong yes costs
one card, and the tables lean that way; a command nobody can read is a yes too. ``git``,
``gh``, ``sed``, ``awk`` and ``crontab`` are read by what is known to be harmless, and every
other form of theirs asks: one these tables miss costs a card and lets nothing through. A
wrong no leaves the call to the engine's check alone, as the chat's own calls are. What a
script file, a patch file or a program does once it runs is not read here (``bash clean.sh``,
``git apply a.patch``, ``make``).
"""

from __future__ import annotations

import json
import logging
import os
import posixpath
import re
from collections.abc import Callable, Iterable
from typing import Any

from kiro_crew.agent_sdk.kas_approve_for_me import cli_writes
from kiro_crew.program_name import windows_program_name
from kiro_crew.security import argv_rules as _argv_rules
from kiro_crew.security import shell_commands as _shell_commands
from kiro_crew.security import shell_normalizer as _shell
from kiro_crew.security.shell_outer_words import SPAN, outer_readings

logger = logging.getLogger(__name__)

#: A longer command, and one nested deeper, is not read: it asks.
MAX_COMMAND_CHARS = 32768
_MAX_NESTING = 3

#: These ask wherever they stand in a command, so ``xargs rm`` and ``sudo -u x rm`` do too.
_ASKS_ANYWHERE = frozenset(
    # Deletes.
    "rm rmdir unlink shred srm truncate rimraf trash del erase rd ri remove-item clear-content"
    " -delete --delete --remove-files --remove-source-files"
    # Ends a process or the machine.
    " kill pkill killall taskkill stop-process shutdown reboot halt poweroff"
    # Talks to another machine. A plain curl or wget does too: its address can carry data.
    " curl wget scp sftp rsync ftp lftp tftp nc ncat netcat socat telnet ssh mosh mail mailx mutt"
    " sendmail msmtp swaks rclone s3cmd s5cmd gsutil azcopy http https xh aria2c lynx w3m wscat"
    " websocat grpcurl s_client dig nslookup drill whois ping invoke-webrequest"
    " invoke-restmethod iwr irm"
    # Holds a command for later.
    " trap alias".split()
)
#: What a tool's own subcommand is called when it deletes, sends or ends something
#: (``kubectl delete``, ``npm publish``, ``terminate-instances``).
_VERBS = frozenset(
    "delete destroy terminate remove rmi uninstall purge prune drop wipe publish upload push"
    " send deploy apply stop restart down".split()
)
#: Programs whose own subcommand says what they do, so one that the shell fills in
#: (``docker $X web``) cannot be read: what each takes with a value before it, and its
#: subcommands that take one of their own (``docker compose down``).
_BY_SUBCOMMAND: dict[str, tuple[frozenset[str], frozenset[str]]] = {
    name: (frozenset(values.split()), frozenset(groups.split()))
    for names, values, groups in (
        (
            "docker docker-compose podman",
            "-H --host -c --context --config -l --log-level --url --connection --tlscacert --tlscert"
            " --tlskey -f --file -p --project-name --profile --env-file --project-directory --ansi"
            " --progress --parallel",
            "builder buildx compose config container context image manifest network plugin secret"
            " service stack swarm system trust volume",
        ),
        (
            "kubectl",
            "-n --namespace --context --cluster --user --kubeconfig -s --server --token --as"
            " --as-group --as-uid --request-timeout -v --v --cache-dir --certificate-authority"
            " --client-certificate --client-key --tls-server-name --username --password --profile",
            "auth certificate config rollout set",
        ),
        (
            "helm",
            "-n --namespace --kube-context --kubeconfig --registry-config"
            " --repository-config --repository-cache --kube-apiserver --kube-token",
            "dependency plugin registry repo",
        ),
        (
            "npm pnpm yarn bun",
            "--prefix -w --workspace --registry --userconfig --loglevel -C --dir"
            " --filter -F --cwd --env-file --config",
            "cache config dist-tag",
        ),
        (
            "systemctl launchctl",
            "-H --host -M --machine -t --type -p --property -n --lines -o"
            " --output --state --root -s --signal",
            "",
        ),
        (
            "apk apt apt-get dnf yum",
            "-o --option -c --config --config-file --repo --enablerepo"
            " --disablerepo --installroot --releasever -x --exclude --setopt",
            "",
        ),
        (
            "brew cargo gem pip pip3 snap",
            "--config -Z --color --manifest-path -C --python --proxy" " --log --cache-dir",
            "services cache",
        ),
        ("terraform tofu pulumi", "-C --cwd -s --stack --color", "state workspace stack"),
        (
            "flyctl glab heroku netlify vercel",
            "-a --app -c --config -R --repo -t --token -S --scope"
            " --cwd -A --local-config -Q --global-config --auth --site --filter",
            "",
        ),
        (
            "az gcloud",
            "--project --account --configuration --region --zone --format --verbosity"
            " --impersonate-service-account --billing-project --subscription -o --output --query",
            "",
        ),
    )
    for name in names.split()
}
#: What ``gcloud`` and ``az`` call it, after any number of groups (``gcloud compute instances``).
_CLOUD_DOES = re.compile(
    r"(?:access|activate|add|build|builds|call|cat|config|connect|copy|cp|create|describe|disable|enable"
    r"|export|get|import|invoke|info|init|list|logs?|login|ls|print|query|read|reset|restart|run|scp"
    r"|search|set|show|ssh|start|submit|tail|test|unset|update|version|wait)(?:-[a-z-]+)?"
)
#: Programs whose words name files or text, so no word of theirs is a program or a subcommand
#: (``mkdir -p build/ssh``), but for what :func:`_options_ask` reads.
_TAKES_NAMES = frozenset(
    "cd mkdir touch cp mv ln cat ls echo printf grep rg test [ [[ export set head tail less stat"
    " du file sed awk sort uniq cut tr wc tee diff cmp which chmod basename dirname realpath"
    " jq yq ruff black mypy flake8 eslint prettier tsc source .".split()
)
#: Programs that run what a list, a file or their input says, at once or later.
_RUNS_A_LIST = frozenset({"at", "batch", "parallel"})
#: More programs whose input is data. What another program does with input that is not read
#: here is not known: it may run it (``./list | make -f -``). What stands in a loop or a
#: group is read on its own, so its end counts too (``done < a.txt``).
_TAKES_INPUT = frozenset(
    "done fi esac } awk base64 bat bzip2 column comm delta expand fmt fold fzf gawk gunzip gzip hexdump iconv join"
    " mapfile mawk md5sum nl od paste patch pbcopy read rev sha1sum sha256sum shasum shuf"
    " split strings tac tar tsort xxd xmllint xz zcat zip zstd b2sum bc cksum dot envsubst gron"
    " mlr numfmt pandoc pr pv sha224sum sha384sum sha512sum ts wl-copy xclip xsel".split()
)
#: The start of a line that runs tests: its later words pick the tests (``pytest -k delete``),
#: but for an address and what :func:`_options_ask` reads.
_RUNS_TESTS = re.compile(
    r"(?:(?:npx|bunx|uvx|yarn|pnpm|(?:uv|poetry|pipenv|pdm|hatch) run|(?:npm|pnpm) exec) )?"
    r"(?:python[\d.]* (?:-[WX] \S+ |-(?:[A-VYZbdiqsuv][A-Zbdiqsuv]*|[WX][A-Zbdiqsuv]+) )*-m )?"
    r"(?:pytest|unittest|jest|vitest|mocha|rspec|phpunit) "
    r"|(?:cargo|go|deno|dotnet|swift|bazel) test "
    r"|(?:npm|pnpm|yarn|bun) (?:run )?test(?:[:-][\w:-]*)? "
)
#: Lines whose words only name programs: what one is, its version or help, and packages.
_ONLY_NAMES = re.compile(
    r"command -[vV](?: [\w.+-]+)+|type(?: -[afptP]+)*(?: [\w.+-]+)+|man(?: \d)?(?: [\w.+][\w.+-]*)+"
    r"|[\w.+-]+ (?:--version|--help)|ssh -V"
    r"|(?:apk|apt|apt-cache|apt-get|brew|bun|cargo|dnf|dpkg|gem|npm|pip3?|pnpm|yarn|yum)"
    r"(?: -[yq]+)* (?:add|i|info|install|list|outdated|policy|search|show|view|-[slL])"
    r"(?: (?:-[yqfgDESU]+|--(?:dev|global|no-cache|no-install-recommends|no-save|quiet|save-dev"
    r"|save-exact|upgrade|user|yes)|[\w@][\w@./+~^=<>\[\]*,-]*))+"
)
#: Long options whose value is a pattern, a name or a text, never a program.
_HOLDS_TEXT = frozenset(
    "-run -skip -bench -list --grep --test_filter --test"
    " --tests --testnamepattern --testpathpattern --test-name-pattern --deselect --ignore"
    " --package --features --workspace --project --message --regexp --glob --iglob --include"
    " --exclude --exclude-dir --type --format --pretty --date".split()
)
#: Long options whose value is a program: one that is not written there cannot be read.
_HOLDS_PROGRAM = frozenset(
    "-exec -toolexec --pre --hostname-bin --compress-program --use-compress-program"
    " --to-command --run_under --upload-pack --exec --extcmd --open-files-in-pager".split()
)
#: The options of ``sed`` that are known, and what one holds: a script, or a file of one.
_SED_OPTION = re.compile(
    r"-[nErsuzb]+|-[nErsuzb]*i.*|--in-place=.*|--(?:quiet|silent|regexp-extended|in-place|separate"
    r"|unbuffered|null-data|zero-terminated|binary|posix|debug|sandbox|follow-symlinks)"
    r"|(?:-[nErsuzb]*e|--expression(?:=|$))(?P<script>.*)"
    r"|(?:-[nErsuzb]*f|--file(?:=|$))(?P<file>.*)",
    re.DOTALL,
)
#: The parts of a ``sed`` script: a text to the end of its line (a ``\\`` there takes the next
#: line in too), a pattern and a replacement to their end mark. Whether a mark inside ``[...]``
#: ends the pattern depends on the ``sed``, so a set that holds one is not read.
_SED_TEXT = r"(?:\\[\s\S]|[^\\\n])*(?=\n|$)"
_SED_MARK = r"(?P<m>[/|#,:;@!%+=~_])"
_SED_SET = (
    r"\[(?:\^?\]|\^(?!\])|(?![\]^]))"
    r"(?:\[:\w+:\]|\\[^\]\n]|\\(?=\])|(?!(?P=m))(?:[^\]\\\n\[]|\[(?![:.=])))*\]"
)
_SED_PATTERN = rf"(?:(?!(?P=m))(?:\\.|[^\\\n\[]|{_SED_SET}))*(?P=m)"
_SED_INTO = r"(?:(?!(?P=m))(?:\\[\s\S]|[^\\\n]))*(?P=m)"
#: The steps of a ``sed`` script that run nothing. The ``e`` command and the ``e`` flag of
#: ``s`` run a line of the text or the command after them (``1e rm x``, ``s/a/b/e``): no step.
_SED_STEPS = [
    re.compile(step)
    for step in (
        r"[\s\d;{}!,$~+=dDgGhHnNpPxzFlqQIM]|[btT:][^\S\n]*[\w.-]*(?=[\s;}]|$)",
        rf"[aic]{_SED_TEXT}",
        r"[rRwW#][^\n]*",
        rf"(?:(?=/)|\\){_SED_MARK}{_SED_PATTERN}",
        rf"s{_SED_MARK}{_SED_PATTERN}{_SED_INTO}[gpiImM\d]*(?:w[^\n]*)?",
        rf"y{_SED_MARK}(?:{_SED_INTO}){{2}}",
    )
]
#: Where a path to a program ends. Another path that ends in a program's name is a file.
_PROGRAM_FOLDERS = frozenset({"bin", "sbin", ".bin"})
#: What ``find`` and ``fd`` run a command after; ``fd`` also takes its start in the same word.
_FIND_RUNS = re.compile(r"-(?:exec|execdir|ok|okdir)")
_FD_RUNS = re.compile(r"-[a-zA-Z\d]*?[xX](?P<a>.*)|--exec(?:-batch)?(?:=(?P<b>.*))?", re.DOTALL)

#: What ``git`` takes before its subcommand: with its value in the next word, and alone.
_GIT_BEFORE_VALUE = frozenset("-C -c --git-dir --work-tree --namespace".split())
_GIT_BEFORE = re.compile(
    r"-[pPvh]|--(?:paginate|no-pager|no-optional-locks|no-replace-objects|bare|version|help"
    r"|literal-pathspecs|(?:git-dir|work-tree|namespace)=.*)"
)


def _options(short: str, long: str) -> str:
    """The options a form of ``git`` may have: *short* ones, and *long* ones by name."""
    names = "|".join(long.split())
    return rf"{short}|--(?:no-)?(?:{names})" if names else short


#: Options of ``fetch`` and ``pull`` that take no value: the word after one is the repository,
#: and a later ``main:main`` names branches.
_GIT_FLAG = _options(
    r"-[46aknqtuv]+",
    "all append atomic autostash dry-run edit ff ff-only multiple progress quiet rebase"
    " recurse-submodules set-upstream squash tags unshallow verbose",
)
_GIT_GETS = (
    _GIT_FLAG + "|" + _options(r"-[jsSX].*", "deepen depth filter jobs shallow-since strategy")
)
#: The subcommands that only print, and their options: none of the short ones deletes, sends
#: or runs a thing (the pager of ``grep -O`` is read below). ``--output``, which writes a file,
#: is not here.
_GIT_PRINTS = (
    "annotate blame cat-file check-attr check-ignore cherry count-objects describe diff diff-files"
    " diff-index diff-tree for-each-ref fsck grep hash-object help log ls-files ls-tree merge-base name-rev"
    " range-diff reflog rev-list rev-parse shortlog show show-branch show-ref status var"
    " verify-commit verify-tag version whatchanged"
).split() + ["reflog exists", "reflog list", "reflog show", "stash list", "stash show"]
_GIT_PRINT_OPTIONS = _options(
    r"-[^-].*|--no-[a-z-]+",
    "abbrev abbrev-commit abbrev-ref absolute-git-dir after after-context ahead-behind all"
    " all-match always ancestry-path anchored and annotate-stdin author author-date-order"
    " basic-regexp batch batch-check before before-context binary boundary branch branches break"
    " break-rewrites cached candidates cc check cherry cherry-mark cherry-pick children color"
    " color-by-age color-lines color-moved color-moved-ws color-words column committer"
    " compact-summary contains context count cumulative current dangling date date-order"
    " decorate decorate-refs deduplicate default deleted dense dereference diff-algorithm"
    " diff-filter diff-merges directory dirstat dirty dst-prefix email encoding eol"
    " error-unmatch exact-match exclude exclude-from exclude-standard exists exit-code"
    " extended-regexp files-with-matches files-without-match find-copies find-copies-harder"
    " find-object find-renames first-parent fixed-strings follow fork-point format full"
    " full-diff full-history full-index full-name full-tree function-context git-common-dir"
    " git-dir git-path glob graph grep grep-reflog group hash head heading heads histogram"
    " human-readable ignore-all-space ignore-blank-lines ignore-case ignore-cr-at-eol"
    " ignore-matching-lines ignore-missing ignore-rev ignore-revs-file ignore-space-at-eol"
    " ignore-space-change ignore-submodules ignored indent-heuristic independent index"
    " inter-hunk-context invert-grep invert-match is-ancestor is-bare-repository"
    " is-inside-git-dir is-inside-work-tree is-shallow-repository left-only left-right"
    " line-number line-porcelain line-prefix list long match max-count max-depth max-parents"
    " merge-base merged merges min-parents minimal modified name name-only name-status not notes"
    " null numbered numstat object-only objects octopus oneline only-matching or others parents"
    " patch patch-with-stat path path-format patience perl-regexp pickaxe-all pickaxe-regex"
    " points-at porcelain prefix pretty progress quiet raw recurse-submodules recursive refs"
    " regexp-ignore-case relative relative-date remerge-diff remotes reverse right-only root"
    " short shortstat show-cdup show-email show-function show-name show-notes show-number"
    " show-prefix show-pulls show-signature show-stash show-superproject-working-tree"
    " show-toplevel simplify-by-decoration simplify-merges since skip sort source sparse sq"
    " src-prefix stage staged stat stat-count stat-width stdin submodule summary symbolic"
    " symbolic-full-name tags text threads topo-order unified unmerged until untracked"
    " untracked-files verbose verify version walk-reflogs with-tree word-diff word-diff-regex"
    " word-regexp ws-error-highlight",
)
_GIT_PICKS = _options(
    r"-[enrsx]*(?:[mSX].*)?",
    "abort allow-empty allow-empty-message cleanup commit continue edit empty ff gpg-sign"
    " keep-redundant-commits mainline quit reference rerere-autoupdate signoff skip strategy"
    " strategy-option",
)
_GIT_STASHES = _options(
    r"-[akpqSu]*(?:m.*)?", "all include-untracked keep-index message patch quiet staged"
)
_GIT_CONFIGS = _options(
    r"-[lz]|-f.*",
    "add all bool default file fixed-value get get-all get-regexp get-urlmatch global includes int"
    " list local name-only null path replace-all show-names show-origin show-scope system type"
    " value worktree",
)
_GIT_SUBTREES = _options(
    r"-[bmP].*", "annotate branch ignore-joins message onto prefix rejoin squash"
)
_GIT_LFS = _options(r"-[adhlnsIX]", "all exclude include json local long name-only recent size")
#: The options belong to the command that stands there, which is read as one.
_GIT_ANY = r".*"
#: What ``git`` does without a card: a subcommand, by its own one where it has those, and the
#: options it may have. Everything else asks: what deletes or sends, an option that may
#: (``branch -D``, ``fetch --server-option``), one that is not listed, and an alias, which
#: nobody can read here.
_GIT_QUIET = {
    **dict.fromkeys(_GIT_PRINTS, _GIT_PRINT_OPTIONS),
    **dict.fromkeys(("cherry-pick", "revert"), _GIT_PICKS),
    **dict.fromkeys(("stash", "stash push", "stash save"), _GIT_STASHES),
    **dict.fromkeys(("stash apply", "stash branch", "stash pop"), _options("-q", "index quiet")),
    **dict.fromkeys(("config", "config get", "config list", "config set"), _GIT_CONFIGS),
    **dict.fromkeys(("bisect run", "submodule foreach"), _GIT_ANY),
    **{"bisect " + own: "-" for own in "bad good log new old replay reset skip terms".split()},
    **{"lfs " + own: _GIT_LFS for own in "env fetch ls-files pull status track version".split()},
    **{"subtree " + own: _GIT_SUBTREES for own in "add merge pull split".split()},
    "add": _options(
        r"-[ADNefinpuv]*",
        "all chmod dry-run edit force ignore-errors ignore-missing intent-to-add interactive patch"
        " pathspec-from-file refresh renormalize sparse update verbose",
    ),
    "am": _options(
        r"-[3ikmqsu]*(?:[CpS].*)?",
        "3way abort continue directory exclude gpg-sign ignore-space-change ignore-whitespace"
        " include keep keep-cr message-id quiet quit reject resolved scissors show-current-patch"
        " signoff skip whitespace",
    ),
    "apply": _options(
        r"-[3NRqvz]*(?:[Cp].*)?",
        "3way allow-empty apply binary cached check directory exclude ignore-space-change"
        " ignore-whitespace include index intent-to-add numstat quiet recount reject reverse stat"
        " summary unidiff-zero verbose whitespace",
    ),
    "archive": _options(r"-[lv\d]*(?:o.*)?", "format list output prefix verbose"),
    "bisect start": _options("-", "checkout first-parent term-bad term-good term-new term-old"),
    "branch": _options(
        r"-[acilmqrtv]*(?:u.*)?",
        "abbrev all color column contains copy format ignore-case list merged move points-at quiet"
        " remotes set-upstream-to show-current sort track verbose",
    ),
    "bundle create": _options("-q", "all branches progress quiet since tags"),
    "bundle list-heads": "-",
    "bundle verify": _options("-q", "quiet"),
    # To a new branch, or to what :data:`_GIT_A_COMMIT` names.
    "checkout": _options(r"-[bqt]+|-", "detach quiet track"),
    "clone": _options(
        r"-[46lnqsv]*(?:[bjo].*)?",
        "bare branch checkout depth filter hardlinks jobs local mirror origin progress quiet"
        " recurse-submodules recursive reference shallow-since shallow-submodules shared"
        " single-branch sparse tags verbose",
    ),
    "commit": _options(
        r"-[aeinopqsvz]*(?:[CFScmtu].*)?",
        "all allow-empty allow-empty-message amend author branch cleanup date dry-run edit file"
        " fixup gpg-sign include interactive long message null only patch pathspec-from-file"
        " porcelain quiet reedit-message reset-author reuse-message short signoff squash status"
        " template trailer untracked-files verbose verify",
    ),
    "difftool": _options(
        r"-[dgy]*(?:t.*)?", "cached dir-diff gui prompt staged symlinks tool tool-help"
    ),
    "fetch": _GIT_GETS,
    "format-patch": _options(
        r"-\d+|-[kNnqs]*(?:[ov].*)?",
        "attach base binary cover-letter from inline keep-subject notes numbered numbered-files"
        " output-directory patch quiet range-diff reroll-count rfc root signature signoff"
        " start-number stat stdout subject-prefix suffix thread zero-commit",
    ),
    "init": _options(r"-q?(?:b.*)?", "bare initial-branch object-format quiet shared"),
    "ls-remote": _options(
        r"-[bhqt]*", "branches exit-code get-url heads quiet refs sort symref tags"
    ),
    "merge": _options(
        r"-[enqv]*(?:[FSXms].*)?",
        "abort allow-unrelated-histories autostash cleanup commit continue edit ff ff-only file"
        " gpg-sign into-name log message progress quiet quit signoff squash stat strategy"
        " strategy-option summary verbose verify verify-signatures",
    ),
    "mergetool": _options(r"-[gy]*(?:t.*)?", "gui prompt tool tool-help"),
    "mv": _options(r"-[knv]*", "dry-run verbose"),
    "pull": _GIT_GETS,
    "rebase": _options(
        r"-[fikmnqrv]*(?:[CSXsx].*)?",
        "abort apply autosquash autostash committer-date-is-author-date continue edit-todo empty"
        " exec ff force-rebase fork-point gpg-sign ignore-date ignore-whitespace interactive"
        " keep-base keep-empty merge onto quiet quit reapply-cherry-picks rebase-merges"
        " reschedule-failed-exec root show-current-patch signoff skip stat strategy"
        " strategy-option update-refs verbose verify whitespace",
    ),
    "remote": _options(r"-v", "verbose"),
    "remote add": _options(r"-f?(?:[mt].*)?", "tags"),
    "remote get-url": _options("-", "all push"),
    "remote rename": _options("-", "progress"),
    "remote show": r"-n",
    "reset": _options(r"-[Npq]+", "intent-to-add mixed patch quiet soft"),
    # Only ``--staged``: without it a file is put back.
    "restore": _options(r"-[Sq]+", "quiet source staged"),
    "submodule": _options("-q", "quiet"),
    "submodule add": _options(r"-b.*", "branch depth name quiet"),
    "submodule init": "-",
    "submodule status": _options("-", "cached recursive"),
    "submodule summary": _options(r"-n.*", "cached files summary-limit"),
    "submodule sync": _options("-", "recursive"),
    "submodule update": _options(
        r"-N|-j.*", "depth fetch init jobs merge progress rebase recursive remote"
    ),
    "switch": _options(r"-[cdqt]*", "create detach guess quiet track"),
    "symbolic-ref": _options("-q", "quiet short"),
    "tag": _options(
        r"-[ailnsv\d]*(?:[Fmu].*)?",
        "annotate column contains file format ignore-case list local-user merged message points-at"
        " sign sort verify",
    ),
    "worktree add": _options(
        r"-[dq]*(?:b.*)?", "checkout detach guess-remote lock orphan quiet reason track"
    ),
    **{
        "worktree " + own: _options(r"-[vz]*", "expire porcelain reason verbose")
        for own in "list lock repair unlock".split()
    },
}
#: What is a commit for sure. Any other ``git checkout x``, ``main`` too, puts back a file or a
#: folder named ``x`` where no branch has that name: :func:`_as_switches` looks for one.
_GIT_A_COMMIT = re.compile(r"-|@|HEAD(?:[~^]\d*)*")
#: ``git checkout x`` as a command of its own, for an ``x`` that can name a branch and with
#: nothing after it. Git lets no branch be called ``x/../a``, ``a//b`` or ``a/.b``.
_GIT_CHECKOUT = re.compile(
    r"(?m)(?P<before>(?:^|[;&|(])\s*git (?:-C \S+ )?)checkout"
    r"(?P<after> (?:-q |--quiet )?(?P<name>\w[\w@+-]*(?:[./][\w@+-]+)*)"
    r"(?=(?:\s+\d?>\S+)*\s*(?:$|[;&|)])))"
)
_GOES_TO = re.compile(
    r"(?<![\w./-])(?:(?:cd|pushd|popd)\b|-C\s)[^\S\n]*(\"[^\"]*\"|'[^']*'|[^\s;&|)]*)"
)
#: Subcommands with one of their own after them (``git stash drop``).
_GIT_OWN = frozenset(key.partition(" ")[0] for key in _GIT_QUIET if " " in key)
#: Those that take options before it (``git remote -v prune origin``). The others refuse one.
_GIT_FLAGS_FIRST = ("remote", "submodule")
#: An option that ends in one that takes no value, for ``git`` and for a search (``-rn``).
_NO_VALUE = re.compile(r"-[a-zA-Z]*[ailnqvw]")
#: Subcommands that take the address of a repository. Git reads ``host:path`` as one on
#: another machine, with or without a user; elsewhere it is a file of a commit (``HEAD:a``).
_GIT_TALKS = frozenset("clone fetch lfs ls-remote pull remote submodule subtree".split())
_GIT_HOST = re.compile(r"(?!file:)[^\s/:]+:")
#: A setting that says where a remote is (``remote.origin.url``, ``url.x.insteadOf``).
_GIT_WHERE = re.compile(r"(?i)\S*\.(?:push)?(?:url|insteadof)(?:=(.+))?")
#: Short options that hold a program in the same word (``grep -Oless``).
_GIT_GLUED = ("-O", "-x", "-u")
#: Subcommands that can run a command given in their words, or keep one for later.
_GIT_RUNS = frozenset("bisect clone config difftool mergetool rebase submodule".split())

#: What of ``gh`` only reads, or writes files here: a command, a verb of any command, and the
#: clones (``gh label clone`` writes labels). ``gh api`` is read by its method.
_GH_COMMANDS = frozenset("browse completion help search status version".split())
_GH_VERBS = frozenset(
    "check checks diff download field-list get item-list list logs ls preview read-dir read-file"
    " search status verify verify-asset view watch".split()
)
_GH_CLONES = frozenset({("gist", "clone"), ("repo", "clone")})
#: Commands that stand under another one (``gh repo deploy-key list``).
_GH_NESTED = frozenset("artifact autolink deploy-key gitignore license".split())

#: A word that is an address on another machine, also as an option's value
#: (``--registry=https://x``, ``git@host:x``), a command git talks to (``ext::sh -c x``) or a
#: script in an address (``deno run data:text/javascript,x``).
_ADDRESS = re.compile(
    r"(?i)(?:[^\s:/]*[=+])?(?:(?:https?|ftps?|sftp|wss?|ssh|git|rsync)://|ext::|data:[\w.+-]+/)"
    r"|[^\s/:@=]+@(?!sha\d+:)[^\s/:@{]+:[^\s:]"
)

_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh", "fish"})
_SHELL_C = re.compile(r"-[a-zA-Z]*[cC][a-zA-Z]*|--(?:init-)?command(?:=.*)?", re.DOTALL)
_SHELL_STDIN = re.compile(r"-[a-zA-Z]*s[a-zA-Z]*")
#: A file that is the command's own input.
_ITS_INPUT = re.compile(r"-|[./]*/(?:dev/(?:stdin|fd/|tty)|proc/(?:self|\d+)/).*")
#: Programs that run a file, or the code after one of the :data:`_CODE_OPTION` options.
_INTERPRETER = re.compile(
    r"(?:python|pypy)[\d.]*|node|deno|bun|ruby|perl|php|osascript|lua|rscript"
)
_CODE_OPTION = re.compile(r"-[A-Za-z]*[ceEpr].*|--(?:eval|print)\b.*|eval", re.DOTALL)
#: One of those with nothing after it in its word: the code is the next word.
_CODE_ALONE = re.compile(r"-[A-Za-z]*[ceEpr]|--(?:eval|print)|eval")
#: Words before a program that say it runs: behind another word its name can be the name of a
#: process, a service or a package (``ps -C python3``, ``docker compose logs node``).
_RUNS_NEXT = frozenset({"exec", "run", "watch"})
#: Programs whose plain arguments are code.
_TAKES_CODE = frozenset(
    "awk gawk mawk cmd powershell pwsh psql mysql mariadb sqlite3 mongosh mongo redis-cli".split()
)
_WINDOWS_SHELLS = frozenset({"cmd", "powershell", "pwsh"})
#: Those that take code only after an option, and those whose first plain word is a database.
_CODE_BY_OPTION = frozenset("psql mysql mariadb mongosh mongo".split())
_DATABASE_FIRST = frozenset({"sqlite3"})
#: Their options that say where a database is or how to print: no value of one is code.
_CLIENT_WHERE = (
    r"-[dDFhnpPSuU]|--(?:dbname|host|port|user|username|database|socket|field-separator)"
    r"|-(?:separator|nullvalue|newline)"
)
_CLIENT_WORD = re.compile(
    r"-[dDFhnpPSuU].+|--(?:dbname|host|port|user|username|database|socket)=.*"
)
_CLIENT_FLAG = re.compile(
    r"-[AbBENqstwWxX01]+|--(?:batch|csv|json|no-align|no-psqlrc|quiet|raw|readonly|silent"
    r"|skip-column-names|table|tuples-only)"
    r"|-(?:bail|batch|box|column|csv|header|json|line|list|markdown|noheader|readonly|safe|table)"
)
#: What a client starts a program with (``\\! x``, ``.shell x``, ``\\g | x``), but for the two
#: forms :func:`_client_runs` reads.
_CLIENT_RUNS = re.compile(
    r"(?im)\\!|\\(?:g|gx|o|out|w|write)\s*\||\\setenv\b|\bedit\s*\("
    r"|^[^\S\n]*(?:(?:pager|\\P)\s|\.(?:sh(?:e(?:ll?)?)?|sy\w*)\s|\.(?:ex|im|o|r)\w*\s[^\n]*\|)"
)
#: The options of ``awk`` that are known, and what one holds: a program, or a file of one.
_AWK_OPTION = re.compile(
    r"-[bcghkMnNOPrsStV]+|--(?:bignum|characters-as-bytes|csv|help|non-decimal-data|optimize"
    r"|posix|re-interval|sandbox|traditional|version)"
    r"|(?:-[Fv]|--(?:field-separator|assign)(?:=|$))(?P<value>.*)"
    r"|(?:-e|--source(?:=|$))(?P<code>.*)"
    r"|(?:-[fE]|--(?:file|exec)(?:=|$))(?P<file>.*)"
    r"|(?:-i|--include(?:=|$))(?P<library>.*)",
    re.DOTALL,
)
_AWK_TELLS = frozenset("-h -V --help --version".split())
#: The parts of an ``awk`` program. A pattern stands only where no value came before it: a
#: ``/`` after one divides. As in ``sed``, a set that holds the end mark is not read.
_AWK_PART = re.compile(
    r"\"(?:\\[\s\S]|[^\"\\\n])*\"|#[^\n]*|\\\r?\n|[^\S\n]+|[\w.]+|\|\||\+\+|--|[\s\S]"
)
_AWK_PATTERN = re.compile(
    r"/(?:\\.|[^/\\\n\[]"
    r"|\[(?:\^(?:\]|\\.|[^/\]\\\n])|\]|\\.|[^/\]\\\n^])(?:\\.|[^/\]\\\n])*\])*/"
)
#: Words of ``awk`` that no value ends with.
_AWK_KEYWORDS = frozenset("case do else exit getline in print printf return".split())

#: How a program only checks the patch in its input, and what deletes a file in one: a patch
#: to ``/dev/null``, a file dated 1970, the older forms, and one applied in reverse.
_PATCH_CHECKS = frozenset("--check --dry-run --numstat --stat --summary".split())
_PATCH_OPTION = re.compile(r"-[a-zA-Z\d]*[ReE].*|--(?:rev|rem).*|--ed?", re.DOTALL)
_PATCH_FORM = re.compile(r"(?m)^(?:\+\+\+ |diff --git )")
_PATCH_DELETES = re.compile(
    r"(?m)^(?:\+\+\+ \"?/dev/null|deleted file|\*\*\* |(?:\+\+\+|---) .*\b19(?:69|70)-)"
)
#: What inline code is called when it deletes, sends, ends something or starts a program.
#: ``delete_object`` and ``deleteObject`` count, ``deleted`` does not.
_CODE_ASKS = re.compile(
    r"(?i)(?<![a-z])(?:rm|rmdir|rmtree|rmsync|rmdirsync|unlink|unlinksync|removedirs|remove"
    r"|remove-item|delete|del|erase|rd|destroy|drop|truncate|flushall|flushdb|terminate|kill"
    r"|killpg|send|sendmail|sendto|sendall|upload|post|put|patch|push|publish|request|requests"
    r"|urlopen|urllib|httpx|aiohttp|https?|socket|fetch|axios|smtplib|ftplib|paramiko|boto3"
    r"|system|popen|subprocess|child_process|exec|exec[lv]p?e?|execsync|spawn|spawn[lv]p?e?|spawnsync|eval"
    r"|__import__|importlib|getattr|base64)(?![a-z])|(?<![a-z])(?:delete|remove|send|upload)(?-i:(?=[A-Z_]))"
    r"|(?<![a-z])drop(?-i:(?=[A-Z]))"
    r"|[\"'](?:/[\w/]*/)?(?:ba|z|da|k)?sh\b"
)

#: Uses of those words that only read or change what the program holds in memory. An import
#: of one counts where its name is used.
_CODE_IN_MEMORY = re.compile(
    r"\bdel\s+(?=[A-Za-z_])|\bplatform\.system\(\)|\burllib\.parse\b|\bimportlib\.metadata\b"
    r"|\bfrom http import HTTPStatus\b|\bbase64\.b64encode\(|\bgetattr(?=\([\w.]+, ?[\"']\w+[\"'] ?[,)])"
    r"|\.drop\((?=(?:columns|index|labels)=|\[)|\.drop_duplicates\(|\brequests\.__version__"
    r"|\bimport (?:base64|boto3|httpx|requests|socket|subprocess)\b(?=[^\S\n]*(?:[;\n]|$))"
    r"|\bversion\([\"'][\w-]+[\"']\)"
)
_CODE_LIST_PUSH = re.compile(r"\.push(?=[ (])|\bpush(?= ?[@(])")
_CODE_PUSHES_OUT = re.compile(r"(?i)docker|git|image|podman|registry|remote|repo")
#: The name of a table in SQL (``from requests``), but for a function's.
_SQL_TABLE = re.compile(r"(?i)\b(?:from|into|join|table|update)\s+[\w.\"`]+(?![\w.\"`]|\s*\()")
_SQL_CLIENTS = frozenset("psql mysql mariadb sqlite3".split())

#: What starts a program in ``perl``, ``ruby`` and ``php`` alone.
_QUOTED_RUNS = re.compile(r"`|(?<!\w)(?:qx|%x)\W|\bopen\b[^;\n]{0,200}\|")

#: Kinds of a call that names no tool and only reads, searches or edits.
_QUIET_KINDS = frozenset({"read", "search", "fetch", "edit", "think"})
#: The words of an MCP tool's own name. It follows the mode only with one of the first set
#: and none of the second: its name is all that says what it does.
_NAME_WORD = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+")
_READS = frozenset(
    "get list read search find query describe show view fetch lookup recall status inspect".split()
)
_ACTS = frozenset(
    "add approve archive call cancel click close comment create delete deploy destroy drop edit"
    " exec execute forward insert invite invoke kill mark merge move post publish push put remove"
    " reply reset restart revoke run save send set share start stop submit terminate transfer type"
    " update upload write".split()
)


#: What the shell fills in, outside single quotes.
_FILLS = ("`", _shell_commands.SUBST)
#: What follows a ``$`` that the shell fills in; before anything else it is a ``$``.
_FILLED_NEXT = re.compile(r"[\w{(@*#?$!-]")
#: A part of a here-document that the shell fills in, in the group; a ``\\`` keeps the next
#: character as it is.
_FILLED_BODY = re.compile(r"\\[\s\S]|(`|\$[\w{(@*#?$!-])")
_ESCAPED_BODY = re.compile(r"\\([$`\\])|\\\n")
#: A redirect of input that is no here-document.
_A_FILE_IN = re.compile(r"(?<!<)<(?!<)|<<<")


class _Filled(str):
    """A word the shell fills in (``"$X"``): what it holds then is not written there."""


class _Span(str):
    """A word with a part that is read on its own (``$(pwd)/a``), which stands in it as ``_``."""


def _as_word(word: str) -> str:
    return _Span(word.replace(SPAN, "_")) if SPAN in word else word


class _Given(_Filled):
    """A word that holds what ``xargs`` reads (``xargs -I{} sh {}``)."""


def asks_a_person(event: Any, runs_in: str = "") -> bool:
    """Whether *event* keeps its card, for a sub-agent that runs in the folder *runs_in*. Reads
    the call, and looks for a file that ``git checkout x`` may name, off the event loop. A
    call it fails to read asks."""
    try:
        return _asks(event, runs_in)
    except Exception:
        logger.warning("could not read a sub-agent's call; it asks", exc_info=True)
        return True


def _asks(event: Any, runs_in: str) -> bool:
    server = str(getattr(event, "mcp_server_name", "") or "")
    tool = str(getattr(event, "tool_name", "") or getattr(event, "harness_tool_id", "") or "")
    if server:
        words = {w.lower() for w in _NAME_WORD.findall(tool.rsplit("/", 1)[-1])}
        return not words & _READS or bool(words & _ACTS)
    from kiro_crew.security.soft_confirm import event_command

    command = event_command(event)
    if command:
        return command_asks(command, _folder(event, runs_in))
    kind = str(getattr(event, "tool_kind", "") or "")
    if kind == "delete" or tool == "delete_file" or getattr(event, "is_shell", False):
        return True
    return not tool and kind not in _QUIET_KINDS


def _folder(event: Any, runs_in: str) -> str:
    """The folder the command of *event* runs in: the one the call names, or *runs_in*. Empty
    when the call cannot be read."""
    call = getattr(event, "raw_tool_params", None)
    if not isinstance(call, dict):
        try:
            call = json.loads(getattr(event, "tool_input", ""))
        except (TypeError, ValueError):
            return ""
    named = (call.get("cwd") or "") if isinstance(call, dict) else None
    return os.path.join(runs_in, named) if isinstance(named, str) else ""


def _as_switches(command: str, folder: str) -> str:
    """*command*, run in *folder*, with ``git checkout x`` written as ``git switch x`` where no
    file or folder is named ``x``: git has nothing to put back then, so ``x`` is a branch. A
    line that moves files can put one there first."""
    if "checkout" not in command or re.search(r"\bmv\b", command):
        return command
    if not (os.path.isabs(folder) and os.path.isdir(folder)):
        return command
    places = {folder}
    for target in _GOES_TO.findall(command):
        plain = target.strip("\"'")
        moved = [os.path.join(p, os.path.expanduser(plain)) for p in places]
        # Behind a link the shell and git take ``..`` to different folders.
        there = {*map(os.path.normpath, moved), *map(os.path.realpath, moved)}
        if len(places) > 8 or not re.fullmatch(r"[\w./~@+ -]+", plain) or plain == "-":
            return command
        if not any(map(os.path.isdir, there)):
            return command
        places |= there
    return _GIT_CHECKOUT.sub(
        lambda m: (
            m[0]
            if any(os.path.lexists(os.path.join(p, m["name"])) for p in places)
            else f"{m['before']}switch{m['after']}"
        ),
        command,
    )


def command_asks(command: str, folder: str = "") -> bool:
    """Whether the shell line *command*, run in *folder*, deletes, uploads, sends or ends
    something, or cannot be read. A line one of the shipped deny rules or cloud confirm rows
    names asks too, whether the owner turned that rule on or not."""
    from kiro_crew.security import would_deny
    from kiro_crew.security.readonly_bash import is_read_only_bash
    from kiro_crew.security.soft_confirm import matching_rows

    if len(command) > MAX_COMMAND_CHARS:
        return True
    if would_deny(command) or matching_rows(command):
        return True
    return not is_read_only_bash(command) and _line_asks(command, 0, folder)


def _line_asks(line: str, depth: int, folder: str = "") -> bool:
    """Whether the shell line *line* does, read as it is and with each word that the shell fills
    in kept in its command (``git -C $(pwd) status``)."""
    if depth > _MAX_NESTING:
        return True
    here = _PWD.sub(".", _folded(line))
    filled = outer_readings(here)
    if filled is None:
        return True
    readings = dict.fromkeys((line, here, *filled))
    return any(_reading_asks(_folded(_as_switches(r, folder)), depth) for r in readings)


#: The folder a line runs in, as the shell writes it.
_PWD = re.compile(r"\$\(pwd\)|`pwd`")


def _folded(line: str) -> str:
    return _shell._fold_line_continuations(line) if "\\\n" in line else line


def _reading_asks(text: str, depth: int) -> bool:
    piped = False
    for cmd in _shell_commands.read_commands(text, heredocs=True):
        words: list[str] = []
        for word in cmd.argv:
            filled = _shell_fills(word)
            read = _shell._shell_tokens(text[word.start : word.end])
            words += map(_Filled if filled else _as_word, read)
        stdin = [
            doc.body if doc.quoted else _ESCAPED_BODY.sub(r"\1", doc.body) for doc in cmd.heredocs
        ]
        # Input that is not read here: a pipe, ``< a.sh``, ``<<< 'x'``, ``<(x)``, and a body
        # that the shell fills in.
        fed = (
            piped
            or any(
                _A_FILE_IN.search(text[w.start : w.end])
                and text[w.start : (to or w).end].split("<")[-1].strip() != "/dev/null"
                for w, to in cmd.redirects
            )
            or any(
                not doc.quoted and any(m[1] for m in _FILLED_BODY.finditer(doc.body))
                for doc in cmd.heredocs
            )
        )
        if words == ["*"] and cmd.separator == ")" and "esac" in text:
            words = []  # the last pattern of a ``case``
        if words and _command_asks(words, stdin, fed, depth):
            return True
        if words or cmd.separator == "|":  # ``|&`` reads as a pipe and an empty command
            piped = cmd.separator == "|"
    return False


def _shell_fills(word: Any) -> bool:
    """Whether the shell fills in a part of *word* (``"$X"``); ``"/x$/p"`` has none."""
    chars = [(step.text, step.state) for step in word.steps if step.state != 1]
    return any(
        text in _FILLS
        or (text == "$" and (_FILLED_NEXT.match(after) or (not state and after in ("'", '"'))))
        for (text, state), (after, _) in zip(chars, [*chars[1:], ("", 0)])
    )


def _name(word: str) -> str:
    return windows_program_name(_shell._program_basename(word)).lower()


def _command_asks(words: list[str], stdin: list[str], fed: bool, depth: int) -> bool:
    if words[0] in ("case", "for"):
        return False  # what it runs is read on its own (``for t in gh jq``)
    at = _argv_rules._program_index(words)
    # ``env '-Sx y'`` names no program of its own.
    program = "" if at is None else words[at]
    # ``$CMD x``, ``/bin/r?`` or ``xargs -I{} {}``: which program runs is not written there.
    if program not in ("[", "[[") and (
        set(program.rsplit("/", 1)[-1]) & set("$`*?[%") or "{}" in program
    ):
        return True
    name, rest = _name(program), [] if at is None else words[at + 1 :]
    if _only_names(words, at, fed or bool(stdin)):
        return False
    if name in _RUNS_A_LIST:
        return True
    has_code = name in _TAKES_CODE or _INTERPRETER.fullmatch(name) is not None
    if at is not None and "xargs" in map(_name, words[:at]):
        # ``xargs git``, ``xargs awk -F:`` and ``xargs -I X X``: its input says what to do.
        mark = _xargs_mark(words[:at])
        if mark and mark in program or name in _JUDGES and not rest:
            return True
        words = [_Given(w) if mark and mark in w else w for w in words]
        rest = words[at + 1 :]
    # What the program is told to run, also through its environment (``GIT_PAGER='rm x' git log``).
    settings = words[:at] + (rest if name == "export" else [])
    if any(_value_asks(w.partition("=")[2], depth) for w in settings if "=" in w):
        return True
    # After a wrapper's option the program may stand elsewhere (``systemd-run -M cat rm x``),
    # so only a program that is one for sure says what its words are.
    sure = at is not None and not any(w.startswith("-") for w in words[:at])
    if sure and name in ("echo", "printf"):
        return False
    runs_tests = _RUNS_TESTS.match(" ".join([name, *rest[:7], ""])) is not None
    # ``rg -- --pre=rm``: a program that takes names reads no option after ``--``.
    options = _before_dashes(rest) if sure and name in _TAKES_NAMES else rest
    if name not in ("gh", "aws") and _options_ask(options, depth, runs_tests):
        return True
    if at is not None and sure:
        if name == "sed" and (fed or stdin) and _sed_scripts(rest)[1]:
            return True  # ``sed -f - <<< '1e rm x'``
        if name.endswith("awk") and name in _TAKES_CODE:
            return _awk_asks(rest, stdin, fed)
        if name == "git" and _patch_asks(words, at, stdin, fed):
            return True
        if name in _JUDGES:
            return _JUDGES[name](words[at:])
        if name in (".", "source") and (fed or stdin):
            return True  # ``source <(x)``
        if name in _TAKES_NAMES - _TAKES_CODE:
            return False
        if runs_tests:
            return any(_ADDRESS.match(w) for w in rest)
    if _any_word_asks(words, at, stdin, fed, depth):
        return True
    known = name in _TAKES_NAMES or name in _JUDGES
    if not (known or has_code):
        # ``su -c 'x y'``, ``env '-Sx y'``, ``tmux new -d 'x y'``
        lines = [_text(w).lstrip("!:+") for w in words if " " in w]
        if any(_line_asks(line, depth + 1) for line in lines):
            return True
    takes_data = sure and (known or has_code or name in _SHELLS or name in _TAKES_INPUT)
    if not takes_data and _runs_its_input(words, at, stdin, fed, depth):
        return True
    if at is None or known:
        return False
    if name in _BY_SUBCOMMAND and _hides_its_subcommand(name, rest):
        return True
    return any(_does(w) or _ADDRESS.match(w) for w in rest)


def _hides_its_subcommand(name: str, rest: list[str]) -> bool:
    """Whether the shell fills in the subcommand of the program *name* in *rest*."""
    takes_value, groups = _BY_SUBCOMMAND[name]
    before = ""
    for word in rest:
        is_value, before = before in takes_value, word
        if is_value or word[:1] == "-" or word in groups:
            continue
        if _is_filled(word):
            return True
        if name not in ("az", "gcloud") or _CLOUD_DOES.fullmatch(word) or _does(word):
            return False
    return False


def _does(word: str) -> bool:
    return word.lower().partition("-")[0] in _VERBS


def _is_filled(word: str) -> bool:
    """Whether the shell fills in a part of *word*."""
    return isinstance(word, (_Filled, _Span))


def _runs_its_input(
    words: list[str], at: int | None, stdin: list[str], fed: bool, depth: int
) -> bool:
    """Whether a program that is not known may run its input, and that asks or is not read
    (``./list | make -f -``, ``./list | sudo -s``)."""
    names = [_name(w) for w in (words if at is None else words[: at + 1])]
    if "xargs" in names:
        # Its input are the words of the command, or the command (``xargs sudo``).
        after = names[names.index("xargs") + 1 :]
        return at is None and any(not w.startswith("-") for w in after)
    if at is not None and not _can_be_a_program(words[at]):
        return False  # a script of the project, as ``bash a.sh < a.txt``
    return fed or _code_asks(stdin) or any(_line_asks(body, depth + 1) for body in stdin)


def _any_word_asks(
    words: list[str], at: int | None, stdin: list[str], fed: bool, depth: int
) -> bool:
    """Whether a program that asks stands anywhere in *words* (``xargs rm``, ``sudo -u x rm``)."""
    for i, word in enumerate(words):
        if "://" in word:
            continue
        name, rest = _name(word), words[i + 1 :]
        if name in _ASKS_ANYWHERE and (i == at or _can_be_a_program(word)):
            if name != "ping" or "redis-cli" not in words[:i]:
                return True
        runs = name in _SHELLS or name in _TAKES_CODE or _INTERPRETER.fullmatch(name) is not None
        if name in ("git", "patch") and _patch_asks(words, i, stdin, fed):
            return True
        if runs and not (rest or stdin or fed or _is_run(words, i, at)):
            continue  # the name of a process or a service
        if name in _SHELLS or name == "eval":
            if _shell_asks(name, rest, stdin, fed, depth):
                return True
        elif name.endswith("awk") and runs:
            if _awk_asks(rest, stdin, fed):
                return True
        elif name in _TAKES_CODE:
            code = [*(w for w in rest if w != "--eval"), *stdin]
            sql = name in _SQL_CLIENTS
            named = [_SQL_TABLE.sub(" ", c) for c in code] if sql else code
            # ``cat a.sql | psql``
            if fed or _code_asks(named) or any(map(_client_runs, code)):
                return True
            if _client_takes_unread_code(name, rest):
                return True
            if name in _WINDOWS_SHELLS and any(" " in w and _line_asks(w, depth + 1) for w in rest):
                return True
        elif runs:
            if _interpreter_asks(name, rest, stdin, fed):
                return True
        elif (judge := _JUDGES.get(name)) is not None and judge(words[i:]):
            return True
    return False


def _only_names(words: list[str], at: int | None, has_input: bool) -> bool:
    """Whether *words* only look programs up, or install packages (``command -v curl``)."""
    line = " ".join(words if words[0] == "command" else words[at:] if at is not None else [])
    plain = at is not None and all(w == "sudo" for w in words[:at] if words[0] != "command")
    return (
        plain
        and not has_input
        and not any(isinstance(w, _Filled) for w in words)
        and _ONLY_NAMES.fullmatch(line) is not None
    )


def _is_run(words: list[str], i: int, at: int | None) -> bool:
    """Whether the program named at *i* runs: in its place, or behind a word that runs one
    (``sudo --x python3``, ``docker exec web bash``)."""
    return (
        i == at
        or not _RUNS_NEXT.isdisjoint(words[:i])
        or any(_name(w) in _argv_rules._WRAPPERS for w in words[:at])
    )


def _xargs_mark(words: list[str]) -> str:
    """What ``xargs`` puts its input in place of (``{}`` in ``xargs -I{} cp {} out``)."""
    for word, after in zip(words, [*words[1:], ""]):
        if short := re.fullmatch(r"-[0oprtx]*([IJi])(.*)", word, re.DOTALL):  # ``-0I{}``
            return short[2] or ("{}" if short[1] == "i" else after)
        if word.startswith("--replace"):
            return word.partition("=")[2] or "{}"
    return ""


def _client_runs(code: str) -> bool:
    """Whether *code* of a database client starts a program: also ``copy t to program 'x'``,
    and a part in backquotes of a line with a ``\\`` command."""
    if _CLIENT_RUNS.search(code) or {"copy", "program"} <= set(re.findall(r"\w+", code.lower())):
        return True
    return any("`" in line.partition("\\")[2] for line in code.split("\n"))


def _client_takes_unread_code(name: str, rest: list[str]) -> bool:
    """Whether a word the shell fills in can be code for the client *name* (``psql -c "$Q"``),
    and is not where the database is (``psql -h "$H" "$DB"``, ``sqlite3 "$DB" 'select 1'``)."""
    if name in _WINDOWS_SHELLS:
        return any(isinstance(w, _Filled) for w in rest)
    first, before = True, ""
    for word in rest:
        where = re.fullmatch(_CLIENT_WHERE, before) is not None
        if isinstance(word, _Filled) and not where and not _CLIENT_WORD.fullmatch(word):
            names = name in _CODE_BY_OPTION or (first and name in _DATABASE_FIRST)
            option = word if word[:1] == "-" else before  # ``--command="$Q"``
            if not names or (option[:1] == "-" and not _CLIENT_FLAG.fullmatch(option)):
                return True
        first = first and (where or word[:1] == "-")
        before = "" if where else word
    return False


def _awk_asks(rest: list[str], stdin: list[str], fed: bool) -> bool:
    """Whether ``awk`` is given a program that is not written in *rest*, or that runs another."""
    programs: list[str] = []
    files: list[str] = []
    libraries: list[str] = []
    into: dict[str, list[str]] = {
        "value": [],
        "code": programs,
        "file": files,
        "library": libraries,
    }
    words = iter(rest)
    for word in words:
        option = _AWK_OPTION.fullmatch(word)
        if word[:1] != "-" or word in ("-", "--"):
            if not (programs or files):
                programs = [next(words, "")] if word == "--" else [word]
            break
        if option is None:
            return True
        if word in _AWK_TELLS:
            return False
        for held, place in into.items():
            if option[held] is not None:
                place.append(type(word)(option[held]) or next(words, ""))
    if any(
        isinstance(f, _Filled) or "<" in f or _ITS_INPUT.fullmatch(f) for f in files + libraries
    ):
        if fed:
            return True  # ``awk -f - a.txt``
        programs += stdin
    if not any([*programs, *files]):
        return True  # ``xargs awk -F:``
    return any(isinstance(p, _Filled) or _awk_runs(p) for p in programs)


def _awk_runs(program: str) -> bool:
    """Whether *program* can start another one or talk to another machine: ``system``, a pipe,
    a call by a name in a variable, and ``/inet``. One that cannot be read can."""
    at, before = 0, ""
    while at < len(program):
        value = bool(before) and before not in _AWK_KEYWORDS
        pattern = _AWK_PATTERN.match(program, at) if program[at] == "/" else None
        if program[at] == "/" and before == ")":  # ``if (x) /"/`` or ``(x) / 2 "/"``
            if "/" in program[at + 1 :].partition("\n")[0] and (
                pattern is None or set(pattern[0]) & set('"#')
            ):
                return True
        if program[at] == "/" and not value:
            if pattern is None:
                return True
            at, before = pattern.end(), "/"
            continue
        part = _AWK_PART.match(program, at)
        assert part is not None  # the last choice takes any character
        at, text = part.end(), part[0]
        if text in ("|", "@", '"', "system") or "/inet" in text:
            return True
        if text[0] in " \t\r\f\v#\\" or text in ("++", "--"):
            continue
        before = text if re.match(r"[\w.)\]\"]", text) else ""
    return False


def _patch_asks(words: list[str], i: int, stdin: list[str], fed: bool) -> bool:
    """Whether the program named at *i* is ``patch``, ``git apply`` or ``git am``, and the patch
    in its input deletes a file or is not written there. ``xargs`` gives it names of files."""
    rest = words[i + 1 :]
    if not (fed or stdin) or "xargs" in map(_name, words[:i]):
        return False
    if _name(words[i]) == "git" and not {"apply", "am"} & set(rest):
        return False
    undone = _name(words[i]) == "git" and any(w[:5] in ("--app", "--no-") for w in rest)
    if _PATCH_CHECKS & set(rest) and not undone:
        return False
    return (
        fed
        or any(_PATCH_OPTION.fullmatch(w) for w in rest)
        or any(not _PATCH_FORM.search(b) or _PATCH_DELETES.search(b) for b in stdin)
    )


def _options_ask(rest: list[str], depth: int, runs_tests: bool) -> bool:
    """Whether a long option says what to run, and that asks or cannot be read
    (``rg --pre rm``, ``go test -exec 'ssh host'``, ``tar --checkpoint-action=exec='rm x'``)."""
    option = ""
    for word in rest:
        value = word
        if word.startswith("-"):
            option, _, value = word.partition("=")
        # ``-la`` is a bundle of short options; ``go test`` has long ones with one dash.
        may_run = option in _HOLDS_PROGRAM or (runs_tests and len(option) > 2)
        if value and option.lower() not in _HOLDS_TEXT:
            if may_run and set(value) & set("$`"):
                return True
            if (may_run or option.startswith("--") and option != "--") and _value_asks(
                value, depth
            ):
                return True
        if value:
            option = ""
    return False


def _value_asks(value: str, depth: int) -> bool:
    """Whether *value* names a program that asks, or is a line that does (``!rm x``)."""
    value = value.lstrip("!")
    named = [w for w in re.split(r"[\s='\"]+", value) if _can_be_a_program(w)]
    if any(_name(w) in _ASKS_ANYWHERE for w in named):
        return True
    # ``CFLAGS="$CFLAGS -O2"`` is a list of words, not a line.
    return " " in value and not value.startswith("$") and _line_asks(value, depth + 1)


def _can_be_a_program(word: str) -> bool:
    """Whether *word* is a bare name or a path into a folder of programs."""
    folder = posixpath.dirname(word)
    return not folder or posixpath.basename(folder) in _PROGRAM_FOLDERS


def _text(word: str) -> str:
    """*word*, or what an option holds in the same word (``--command=x``, ``-Sx``)."""
    if word.startswith("--"):
        return word.partition("=")[2]
    return word[2:] if word.startswith("-") else word


def _operands(rest: list[str]) -> tuple[list[int], bool]:
    """Where the first operand of *rest* can stand, and whether the last place is one for sure.

    A word right after an option can be that option's value (``bash -o pipefail``) or the
    operand (``bash -x a.sh``). No table here says which, so both places are given."""
    places: list[int] = []
    after_option = False
    for i, word in enumerate(rest):
        if word == "--":
            return ([*places, i + 1], True) if rest[i + 1 :] else (places, False)
        if word[:1] in ("-", "+"):
            after_option = len(word) > 1 and "=" not in word
            continue
        places.append(i)
        if not after_option:
            return places, True
        after_option = False
    return places, False


def _shell_asks(name: str, rest: list[str], stdin: list[str], fed: bool, depth: int) -> bool:
    if name == "eval":
        return any(isinstance(w, _Filled) for w in rest) or _line_asks(" ".join(rest), depth + 1)
    places, sure = _operands(rest)
    operands = [rest[i] for i in places]
    if any(_SHELL_C.fullmatch(w) for w in rest):
        lines = operands + [_text(w) for w in rest if w.startswith("--") and "=" in w]
        return not lines or any(
            isinstance(line, _Filled) or _line_asks(line, depth + 1) for line in lines
        )
    if rest[:1] in (["--version"], ["--help"]):
        return False
    if not any(_SHELL_STDIN.fullmatch(w) for w in rest):
        if any(isinstance(w, _Given) or set(w) & set("<$`") for w in operands):
            return True
        if sure and not any(_ITS_INPUT.fullmatch(w) for w in operands):
            return False  # a script file
    # It runs its input: a body on the line is read, a pipe or a file is not.
    return fed or not (operands or stdin) or any(_line_asks(body, depth + 1) for body in stdin)


def _interpreter_asks(name: str, rest: list[str], stdin: list[str], fed: bool) -> bool:
    places, sure = _operands(rest)
    if sure and rest[places[-1]] == "run":  # ``deno run -``
        return _interpreter_asks(name, rest[places[-1] + 1 :], stdin, fed)
    quoted = name in ("perl", "ruby", "php")
    head = rest[: places[-1] + 1] if sure else rest
    for i, word in enumerate(head):
        if word == "-m":
            return False
        if _CODE_OPTION.fullmatch(word):
            code = [w for w in rest[i:] if w not in ("eval", "--eval")]
            return _code_asks(map(_out_of_memory, code), quoted) or _code_is_filled(rest[i:])
    if any(isinstance(rest[i], _Given) for i in places):
        return True  # ``xargs -I{} python3 {}``
    if sure and not any(_ITS_INPUT.fullmatch(w) for w in head):
        return False  # a script file
    return fed or not (rest or stdin) or _code_asks(map(_out_of_memory, stdin), quoted)


def _code_is_filled(rest: list[str]) -> bool:
    """Whether the shell fills in code after an option of *rest*. More than one can hold code
    (``perl -pi -e "$X"``); what follows python's ``-c x`` is data."""
    for i, word in enumerate(rest):
        if not _CODE_OPTION.fullmatch(word):
            continue
        alone = _CODE_ALONE.fullmatch(word) is not None
        code = rest[i : i + 1 + alone]
        if any(isinstance(w, _Filled) for w in code):
            return True
        if alone and word[-1] == "c" and code[-1][:1] != "-":
            return False
    return False


def _out_of_memory(code: str) -> str:
    """*code* without what :data:`_CODE_IN_MEMORY` names, and without a ``push`` to a list."""
    code = _CODE_IN_MEMORY.sub(" ", code)
    return code if _CODE_PUSHES_OUT.search(code) else _CODE_LIST_PUSH.sub(" ", code)


def _code_asks(texts: Iterable[str], quoted: bool = False) -> bool:
    return any(
        _CODE_ASKS.search(text) or (quoted and _QUOTED_RUNS.search(text) is not None)
        for text in texts
    )


def _git_asks(words: list[str]) -> bool:
    rest = words[1:]
    if any(_ADDRESS.match(w) for w in rest):
        return True  # ``git clone https://…``
    for word, after in zip(rest, [*rest[1:], ""]):
        where = _GIT_WHERE.fullmatch(word)
        if where is not None and (where[1] or after and "config" in rest):
            return True
        told = word[2:] if word[:2] in _GIT_GLUED else ""
        if word[:2] == "-c":  # ``-c core.pager=rm``
            told = (word[2:] or after).partition("=")[2]
        if told and _value_asks(told, 1):
            return True
    while rest and rest[0].startswith("-"):
        if rest[0] not in _GIT_BEFORE_VALUE and not _GIT_BEFORE.fullmatch(rest[0]):
            return True
        rest = rest[2 if rest[0] in _GIT_BEFORE_VALUE else 1 :]
    return bool(rest) and _git_does(rest[0], rest[1:])


def _before_dashes(rest: list[str]) -> list[str]:
    """The words of *rest* before the ``--`` that ends the options. One right after an option
    can be that option's value (``git branch --format -- -D x``), so then all are read."""
    for before, (i, word) in zip(["", *rest], enumerate(rest)):
        if word == "--" and (before[:1] != "-" or _NO_VALUE.fullmatch(before)):
            return rest[:i]
    return [w for w in rest if w != "--"]


def _git_does(subcommand: str, rest: list[str]) -> bool:
    if subcommand in _GIT_FLAGS_FIRST:
        while rest and re.fullmatch(_GIT_QUIET[subcommand], rest[0]):
            rest = rest[1:]
    form, named = subcommand, rest
    if subcommand in _GIT_OWN and rest:
        if _is_filled(rest[0]):
            return True  # ``git stash "$X"``
        if re.fullmatch(r"[a-z][a-z-]*", rest[0]):
            form = f"{subcommand} {rest[0]}"
    may_have = _GIT_QUIET.get(form)
    options = _before_dashes(rest)
    if may_have is None:
        return True
    if form == "restore" and ("--no-staged" in options or not {"-S", "--staged"} & set(options)):
        return True
    if form == "checkout" and "-b" not in options:
        to = [w for w in rest if w == "-" or w[:1] != "-"]
        if "--" in rest or len(to) != 1 or not _GIT_A_COMMIT.fullmatch(to[0]):
            return True
    if may_have != _GIT_ANY and any(
        w[:1] in ("-", "+") and not re.fullmatch(may_have, w.partition("=")[0], re.DOTALL)
        for w in options
    ):
        return True  # ``+main`` is a forced ``main``
    if subcommand in _GIT_TALKS:
        if subcommand in ("fetch", "pull"):
            words = [w for w in rest if not re.fullmatch(_GIT_FLAG, w)]
            named = [words[i] for i in _operands(words)[0]]
        if any(_GIT_HOST.match(w) for w in named):
            return True
    lines = [w for w in rest if " " in w]
    if may_have == _GIT_ANY and any(isinstance(w, _Filled) for w in rest):
        return True
    return subcommand in _GIT_RUNS and (
        _any_word_asks(rest, None, [], False, 1) or any(_value_asks(w, 1) for w in lines)
    )


#: A query that starts with what the shell fills in. One with a value of the shell in it is read.
_GH_QUERY = re.compile(r"(?:-[fF]=?|--(?:raw-)?field=)?query=[$`_]")


def _gh_asks(words: list[str]) -> bool:
    rest = words[1:]
    if not rest or rest == ["--version"] or rest == ["--help"]:
        return False
    if rest[-1] == "--help" and not rest[-2].startswith("-"):
        return False  # ``gh pr create --help``
    form: list[str] = []
    while rest and len(form) < 2:
        word, rest = rest[0], rest[1:]
        if word in ("-R", "--repo"):
            rest = rest[1:]
        elif word.startswith("-"):
            if not word.startswith(("-R", "--repo=")):
                break  # the value of an option could pass for the verb
        elif not (form and word in _GH_NESTED):
            form.append(word)
    if form[:1] == ["api"]:
        for before, word in zip(words, words[1:]):
            # The method, or the query, decides whether it writes.
            if before in ("-X", "--method") or word.startswith(("-X", "--method=")):
                if _is_filled(word):
                    return True
            elif _is_filled(word) and _GH_QUERY.match(word):
                return True
        return cli_writes(["gh", *words[1:]])
    if form[:1] and form[0] in _GH_COMMANDS:
        return False
    if form == ["pr", "checkout"]:
        return not {"-f", "--force"}.isdisjoint(rest)
    return len(form) < 2 or form[1] not in _GH_VERBS and tuple(form) not in _GH_CLONES


def _sed_scripts(rest: list[str]) -> tuple[list[str], bool, bool]:
    """The scripts that ``sed`` is given in *rest*, whether a file holds one too, and whether
    every option is known."""
    scripts: list[str] = []
    operands: list[str] = []
    in_file, known = False, True
    words = iter(rest)
    for word in words:
        if not word.startswith("-") or word == "-":
            operands += [word] if word else []  # ``sed -i '' s/a/b/``
            continue
        option = _SED_OPTION.fullmatch(word)
        if option is None:
            known = False
        elif option["script"] is not None:
            scripts.append(type(word)(option["script"]) or next(words, ""))
        elif option["file"] is not None:
            in_file = bool(option["file"] or next(words, ""))
    return scripts or ([] if in_file else operands[:1]), in_file, known


def _sed_asks(words: list[str]) -> bool:
    scripts, _, known = _sed_scripts(words[1:])
    return not known or any(isinstance(s, _Filled) or _sed_runs(s) for s in scripts)


def _sed_runs(script: str) -> bool:
    """Whether a step of *script* is none that is known to run nothing."""
    at = 0
    while at < len(script):
        step = next((found for known in _SED_STEPS if (found := known.match(script, at))), None)
        if step is None:
            return True
        at = step.end()
    return False


def _crontab_asks(words: list[str]) -> bool:
    options = [w for w in words if w.startswith("-")]
    return "-l" not in options or not {"-l", "-u"}.issuperset(options)


def _find_asks(words: list[str]) -> bool:
    return "-delete" in words or any(
        _FIND_RUNS.fullmatch(word) and _command_asks(words[i + 1 :], [], False, 1)
        for i, word in enumerate(words)
    )


def _fd_asks(words: list[str]) -> bool:
    return any(
        (runs := _FD_RUNS.fullmatch(word)) is not None
        and _command_asks([*filter(None, runs.groups()), *words[i + 1 :]], [], False, 1)
        for i, word in enumerate(words)
    )


_JUDGES: dict[str, Callable[[list[str]], bool]] = {
    "git": _git_asks,
    "find": _find_asks,
    "fd": _fd_asks,
    "sed": _sed_asks,
    "crontab": _crontab_asks,
    "gh": _gh_asks,
    "aws": lambda words: cli_writes(["aws", *words[1:]]),
}
