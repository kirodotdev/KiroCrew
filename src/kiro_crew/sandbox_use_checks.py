"""Refuse a sealed file reached by a second name, at the point a command consumes it.

The spawn path only warns about such an alias (``sandbox_seals``); the refusal lives here,
where one launch, one ``cloud destroy`` or one model load is about to trust the file. One of
the owners ``kiro_crew.sandbox`` is carved into: every name here stays readable and patchable
as ``kiro_crew.sandbox.<name>``.
"""

from __future__ import annotations

import os
import shlex

from kiro_crew import platform_compat
from kiro_crew.config.paths import config_dir
from kiro_crew.sandbox_precreate import _CREW_NOFOLLOW_READONLY_FILE_LEAVES
from kiro_crew.sandbox_seals import _require_real_file_nofollow


def require_unaliased_cloud_config() -> None:
    """Refuse an aliased ``cloud.json`` at the point a launch consumes it.

    PUBLIC, and called from ``platform.defaults.DefaultRemoteProvisionerProvider`` where the
    saved block becomes a `FargateLaunchEngine`. That is the only place the alias matters: a
    write through an unsealed second name picks the container image a launch runs, and the
    task's execution role delivers the model credential into it.

    Placed here rather than on the spawn path so the refusal costs one lane's launch instead
    of every sandboxed spawn on a host whose files legitimately carry a second name. It is
    still unconditional on CONTENT -- an agent that can write through an alias does not need
    to swap a block it can create -- and reads no file contents, only ``lstat``.

    Platform-independent, and that is why it is one function rather than a check inside each
    launcher: the refusal is a fact about the NAME and never depended on the sealing
    mechanism, so a per-launcher copy would only give the two platforms something to drift
    on. Both mechanisms are name-based and neither follows a link -- a read-only bind seals a
    mount, a Seatbelt ``deny file-write*`` matches a pathname -- so in each case the alias
    reaches the same inode by a name the rule does not cover.
    """
    for leaf in _CREW_NOFOLLOW_READONLY_FILE_LEAVES:
        _require_real_file_nofollow(
            os.path.join(str(config_dir()), leaf),
            harm=(
                "choose the container image a Fargate launch runs, which is what the task's "
                "execution role delivers the model credential into"
            ),
            remedy=(
                "Make the path a lone regular file: replace a link with a regular file, or "
                "break the extra hardlink."
            ),
        )


def _delete_file_command(target: str, *, windows: "bool | None" = None) -> str:
    """The command an operator runs to delete *target*, in the shell they are actually in.

    A refusal's whole value is that the person reading it can act on it, so the remedy has to
    be a command that exists on their box. ``rm`` is not one on Windows outside PowerShell, and
    POSIX single quotes are not quoting characters to ``cmd`` at all -- so ``shlex.quote`` on a
    ``C:\\...`` path produces ``rm 'C:\\Users\\...'``, which names a command they do not have,
    quoted in a way their shell would not accept, for a file they do have.

    ``del`` is the one spelling that works in both shells a Windows operator is plausibly in:
    a ``cmd`` builtin, and a PowerShell alias for ``Remove-Item``. Double quotes are what both
    accept, and a Windows path cannot contain ``"``, so no escaping question arises.

    *windows* defaults to this host and exists as a PARAMETER so BOTH renderings are
    exercisable from one platform. Every platform defect in this area came from the same shape:
    a string written once, verified where it was written, and asserted as general. A default-only
    reading of ``IS_WINDOWS`` would leave the Windows branch measurable on Windows alone, which
    is how this one reached CI.
    """
    on_windows = platform_compat.IS_WINDOWS if windows is None else windows
    if on_windows:
        return f'del "{target}"'
    return f"rm {shlex.quote(target)}"


def require_unaliased_launch_state(path: str, *, fd: "int | None" = None) -> None:
    """Refuse an alias-backed launch record at the point a command consumes its tag.

    PUBLIC, and called from ``cloud.launch_state.LaunchState.load`` -- the one read every
    tag-consuming verb goes through, and the read ``cloud destroy`` resolves its target
    from. The harm is narrower than ``cloud.json``'s and just as unrecoverable: a write
    through an unsealed second name puts any tag in the record, and ``cloud destroy --yes``
    deletes the stack it names. ``cloud launch`` re-attaching to a forged tag is the same
    substitution, quieter.

    The record is sealed against agent writes on three layers already -- the file-write
    gate, the kernel read-only seal, and pre-creation so an absent name cannot be squatted
    -- and every one of those covers a PATH. An alias reaches the same inode by a name none
    of them names, which is exactly the gap this refuses; the layers are what keep an agent
    from creating the alias in the first place, and this is what stops a tag being consumed
    from one that already exists.

    Takes the path being READ rather than deriving it, so the file this checks and the file
    the caller goes on to consume cannot be two different files.

    *fd* is how the check stops being a check-then-use. Without it this ``lstat``s the NAME
    and the caller opens that name again, so the judged inode and the consumed inode are two
    resolutions with a window between them. ``LaunchState.load`` therefore calls this twice:
    once by name, which is what refuses a symlinked leaf and names the remedy, and once on
    the DESCRIPTOR the record's bytes were actually read from, after the read. The second
    call is what ties the answer to the inode that was consumed, so content that was never
    judged cannot be put in front of a caller by swapping the name in between.

    What that does NOT close, stated because the guard's value depends on it: an alias that
    existed EARLIER, was written through in place, and was unlinked before this read leaves a
    lone regular file holding forged bytes, and no ``lstat`` or ``fstat`` rule can see that
    an inode once had a second name. Closing that shape needs the tag verified through a
    channel the sandbox cannot reach, or the unbounded verb requiring an explicit ``--tag``;
    both are design choices for the launch lane rather than something this seam can decide.
    So this remains one layer of several -- what it now guarantees is that the layer answers
    about the right inode.

    NOT added to :data:`_CREW_NOFOLLOW_READONLY_FILE_LEAVES`. That list is walked where a
    spawn is prepared, so a leaf in it refuses every sandboxed spawn on a host whose files
    legitimately carry a second name (stow, chezmoi, ``rsync --link-dest``) -- the whole box
    for one command's exposure, and the regression a review already blocked once. The warn
    on the spawn path stays a warn.
    """
    _require_real_file_nofollow(
        path,
        harm=(
            "choose which stack `kirocrew cloud destroy --yes` deletes, and a deleted stack "
            "and its data do not come back"
        ),
        remedy=(
            f"Remove the aliased name with `{_delete_file_command(path)}`; `kirocrew cloud list` "
            "finds your instance again."
        ),
        fd=fd,
    )


def require_unaliased_model_file(path: str, *, fd: int) -> None:
    """Refuse an alias-backed loader file at the point a loader is about to trust it.

    PUBLIC, and called from ``embeddings._model_file_stamp_unaliased`` before llama.cpp maps
    the bundled GGUF, and from ``stt.models.ModelStore._verified_on_disk`` -- the single gate
    for "there is already a usable file here", which hashes the file and then hands its PATH
    to a native loader that reopens it. That gap is the whole exposure: a second name on the
    same inode is a writable handle onto bytes the digest already blessed, and the ``models``
    seal covers paths, so no mount or Seatbelt rule names the alias. The GGUF has no
    digest at load, which makes the same alias worse rather than harmless: nothing else
    stands between a write through it and the next load.

    Takes a DESCRIPTOR and nothing else, which is what makes this a check rather than a
    check-then-use. The judgement lands on the inode the digest was computed from, so a swap
    at the name between the hash and this call cannot put un-judged content in front of the
    loader. There is deliberately no by-name mode: ``O_NOFOLLOW`` on the loader's own open
    already refuses a symlinked leaf, reported as this same exception, and the loader's own
    walk (:func:`require_real_model_path`) is what refuses a symlink or junction at the
    directory components above it.

    Refuses the LOAD, not the spawn. The blast radius of refusing here is one model load on a
    host whose weights carry a second name; refusing on the spawn path would cost every
    sandboxed spawn on that host, which is the whole box for one file's exposure.

    What this does NOT close: an alias that existed earlier, was written through, and was
    unlinked before the check leaves a lone regular file holding forged bytes, and no
    ``fstat`` rule can see that an inode once had a second name; the whisper digest catches
    those bytes, and the GGUF has no digest at load. Nor does it see a descriptor opened
    through such an alias and still held. The whisper verifier judges before its first read
    and refuses an inode stamp that moves during the read, but a write through a held
    descriptor after the hash and before the native loader reopens the path is not seen.
    The seal and the file-write gate are what keep the agent from creating the alias at
    all; this is what stops bytes being consumed through one that already exists.
    """
    _require_real_file_nofollow(
        path,
        harm=(
            "replace the verified weights with bytes no digest covered, which the loader "
            "then reopens by name and uses for every later request"
        ),
        remedy=(
            "Replace the link with a plain copy: copy it to a temporary name in the same "
            "directory, then rename that copy over this path."
        ),
        fd=fd,
        subject="verified model file",
    )
