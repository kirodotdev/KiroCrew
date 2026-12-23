"""What each kind of a member's secret holds, and what it becomes on a runner.

A secret (:mod:`.member_secrets`) is a ``kind``, a name and the kind's fields.
The server checks the fields here (:func:`check_fields`) and refuses two mounted
secrets that would land in the same place (:func:`claims`). The runner turns the
secrets a session-channel frame carries into the environment, files and home
links a chat's agent starts with (:func:`render`). Pure: no store, no disk.

* ``github``: ``GH_TOKEN`` for ``gh`` and API clients, and a git credential
  helper for the host, with its SSH addresses rewritten to HTTPS, so ``git
  clone``, ``fetch`` and ``push`` work with the one token. ``git_name`` and
  ``git_email`` sign commits. An enterprise host sets ``GH_ENTERPRISE_TOKEN``.
* ``aws``: one named profile. Every ``aws`` secret goes in one credentials file
  and one config file, which ``AWS_SHARED_CREDENTIALS_FILE`` and
  ``AWS_CONFIG_FILE`` name. The only profile is also ``AWS_PROFILE``.
* ``env``: one environment variable.
* ``file``: a file at a path under the home folder, such as ``~/.kube/config``.

Files live in a folder beside the lease's workspace, never in it, so neither a
snapshot nor a commit takes them. Only a ``file`` secret shows in the home
folder, as a link to it; git is told to ignore those links.
"""

from __future__ import annotations

import hashlib
import re
import shlex
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Optional
from urllib.parse import quote

from kiro_crew.kirocrew_server.harness_sign_ins import NAME_RE, REFUSED_NAMES, REFUSED_PREFIXES

KIND_GITHUB = "github"
KIND_AWS = "aws"
KIND_ENV = "env"
KIND_FILE = "file"

GITHUB_HOST = "github.com"
AWS_DEFAULT_PROFILE = "default"
MAX_VALUE_CHARS = 4096
MAX_FILE_CHARS = 12000
MAX_PATH_CHARS = 256

FILE_GIT_CREDENTIALS = "git-credentials"
FILE_GIT_EXCLUDES = "git-excludes"
FILE_AWS_CREDENTIALS = "aws-credentials"
FILE_AWS_CONFIG = "aws-config"

#: First parts of a home path a secret may not take: what a shell or an agent
#: runs or loads at start, git's own folder, and the session host's.
REFUSED_HOME = frozenset(
    {
        ".bash_login",
        ".bash_profile",
        ".bashrc",
        ".claude",
        ".codex",
        ".git",
        ".kiro",
        ".kirocrew-engine",
        ".kirocrew-host",
        ".profile",
        ".zprofile",
        ".zshenv",
        ".zshrc",
    }
)

_HOST_RE = re.compile(r"[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?(:[0-9]{1,5})?")
_PROFILE_RE = re.compile(r"[A-Za-z0-9_.@+-]{1,64}")
_REGION_RE = re.compile(r"[a-z]{2}(-[a-z]+)+-[0-9]{1,2}")
_TOKEN_RE = re.compile(r"[\x21-\x7e]+")
_EMAIL_RE = re.compile(r"[^\s@<>]+@[^\s@<>]+")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_FILE_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class SecretFieldError(ValueError):
    """A field that does not fit its kind; the message never holds the value."""


@dataclass(frozen=True)
class FieldSpec:
    name: str
    required: bool = False
    #: Sealed and answered as a hint only; any other field reads back as it is.
    secret: bool = False


KINDS: Mapping[str, tuple[FieldSpec, ...]] = {
    KIND_GITHUB: (
        FieldSpec("token", required=True, secret=True),
        FieldSpec("host"),
        FieldSpec("git_name"),
        FieldSpec("git_email"),
    ),
    KIND_AWS: (
        FieldSpec("profile"),
        FieldSpec("access_key_id", required=True),
        FieldSpec("secret_access_key", required=True, secret=True),
        FieldSpec("session_token", secret=True),
        FieldSpec("region"),
    ),
    KIND_ENV: (
        FieldSpec("variable", required=True),
        FieldSpec("value", required=True, secret=True),
    ),
    KIND_FILE: (
        FieldSpec("path", required=True),
        FieldSpec("content", required=True, secret=True),
    ),
}


def secret_fields(kind: str) -> frozenset[str]:
    return frozenset(f.name for f in KINDS[kind] if f.secret)


# -- checking ------------------------------------------------------------------------------


def variable_problem(name: str) -> Optional[str]:
    if not NAME_RE.fullmatch(name):
        return "variable is an environment name such as NPM_TOKEN"
    if name in REFUSED_NAMES or name.startswith(REFUSED_PREFIXES):
        return f"{name} changes how a process starts, so it cannot be a secret"
    return None


def clean_path(raw: str) -> str:
    """``raw`` as a path under the home folder (``.kube/config``), or an error."""
    path = raw.strip()
    if path.startswith("~/"):
        path = path[2:]
    parts = path.split("/")
    if (
        not path
        or len(path) > MAX_PATH_CHARS
        or "\\" in path
        or ":" in path
        or _CONTROL_RE.search(path)
        or any(p in ("", ".", "..") for p in parts)
    ):
        raise SecretFieldError("path is a file under the home folder, such as ~/.kube/config")
    # Compared without case: macOS and Windows runners fold it.
    if parts[0].casefold() in REFUSED_HOME:
        raise SecretFieldError(f"~/{parts[0]} is not a place for a secret")
    return path


def _check(kind: str, name: str, value: str) -> str:
    """One field's value, cleaned."""
    if kind == KIND_FILE and name == "content":
        if len(value) > MAX_FILE_CHARS or _FILE_CONTROL_RE.search(value):
            raise SecretFieldError(f"content is text of at most {MAX_FILE_CHARS} characters")
        return value
    if len(value) > MAX_VALUE_CHARS or _CONTROL_RE.search(value):
        raise SecretFieldError(f"{name} is one line of at most {MAX_VALUE_CHARS} characters")
    if kind == KIND_ENV and name == "value":
        return value
    value = value.strip()
    if name == "path":
        return clean_path(value)
    if name == "variable":
        problem = variable_problem(value)
        if problem:
            raise SecretFieldError(problem)
    elif name == "host":
        value = value.lower()
        if not _HOST_RE.fullmatch(value):
            raise SecretFieldError("host is a name such as github.com")
    elif name == "profile":
        if not _PROFILE_RE.fullmatch(value):
            raise SecretFieldError("profile is a name without spaces, such as work")
    elif name == "region":
        if not _REGION_RE.fullmatch(value):
            raise SecretFieldError("region is a name such as us-east-1")
    elif name == "git_email":
        if not _EMAIL_RE.fullmatch(value):
            raise SecretFieldError("git_email is an email address")
    elif name != "git_name" and not _TOKEN_RE.fullmatch(value):
        raise SecretFieldError(f"{name} holds no spaces")
    return value


def check_fields(kind: str, raw: Mapping[str, Any]) -> dict[str, str]:
    """``raw`` as ``kind``'s fields, cleaned, blanks dropped and defaults filled."""
    specs = KINDS.get(kind)
    if specs is None:
        raise SecretFieldError(f"kind is one of {', '.join(KINDS)}")
    unknown = sorted(set(raw) - {s.name for s in specs})
    if unknown:
        raise SecretFieldError(
            f"{kind} has no field {unknown[0][:64]}; it takes {', '.join(s.name for s in specs)}"
        )
    out: dict[str, str] = {}
    for spec in specs:
        value = raw.get(spec.name)
        if value is not None and not isinstance(value, str):
            raise SecretFieldError(f"{spec.name} is text")
        if value is None or not value.strip():
            if spec.required:
                raise SecretFieldError(f"{spec.name} is missing")
            continue
        out[spec.name] = _check(kind, spec.name, value)
    if kind == KIND_GITHUB:
        out.setdefault("host", GITHUB_HOST)
    if kind == KIND_AWS:
        out.setdefault("profile", AWS_DEFAULT_PROFILE)
    return out


# -- where a secret lands ------------------------------------------------------------------


def _github_env(host: str) -> str:
    return "GH_TOKEN" if host == GITHUB_HOST else "GH_ENTERPRISE_TOKEN"


def available_as(kind: str, fields: Mapping[str, str]) -> list[str]:
    """Where a chat finds the secret, for a person or an agent to read."""
    if kind == KIND_GITHUB:
        host = fields.get("host", GITHUB_HOST)
        return [_github_env(host), f"git https://{host}"]
    if kind == KIND_AWS:
        return [f"AWS profile {fields.get('profile', AWS_DEFAULT_PROFILE)}"]
    if kind == KIND_ENV:
        return [fields.get("variable", "")]
    return ["~/" + fields.get("path", "")]


def claims(kind: str, fields: Mapping[str, str]) -> dict[str, str]:
    """What a mounted secret takes, by place, with the kind that may share it (or "").

    Read from the fields that are not secret, so the server compares two secrets
    without opening either.
    """
    if kind == KIND_GITHUB:
        host = fields.get("host", GITHUB_HOST)
        out = {f"host:{host}": "", f"env:{_github_env(host)}": ""}
        if host != GITHUB_HOST:
            out["env:GH_HOST"] = ""
        return out
    if kind == KIND_AWS:
        shared = ("env:AWS_PROFILE", "env:AWS_SHARED_CREDENTIALS_FILE", "env:AWS_CONFIG_FILE")
        # The two variables name other files, so nothing would read these.
        files = ("file:.aws/credentials", "file:.aws/config")
        return {
            f"profile:{fields.get('profile', AWS_DEFAULT_PROFILE)}": "",
            **{place: KIND_AWS for place in (*shared, *files)},
        }
    if kind == KIND_ENV:
        return {f"env:{fields.get('variable', '')}": ""}
    return {f"file:{fields.get('path', '').casefold()}": ""}


def _overlap(a: str, b: str) -> bool:
    """Whether two places cannot both exist: the same, or a file where a folder must be."""
    if a == b:
        return True
    return a.startswith("file:") and (b.startswith(a + "/") or a.startswith(b + "/"))


def collides(mine: Mapping[str, str], theirs: Mapping[str, str]) -> bool:
    return any(
        _overlap(place, other) and not (sharer and sharer == other_sharer)
        for place, sharer in mine.items()
        for other, other_sharer in theirs.items()
    )


# -- rendering -----------------------------------------------------------------------------


@dataclass
class Rendered:
    """What a runner puts in place for one set of secrets."""

    env: dict[str, str] = field(default_factory=dict)
    #: File name in the secrets folder to its content.
    files: dict[str, str] = field(default_factory=dict)
    #: Path under the home folder to the file name it links to.
    links: dict[str, str] = field(default_factory=dict)


def _valid(raw: Iterable[Any]) -> list[tuple[str, dict[str, str]]]:
    """The secrets of a frame this build knows how to place; any other is left out."""
    out = []
    for item in raw:
        if not isinstance(item, Mapping) or not isinstance(item.get("fields"), Mapping):
            continue
        try:
            kind = str(item.get("kind"))
            out.append((kind, check_fields(kind, item["fields"])))
        except SecretFieldError:
            continue
    return out


def render(raw: Iterable[Any], root: str) -> Rendered:
    """The environment, files and links for ``raw``; ``root`` is the secrets folder's
    path as the chat's processes see it."""
    out = Rendered()
    base = root.replace("\\", "/").rstrip("/")
    git: list[tuple[str, str]] = []
    helpers: list[str] = []
    enterprise: list[str] = []
    credentials: list[str] = []
    config: list[str] = []
    profiles: list[str] = []
    for kind, fields in _valid(raw):
        if kind == KIND_GITHUB:
            _render_github(out, fields, git, helpers, enterprise, f"{base}/{FILE_GIT_CREDENTIALS}")
        elif kind == KIND_AWS:
            profiles.append(fields["profile"])
            _render_aws(fields, credentials, config)
        elif kind == KIND_ENV:
            out.env[fields["variable"]] = fields["value"]
        elif kind == KIND_FILE:
            name = "file-" + hashlib.sha256(fields["path"].encode("utf-8")).hexdigest()[:16]
            out.files[name] = fields["content"]
            out.links[fields["path"]] = name
    if enterprise and "GH_TOKEN" not in out.env:
        # With a github.com token too, gh reads the host from the repository.
        out.env["GH_HOST"] = enterprise[0]
    if helpers:
        out.files[FILE_GIT_CREDENTIALS] = "\n".join(helpers) + "\n"
    if profiles:
        out.files[FILE_AWS_CREDENTIALS] = "\n".join(credentials) + "\n"
        out.files[FILE_AWS_CONFIG] = "\n".join(config) + "\n"
        out.env["AWS_SHARED_CREDENTIALS_FILE"] = f"{base}/{FILE_AWS_CREDENTIALS}"
        out.env["AWS_CONFIG_FILE"] = f"{base}/{FILE_AWS_CONFIG}"
        if len(profiles) == 1:
            out.env["AWS_PROFILE"] = profiles[0]
    if out.links:
        out.files[FILE_GIT_EXCLUDES] = "".join(f"/{_ignored(p)}\n" for p in sorted(out.links))
        git.append(("core.excludesFile", f"{base}/{FILE_GIT_EXCLUDES}"))
    if git:
        out.env["GIT_CONFIG_COUNT"] = str(len(git))
        for i, (key, value) in enumerate(git):
            out.env[f"GIT_CONFIG_KEY_{i}"] = key
            out.env[f"GIT_CONFIG_VALUE_{i}"] = value
    return out


def _render_github(
    out: Rendered,
    fields: Mapping[str, str],
    git: list[tuple[str, str]],
    helpers: list[str],
    enterprise: list[str],
    store: str,
) -> None:
    host, token = fields["host"], fields["token"]
    out.env[_github_env(host)] = token
    if host != GITHUB_HOST:
        enterprise.append(host)
    helpers.append(f"https://x-access-token:{quote(token, safe='')}@{host}")
    section = f"credential.https://{host}.helper"
    # The empty value drops the machine's own helpers, which could ask on a screen.
    git += [(section, ""), (section, f"store --file={shlex.quote(store)}")]
    bare = host.partition(":")[0]
    for ssh in (f"git@{bare}:", f"ssh://git@{bare}/"):
        git.append((f"url.https://{host}/.insteadOf", ssh))
    for key, name in (("user.name", "git_name"), ("user.email", "git_email")):
        if fields.get(name) and not any(k == key for k, _ in git):
            git.append((key, fields[name]))


def _render_aws(fields: Mapping[str, str], credentials: list[str], config: list[str]) -> None:
    profile = fields["profile"]
    credentials += [
        f"[{profile}]",
        f"aws_access_key_id = {fields['access_key_id']}",
        f"aws_secret_access_key = {fields['secret_access_key']}",
    ]
    if fields.get("session_token"):
        credentials.append(f"aws_session_token = {fields['session_token']}")
    config.append("[default]" if profile == AWS_DEFAULT_PROFILE else f"[profile {profile}]")
    if fields.get("region"):
        config.append(f"region = {fields['region']}")


def _ignored(path: str) -> str:
    """``path`` as a literal gitignore pattern."""
    return re.sub(r"([\\*?\[\] !#])", r"\\\1", path)


__all__ = [
    "KINDS",
    "KIND_AWS",
    "KIND_ENV",
    "KIND_FILE",
    "KIND_GITHUB",
    "MAX_FILE_CHARS",
    "Rendered",
    "SecretFieldError",
    "available_as",
    "check_fields",
    "claims",
    "collides",
    "render",
    "secret_fields",
]
