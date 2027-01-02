"""What an app's own agent adds to one spawn's sandbox plan (``acp.launch_app_masks``).

:class:`AppLayer` travels from ``sandbox_wrap.wrap_argv`` to the plan host
(``sandbox_argv._live_plan_host``): single files and sockets to hide, and, when the app
declares ``agentWritableDirs``, the folders left writable while :func:`readonly_roots`
are made read-only through the layer ``agent.sandbox_readonly_paths`` already uses.
Every other spawn carries :data:`NO_APP_LAYER`, which adds nothing.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any, Callable, Iterable, NamedTuple

from kiro_crew import platform_compat

if TYPE_CHECKING:
    from kiro_crew.sandbox_plan import CarveoutProbe, SandboxRequest


class AppLayer(NamedTuple):
    """Files and sockets to hide, and the only writable folders (``None``: unchanged)."""

    hidden_files: tuple[str, ...] = ()
    write_dirs: tuple[str, ...] | None = None
    hidden_sockets: tuple[str, ...] = ()

    def readonly_roots(self) -> tuple[str, ...]:
        """The folders made read-only for this spawn: none without ``write_dirs``.

        The home folder and ``platform_compat.SHARED_TEMP_DIRS`` (``/tmp`` and ``/var/tmp``),
        the places this user can write.
        shortcut: ``/dev/shm`` and ``/run/user/<uid>`` stay writable, since the Linux
        launcher builds its masks there (the plan refuses them); seal them after the
        masks if an app needs that.
        """
        if self.write_dirs is None:
            return ()
        roots = (os.path.expanduser("~"), *platform_compat.SHARED_TEMP_DIRS)
        return tuple(dict.fromkeys(os.path.realpath(r) for r in roots if os.path.isdir(r)))

    def socket_patterns(self) -> tuple[str, ...]:
        """Seatbelt connect denies for :attr:`hidden_sockets`, in both spellings."""
        from kiro_crew.sandbox_plan import ere_literal

        spellings = (s for p in self.hidden_sockets for s in (p, os.path.realpath(p)))
        return tuple(f"^{ere_literal(s)}$" for s in dict.fromkeys(spellings))


NO_APP_LAYER = AppLayer()


def operator_write_rule(
    readonly_probes: Iterable[CarveoutProbe],
    exception_probes: Iterable[CarveoutProbe],
    *,
    protected_roots: Iterable[str] = (),
) -> Callable[[str], bool]:
    """Whether the operator's read-only layer, as the plan applies it, lets a path be written.

    Only the entries and exceptions the plan accepts count (``sandbox_plan``'s own
    checks), and the deepest one holding the path decides, as both renderers apply the
    layer (``/X`` read-only, ``/X/Docs`` writable, ``/X/Docs/Taxes`` read-only again).
    A path no entry holds is the operator's to write. Both spellings must be allowed.
    The crew guards are not checked here: :func:`configured_write_rule` passes only the
    exceptions the operator-only plan accepted.
    """
    from kiro_crew import sandbox_plan

    readonly_probes = tuple(readonly_probes)
    roots = tuple(protected_roots)
    accepted, _refused = sandbox_plan.accepted_readonly_probes(readonly_probes, roots)
    _readonly, opened, _refusals = sandbox_plan.operator_readonly_layer(
        readonly_probes,
        tuple(exception_probes),
        crew_subtree_guards=[],
        crew_literal_guards=[],
        protected_roots=list(roots),
        canonical_only=False,
    )
    rules = [(s, False) for p in accepted for s in dict.fromkeys((p.lexical, p.canonical))]
    rules += [(os.path.normpath(o), True) for o in opened]

    def allows(path: str) -> bool:
        for spelling in dict.fromkeys((os.path.normpath(path), os.path.realpath(path))):
            holding = [r for r in rules if sandbox_plan.path_within(spelling, r[0])]
            # The deepest rule decides; on a tie the read-only one does.
            if holding and not max(holding, key=lambda r: (len(r[0]), not r[1]))[1]:
                return False
        return True

    return allows


def configured_write_rule(
    protected_roots: Iterable[str] = (),
    layer: tuple[tuple[str, ...], tuple[str, ...]] | None = None,
    *,
    accepted: Iterable[str],
) -> Callable[[str], bool]:
    """:func:`operator_write_rule` for the ``agent.sandbox_readonly_*`` keys: *layer*, the
    ``(paths, exceptions)`` a caller already read, else the configured ones.

    Only the exceptions among *accepted*, the ``operator_writable`` of the operator-only
    plan (:func:`operator_plan_writable`), count: that plan also refuses an exception
    that holds a crew rule, such as one over the strict tier's hidden ``.config/gh``.
    """
    from kiro_crew.sandbox import configured_readonly_layer
    from kiro_crew.sandbox_argv import _operator_layer_probes

    paths, exceptions = configured_readonly_layer() if layer is None else layer
    opened = set(accepted)
    exceptions = tuple(
        e
        for e in exceptions
        if os.path.isabs(e) and not {os.path.normpath(e), os.path.realpath(e)}.isdisjoint(opened)
    )
    return operator_write_rule(
        _operator_layer_probes(paths, keep_unprobeable=True),
        _operator_layer_probes(exceptions, keep_unprobeable=False),
        protected_roots=protected_roots,
    )


def operator_plan_writable(request: SandboxRequest, **host_options: Any) -> tuple[str, ...]:
    """The write exceptions the plan for *request* accepts without an app layer.

    That is the operator's policy as it takes effect, after every crew guard the plan
    checks. *host_options* are the rest of ``sandbox_argv._live_plan_host``'s arguments.
    """
    from kiro_crew import sandbox_argv, sandbox_plan

    host = sandbox_argv._live_plan_host(request, **host_options)
    return sandbox_plan.plan_confinement(request, host).operator_writable


def app_write_rule(
    request: SandboxRequest,
    layer: AppLayer,
    protected_roots: Iterable[str],
    operator_layer: tuple[tuple[str, ...], tuple[str, ...]],
    host_args: tuple[tuple[str, ...] | None, tuple[str, ...] | None, tuple[str, ...]],
) -> Callable[[str], bool]:
    """:func:`configured_write_rule` for *request*'s spawn, over its operator-only plan.

    *host_args* are ``_live_plan_host``'s ``permission_rule_leaves``,
    ``configured_hooks_dirs`` and ``own_app_dirs``. Without ``write_dirs``
    :func:`joint_write_layer` asks nothing, so no second plan is made.
    """
    if layer.write_dirs is None:
        return lambda path: True
    rule_leaves, hooks_dirs, own_app_dirs = host_args
    accepted = operator_plan_writable(
        request,
        permission_rule_leaves=rule_leaves,
        configured_hooks_dirs=hooks_dirs,
        own_app_dirs=own_app_dirs,
    )
    return configured_write_rule(protected_roots, operator_layer, accepted=accepted)


class JointWrites(NamedTuple):
    """What :func:`joint_write_layer` leaves writable."""

    operator_exceptions: tuple[str, ...]
    app_exceptions: tuple[str, ...]
    app_writes: tuple[str, ...]
    windows: tuple[str, ...]


def joint_write_layer(
    layer: AppLayer,
    exceptions: tuple[str, ...],
    app_exceptions: tuple[str, ...],
    *,
    held: Callable[[str, Iterable[str]], bool],
    operator_allows: Callable[[str], bool],
    app_roots: tuple[str, ...],
    windows: tuple[str, ...] = (),
) -> JointWrites:
    """The operator exceptions, installed apps' ``data/`` exceptions, app write folders and
    scratch windows both policies allow.

    The operator's read-only layer and the app's ``agentWritableDirs`` are two policies,
    and a folder is writable only where both allow it: an operator exception, or an
    installed app's ``data/`` (*app_exceptions*, ``sandbox_app_seal``), under the app's
    read-only roots stays only inside a folder the app lists, and a folder the app lists
    stays only where *operator_allows* it (:func:`operator_write_rule`). A listed folder
    never re-opens the app's code (*app_roots*), only a folder inside its ``data/``. The
    session's scratch *windows* under the app's read-only roots that the operator allows
    are returned in both spellings, for the Seatbelt plan, whose home-wide write deny
    would otherwise cover them. *held* is the plan host's containment test.
    """
    write_dirs = layer.write_dirs
    if write_dirs is None:
        return JointWrites(exceptions, app_exceptions, (), ())
    roots = layer.readonly_roots()

    def listed(entries: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(
            e for e in entries if not os.path.isabs(e) or not held(e, roots) or held(e, write_dirs)
        )

    writes = tuple(
        w
        for w in write_dirs
        if (not held(w, app_roots) or held(w, app_exceptions)) and operator_allows(w)
    )
    opened = (
        spelling
        for w in windows
        if os.path.isabs(w) and held(w, roots) and operator_allows(w)
        for spelling in (os.path.normpath(w), os.path.realpath(w))
    )
    return JointWrites(
        listed(exceptions), listed(app_exceptions), writes, tuple(dict.fromkeys(opened))
    )


def exposures_outside(
    files: Iterable[str], home: str, hidden_dirs: Iterable[str]
) -> tuple[str, ...]:
    """The re-exposed *files* (``$HOME``-relative or absolute) no folder in *hidden_dirs* holds.

    The launcher reads an exposed file before it masks and restores it afterwards, so one
    inside a folder a caller hides on purpose (an app's ``hide`` entry over ``.aws``)
    would be handed back inside that folder. Each spelling is compared.
    """
    from kiro_crew import sandbox_plan

    hidden = [
        spelling
        for d in hidden_dirs
        if os.path.isabs(d)
        for spelling in dict.fromkeys((os.path.normpath(d), os.path.realpath(d)))
    ]

    def covered(rel: str) -> bool:
        path = os.path.join(home, rel)
        spellings = dict.fromkeys((os.path.normpath(path), os.path.realpath(path)))
        return any(sandbox_plan.path_within(s, d) for s in spellings for d in hidden)

    return tuple(f for f in files if not covered(f))
