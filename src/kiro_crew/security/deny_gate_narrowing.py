"""The shipped-row narrowings of the command deny gate's regex tier.

:func:`kiro_crew.security.deny_gate.is_denied` lets a shipped catalog row through on a
command that one of these readings proves benign: a plain ``aws s3`` download
(:func:`_s3_download_narrows`), an nc input redirect that belongs to another command
(:func:`_nc_redirect_narrows`) or an inert search that names the ``--data @`` form
(:func:`_file_body_narrows`). :func:`_deny_exception_mechanism_for` names the SEL mechanism
the granted exception is audited under. The deny gate imports those four names from here.
Each reads its predicate from ``s3_direction`` or ``exfil_bash`` through the package's
``_submodule`` resolver when it is called, so the package imports this module at its foot
with the other owners that read the resolver.
"""

from __future__ import annotations

from kiro_crew.security import _submodule
from kiro_crew.security import guest_platform as _guest_platform

#: SEL ``mechanism`` value for the s3 download narrowing. Distinct from the glob
#: carve-out map's ``_DENY_EXCEPTIONS`` so the audit trail can tell the two apart.
_S3_DOWNLOAD_MECHANISM = "_S3_DOWNLOAD"


def _deny_exception_mechanism_for(pattern: str) -> str:
    """The SEL mechanism name for the exception about to be granted.

    Pass 2 reaches the emitter from an OR of the glob carve-out and the s3
    download reading, so the branch alone cannot say which one fired. The s3
    reading applies only to its three rows, so membership decides the label.
    """
    if pattern in _submodule("s3_direction")._S3_TRANSFER_PATTERNS:
        return _S3_DOWNLOAD_MECHANISM
    if pattern == _submodule("exfil_bash")._NC_FILE_REDIRECT_PATTERN:
        return _NC_REDIRECT_SCOPE_MECHANISM
    if pattern == _submodule("exfil_bash")._FILE_BODY_PATTERN:
        return _FILE_BODY_SCOPE_MECHANISM
    return "_DENY_EXCEPTIONS"


_NC_REDIRECT_SCOPE_MECHANISM = "_NC_REDIRECT_SCOPE"

_FILE_BODY_SCOPE_MECHANISM = "_FILE_BODY_SCOPE"


def _file_body_narrows(
    pattern: str, raw: str, shipped: frozenset[str], posix_shell_only: bool = False
) -> bool:
    """Whether the shipped ``-d @`` / ``--data @`` file-body row is narrowed away
    on *raw*.

    The catalog regex matches the flag text anywhere, so a ``curl --data-binary @``
    written inside a search PATTERN is refused by the regex tier even though no
    curl runs. True only when :func:`~.exfil_bash._file_body_line_is_inert` reads
    the whole line as a benign search that reaches no HTTP client -- the same
    carve-out the substring tier already applies. An operator's own copy of the
    pattern is not shipped-only and keeps reading the full text.
    """
    exfil = _submodule("exfil_bash")
    if pattern != exfil._FILE_BODY_PATTERN or pattern not in shipped:
        return False
    # False on Windows, like the nc-redirect narrower: a Windows script hook runs
    # under cmd.exe, which reads `'` literally and splits on `&`, so the bash
    # reading this carve-out relies on is the wrong shell. Gating the regex tier
    # here keeps the row fail-closed on Windows without touching the substring
    # tier's own behaviour. A remote workspace's command runs in the guest's POSIX
    # shell (*posix_shell_only*), so it is read there.
    if _guest_platform.reads_windows() and not posix_shell_only:
        return False
    return exfil._file_body_line_is_inert(raw)


def _nc_redirect_narrows(
    pattern: str, raw: str, shipped: frozenset[str], posix_shell_only: bool = False
) -> bool:
    """Whether the shipped nc file-redirect row is narrowed away on *raw*.

    True only when :func:`~.exfil_bash._nc_redirect_line_allows` reads the whole
    line and finds every input redirect in a pipeline that names no nc, so the
    ``<`` the row matched belongs to another command. An operator's own copy of
    the pattern is not shipped-only and keeps reading the full text.
    """
    exfil = _submodule("exfil_bash")
    if pattern != exfil._NC_FILE_REDIRECT_PATTERN or pattern not in shipped:
        return False
    return exfil._nc_redirect_line_allows(raw, posix_shell_only=posix_shell_only)


def _s3_download_narrows(
    pattern: str,
    view: str,
    cache: dict[str, bool],
    raw: str = "",
    shipped: frozenset[str] = frozenset(),
    posix_shell_only: bool = False,
) -> bool:
    """Whether an ``aws s3 cp|mv|sync`` row is narrowed away on *view*.

    True only when :func:`~.s3_direction._s3_download_only` reads *view* as a
    sequence of statements whose every ``aws s3`` transfer is a plain download, so
    a command it cannot read in full -- an upload anywhere on the line, an
    unresolvable variable, a pipe, a subshell or a command substitution -- stays
    denied. It gets *raw*, the command before case folding, to refuse any non-ASCII,
    and narrows only a pattern in *shipped*, so an operator's own copy stays denied.
    Returns False for every other pattern. The verdict is cached per command: every
    matching segment would otherwise re-read the whole command.
    """
    s3 = _submodule("s3_direction")
    if pattern not in s3._S3_TRANSFER_PATTERNS or pattern not in shipped:
        return False
    key = f"{view}\0{raw}"
    verdict = cache.get(key)
    if verdict is None:
        verdict = s3._s3_download_only(view, raw, posix_shell_only=posix_shell_only)
        cache[key] = verdict
    return verdict
