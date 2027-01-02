"""Whether a client of a cloud, a cluster, a code host or another machine is told to delete,
upload, send or end something.

What it does is in one word, its operation (``aws ec2 run-instances``, ``kubectl get``). The name
of a thing, a filter and the value of an option can be the same word: ``kubectl -n send get pods``
reads. So :data:`CLIENTS` says for each client which options take a value, which words come before
the operation, and which operations do none of it. Any other operation does, one that nobody
listed included, and so does one behind an option that is not in the table, because what stands
there could be the option's value.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Mapping
from types import MappingProxyType
from typing import NamedTuple

from kiro_crew.agent_sdk.kas_approve_for_me import cli_writes
from kiro_crew.security.shell_outer_words import SPAN


class _Client(NamedTuple):
    #: Operations that only read, create, change, run or fetch something.
    quiet: frozenset[str]
    #: Words before the operation (``docker compose``). Alone they print a help page.
    groups: frozenset[str] = frozenset()
    #: Options with a value in the next word, and options without one.
    values: frozenset[str] = frozenset()
    flags: frozenset[str] = frozenset()
    #: An option that makes one of the quiet operations do it, with its value behind a ``=``.
    but_with: "re.Pattern[str] | None" = None
    #: Words that have operations of their own, and the quiet ones of those (``compose config``).
    under: Mapping[str, frozenset[str]] = MappingProxyType({})


def _client(
    quiet: str,
    groups: str = "",
    values: str = "",
    flags: str = "",
    but_with: str = "",
    **under: str,
) -> _Client:
    return _Client(
        quiet=frozenset(quiet.split()),
        groups=frozenset(groups.split()),
        values=frozenset(values.split()),
        flags=frozenset(flags.split()),
        but_with=re.compile(but_with) if but_with else None,
        under={word.replace("_", "-"): frozenset(own.split()) for word, own in under.items()},
    )


#: Options that take no value, for every client that does not say otherwise.
FLAGS = frozenset("--debug --help --quiet --verbose --version --yes -h -q -v -y".split())

_COMPOSE_QUIET = (
    "attach build config convert cp create events exec help images logs ls pause port ps pull run"
    " scale start stats top unpause up version volumes wait watch"
)
_DOCKER_VALUES = (
    "-c -f -H -l -p --ansi --builder --config --connection --context --env-file --file --host"
    " --log-level --parallel --profile --progress --project-directory --project-name --url"
)
_DOCKER_FLAGS = "-D --tls --tlsverify --compatibility --all-resources --dry-run"
_DOCKER_SENDS = (
    r"--(?:down|push)(?:=true)?|(?:-o|--output)=(?:.*,)?(?:type=registry|push=true)(?:,.*)?"
    r"|--cache-to=(?:.*,)?type=(?!local|inline).*"
)
_DOCKER = _client(
    "attach bake build commit completion connect convert cp create debug df diff du events exec"
    " export generate help history images import info init inspect join list load login logout logs ls pause"
    " play port ps pull rename resume run save scout search show start stats tag top unpause up update use"
    " version wait watch",
    groups="builder buildx checkpoint config container context desktop extension image"
    " imagetools kube machine manifest mcp model network node plugin pod secret service stack swarm"
    " system trust volume",
    values=_DOCKER_VALUES,
    flags=_DOCKER_FLAGS,
    but_with=_DOCKER_SENDS,
    compose=_COMPOSE_QUIET,
    stack="config ls ps services",
)
_COMPOSE = _client(
    _COMPOSE_QUIET, values=_DOCKER_VALUES, flags=_DOCKER_FLAGS, but_with=_DOCKER_SENDS
)
#: Operations of ``docker`` that hand its server a file or a folder, and the addresses that are on
#: this machine. The names are those that Docker Desktop and the like give to their own context: one
#: that a line names counts by its name only where Docker holds no address for it.
_DOCKER_HANDS_ON = frozenset("bake build cp import load up".split())
_DOCKER_HERE = re.compile(
    r"(?i)(?:unix|npipe|fd):.*|(?:default|desktop-linux|orbstack|rancher-desktop|rootless)"
    r"|(?:colima|lima)[\w-]*|(?:\w+://)?(?:localhost|127(?:\.\d+){3}|\[::1\])(?:[:/].*)?|"
)
#: A line that says to use another server (``DOCKER_HOST=ssh://box docker build .``).
_DOCKER_THERE = re.compile(
    r"\bDOCKER_HOST=[\"']?(?P<host>[^\s\"';&|]*)"
    r"|\b(?:DOCKER_CONTEXT=|(?P<use>docker[ \t]+context[ \t]+use[ \t]+))[\"']?"
    r"(?P<context>[^\s\"';&|]*)"
)
_DOCKER_WORD = re.compile(r"(?<![\w./=-])(?:docker|docker-compose|podman)(?=[ \t])")
_TERRAFORM = _client(
    "apply console fmt get graph import init list lock login logout metadata mirror"
    " modules mv new output plan pull refresh replace-provider schema select show taint test untaint"
    " validate version",
    groups="providers state workspace",
    flags="-help -json -no-color -version",
)
#: What a host's own operation is called when it only reads, or gets something.
_HOST = _client(
    "artifact check checkout checks clone code diff download field-list get gitignore issues"
    " item-list license lint list logs ls ports search set-default status trace trusted-root verify"
    " view watch",
    values="-R --repo",
    flags="--admin --auto --delete-branch --draft --fill --force --merge --rebase --squash --web",
    autolink="list view",
    deploy_key="list",
)

CLIENTS: dict[str, _Client] = {
    "docker": _DOCKER,
    "podman": _DOCKER,
    "docker-compose": _COMPOSE,
    "terraform": _TERRAFORM,
    "tofu": _TERRAFORM,
    "kubectl": _client(
        "annotate api-resources api-versions apply attach auth autoscale cluster-info completion"
        " cordon cp create ctx current-context debug describe diff edit events exec explain expose"
        " get get-clusters get-contexts get-users help history info install kustomize label list"
        " logs ns options patch pause plugin port-forward proxy rename-context replace resume run"
        " scale search set set-cluster set-context set-credentials status taint top uncordon update"
        " upgrade use-context version view wait",
        groups="config krew rollout",
        values="-c -l -n -s -v --as --as-group --cluster --container --context --kubeconfig"
        " --namespace --request-timeout --retries --selector --server --token --user",
        flags="-A --all-namespaces --insecure-skip-tls-verify",
        but_with=r"--(?:force|prune)(?:=true)?|--replicas=0",
    ),
    "helm": _client(
        "add build completion create diff env fetch get help hist history index inspect install lint"
        " list login logout ls package pull rollback search show status template test up update"
        " upgrade verify version",
        groups="dependency dep plugin registry repo",
        values="-n --kube-context --kubeconfig --namespace --registry-config --repository-cache"
        " --repository-config",
    ),
    "rclone": _client(
        "about cat check checksum completion create cryptcheck cryptdecode dump edit file hashsum"
        " help listremotes ls lsd lsf lsjson lsl md5sum mkdir mount ncdu obscure paths providers"
        " reconnect selfupdate sha1sum show size test touch tree update userinfo version",
        groups="config",
        values="-f --backup-dir --bwlimit --checkers --config --exclude --exclude-from"
        " --files-from --filter --filter-from --include --include-from --log-file --log-level"
        " --max-age --max-size --min-age --min-size --retries --stats --timeout --transfers",
        flags="-i -n -P -vv --dry-run --fast-list --interactive --progress",
    ),
    "vercel": _client(
        "add bisect build connect create curl dev get help init inspect install link list login"
        " logout logs ls open pull run switch telemetry update verify whoami",
        groups="alias blob cache certs dns domains env git integration project projects target teams",
        values="-A -b -e -m -Q -S -t --build-env --cwd --env --global-config --local-config --meta"
        " --name --regions --scope --target --token",
    ),
    "gh": _HOST,
    "glab": _HOST,
    "aws": _client(
        "ls mb presign website",
        values="--acl --ca-bundle --cache-control --checksum-algorithm --checksum-mode"
        " --cli-connect-timeout --cli-read-timeout --color --content-disposition --content-encoding"
        " --content-language --content-type --copy-props --endpoint-url --exclude --expected-size"
        " --expires --grants --include --metadata --metadata-directive --output --page-size"
        " --profile --query --region --request-payer --source-region --sse --sse-c --sse-c-key"
        " --sse-kms-key-id --storage-class --website-redirect",
        flags="--cli-auto-prompt",
        but_with=r"(?is)--desired-(?:capacity|count)=0|.*\bfileb://.*|.*\"Action\"\s*:\s*\"DELETE\".*"
        r"|(?:.*;)?\s*(?:drop\s+(?:database|schema|table|view)|truncate\s+table|delete\s+from)\b.*",
    ),
    "gcloud": _client(
        "cat du hash ls",
        values="--account --billing-project --cache-control --configuration --content-type"
        " --exclude --format --impersonate-service-account --port --project --region --scp-flag"
        " --ssh-key-file --storage-class --verbosity --zone",
        flags="--log-http",
        but_with=r"--(?:num-nodes|size)=0",
    ),
    "az": _client(
        "",
        values="--location --name --output --query --resource-group --subscription -g -l -n -o -q",
        but_with=r"(?i)--(?:new-capacity|node-count)=0|--mode=complete",
    ),
    "gsutil": _client(
        "acl autoclass cat compose config cors defacl defstorageclass du hash help iam kms label"
        " lifecycle logging ls mb notification pap perfdiag requesterpays retention rewrite setmeta"
        " stat test ubla update version versioning web",
        values="-a -h -i -j -L -o -s -u -x -z",
        flags="-D -DD -m",
    ),
    "s3cmd": _client(
        "accesslog du expire get info la ls mb modify multipart restore setacl setcors setlifecycle"
        " setownership setpolicy settagging setversioning ws-create ws-info",
        values="-c -m --access_key --acl-grant --add-header --config --exclude --host"
        " --host-bucket --include --mime-type --region --secret_key --storage-class",
    ),
    "s5cmd": _client(
        "bucket-version cat du get head help ls mb presign select version",
        values="--acl --concurrency --destination-region --endpoint-url --exclude --include --log"
        " --numworkers --profile --retry-count --source-region --storage-class",
        flags="--json --stat --dry-run",
    ),
    "azcopy": _client(
        "completion doc env help jobs list login logout make version", jobs="list show"
    ),
    # These have no operation: only their options are read.
    "scp": _client("", values="-c -D -F -i -J -l -o -P -S -X"),
    "rsync": _client(
        "",
        values="-B -e -f -M -T --backup-dir --bwlimit --chmod --chown --compare-dest --copy-dest"
        " --exclude --exclude-from --files-from --filter --include --include-from --link-dest"
        " --log-file --max-size --min-size --out-format --partial-dir --password-file --port --rsh"
        " --rsync-path --suffix --temp-dir --timeout",
    ),
    "git": _client("", values="-e -o --exclude --exec --push-option --receive-pack --repo"),
}

#: What the operation of ``aws`` starts with when it does none of it (``create-role``), and for
#: ``gcloud`` and ``az`` with their groups before it (``compute instances create``).
_CLOUD_QUIET = frozenset(
    "accept access account activate add allocate allow analyze apply approve assign associate assume"
    " attach authorize browse call change check clone configure confirm connect converse convert"
    " create decode"
    " decrypt describe detach detect disassociate download enable encrypt estimate evaluate"
    " exists explain filter find generate get head help import info init initiate install"
    " invoke issue link list log login logout logs lookup modify move open patch peek poll preview"
    " print promote provision pull put query read receive recognize refresh register rename renew"
    " replace request resize resolve resume retrieve retry rotate scale scan search select set show"
    " sign simulate ssh start status subscribe synthesize tag tail test topic translate unlock untag unset update upgrade validate"
    " verify version view wait what".split()
)
#: Those that only read.
_CLOUD_READS = frozenset("describe exists get list query search show view".split())
#: Groups of ``gcloud`` that are called like an operation: at the start of its words, and anywhere.
_GCLOUD_FIRST = frozenset("deploy run".split())
_GCLOUD_GROUPS = frozenset(
    "access-approval access-context-manager auth config patch-deployments patch-jobs".split()
)
_GCLOUD_TRACKS = frozenset("alpha beta preview".split())
#: What ends the search for it there: what comes after is a name (``instances delete list-1``).
_CLOUD_ENDS = frozenset(
    "cancel copy deallocate delete deploy deregister destroy disable export kill publish purge"
    " reboot release remove reset restart restore revoke rm rollback send stop suspend"
    " terminate upload".split()
)
#: Words of ``az`` that only set up or ask about this machine, and what is a code host there.
_AZ_LOCAL = frozenset(
    "bicep config configure feedback find help interactive login logout ssh version upgrade".split()
)
_AZ_HOST = frozenset("boards repos".split())
#: A ``put`` or a ``publish`` of ``aws`` by its whole name, where the first word says too little.
_AWS_SENDS = frozenset(
    "copy-object create-commit create-pull-request put put-events put-file put-image put-log-events"
    " put-metric-data put-object put-record put-record-batch put-records submit-multipart".split()
)
_AWS_QUIET = frozenset(
    "execute-change-set execute-query execute-statement execute-transaction publish-layer-version"
    " publish-version submit-job".split()
)
#: More first words for ``aws``, which has no groups: here they copy or restore into a new one.
_AWS_ALSO = frozenset("copy lock restore run".split())
#: Services of ``aws`` and words of ``gh`` and ``glab`` that only set up or ask about this machine.
_AWS_LOCAL = frozenset("configure help history login logout sso".split())
_HOST_LOCAL = frozenset(
    "alias auth browse co completion config copilot extension help search status version".split()
)

#: What a copy to or from a bucket is called, and what takes one away.
_COPIES = frozenset("cp copy sync rsync".split())
_BUCKET_VERBS = frozenset("mv move rm remove rb put del delete".split())
_RCLONE_COPIES = frozenset("copy copyto".split())


def split(name: str, rest: list[str]) -> tuple[list[str], list[str], int]:
    """The options of *rest*, its other words without the values of options, and how many of those
    words are certain: an option that the table of *name* does not know can have the next one as
    its value. Letters in one word are read up to the first that takes a value (``-avze ssh``)."""
    client = CLIENTS[name]
    options: list[str] = []
    others: list[str] = []
    certain = len(rest)
    unknown = False
    words = iter(rest)
    for word in words:
        if word == "--":
            others += words
        elif word[:1] != "-" or word == "-":
            if unknown:
                certain = min(certain, len(others))
            others.append(word)
            unknown = False
        else:
            at = 0
            if word[:2] != "--":
                letters = (i for i, letter in enumerate(word) if "-" + letter in client.values)
                at = next(letters, 0)
            option = word[: at + 1] if at else word
            options.append(option)
            glued = "=" in word or 0 < at < len(word) - 1
            takes = option in client.values or at > 0
            unknown = not (glued or takes or _is_a_flag(word, client))
            if takes and not glued:
                value = next(words, "")
                options[-1] = f"{option}={value}"
            elif at:
                options[-1] = f"{option}={word[at + 1 :]}"
    return options, others, min(certain, len(others))


def _is_a_flag(word: str, client: _Client) -> bool:
    if word[:2] != "--" and (client is CLIENTS["rsync"] or client is CLIENTS["scp"]):
        return True  # each letter of theirs that takes a value is in the table
    return word in client.flags or word in FLAGS or word.startswith("--no-")


def tries(options: list[str], *names: str) -> bool:
    """Whether *options* hold one of *names*, which make a trial of it, and none that says to do it
    after all (``--no-dry-run``, ``--dry-run=false``)."""
    told = {w for w in options if w in names or w.startswith(("--dry", "--no-dry"))}
    return bool(told) and told <= set(names)


def _before_dashes(rest: list[str]) -> list[str]:
    return rest[: rest.index("--")] if "--" in rest else rest


def asks_help(rest: list[str], *also: str, name: str = "") -> bool:
    """Whether *rest* ends in ``--help``, or in one of *also*, and only prints a page. After an
    option that can take a value it is that value (``gh pr merge 5 --body --help``)."""
    if not rest or rest[-1] not in ("--help", *also):
        return False
    before = "".join(rest[-2:-1])
    flags = CLIENTS[name].flags if name in CLIENTS else frozenset()
    return before[:1] != "-" or "=" in before or before in flags or before in FLAGS


def _operation(client: _Client, words: list[str]) -> "tuple[int, frozenset[str]]":
    """Where the operation stands in *words*, after the groups before it, and which ones are quiet
    there. Past the last word when there is none."""
    for i, word in enumerate(words):
        if word in client.under and i + 1 < len(words):
            return i + 1, client.under[word]
        if word not in client.groups and word not in client.under:
            return i, client.quiet
    return len(words), client.quiet


def operation_ends(name: str, rest: list[str]) -> bool:
    """Whether *name*, a client with an operation of its own in the table, does one of the four."""
    client = CLIENTS[name]
    options, words, certain = split(name, rest)
    own = _before_dashes(rest)
    if asks_help(own, name=name):
        return False
    at, quiet = _operation(client, words)
    if at == len(words):
        return certain < at
    if at >= certain or words[at] not in quiet:
        return True
    return _does_with(client, own, options)


def docker_ends(name: str, rest: list[str]) -> bool:
    """On another machine a build sends its folder, and a copy into a container its files."""
    words = split(name, rest)[1]
    at, _ = _operation(CLIENTS[name], words)
    does, places = "".join(words[at : at + 1]), words[at + 1 :]
    if does in _DOCKER_HANDS_ON and (does != "cp" or ":" in "".join(places[1:2])):
        values = CLIENTS[name].values
        own = (i for i, w in enumerate(rest) if w == does and not (i and rest[i - 1] in values))
        told = split(name, rest[: next(own, len(rest))])[0]
        names = ["-H", "--host", "--context", "--connection", "--url"]
        names += ["-c"] * (name != "docker-compose")
        given = [w.partition("=")[::2] for w in told if w.partition("=")[0] in names]
        option, server = given[-1] if given else ("", _docker_server(name))
        if option in ("-c", "--context"):
            server = _docker_address(server) or server
        if "--remote" in told or _DOCKER_HERE.fullmatch(server) is None:
            return True
    return operation_ends(name, rest)


#: More of a file of Docker's settings than this is not read, and then it says nothing.
_MAX_SETTINGS = 100_000


def _docker_setting(path: str, *keys: str) -> str:
    """What the file *path* of Docker's own settings says under *keys*, if it can be read."""
    path = os.path.join(os.environ.get("DOCKER_CONFIG") or os.path.expanduser("~/.docker"), path)
    try:
        if not os.path.isfile(path):
            return ""
        with open(path, encoding="utf-8") as file:
            held = json.loads(file.read(_MAX_SETTINGS))
        for key in keys:
            held = held[key]
    except (OSError, ValueError, LookupError, TypeError, RecursionError):
        return ""
    return held if isinstance(held, str) else ""


def _docker_address(context: str) -> str:
    """The address of the server of *context*, or nothing where Docker holds none for it."""
    folder = hashlib.sha256(context.encode("utf-8", "replace")).hexdigest()
    path = os.path.join("contexts", "meta", folder, "meta.json")
    return _docker_setting(path, "Endpoints", "docker", "Host")


def _docker_server(name: str) -> str:
    """The address that *name* talks to when the line names none, or nothing when that is this
    machine or not known."""
    if name == "podman":
        return os.environ.get("CONTAINER_HOST", "")
    return os.environ.get("DOCKER_HOST") or _docker_address(
        os.environ.get("DOCKER_CONTEXT") or _docker_setting("config.json", "currentContext")
    )


def docker_told(line: str) -> str:
    """*line* with the server that it sets (``DOCKER_HOST=…``, ``docker context use …``) written as
    an option of each ``docker`` after it, and of each one where the line has a loop."""
    told = [
        (m.end(), m["use"] is None, _DOCKER_HERE.fullmatch(server))
        for m in _DOCKER_THERE.finditer(line)
        for server in [m["host"] or _docker_address(m["context"] or "") or m["context"] or ""]
    ]
    if all(here for _, _, here in told):
        return line
    loops = re.search(r"\b(?:for|until|while)\b", line) is not None
    host = context = loops
    at = 0

    def with_server(m: "re.Match[str]") -> str:
        nonlocal at, host, context
        while at < len(told) and told[at][0] <= m.start():
            _, is_host, here = told[at]
            host = host or is_host and not here
            context = loops or (context if is_host else not here)
            at += 1
        return f"{m[0]} --host=there" if host or context else m[0]

    return _DOCKER_WORD.sub(with_server, line)


def helm_ends(rest: list[str]) -> bool:
    """``rollback`` changes a release back, and takes things away with two of its options."""
    words = split("helm", rest)[1]
    forced = any(re.fullmatch(r"--(?:force|cleanup-on-fail)(?:=true)?", w) for w in rest)
    return words[:1] == ["rollback"] and forced or operation_ends("helm", rest)


def _does_with(client: _Client, rest: list[str], options: list[str]) -> bool:
    if client.but_with is None:
        return False
    pairs = (f"{a}={b}" for a, b in zip(rest, rest[1:]) if a[:1] == "-")
    return any(client.but_with.fullmatch(w) for w in [*options, *rest, *pairs])


def terraform_ends(name: str, rest: list[str]) -> bool:
    """``apply`` can delete, and only the check sees what, but for a line that says so."""
    return operation_ends(name, rest) or "apply" in rest and terraform_destroys(rest)


def terraform_destroys(rest: list[str]) -> bool:
    return any(re.fullmatch(r"--?(?:destroy|replace)(?:=(?!false).*)?", w) for w in rest)


def terraform_does(words: list[str]) -> str:
    """The subcommand that *words* give to ``terraform``."""
    at = next(i for i, word in enumerate(words) if word in ("terraform", "tofu"))
    return "".join(split(words[at], words[at + 1 :])[1][:1])


def sends_files(options: list[str], places: list[str], mark: str = ":") -> bool:
    """Whether a copy takes files away: to another machine, whose places hold *mark*, or with an
    option that deletes. It only brings some here when every place but the last is there."""
    if any(re.fullmatch(r"--(?:del|delete.*|remove.*)", w) for w in options):
        return True
    far = [mark in place for place in places]
    return any(far) and (len(far) == 1 or far[-1] or not all(far[:-1]))


def _hosts(places: list[str]) -> list[str]:
    """*places* with no ``:`` behind a ``/``, where it is a part of a file's name. One can hold all
    the values of a loop (``./a,box:/b``)."""
    far = [any(":" in one.partition("/")[0] for one in place.split(",")) for place in places]
    return [place if there else place.replace(":", "") for place, there in zip(places, far)]


def _places(words: list[str], start: int, certain: int, mark: str = ":") -> list[str]:
    """The places of a copy in *words*, from *start* on. The last ones can be the value of an option
    that is not known (``s3://a b --source-region us-west-2``), if two others are left. One with
    *mark* in it can be another machine, so it counts."""
    if certain - start < 2:
        return words[start:]
    far = (word for word in words[certain:] if mark in word or _is_filled_in(word))
    return [*words[start:certain], *far]


def _is_filled_in(place: str) -> bool:
    """Whether the shell fills in where *place* is (``$DEST``), and not only a folder of a known one
    (``$HOME/a``)."""
    return re.match(rf"[$`{SPAN}](?!\{{?(?:HOME|OLDPWD|PWD|TE?MP|TMPDIR)\b)", place) is not None


def _is_a_name(place: str) -> bool:
    """Whether the shell fills in all of *place* (``$DEST``), which can be on another machine. With
    a folder behind it (``$DEST/a``) it is one here."""
    return _is_filled_in(place) and "/" not in place


def to_folders_made(words: list[str], made: set[str]) -> list[str]:
    """*words* with a folder of this machine for each of *made*, the names that ``mkdir`` took
    (``mkdir -p $D && rsync -a a $D``). Adds those of this one."""
    if "mkdir" in words:
        made |= {word.rstrip("/") for word in words if _is_filled_in(word)}
    elif made and "rsync" in words:
        return ["./made" if word.rstrip("/") in made else word for word in words]
    return words


def scp_ends(rest: list[str]) -> bool:
    options, words, certain = split("scp", rest)
    places = _places(words, 0, certain)
    # It always goes to or from another machine, so a place that the shell fills in can be there.
    unknown = not any(":" in p for p in places) and any(map(_is_filled_in, places))
    return unknown or sends_files(options, _hosts(places))


def rsync_ends(rest: list[str]) -> bool:
    """With one place, or ``--list-only``, it only lists what is there."""
    options, words, certain = split("rsync", rest)
    places = _places(words, 0, certain)
    tried = any(re.fullmatch(r"-[a-zA-Z]*n[a-zA-Z]*|--dry-run|--list-only", w) for w in options)
    lists = len(places) == 1 and certain == 1
    far = any(map(_is_a_name, places[-1:]))
    return not tried and (far or sends_files(options, [] if lists else _hosts(places)))


def kubectl_ends(rest: list[str], fed: bool) -> bool:
    """*fed*: the command has an input, which ``kubectl exec`` gives to the pod."""
    _, words, certain = split("kubectl", _before_dashes(rest))
    at, _ = _operation(CLIENTS["kubectl"], words)
    does = "".join(words[at : at + 1]) if at < certain else ""
    if does == "cp":
        return sends_files([], words[at + 1 :])
    return fed and does == "exec" or operation_ends("kubectl", rest)


def bucket_ends(name: str, rest: list[str], service: str = "") -> bool:
    """``gsutil``, ``s5cmd`` and the like, and ``aws s3`` with the *service* ``s3``: a copy to this
    machine does not."""
    options, words, certain = split(name, rest)
    at = words.index(service) + 1 if service else 0
    if not words[at:]:
        return certain < len(words)
    does, places = words[at], _places(words, at + 1, certain, "://")
    if does in _COPIES | _BUCKET_VERBS:
        # For the others ``-n`` copies what is not there yet.
        short = ["-n"] if name == "s3cmd" or (name, does) == ("gsutil", "rsync") else []
        if at < certain and tries(options, "--dry-run", "--dryrun", *short):
            return False
        # Before it, ``-d`` shows what it does.
        after = rest[rest.index(does) :] if (name, does) == ("gsutil", "rsync") else []
        deletes = does in _BUCKET_VERBS or any(re.fullmatch(r"-\w*d\w*", w) for w in after)
        here = not any("://" in p for p in places)
        return deletes or here or sends_files(options, places, "://")
    if at >= certain or does not in CLIENTS[name].quiet:
        return True
    if does in CLIENTS[name].under:
        return bool(places) and places[0] not in CLIENTS[name].under[does]
    return not _BUCKET_VERBS.isdisjoint(places)  # ``gsutil notification delete``


def rclone_ends(rest: list[str]) -> bool:
    options, words, certain = split("rclone", rest)
    if words[:1] and certain and words[0] in _RCLONE_COPIES:
        places = _places(words, 1, certain)
        far = any(map(_is_filled_in, places[-1:]))
        return not tries(options, "-n", "--dry-run") and (far or sends_files(options, places))
    return operation_ends("rclone", rest) and not (certain and tries(options, "-n", "--dry-run"))


def site_ends(rest: list[str]) -> bool:
    """``vercel``: with no operation it deploys the folder, or the one it is given."""
    options, words, _ = split("vercel", rest)
    if not {"--version", "-v", "--help", "-h"}.isdisjoint(options):
        return False
    return not words or operation_ends("vercel", rest)


def aws_ends(rest: list[str]) -> bool:
    options, words, certain = split("aws", rest)
    if words[-1:] == ["help"] and len(words) == certain < 4:
        return False
    if "s3" in words[:1]:
        return certain < 1 or bucket_ends("aws", rest, "s3")
    if words[:1] and words[0] in _AWS_LOCAL:
        return certain < 1
    if len(words) < 2 or words[1] in ("$@", "$*"):
        return False  # a help page, or a line of its own that gives it the words
    if certain > 1 and any(w.startswith("--generate-cli-skeleton") for w in options):
        return False  # prints what it could be given
    does = re.sub(r"^(?:batch|admin)-", "", words[1])
    quiet = does in _AWS_QUIET or does.partition("-")[0] in _CLOUD_QUIET | _AWS_ALSO
    if certain < 2 or does in _AWS_SENDS or not quiet or does.startswith("publish-batch"):
        return True
    return _does_with(CLIENTS["aws"], rest, options)


def gcloud_ends(rest: list[str]) -> bool:
    """Its operation comes after any number of groups, and names come after it."""
    options, words, certain = split("gcloud", rest)
    if asks_help(rest, "-h") or not words:
        return False
    if words[0] in _GCLOUD_TRACKS:
        words, certain = words[1:], certain - 1
    if "storage" in words[:1]:
        does = "".join(words[1:2])
        if does in _COPIES | _BUCKET_VERBS | CLIENTS["gcloud"].quiet:
            return certain < 1 or bucket_ends("gcloud", rest, "storage")
    if words[:2] == ["compute", "scp"] or words[:4] == ["compute", "tpus", "tpu-vm", "scp"]:
        return sends_files([], words[words.index("scp") + 1 :])
    for i, word in enumerate(words):
        if word in _GCLOUD_GROUPS or not i and word in _GCLOUD_FIRST:
            continue
        does = word.partition("-")[0]
        if does in _CLOUD_ENDS:
            return True
        if does in _CLOUD_QUIET or word == "run":
            if i < certain and does in _CLOUD_READS:
                return False
            # A group that is not known to be one (``topic delete``), or a release.
            other = words[0] == "deploy" or not _CLOUD_ENDS.isdisjoint(words[i + 1 : i + 2])
            return i >= certain or other or _does_with(CLIENTS["gcloud"], rest, options)
    return bool(set(words) - _GCLOUD_GROUPS) or certain < len(words)


def az_ends(rest: list[str]) -> bool:
    """Its operation is the last of its words: names are the values of options there."""
    options, words, certain = split("az", _before_dashes(rest))
    if asks_help(rest, "-h") or not words:
        return False
    words = words[:certain]
    if words[:1] and words[0] in _AZ_LOCAL:
        return words[-1] == "publish"
    if words == ["group", "export"]:
        return False  # prints what the group is made of
    if words in (["rest"], ["devops", "invoke"]):
        by = ("-m", "--method", "--http-method")
        told = [b for a, b in zip(rest, rest[1:]) if a in by]
        told += [w.partition("=")[2] for w in rest if w.startswith(("--method=", "--http-method="))]
        return any(w.lower() not in ("get", "head", "options") for w in told)
    does = words[-1].partition("-")[0] if words else ""
    if "run-command" in words or words[:1] and words[0] in _AZ_HOST:
        return does not in _CLOUD_READS
    copies = does == "start" and any(w.endswith(("copy", "restore")) for w in words)
    if copies or does not in _CLOUD_QUIET | {"run"}:
        return True
    return _does_with(CLIENTS["az"], rest, options)


def host_ends(name: str, rest: list[str]) -> bool:
    """``gh`` and ``glab``: whether it writes something on the code host."""
    if not rest or asks_help(rest, "-h", name=name):
        return False
    options, words, certain = split(name, rest)
    if words[:1] == ["api"] and certain:
        method = ""
        for before, word in zip(rest, rest[1:]):
            told = word if before in ("-X", "--method") else ""
            method = told or (re.match(r"(?:-X|--method)=?(.+)", word) or ["", method])[1]
            if re.match(rf"query=[$`{SPAN}]", word):
                return True  # the shell fills in what it asks
        if method.upper() not in ("", "GET"):  # the last one counts
            return method.upper() not in ("HEAD", "OPTIONS")
        return cli_writes(["gh", *rest])
    if len(words) < 2 or words[0] in _HOST_LOCAL or words[0] in ("$@", "$*"):
        return certain < len(words[:1])
    at, quiet = _operation(CLIENTS[name], words[1:])
    return at + 1 >= certain or at + 1 < len(words) and words[at + 1] not in quiet
