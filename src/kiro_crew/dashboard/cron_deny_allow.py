"""A deny rule the owner allows for one cron job, offered when a run is refused by it.

A cron run has nobody to answer an approval card, so a call a turned-on deny rule
refuses stays refused. The run then tells the owner: one notification per job and
rule, naming the job, the rule and the command shape. When the rule is one a person
may override on the dashboard card (``deny_override.override_offer_key``'s test: not
a self-guard rule, not pinned by governance, not added by the companion overlay,
and ``agent.deny_override`` on), the note links to the job's Schedule row, where the
owner can allow the rule for that job, or allow it once and run the job now. For any
other rule the note only says the run was refused.

An allowed rule is kept on the job (``CronJob.deny_rule_allows``). The cron store is
agent-writable, so the list counts only while ``deny_rule_allows_pin`` verifies: an
HMAC under a key derived from the agent-fenced vault key, over the job id, what the
job runs (its prompt, agent, sequence, script and command), the rules and an epoch
kept in the grant-epoch file beside the secret-grant epochs. A job whose prompt or
program changed, by anyone, waives nothing until the owner allows the rule again. Every
write bumps that epoch first, so a saved list an agent writes back after a Remove
verifies under a dead epoch. Allow once lives in this process only and is used by
the job's next run. Each run's waivers go through the gate exactly as a dashboard
session override does: every waiver used writes a ``deny_exception`` audit event or
the call is refused, and a rule pinned or turned self-guard since is dropped again.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import hmac
import itertools
import json
import logging
import math
import threading
import weakref
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.cron_service.model import DENY_ALLOW_EPOCH_PREFIX, DENY_ALLOW_GEN_PREFIX
from kiro_crew.security.deny_waiver import deny_reason_key

logger = logging.getLogger(__name__)

#: What the allow-list pin's payload starts with, so it never equals a secret grant's.
_PIN_DOMAIN = b"deny-allow\x00"
#: The most rules one job may allow; a longer list is refused at the route.
MAX_ALLOWED_RULES = 32
#: The notification channel the refusal note goes out on.
NOTE_CHANNEL = "system.cron"
#: Markdown emphasis and code marks a renderer drops from what it shows.
_MARKS = str.maketrans("", "", "*`~")

#: How long an allow-once waits for the run it was given for to start.
_ONCE_TTL_SECS = 600.0
#: The clock an allow-once deadline is read on (a test sets its own). It keeps counting
#: while the host is suspended, so an allow-once ends after its length of real time.
_clock = platform_compat.deadline_now
_ONCE_LOCK = threading.Lock()
# job id -> (what the job ran when the owner allowed it, deadline, keys, grant
# token, claimed by a run). Kept for the whole run the owner started, its retries
# included, and dropped when that run ends (``end_run``): the run that claimed it,
# or the triggered task holding its token. A newer grant gets a new token and is
# unclaimed, so an earlier run ending never drops it. shortcut: in memory, so a
# gateway restart drops it; persist it only if owners report losing a pending rerun.
_ONCE: dict[str, tuple[str, float, set[str], int, bool]] = {}
_ONCE_TOKENS = itertools.count(1)
# The rules last posted to each job's channel, so a job refused the same way on
# every run posts once (the bell note replaces itself). shortcut: in memory, so a
# gateway restart posts once more.
_POSTED: dict[str, frozenset[str]] = {}
# runtime -> what a cron run of this process launched it with. Keyed by the
# runtime object itself, so a runtime another turn started under the same session
# key has no entry, and an entry goes with its runtime. A reused runtime keeps
# what it was launched with whatever the job says now, so a waiver reaches it
# only when that is what this run asks for.
# shortcut: in memory, so a restart withholds the waiver once (fail closed);
# persist it if owners report a lost allow.
_SESSION_LAUNCH: weakref.WeakKeyDictionary[Any, str] = weakref.WeakKeyDictionary()
# The tell tasks a cut-short run started, held so none is collected mid-flight.
_TELLING: set[asyncio.Task[None]] = set()


def _epoch_key(job_id: str) -> str:
    return f"{DENY_ALLOW_EPOCH_PREFIX}{job_id}"


def offerable_key(key: str) -> bool:
    """Whether the deny rule *key* names is one the owner may allow for a job.

    The dashboard card's own test (``deny_override.key_may_be_overridden``), with
    ``agent.deny_override`` on.
    """
    from kiro_crew.dashboard.deny_override import deny_override_enabled, key_may_be_overridden

    return bool(key) and deny_override_enabled() and key_may_be_overridden(key)


def _job_work(job: Any) -> str:
    """What *job* runs, which the pin binds: a changed prompt, agent or program
    is not the job the owner allowed the rule for."""
    return json.dumps(
        [
            getattr(job, "message", "") or "",
            getattr(job, "agent_id", "") or "",
            list(getattr(job, "agent_sequence", None) or ()),
            getattr(job, "script", "") or "",
            getattr(job, "command", "") or "",
            # Where it runs and as whom: another checkout or another Bot is
            # not the job the owner allowed the rule for.
            getattr(job, "project_path", "") or "",
            getattr(job, "execution_context", None) or {},
            # And everything else that shapes the run: its environment, model,
            # approval mode, memory, Bot and secret names.
            getattr(job, "env", None) or {},
            getattr(job, "model", "") or "",
            getattr(job, "approval_mode", "") or "",
            getattr(job, "owner_approval_mode", "") or "",
            getattr(job, "member_id", "") or "",
            getattr(job, "memory_store", "") or "",
            sorted(getattr(job, "secret_env", None) or ()),
        ],
        sort_keys=True,
        # A field that is not JSON (a stand-in job) is bound by its text.
        default=str,
    )


def work_digest(job: Any) -> str:
    """A short digest of what *job* runs, which the owner's view carries and an
    allow sends back, so an allow given for one version of the job never lands
    on another."""
    return hashlib.sha256(_job_work(job).encode("utf-8")).hexdigest()[:32]


def _pin(job: Any, rules: list[str], epoch: int) -> str:
    """The secret grants' own keyed, epoch-bound digest, over this list's payload."""
    from kiro_crew.cron_script import _pin_digest

    payload = _PIN_DOMAIN + "\x00".join([job.id, _job_work(job), *sorted(rules)]).encode()
    return _pin_digest(payload, domain="active", job_id=_epoch_key(job.id), epoch=epoch)


def verified_allows(job: Any) -> list[str]:
    """The rules *job* allows, or ``[]`` when its pin does not verify or cannot be read."""
    rules = list(getattr(job, "deny_rule_allows", None) or ())
    stored = getattr(job, "deny_rule_allows_pin", "") or ""
    if not rules or not stored:
        return []
    from kiro_crew.cron_script import _grant_epoch

    try:
        expected = _pin(job, rules, _grant_epoch(_epoch_key(job.id)))
    except Exception:
        logger.warning(
            "cron %s: allowed deny rules unverifiable; none apply", job.id, exc_info=True
        )
        return []
    if not isinstance(stored, str) or not hmac.compare_digest(
        expected.encode(), stored.encode("utf-8", "replace")
    ):
        logger.warning(
            "cron %s: allowed deny rules carry a stale or forged pin; none apply", job.id
        )
        return []
    return rules


def _reserve(job_id: str, above: int) -> int:
    """A generation no pin of *job_id* was ever minted under, above *above*.

    Every mint takes its own from a counter kept beside the epoch and never
    reused, so a pin saved by a request whose commit never ran (the gateway
    stopped in between) can never match a generation committed later.
    """
    from kiro_crew.cron_script import bump_grant_epoch

    gen = bump_grant_epoch(f"{DENY_ALLOW_GEN_PREFIX}{job_id}")
    while gen <= above:
        gen = bump_grant_epoch(f"{DENY_ALLOW_GEN_PREFIX}{job_id}")
    return gen


def kill_allows(job_id: str) -> None:
    """Make every allow pin of *job_id* dead: the epoch moves to a generation no
    pin was minted under. A plain bump could land on the generation of a pin
    whose commit never ran and revive it."""
    from kiro_crew.cron_script import _grant_epoch, commit_grant_epoch

    key = _epoch_key(job_id)
    commit_grant_epoch(key, _reserve(job_id, _grant_epoch(key)))


def mint_allows(job: Any, rules: list[str], *, revoke: bool) -> tuple[str, tuple[int, int] | None]:
    """The pin for *rules* on *job*, and what to commit after the save, if anything.

    A removal (*revoke*) moves the epoch to a fresh generation first, so a save
    that then fails leaves the old list unverifiable rather than still live;
    nothing is left to commit. An addition mints under a fresh generation without
    making it current, so a save that fails leaves the rules already allowed
    working; the caller commits ``(current, generation)`` with
    :func:`commit_allows` once the save landed.
    """
    from kiro_crew.cron_script import _grant_epoch, commit_grant_epoch

    key = _epoch_key(job.id)
    current = _grant_epoch(key)
    gen = _reserve(job.id, current)
    if revoke:
        if not commit_grant_epoch(key, gen, expected_current=current):
            # A concurrent change moved it: kill every pin, the fail-closed side.
            kill_allows(job.id)
        return (_pin(job, rules, gen) if rules else ""), None
    return _pin(job, rules, gen), (current, gen)


def commit_allows(job_id: str, staged: tuple[int, int]) -> bool:
    """Make an addition's generation current; ``False`` when the epoch moved meanwhile.

    On a lost race the just-saved pin is killed (one more bump), so the job
    waives nothing until the owner allows again, the fail-closed direction.
    """
    from kiro_crew.cron_script import commit_grant_epoch

    key = _epoch_key(job_id)
    staged_from, gen = staged
    if commit_grant_epoch(key, gen, expected_current=staged_from):
        return True
    kill_allows(job_id)
    return False


def allow_once(job: Any, key: str) -> int:
    """Let the run of *job* the owner starts now pass the rule *key*; returns its token.

    Bound to what the job runs now, for that run only: it is dropped when the run
    ends (``end_run``) or after ``_ONCE_TTL_SECS`` if the run never starts.
    """
    work = _job_work(job)
    with _ONCE_LOCK:
        now = _clock()
        entry = _ONCE.get(job.id)
        # Only a live entry for the same work is extended: a lapsed one stays lapsed.
        live = entry is not None and entry[0] == work and now < entry[1]
        keys = set(entry[2]) if live and entry is not None else set()
        keys.add(key)
        token = next(_ONCE_TOKENS)
        _ONCE[job.id] = (work, now + _ONCE_TTL_SECS, keys, token, False)
    return token


def end_run(job_id: str, *, token: int | None = None) -> None:
    """A run of *job_id* ended: the allow-once it used is used up.

    A runner (no *token*) drops only a grant a run claimed; the task a grant
    triggered drops only the grant holding its *token*. Neither drops a newer one.
    """
    with _ONCE_LOCK:
        entry = _ONCE.get(job_id)
        if entry is not None and (entry[4] if token is None else entry[3] == token):
            del _ONCE[job_id]


def reset_for_testing() -> None:
    """Drop every pending allow-once (tests start each case as a new process)."""
    with _ONCE_LOCK:
        _ONCE.clear()
        _POSTED.clear()
        _SESSION_LAUNCH.clear()
    _TELLING.clear()


def run_view(job: Any) -> Any:
    """A copy of what :func:`run_waivers` reads off *job*: its id, its work and its
    allowed rules with their pin. A fire takes it with the prompt it runs, so an
    edit while the run awaits changes neither."""
    from types import SimpleNamespace

    return SimpleNamespace(
        id=job.id,
        name=getattr(job, "name", "") or "",
        message=getattr(job, "message", "") or "",
        agent_id=getattr(job, "agent_id", "") or "",
        agent_sequence=list(getattr(job, "agent_sequence", None) or ()),
        script=getattr(job, "script", "") or "",
        command=getattr(job, "command", "") or "",
        project_path=getattr(job, "project_path", "") or "",
        execution_context=copy.deepcopy(getattr(job, "execution_context", None) or {}),
        env=dict(getattr(job, "env", None) or {}),
        model=getattr(job, "model", "") or "",
        approval_mode=getattr(job, "approval_mode", "") or "",
        owner_approval_mode=getattr(job, "owner_approval_mode", "") or "",
        member_id=getattr(job, "member_id", "") or "",
        memory_store=getattr(job, "memory_store", "") or "",
        secret_env=list(getattr(job, "secret_env", None) or ()),
        deny_rule_allows=list(getattr(job, "deny_rule_allows", None) or ()),
        deny_rule_allows_pin=getattr(job, "deny_rule_allows_pin", "") or "",
    )


def same_work(view: Any, job: Any) -> bool:
    """Whether *job* still runs what the fire's *view* captured."""
    return view is not None and _job_work(view) == _job_work(job)


def session_launch_ok(runtime: Any, cwd: str | None, job: Any, fresh: bool) -> bool:
    """Whether *runtime* runs in *cwd* as *job* launches it: one this run just
    created does (and is recorded); a reused one only when a cron run of this
    process created that same runtime so."""
    # The job fields a session launch reads (``cron_fire``'s ``get_or_create``
    # call: its environment, from ``env`` and ``approval_mode``, plus the agent,
    # model and channel), so equal values mean the session was launched alike.
    launch = [getattr(job, f, None) for f in ("approval_mode", "agent_id", "model", "channel")]
    env = sorted((getattr(job, "env", None) or {}).items())
    want = json.dumps([cwd or "", env, launch], default=str)
    if fresh and not (_launched_with_env(runtime, job) and _runs_where_asked(runtime, cwd)):
        # A first turn on a runtime another claim started (a focus prefetch,
        # say) is reported as new, so ``fresh`` alone proves nothing: the
        # runtime must carry the job's own environment. Unproven, no waiver.
        return False
    with _ONCE_LOCK:
        try:
            if fresh:
                _SESSION_LAUNCH[runtime] = want
                return True
            return _SESSION_LAUNCH.get(runtime) == want
        except TypeError:
            # A runtime that cannot be weakly referenced is never recorded.
            return bool(fresh)


def _launched_with_env(runtime: Any, job: Any) -> bool:
    """Whether *runtime* was started with every variable of *job*'s env, read
    off the environment the runtime itself holds for its process."""
    from kiro_crew.cron_reserved_env import CRON_RESERVED_ENV_KEYS

    # The env a cron session is launched with: the job's, minus the reserved keys
    # (``cron_dispatch.cron_job_env_without_reserved`` strips the same set).
    env = getattr(job, "env", None) or {}
    want = {k: v for k, v in env.items() if k.upper() not in CRON_RESERVED_ENV_KEYS}
    if not want:
        return True
    from kiro_crew.agent_sdk.codex_transcripts import spawn_env_overrides

    # On the provider, the ACP client it wraps, or the runtime either rides.
    have = spawn_env_overrides(runtime)
    # shortcut: the directory is not read off the runtime (no accessor holds
    # it); a reused one is still checked against the recorded launch below.
    return have is not None and all(have.get(k) == v for k, v in want.items())


def _runs_where_asked(runtime: Any, cwd: str | None) -> bool:
    """Whether *runtime* runs in the directory the run asked for, read off the
    provider itself (``AcpProvider.cwd``): *cwd* when one was asked for, else
    a session directory under the workspace root, never a project elsewhere."""
    from pathlib import Path

    from kiro_crew.config.loader_locations import workspace_root

    have = getattr(runtime, "cwd", None)
    if not isinstance(have, str):
        return False
    if not have:
        # A provider that names no directory cannot have been started in a project.
        return not cwd
    try:
        where = Path(have).resolve()
        if cwd:
            return where == Path(cwd).resolve()
        return where.is_relative_to(Path(workspace_root()).resolve())
    except (OSError, ValueError):
        return False


def turn_waivers(waivers: frozenset[str], view: Any, job: Any) -> frozenset[str]:
    """*waivers* for a turn about to start, or none when what *job* runs differs
    from what the fire captured: an edit after the capture (another environment,
    say) gets no waiver."""
    return waivers if waivers and same_work(view, job) else frozenset()


def run_waivers(job: Any) -> frozenset[str]:
    """The deny-rule keys this run of *job* waives: its allowed rules and any allow-once.

    An allow-once counts only while the job runs what it ran when the owner gave
    it and before its deadline; the run's end drops it. Every key is tested again
    here, so a rule pinned or turned off for overrides since it was allowed waives
    nothing. *job* is the fire's :func:`run_view`; None waives nothing.
    """
    if job is None:
        return frozenset()
    work = _job_work(job)
    with _ONCE_LOCK:
        entry = _ONCE.get(job.id)
        live = entry is not None and entry[0] == work and _clock() < entry[1]
        if live and entry is not None:
            # Claimed by this run: the deadline only bounds the wait for it to
            # start, so a retry later in the same run still has it until end_run.
            _ONCE[job.id] = (entry[0], math.inf, entry[2], entry[3], True)
    once = set(entry[2]) if live and entry is not None else set()
    keys = {k for ref in set(verified_allows(job)) | once for k in waiver_keys(ref)}
    return frozenset(k for k in keys if offerable_key(k)) if keys else frozenset()


def refused_keys(hits: list[tuple[str, str, bool]]) -> dict[str, tuple[str, bool]]:
    """``{rule key: (command shape, waivable)}`` for the deny-rule refusals in *hits*.

    *hits* is ``(title, refusal reason, waivable)`` per refused call, *waivable*
    saying a waiver could reach that call at all (the agent's own, on a provider
    that carries waivers). The first title per rule is kept; a rule is waivable
    when any of its calls was.
    """
    found: dict[str, tuple[str, bool]] = {}
    for title, reason, waivable in hits:
        key = deny_reason_key(reason or "")
        if not key:
            continue
        if key not in found:
            found[key] = (title, waivable)
        elif waivable and not found[key][1]:
            found[key] = (found[key][0], True)
    return found


async def tell_refused(
    gateway: Any, job: Any, hits: list[tuple[str, str, bool]], *, channel: bool = True
) -> None:
    """Tell the owner which deny rules refused *job*'s run: the bell, and the job's channel.

    The channel leg runs only when the job reports to a channel of its own, and
    only with *channel* (the call that holds the run's whole refused set). Never
    raises: the run's result is delivered after this whatever it does.
    """
    refused = refused_keys(hits)
    hits.clear()
    if not refused:
        return
    try:
        # The offer test reads governance profiles from disk: off the loop.
        offers = await asyncio.to_thread(_offers, refused)
        abouts = await asyncio.to_thread(lambda: {key: rule_about(key) for key in refused})
        lines = notify_refused(
            getattr(gateway, "dashboard_state", None), job, refused, offers, abouts
        )
        with _ONCE_LOCK:
            repeat = _POSTED.get(job.id) == frozenset(refused)
        if channel and lines and not repeat and not job.silent and _has_channel(gateway, job):
            from kiro_crew.slack.format import escape_mrkdwn

            text = "\n".join(lines)
            channel_sent, slack_sent, _ = await gateway._deliver_failure_alert(
                job, mrkdwn=escape_mrkdwn(text), plain=text, actor_key=f"cron:{job.id}"
            )
            if channel_sent or slack_sent:
                with _ONCE_LOCK:
                    _POSTED[job.id] = frozenset(refused)
    except Exception:
        logger.warning(
            "cron %s: could not tell the owner about a refused rule", job.id, exc_info=True
        )


def _has_channel(gateway: Any, job: Any) -> bool:
    """Whether *job* reports to a conversation of its own: a channel it names, or
    the channel conversation that scheduled it. A dashboard-only job has none, so
    its refusal is never sent to the owner's Slack DM instead."""
    if job.channel or job.target_id:
        return True
    try:
        return gateway._channel_reply_link(job.session_key or "") is not None
    except Exception:
        logger.debug("cron %s: origin channel unresolvable", job.id, exc_info=True)
        return False


def tell_refused_later(
    gateway: Any, job: Any, hits: list[tuple[str, str, bool]], *, channel: bool = True
) -> None:
    """Start :func:`tell_refused` as its own task, held in ``_TELLING``, so the
    run's deadline or Cancel cannot cut it. Both runners call it once the verdict
    is recorded, and again in their ``finally`` for a run that ended before that.
    Synchronous and never raises; the second call is a no-op, because the first
    empties *hits*."""
    if not hits:
        return
    pending = list(hits)
    hits.clear()
    try:
        task = asyncio.get_running_loop().create_task(
            tell_refused(gateway, job, pending, channel=channel)
        )
    except Exception:
        logger.warning(
            "cron %s: could not tell the owner about a refused rule", job.id, exc_info=True
        )
        return
    _TELLING.add(task)
    task.add_done_callback(_TELLING.discard)


def _offers(refused: dict[str, tuple[str, bool]]) -> dict[str, bool]:
    """``{key: offerable}`` for *refused*, waivable ones only (blocking reads)."""
    return {key: waivable and offerable_key(key) for key, (_t, waivable) in refused.items()}


def rule_label(key: str) -> str:
    """The plain name the note and the Schedule list show for the rule *key*."""
    from kiro_crew.dashboard.deny_override import deny_key_note_label

    return deny_key_note_label(key).strip("`")


def rule_about(key: str) -> str:
    """What the rule *key* guards against, in words, or ``""``: a built-in rule's
    description, an operator rule's own note. Blocking: it reads the rules file."""
    from kiro_crew.security.denied_rules import edition_denied_rules
    from kiro_crew.security.denied_rules_catalog import (
        BUILTIN_DENIED_RULES,
        PIN_ONLY_DENIED_RULES,
    )

    ref = rule_ref(key)
    for rule in (*BUILTIN_DENIED_RULES, *PIN_ONLY_DENIED_RULES, *edition_denied_rules()):
        if rule.id == ref:
            return str(rule.description or "")
    try:
        from kiro_crew.dashboard.handlers.security import _denied_state, _read_denied_data

        for row in _denied_state(_read_denied_data())["user_added"]:
            if isinstance(row, dict) and row.get("pattern") == key:
                return str(row.get("note") or "")
    except Exception:
        logger.warning("deny rules unreadable; the note names the rule only", exc_info=True)
    return ""


def rule_ref(key: str) -> str:
    """What a link names the rule *key* by: a built-in rule's id, else the key itself."""
    from kiro_crew.security.denied_rules import _rule_id_for_pattern

    return _rule_id_for_pattern(key) or key


def waiver_keys(ref: str) -> set[str]:
    """The refusal keys an allowed *ref* waives: itself and, for a built-in rule id,
    its pattern. A git-publish rule refuses under its id, a catalog row under its
    pattern, so the id covers both."""
    from kiro_crew.security.denied_rules_tables import _RULES_BY_ID

    rule = _RULES_BY_ID.get(ref)
    return {ref, rule.pattern} if rule is not None and rule.pattern else {ref}


def _note_key(job_id: str, key: str) -> str:
    """The bell key of the refusal note for *job_id* and the rule *key*."""
    return f"cron-deny:{job_id}:{hashlib.sha256(key.encode()).hexdigest()[:16]}"


def refusal_offered(state: Any, job_id: str, ref: str) -> bool:
    """Whether the bell holds the gateway's own offering note for *job_id* and *ref*.

    An allow answers a refusal that happened: a link that names a job and a rule
    no run of that job was refused by offers nothing to allow.
    """
    from kiro_crew.dashboard.notification_coordinator import _notes_held_under

    for key in waiver_keys(ref):
        for held in _notes_held_under(state, "system", _note_key(job_id, key)):
            if (held.get("i18n") or {}).get("id") == "cron_deny_refused_offer":
                return True
    return False


def settle_refusal(state: Any, job_id: str, ref: str) -> None:
    """Take the refusal notes *ref* answers for *job_id* off the bell: the person allowed it."""
    from kiro_crew.dashboard.inbox_settle import settle_refused_rule

    for key in waiver_keys(ref):
        settle_refused_rule(state, _note_key(job_id, key))


def notify_refused(
    state: Any,
    job: Any,
    refused: dict[str, tuple[str, bool]],
    offers: dict[str, bool],
    abouts: dict[str, str] | None = None,
) -> list[str]:
    """Raise one bell note per deny rule that refused *job*'s run; returns the plain lines.

    The note for an offerable rule links to the job's Schedule row with the rule
    named, where the owner decides; any other rule's note only says the run was
    refused. A repeat of the same job and rule replaces the earlier note. *offers*
    is :func:`_offers`' answer, read off the loop.
    """
    from urllib.parse import quote

    from kiro_crew.messaging.display_safety import redact_for_display
    from kiro_crew.notifications.bus import NotificationPayload
    from kiro_crew.security import redact_credentials, redact_exfiltration_urls

    def _safe(text: str, cap: int) -> str:
        # Against the DISPLAY form: the bell renders Markdown, so emphasis split
        # across a credential would show it whole after a byte scan alone.
        def scrub(t: str) -> str:
            return redact_credentials(t)[0]

        text = redact_exfiltration_urls(text or "")[0]
        # A single star of emphasis inside a word (``ghp_*rest*``) is not undone by
        # redact_for_display's canonical form, so the text with every emphasis and
        # code mark dropped is scanned as well, and wins when it hides a secret.
        bare = text.translate(_MARKS)
        text = scrub(bare) if scrub(bare) != bare else redact_for_display(text, scrub)[0]
        return text if len(text) <= cap else text[: cap - 1] + "…"

    lines: list[str] = []
    name = _safe(job.name, 80)
    for key, (title, waivable) in refused.items():
        # An operator rule's key is its pattern, which may hold a literal secret.
        label = _safe(rule_label(_safe(key, len(key) + 1)), 200)
        shape = _safe(title, 200)
        # What the rule guards against, so the owner knows what an allow lets through.
        # The copy adds its own stop after it.
        about = _safe((abouts or {}).get(key, ""), 200).strip().rstrip(".。।").strip()
        base = f"/schedule?job={quote(job.id)}&denyRule={quote(rule_ref(key), safe='')}"
        # shortcut: an operator rule too long for a link, or holding text the
        # redactor rewrites (the link would then name another rule), gets no card;
        # it can still be turned off in Settings. Carry the rule by an opaque id if
        # owners need it. Only where an allow would reach the call: never a
        # sub-agent's call, or one on a backend or provider that cannot carry it.
        offer = offers.get(key, False) and len(base) <= 400 and _safe(key, len(key) + 1) == key
        said = f"Rule {label} refused: {shape}." + (f" About this rule: {about}." if about else "")
        body = (
            f"{said} Review it in the job to allow it."
            if offer
            else f"{said} This rule cannot be allowed for a job."
        )
        lines.append(f"Cron job {name}: {body}")
        if state is None:
            continue
        # One link to the job, where the owner reads the job and the rule and then
        # allows once, allows for good, or dismisses: the note itself allows nothing.
        actions = [{"id": "deny_review", "label": "Review in job", "url": base}] if offer else None
        # No ``job_id`` in meta: that marks a run's result note, which offers
        # Acknowledge and the last result; this note offers neither.
        state.notification_bus.push(
            NotificationPayload(
                source="system",
                channel=NOTE_CHANNEL,
                title=f"Cron job {name} was refused",
                body=body,
                key=_note_key(job.id, key),
                actions=actions,
                meta={"deny_job": job.id},
                # The rule refuses this job's every run until the person allows it or
                # changes the job, and this is said once per job and rule.
                waits_on_person=True,
                i18n={
                    "id": "cron_deny_refused_offer" if offer else "cron_deny_refused",
                    "params": {
                        "job": name,
                        "rule": label,
                        "command": shape,
                        **({"about": about} if about else {}),
                    },
                },
            )
        )
    return lines
