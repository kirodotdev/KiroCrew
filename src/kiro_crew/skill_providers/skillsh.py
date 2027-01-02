"""skills.sh provider — public skill registry search and fetch.

skills.sh exposes a public REST API (no auth for reads) that returns
skill metadata including GitHub repo URLs. Installation reads the skill's
files out of the registry's own download bundle (``fetch_skill_bundle``).

The SSRF screen, the redirect allowlist and the bounded body read all live in
``_http`` and are shared with every other provider; the names re-exported below
are thin bindings of this provider's own allowlist and audit label onto that one
implementation.
"""

from __future__ import annotations

import asyncio
import logging
import urllib.parse
from dataclasses import dataclass
from pathlib import PurePath, PurePosixPath
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.constants import WINDOWS_DEVICE_STEMS
from kiro_crew.skill_providers import _http
from kiro_crew.skill_providers.base import (
    INSTALL_RECORD,
    SkillProviderError,
    SkillSearchResult,
    digest_install_key,
)

logger = logging.getLogger(__name__)

# skills.sh API base (no trailing slash)
_API_BASE = "https://skills.sh/api"

# User-Agent for our requests (good citizenship)
_USER_AGENT = _http.USER_AGENT

# Maximum response body size (1 MiB). Rationale in ``_http.MAX_RESPONSE_BYTES``.
_MAX_RESPONSE_BYTES = _http.MAX_RESPONSE_BYTES

# Read ceiling for the install-bundle download only. The discover handler refuses
# a bundle whose decoded files total over 5 MiB, but this ceiling counts the raw
# JSON body, which JSON escaping makes larger than the files it carries, so it
# sits above that guard: a bundle the handler would accept is read whole instead
# of being cut short and reported as "not found or empty". Search and every
# other fetch keep the 1 MiB default.
_MAX_BUNDLE_RESPONSE_BYTES = 6 * 1024 * 1024


def _s(v: Any) -> str:
    """Coerce one provider-supplied value to str — non-strings become ''.

    skills.sh rows are external input, and a non-string that survives into a
    ``SkillSearchResult`` crashes a consumer far from here: a numeric ``id``
    reaches ``_slugify``'s ``raw.strip()`` in the discover handler and 500s the
    request. Coercing to '' is what lets one falsiness test at the call site
    drop the row; this helper never drops anything itself.
    """
    return v if isinstance(v, str) else ""


@dataclass
class SkillsShConfig:
    """Configuration for the skills.sh provider."""

    enabled: bool = True

    # This module's SSRF host allowlist does not reach the base: `_is_allowed_host`
    # gates redirect targets only, so an initial URL built from this field is
    # checked by `_is_internal_url` alone. That rejects internal, private and
    # loopback addresses, but it does not require HTTPS and does not hold the host
    # to `_ALLOWED_HOSTS`. Any caller that lets a user set this must validate the
    # base URL itself before constructing the provider. The platform `discovery`
    # policy allowlist that `api_base` below feeds is a separate, policy-level gate.
    api_base: str = _API_BASE


class SkillsShProvider:
    """Provider that searches and fetches skills from skills.sh."""

    def __init__(self, config: SkillsShConfig | None = None) -> None:
        self._config = config or SkillsShConfig()

    @property
    def api_base(self) -> str:
        """The registry base URL this provider fetches from.

        Public because the platform ``discovery`` policy allowlists a registry by
        URL rather than by name: the name is a self-chosen label, while the base
        URL is what determines where skill content comes from.
        """
        return self._config.api_base

    @property
    def name(self) -> str:
        return "skillsh"

    def install_slug(self, skill_id: str) -> str:
        """The local key for *skill_id*: a readable label plus a digest of the id.

        The handler's default ``_slugify(id)`` lowercases, folds ``/`` onto ``-``
        and cuts at 64 characters, so distinct ids (``a/b-c/d`` and ``a-b/c/d``,
        or two skills of one long ``owner/repo``) share a key and a Reinstall
        replaces the other skill. The digest covers the whole id, so they cannot.
        It is taken over the lowercased id, as the old key was: GitHub owner and
        repository names ignore case, so ids that differ only in case name one skill.
        """
        ident = skill_id.strip().lower()
        return digest_install_key(ident.rsplit("/", 1)[-1], ident) if ident else ""

    def install_record(self, skill_id: str) -> dict[str, str]:
        """The record the install handler writes into an install of *skill_id*.

        skills.sh bundles carry no provenance, so the handler writes this one after
        the bundle's own files. The id is normalised as ``install_slug`` keys it.
        """
        return {"provider": "skillsh", "id": skill_id.strip().lower()}

    def is_install_of(self, record: dict[str, Any], skill_id: str) -> bool:
        """Whether a folder's *record* is the one an install of *skill_id* writes.

        Optional protocol surface (see ``base.py``).
        """
        return record == self.install_record(skill_id)

    @property
    def display_name(self) -> str:
        return "skills.sh"

    def is_available(self) -> bool:
        return self._config.enabled

    async def search(self, query: str, *, limit: int = 20) -> list[SkillSearchResult]:
        """Search skills.sh catalog via their public API."""
        if not query.strip():
            return []

        url = f"{self._config.api_base}/search?q={urllib.parse.quote(query)}&limit={limit}"
        try:
            data = await _fetch_json(url)
        except _http.FetchError as exc:
            raise _fetch_failure(exc, "search") from None
        if data is None:
            return []

        # skills.sh returns {"skills": [...]} or a flat list — handle both.
        # Guard the scalar case too: a JSON string/number body ("maintenance",
        # an error page) is not a list and has no .get() (AttributeError), and
        # {"skills": null} yields a non-list -> items[:limit] raises TypeError.
        # Either way ProviderRegistry.search would swallow it and silently zero
        # ALL skillsh results. Coerce anything that isn't a list to [] instead.
        raw_items = data.get("skills") if isinstance(data, dict) else data
        items: list[Any] = raw_items if isinstance(raw_items, list) else []
        results: list[SkillSearchResult] = []
        for item in items[:limit]:
            if not isinstance(item, dict):
                continue
            # skills.sh search response shape:
            # {"id": "owner/repo/skill-name", "skillId": "skill-name",
            #  "name": "skill-name", "installs": N, "source": "owner/repo"}
            source = _s(item.get("source"))
            repo_url = f"https://github.com/{source}" if source else ""
            try:
                installs = int(item.get("installs", 0) or 0)
            except (TypeError, ValueError, OverflowError):
                # OverflowError: ``1e999`` parses as an infinite float. One bad row
                # loses its count, never the provider's whole result list.
                installs = 0
            skill_ident = _s(item.get("id")) or _s(item.get("skillId")) or _s(item.get("name"))
            if not skill_ident:
                continue  # entry without a usable string identifier — drop it
            # A non-string tag reaches the discover handler's per-field
            # redactor and 500s the whole response, so drop it here.
            raw_tags = item.get("tags", [])
            tags = [t for t in raw_tags if isinstance(t, str)] if isinstance(raw_tags, list) else []
            results.append(
                SkillSearchResult(
                    id=skill_ident,
                    name=_s(item.get("name")) or _s(item.get("skillId")),
                    description=_s(item.get("description")),
                    provider=self.name,
                    repo_url=repo_url,
                    # `source` is the registry's "owner/repo" identifier, not a
                    # filesystem path, so the separator is always "/". Take the
                    # owner segment without building the whole list.
                    author=source.partition("/")[0],
                    tags=tags,
                    installs=installs,
                )
            )
        return results

    async def fetch_skill_content(self, skill_id: str) -> str | None:
        """Fetch the SKILL.md content for a skill via skills.sh download API.

        Uses GET /api/download/{id} which returns a JSON bundle with all
        skill files. We extract SKILL.md (or AGENTS.md as fallback) from
        the bundle. For full bundle installation, use fetch_skill_bundle().
        """
        bundle = await self.fetch_skill_bundle(skill_id)
        if bundle is None:
            return None

        # SKILL.md first, then AGENTS.md, then any .md. First match in bundle
        # order wins at each tier.
        for wanted in ("SKILL.md", "AGENTS.md"):
            named = next((f for f in bundle if f[0] == wanted), None)
            if named:
                return named[1]
        any_md = next((f for f in bundle if f[0].endswith(".md")), None)
        return any_md[1] if any_md else None

    async def fetch_skill_bundle(self, skill_id: str) -> list[tuple[str, str]] | None:
        """Fetch the full skill bundle (all files) from skills.sh.

        Returns a list of (relative_path, content) tuples, or None when there is
        nothing to install (a malformed id, or a bundle with no usable file). A
        fetch that fails raises ``SkillProviderError`` with the reason, as does, on
        Windows, a bundle with a file name Windows cannot hold.
        Uses GET /api/download/{id} which returns all skill files.
        """
        # The skills.sh id is an "owner/repo/skill" path whose slashes are real
        # path segments. The download route is /api/download/{owner}/{repo}/{skill},
        # so the slashes MUST survive into the URL (safe="/"). Encoding them
        # (safe="") collapses the id into a single segment, misses the API route,
        # and skills.sh returns its HTML SPA page instead of the JSON bundle, so
        # the install surfaces as "not found or empty on skillsh". We still block
        # traversal and smuggling: reject any empty, "." or ".." segment (which
        # also covers a leading, trailing, or doubled slash), and quote() keeps
        # encoding "?", "#", space, and similar so a query string cannot be
        # smuggled in.
        if not skill_id or any(seg in ("", ".", "..") for seg in skill_id.split("/")):
            logger.debug("Rejecting malformed skill_id for download: %r", skill_id)
            return None
        url = f"{self._config.api_base}/download/{urllib.parse.quote(skill_id, safe='/')}"
        try:
            data = await _fetch_json(url, bundle=True)
        except _http.FetchError as exc:
            raise _fetch_failure(exc, "download") from None
        # skills.sh is untrusted external input: an error/maintenance payload (or
        # a CDN interposing its SPA HTML) can be valid JSON that is not an object,
        # so guard the shape before .get() — a bare data.get() on a list/str/number
        # raises AttributeError and the caller converts a clean not-found into a
        # misleading 502 + spurious error audit. Mirrors the isinstance guard in
        # search() above.
        if not isinstance(data, dict):
            return None

        files = data.get("files")
        if not isinstance(files, list) or not files:
            return None

        result: dict[str, str] = {}
        sent: list[str] = []
        for f in files:
            # Each entry and its path/contents are attacker-controllable. A
            # non-dict entry crashes at f.get(); a truthy non-string contents
            # (e.g. a JSON number) survives the checks below and later blows up
            # the install handler's `c.encode("utf-8")` with AttributeError; a
            # non-string path raises TypeError at the `".." in path` check.
            # Coerce/drop instead of trusting, matching search()'s idiom.
            if not isinstance(f, dict):
                continue
            path = f.get("path", "")
            contents = f.get("contents", "")
            if not isinstance(path, str) or not isinstance(contents, str):
                continue
            if not path or not contents:
                continue
            # Skip paths with traversal attempts
            if ".." in path or path.startswith("/"):
                continue
            sent.append(path)
            # One entry per path (this platform's separators), the first: what the preview reads.
            result.setdefault(PurePath(path).as_posix(), contents)

        # An install writes its record under this name, so a bundle with a file or
        # folder there could not be installed as previewed. Refused by name, for preview
        # and install alike, as the GitHub provider refuses a dot-prefixed path.
        if any(path.split("/", 1)[0].lower() == INSTALL_RECORD for path in result):
            raise SkillProviderError(
                "refused",
                f"This skill has a file or folder named {INSTALL_RECORD}, "
                "the name an install uses.",
            )
        if result and platform_compat.IS_WINDOWS:
            # The paths as sent, since on Windows the fold above reads a backslash as a
            # separator, which can merge two entries or root one before this check sees it.
            names = sent
            if "SKILL.md" not in result and "AGENTS.md" in result:
                # The install writes AGENTS.md's text to SKILL.md, which a folder would block.
                names.append("SKILL.md")
            if problem := await asyncio.to_thread(_windows_name_problem, names):
                raise SkillProviderError(
                    "refused", f"Can't install this skill on Windows: {problem}."
                )
        return list(result.items()) if result else None


# Characters Windows does not allow in a file name. A colon costs most: NTFS reads
# ``notes:v2.md`` as a stream on an empty ``notes``, and the write appears to succeed.
_WINDOWS_RESERVED_CHARS = frozenset('<>:"\\|?*')

# Control characters (C0, DEL and C1), refused as the dashboard's upload check does.
_CONTROL_CHARS = frozenset(map(chr, [*range(0x20), *range(0x7F, 0xA0)]))

# Names Windows keeps for a device in any folder and with any extension: the
# shared stems, plus the console names and superscript ports app storage refuses.
_SUPERSCRIPT_PORTS = {port + digit for port in ("com", "lpt") for digit in "\u00b9\u00b2\u00b3"}
_WINDOWS_DEVICE_NAMES = WINDOWS_DEVICE_STEMS | {"conin$", "conout$"} | _SUPERSCRIPT_PORTS

# Room for each name in a refusal naming one path, two, or two and a folder: all fit in 300.
_SHOWN_ONE, _SHOWN_TWO, _SHOWN_THREE = 180, 100, 60


def _fold(name: str) -> str:
    # Upper case, then case folding. Two names that either step makes equal count
    # as one, which covers every pairing the other name checks treat as one.
    return name.upper().casefold()


def _shown(name: str, room: int = _SHOWN_THREE) -> str:
    pieces = [ch if ch.isprintable() else ascii(ch)[1:-1] for ch in name]
    text = "".join(pieces)
    if len(text) <= room:
        return f"'{text}'"
    # Both ends stay, the first folder and the file, cut between characters, never in an escape.
    room -= 3
    head = tail = ""
    for piece in reversed(pieces):
        if len(tail) + len(piece) > room // 2:
            break
        tail = piece + tail
    for piece in pieces:
        if len(head) + len(piece) > room - len(tail):
            break
        head += piece
    return f"'{head}...{tail}'"


def _windows_name_problem(paths: list[str]) -> str:
    """Why Windows cannot hold the bundle's files under these names, or ``''``.

    Windows refuses some names and quietly changes others: ``what?.md`` fails the write, ``trail.``
    lands on ``trail``, and ``Run.py`` and ``run.py`` are one file. Asked of the whole set before
    anything is written, so the install is refused with the file's name, not left short of a file.

    Unlike the GitHub provider's allowlist, this refuses only names Windows cannot hold and a few it
    can, such as DEL and C1 control characters and pairs that upper-casing and case folding make
    equal, like ``straße.md`` and ``strasse.md``; a name with a space or a letter outside ASCII
    installs as elsewhere. Folders that differ only in case pass when no file in them collides,
    since Windows merges them, as do a file listed twice with one spelling and two spellings of a
    top-level SKILL.md or AGENTS.md, which the install may write to one file.
    """
    # One entry per name per folder, folded and as spelled: linear in the paths' total length.
    folded: dict[tuple[int, str], tuple[int, int, bool, str]] = {}
    spelled: dict[tuple[int, str], int] = {}
    for path in paths:
        parts = PurePosixPath(path).parts
        folder = as_spelled = 0
        for index, segment in enumerate(parts):
            bad = next((ch for ch in segment if ch in _WINDOWS_RESERVED_CHARS), None)
            if bad is not None:
                return (
                    f"{_shown(path, _SHOWN_ONE)} has {_shown(bad)}, which Windows does "
                    "not allow in a file name"
                )
            bad = next((ch for ch in segment if ch in _CONTROL_CHARS), None)
            if bad is not None:
                return (
                    f"{_shown(path, _SHOWN_ONE)} has the control character {_shown(bad)} "
                    "in its name"
                )
            if segment.endswith((".", " ")):
                end = "a dot" if segment.endswith(".") else "a space"
                return f"{_shown(path, _SHOWN_ONE)} has a name ending in {end}, which Windows drops"
            stem = segment.split(".", 1)[0].rstrip(" ")
            if _fold(stem) in _WINDOWS_DEVICE_NAMES:
                return (
                    f"{_shown(path, _SHOWN_ONE)} uses {_shown(stem)}, a name Windows keeps "
                    "for a device"
                )
            is_file = index == len(parts) - 1
            as_spelled = spelled.setdefault((as_spelled, segment), len(spelled) + 1)
            folder, first_spelled, first_is_file, first_path = folded.setdefault(
                (folder, _fold(segment)), (len(folded) + 1, as_spelled, is_file, path)
            )
            if is_file == first_is_file and (first_spelled == as_spelled or not is_file):
                continue
            if is_file and first_is_file:
                if index == 0 and _fold(segment) in ("skill.md", "agents.md"):
                    continue  # the install may land it on the earlier spelling, as elsewhere
                pair = f"{_shown(path, _SHOWN_TWO)} and {_shown(first_path, _SHOWN_TWO)}"
                return f"{pair} are one name when case is ignored"
            pair = f"{_shown(path)} and {_shown(first_path)}"
            ignoring = "" if first_spelled == as_spelled else " when case is ignored"
            return f"{pair} need {_shown(segment)} as both a file and a folder{ignoring}"
    return ""


def _fetch_failure(exc: _http.FetchError, what: str) -> SkillProviderError:
    """Turn a failed skills.sh fetch into the reason the user reads.

    Built from fixed text and the status code only -- never the response body
    or the URL. *what* is ``search`` or ``download``.
    """
    if exc.rate_limited:
        return SkillProviderError(
            "rate_limited", "skills.sh is limiting requests. Try again in a few minutes."
        )
    if exc.status == 404 and what == "download":
        return SkillProviderError("not_found", "skills.sh has no skill with that id.")
    if exc.reason == "too_large":
        return SkillProviderError("refused", "skills.sh sent a bundle over the size limit.")
    if exc.reason == "decode":
        return SkillProviderError("unavailable", "skills.sh sent an answer that could not be read.")
    detail = f" (HTTP {exc.status})" if exc.status else ""
    return SkillProviderError("unavailable", f"Could not reach skills.sh{detail}.")


async def _fetch_json(url: str, *, bundle: bool = False) -> Any | None:
    """Fetch JSON from a URL. Raises ``_http.FetchError`` when the fetch fails.

    Calls the module-global ``_sync_fetch_json`` so a test may patch this
    provider's fetch without reaching into ``_http``. ``bundle`` selects the
    larger install-bundle read ceiling and is forwarded only when set, so every
    other fetch calls ``_sync_fetch_json(url)`` with the URL alone.
    """
    if bundle:
        return await _http.run_off_loop(lambda: _sync_fetch_json(url, bundle=True))
    return await _http.run_off_loop(lambda: _sync_fetch_json(url))


def _sync_fetch_json(url: str, *, bundle: bool = False) -> Any | None:
    """Synchronous JSON fetch (for the executor), bounded and SSRF-screened."""
    return _http.sync_fetch_json(
        url,
        allowed_hosts=_ALLOWED_HOSTS,
        internal_check=_is_internal_url,
        headers={"User-Agent": _USER_AGENT},
        max_bytes=_MAX_BUNDLE_RESPONSE_BYTES if bundle else _MAX_RESPONSE_BYTES,
        raise_on_failure=True,
    )


def _audit_ssrf_blocked(url: str, host: str, canonical_host: str) -> None:
    """Emit a SEL audit event for a blocked SSRF-to-internal-IP attempt here.

    A separate function rather than a direct ``_http.audit_ssrf_blocked``
    reference so this provider's audit label is fixed in one place and so a test
    can observe the guard firing by patching this name.
    """
    _http.audit_ssrf_blocked("skillsh", url, host, canonical_host)


def _is_internal_url(url: str) -> bool:
    """This provider's binding of the shared internal-address screen.

    Reads ``_audit_ssrf_blocked`` from the module globals at call time, so
    patching that name observes the guard.
    """
    return _http.is_internal_url(url, audit=_audit_ssrf_blocked)


# Hosts a fetch may be REDIRECTED to; the initial URL is checked by
# `_is_internal_url` alone (see `SkillsShConfig.api_base`). Every request this
# module makes starts at the configured skills.sh API base, so the GitHub hosts
# are here only as redirect targets of the download endpoint, which serves
# bundle payloads from GitHub's raw, media and objects CDNs. A redirect to ANY
# other host —
# including an internal DNS name that would resolve to a private address
# (DNS-rebinding style SSRF) — is refused. Keep this list tight: add hosts
# only for a concrete, observed redirect target.
_ALLOWED_HOSTS = frozenset(
    {
        "skills.sh",
        "www.skills.sh",
        "github.com",
        "raw.githubusercontent.com",
        "objects.githubusercontent.com",
        "media.githubusercontent.com",
        "codeload.github.com",
    }
)


def _is_allowed_host(url: str) -> bool:
    """True iff *url* is HTTPS on a host this provider may be redirected to."""
    return _http.is_allowed_host(url, _ALLOWED_HOSTS)
