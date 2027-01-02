"""The macOS Seatbelt profile a sandboxed agent spawn runs under.

:func:`render_seatbelt_profile` renders a :class:`~kiro_crew.sandbox_plan.ConfinementPlan`
as ``sandbox-exec`` profile text: a read deny over each masked tree (with the private
windows and the exposed files carved back out), write and hardlink denies over the trees
whose writes matter, and the approved write carve-outs last, because Seatbelt is
last-match-wins between an allow and a deny. What is masked, sealed or re-opened is the
plan's decision; this module only spells it as rules. ``kiro_crew.sandbox`` plans the
spawn, writes the text to ``<config_dir>/run`` and wraps the command in
``sandbox-exec -f <profile>`` (``sandbox_exec_argv``).
"""

from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.sandbox_plan import ConfinementPlan


_SEATBELT_PROFILE = """\
(version 1)
(allow default)
{deny_rules}
"""


def _quoted(path: str) -> str:
    """Escape *path* so it stays one literal SBPL string.

    Double quotes are always escaped. Backslashes are escaped wherever they are a
    filename character (every host that runs ``sandbox-exec``); on Windows they are the
    path separator and no profile is ever executed, so they are left as the paths spell
    them and the rendered text reads like the paths do.
    """
    if os.sep == "/":
        path = path.replace("\\", "\\\\")
    return path.replace('"', '\\"')


def _metadata_allows(directories: tuple[str, ...]) -> list[str]:
    """Stat-only allows for the masked directories ``realpath`` walks through.

    ``realpath`` lstat()s every component, so a file re-opened inside a masked tree is
    unreachable by a program that canonicalizes its path first (a Node CLI resolving the
    ``--mcp-config`` it was handed) unless each masked directory above it may be stat'ed.
    Metadata only, literal paths only: no directory becomes listable and no sibling
    readable. Emitted after the mask's own denies, because an allow wins only over the
    denies before it.
    """
    return [f"(allow file-read-metadata (literal {json.dumps(d)}))" for d in directories]


def render_seatbelt_profile(plan: ConfinementPlan) -> str:
    """Render *plan* as a Seatbelt profile.

    Rule order is part of the contract: Seatbelt is deny-wins across deny rules and
    last-match-wins between an allow and a deny, so the operator's read-only layer comes
    first (every crew rule after it decides where both match) and the write carve-outs
    come last and override only the runtime parent's write seal.
    """
    rules: list[str] = []
    # The operator's read-only directories and their exceptions come FIRST: every crew
    # rule below is emitted later, so wherever one matches the same path it decides,
    # and the operator's layer can never re-open a crew mask or seal. Within the layer
    # the rules run shallowest path first, so each nested entry decides over the one
    # holding it -- ``/X`` read-only, ``/X/Docs`` writable, ``/X/Docs/Taxes`` read-only
    # again -- the same answer the Linux mount order gives. ``file-link`` stops a
    # hardlink giving a read-only file a writable second name (an exception re-allows
    # links to its own, already writable, files), and the literal write
    # denies on each read-only directory and its ancestors come after every allow, so a
    # rename cannot move a read-only tree out from under its path rule even when one of
    # those ancestors is itself a writable exception.
    layer = [(path, False) for path in plan.operator_readonly]
    layer += [(path, True) for path in plan.operator_writable]
    for path, writable in sorted(layer, key=lambda entry: (entry[0].count("/"), entry[0])):
        escaped = _quoted(path)
        if writable:
            rules.append(f'(allow file-write* (subpath "{escaped}"))')
            rules.append(f'(allow file-link (subpath "{escaped}"))')
        else:
            rules.append(f'(deny file-write* (subpath "{escaped}"))')
            rules.append(f'(deny file-link (subpath "{escaped}"))')
    for target in plan.operator_ancestor_guards:
        rules.append(f'(deny file-write* (literal "{_quoted(target)}"))')
    # Each exception's OWN name too, in every spelling the plan carries: its subpath
    # allow matches the directory itself, so without this the agent could move the
    # exception aside and plant a link to a read-only sibling under its name, which
    # the next plan would re-open. Writes inside the exception are other paths and
    # stay allowed.
    for target in plan.operator_writable:
        rules.append(f'(deny file-write* (literal "{_quoted(target)}"))')
    for mask in plan.masks:
        if mask.origin != "tier":
            continue
        if mask.windows:
            # A private window (the spawn's own scratch) inside a masked tree: deny the
            # tree except the window, in every direction, so siblings stay hidden while
            # the process keeps read-write on its own directory.
            exceptions = " ".join(f"(require-not (subpath {json.dumps(w)}))" for w in mask.windows)
            predicate = f"(require-all (subpath {json.dumps(mask.path)}) {exceptions})"
            for operation in ("file-read*", "file-write*", "file-link"):
                rules.append(f"(deny {operation} {predicate})")
            # ...but stat on the masked directories ABOVE each window stays allowed, so a
            # harness that canonicalizes its $TMPDIR does not fail on its own window.
            rules.extend(_metadata_allows(mask.window_ancestors))
            continue
        if mask.cancelled:
            # A lifted governance cache stays READ-only: the write and hardlink denies
            # hold and only the read deny is dropped. Mirrors readonly_dirs on Linux.
            if mask.read_only_when_cancelled:
                sealed = _quoted(mask.path)
                rules.append(f'(deny file-write* (subpath "{sealed}"))')
                rules.append(f'(deny file-link (subpath "{sealed}"))')
            continue
        escaped = _quoted(mask.path)
        if mask.exposed:
            exceptions = " ".join(f'(require-not (literal "{_quoted(f)}"))' for f in mask.exposed)
            hidden = f'(require-all (subpath "{escaped}") {exceptions})'
        else:
            hidden = f'(subpath "{escaped}")'
        rules.append(f"(deny file-read* {hidden})")
        if mask.unlink_sealed:
            # The read deny is a path rule, so an entry moved out of the tree, or the tree
            # renamed (subpath matches its root too), is readable at its new name. Deny the
            # unlink half of a rename or delete over the same paths; writing in place and
            # creating files stay allowed.
            rules.append(f"(deny file-write-unlink {hidden})")
        if mask.write_sealed:
            # Linux bind-masks these roots away, which blocks both directions; macOS
            # needs an explicit write deny as well. Governance metadata is a trust root,
            # a writable voice-runtime image would race the gateway's decoder spawn, and
            # a crew-home secret that is read-denied but writable can still be
            # OVERWRITTEN. Not every mask: ``.aws`` is rewritten legitimately when a tool
            # refreshes a cached token.
            rules.append(f'(deny file-write* (subpath "{escaped}"))')
            if mask.literal_write_sealed:
                # A leaf may be a plain file; whether a subpath rule alone reaches a
                # plain-file anchor is not checked against the kernel, so emit the literal
                # too -- redundant if subpath covers files, load-bearing if it does not.
                rules.append(f'(deny file-write* (literal "{escaped}"))')
        # Deny creating a HARDLINK whose target is under this dir: ``file-read*`` is
        # path-based, so a hardlink at a non-denied path would read the same inode past
        # the deny. ``file-link`` fires on the link TARGET.
        rules.append(f'(deny file-link (subpath "{escaped}"))')
        # A file-shaped leaf also takes the LITERAL read and hardlink denies, matching the
        # literal write deny above and the ``file-read*``/``file-link`` literal forms the
        # caller-origin masks below already emit. Whether a subpath rule alone covers a
        # plain-file anchor has never been checked against the kernel, so the three
        # directions emit the same pair of spellings rather than trusting subpath to reach
        # the leaf for read and link but not write: the literal is redundant if subpath
        # covers files and load-bearing if it does not. Only when there is no read
        # carve-out (a crew-secret leaf has none), so the literal cannot re-open an exposed
        # file the subpath require-all above deliberately spared.
        if mask.literal_write_sealed and not mask.exposed:
            rules.append(f'(deny file-read* (literal "{escaped}"))')
            rules.append(f'(deny file-link (literal "{escaped}"))')
        rules.extend(_metadata_allows(mask.exposed_ancestors))

    # The voice image lives below ``run``. That parent stays readable (the launcher is
    # stored there), but every write through both spellings is denied, and literal
    # ancestor rules stop an agent renaming a parent around the subtree deny.
    for target in plan.runtime_parents:
        escaped = _quoted(target)
        rules.append(f'(deny file-write* (literal "{escaped}"))')
        rules.append(f'(deny file-write* (subpath "{escaped}"))')
        rules.append(f'(deny file-link (subpath "{escaped}"))')
    for target in plan.runtime_ancestor_guards:
        rules.append(f'(deny file-write* (literal "{_quoted(target)}"))')
    # The project folder's own rename guard denies only the unlink half of a rename or
    # delete, like a hidden home file below: a full write deny on the folder would make
    # ``access(W_OK)`` on it fail, and build tools that check it refuse to run.
    for target in plan.project_root_guards:
        rules.append(f'(deny file-write-unlink (literal "{_quoted(target)}"))')
    # The crew data home's ceilings: readable but never writable. A ceiling may be a
    # file (``literal``) or a directory (``subpath``), and ``file-link`` stops the agent
    # minting a writable alias to the same inode.
    for target in plan.readonly:
        escaped = _quoted(target)
        rules.append(f'(deny file-write* (literal "{escaped}"))')
        rules.append(f'(deny file-write* (subpath "{escaped}"))')
        rules.append(f'(deny file-link (subpath "{escaped}"))')
    # A hidden home file is held at its name the same way: it cannot be renamed or
    # deleted, while writing it in place stays allowed.
    for target in plan.files:
        escaped = _quoted(target)
        rules.append(f'(deny file-read* (literal "{escaped}"))')
        rules.append(f'(deny file-write-unlink (literal "{escaped}"))')
        rules.append(f'(deny file-link (literal "{escaped}"))')

    for mask in plan.masks:
        if mask.origin != "caller":
            continue
        if mask.windows:
            # Deny the tree except the window, in every direction: the window is the
            # process's own state, so it stays read-WRITE, while every sibling -- and
            # anything installed into the tree after the profile was built -- stays
            # denied. An exposed file and a read-only window keep their READ carve-out
            # only. A path rule reads the live tree, so a read-only window shows files
            # written after the spawn.
            read_exceptions = " ".join(
                f"(require-not (subpath {json.dumps(w)}))" for w in mask.windows
            ) + "".join(f" (require-not (literal {json.dumps(f)}))" for f in mask.exposed)
            write_exceptions = "".join(
                f" (require-not (subpath {json.dumps(w)}))"
                for w in mask.windows
                if w not in plan.readonly_windows
            )
            subpath = f"(subpath {json.dumps(mask.path)})"
            rules.append(f"(deny file-read* (require-all {subpath} {read_exceptions}))")
            written = f"(require-all {subpath}{write_exceptions})" if write_exceptions else subpath
            for operation in ("file-write*", "file-link"):
                rules.append(f"(deny {operation} {written})")
            ancestors = (*mask.window_ancestors, *mask.exposed_ancestors)
            rules.extend(_metadata_allows(tuple(dict.fromkeys(ancestors))))
            continue
        if mask.cancelled:
            continue
        escaped = _quoted(mask.path)
        if mask.exposed:
            exceptions = " ".join(f'(require-not (literal "{_quoted(f)}"))' for f in mask.exposed)
            rules.append(f'(deny file-read* (require-all (subpath "{escaped}") {exceptions}))')
        else:
            rules.append(f'(deny file-read* (subpath "{escaped}"))')
        rules.append(f'(deny file-write* (subpath "{escaped}"))')
        rules.append(f'(deny file-link (subpath "{escaped}"))')
        # BOTH shapes, because most caller masks are plain FILES: whether a subpath rule
        # alone covers a plain file has never been checked against the kernel, and this
        # mask is the only compensating control for a harness whose passive reads never
        # reach the gate. The literal is redundant if subpath covers files, and
        # load-bearing if it does not.
        rules.append(f'(deny file-read* (literal "{escaped}"))')
        rules.append(f'(deny file-write* (literal "{escaped}"))')
        rules.append(f'(deny file-link (literal "{escaped}"))')
        rules.extend(_metadata_allows(mask.exposed_ancestors))

    if plan.hide_ssh:
        # Deny all access except reading known_hosts; hardlinking any key out of the
        # subtree is denied too, with no known_hosts exception.
        ssh_escaped = _quoted(plan.ssh_dir)
        ssh_kh_escaped = _quoted(plan.ssh_known_hosts)
        rules.append(
            f'(deny file-read* (require-all (subpath "{ssh_escaped}")'
            f' (require-not (literal "{ssh_kh_escaped}"))))'
        )
        rules.append(f'(deny file-write* (subpath "{ssh_escaped}"))')
        rules.append(f'(deny file-link (subpath "{ssh_escaped}"))')

    # Host UNIX sockets the agent must not connect to. ``(allow default)`` lets a
    # sandboxed process connect() to any socket its uid can reach, and these listeners
    # trust that uid alone. No rule below allows network-outbound, so nothing re-opens
    # them. The ``#"..."`` form is a raw string: a regex backslash stays one backslash.
    for pattern in plan.denied_socket_patterns:
        if '"' in pattern or "\n" in pattern:
            # The producer escapes both; refusing here keeps a stray one from ending the
            # raw string early and turning the rest of the pattern into profile syntax.
            raise ValueError(f"unrenderable socket deny pattern: {pattern!r}")
        rules.append(f'(deny network-outbound (remote unix-socket (path-regex #"{pattern}")))')
    # A connect deny matches the path, so a socket in an agent-writable dir must not be
    # renamed (``file-write*`` covers the unlink of the old name) or hard-linked
    # (``file-link`` fires on the target) to a name the deny does not match.
    for pattern in plan.sealed_socket_patterns:
        if pattern not in plan.denied_socket_patterns:
            raise ValueError(f"sealed socket pattern is not denied: {pattern!r}")
        rules.append(f'(deny file-write* (regex #"{pattern}"))')
        rules.append(f'(deny file-link (regex #"{pattern}"))')

    # Write carve-outs, validated against every seal above and emitted LAST. The
    # subtree's ``file-link`` deny stays in force: a probe scratch dir never needs to
    # mint hardlinks, and the deny stops aliasing a sealed inode into the window.
    for spelling in plan.writable:
        rules.append(f'(allow file-write* (subpath "{_quoted(spelling)}"))')

    return _SEATBELT_PROFILE.format(deny_rules="\n".join(rules))
