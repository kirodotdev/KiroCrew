"""The App Kit seam level this gateway provides (adoption pins require a minimum).

Level 9 adds ``permissions.bots``: an app's backend reaches the Bots the owner ticks
for it with its app token. Level 10 adds the agent tool gate's fence on an installed
app's ``credentialMasks``, and ``permissions.chatLaunch``: an app's page opens the
person's chat it declares; and ``permissions.browserSites``: the app's own agent
browses the pages the owner approved without a card per step, and the page's
``useBrowserMedia`` controls that tab's media through ``POST /api/browser/media``.
``ctx.embed``'s batch members share level 10.
Level 11 adds the page's ``BrowserView``, ``useBrowserView`` and ``useBrowserCoords``:
the live view of the app's own chat slot, with take over and hand back, behind the
``app_browser_sdk`` preview; and the SDK's ``appWebOriginStatus``.
Level 12 adds ``permissions.kiroOperations``: ``POST /api/apps/<name>/kiro/<operation>``
and ``ctx.kiro_call`` call the Kiro operations the owner approved for the app, with
the person's Kiro sign-in, which never reaches the app; and the SDK's
``SessionChanges`` and ``DiffView``.
Level 13 adds ``/api/apps/<name>/browser-sites``: the app's browsing list with the
sites the owner added, which the app and its backend read, and the owner's edits to
it; and the SDK's ``useBrowserSites``, whose add asks the owner in the dashboard.
Level 14 adds backend SDK names, one batch: ``canonical_file_path``, the gateway's
file path gate (the UNC and link screens and the sensitive-path list, answered as the
canonical path or None); and ``vet_public_url``, ``UrlRejectedError`` and
``address_is_not_public``, the gateway's outbound public-address check for a URL, or
a resolved address, an app's backend fetches. Level 14 also adds ``sniff_raster_mime``
and ``RASTER_SNIFF_BYTES``: the gateway's own raster sniffer, by reference. Level 14
also adds the descriptor-pinned path walk and copy: ``supports_pinned_walk``,
``is_reparse_point``, ``pin_parent``, ``copy_file_pinned``, ``fd_real_path`` and
``PinnedPathRefusal``.

Level 15 adds ``permissions.browserRecipes``: fixed clicks on CSS selectors the gateway
runs on the app's own agent's tab, through ``POST /api/browser/media`` (``action:
"recipe"``, the SDK's ``useBrowserMedia().runRecipe``) and, for a ``watch`` recipe, by
itself while the app's media plays; and the SDK's ``isStatusRow``, the chat's verdict
on a row the gateway wrote.
Level 16 adds the SDK's ``useKeepAlive``: a routed page stays mounted, hidden, while
the app says it is busy, and the dashboard names it on every page with Open and Stop.

Level 17 adds backend SDK names, one batch: ``iter_credential_matches`` and
``CREDENTIAL_PLACEHOLDER``, the gateway's credential scan over text an app holds and
the text its redactor writes; ``contains_exfiltration_url``, its exfiltration-URL
check, answered as a bool; ``DENIED_ROOT_PARTS``, the credential directory names
refused at any depth of a picked folder; ``minimal_env``, the location-hints-only
environment; ``git_hook_disable_args``, ``git_hook_disable_args_async`` and
``GitHookScanError``, the overrides that turn off a repository's config-defined git
hooks, listed by a sandboxed git; ``max_output_bytes`` on ``run_sandboxed_async`` with
``OutputLimitExceeded``; and ``record_or_raise`` on the audit writer (``ctx.audit``
and ``audit_log``), the fail-closed row, written only under the name the gateway
gave the app.

Level 18 adds backend SDK names, one batch: ``trusted_git_bin``,
``trusted_system_bin``, ``uv_executable`` and ``nvm_version_bin_dirs``, the gateway's
own lookups for the tools it runs; ``agent_template_host_values``, the values it
renders for the agent-template placeholders that name no app;
``address_covers_loopback``, the bind-address predicate; and ``extra_hidden_dirs`` on
the spawn names, more paths hidden from a child and nothing lifted.
Level 19 adds the page's ``FileTree``: the dashboard's project file tree, behind the
app's declared ``/api/project/tree``.

Level 20 adds the verified download: ``ctx.verified_download`` in-process and the
backend SDK's ``verified_download`` and ``VerifiedDownloadError`` in a spawned backend.
One https file, pinned by its sha256 and exact size, into the app's own data
directory, with one fetch per destination folder at a time.

Level 21 adds backend SDK names, one batch, each by reference to the gateway's own:
``read_bytes_with_retry``, ``replace_with_retry`` and ``rename_with_retry``, the
Windows sharing-violation retries; ``restrict_to_owner``, the owner-only lockdown of an
existing file; ``redact_local_paths``, the local-path pass over an error body;
``WINDOWS_DEVICE_STEMS``, the reserved device names; ``worktree_probe_failure_is_empty_scope``,
the empty worktree config scope; ``open_file_no_reparse``, ``rename_noreplace`` and
``RENAME_NOREPLACE_AVAILABLE``, the no-reparse open and the no-replace rename; and
``iter_fence_spans``, the fenced-code scan. Level 21 also adds ``hide_data_home_secrets``
on the spawn names, which hides the gateway's own secret list from a child at the
default and live data home and leaves only the four governance ceilings readable.
Level 21 also adds ``ctx.appearance_packs``: the gateway's appearance-pack library
(list, read, save, recolour and delete packs, bundles and the PetDex fetch), by
reference over the app's own data directory. On ``ctx.chat_slots``, ``open`` takes ``project`` and ``model``,
stamped on a new slot as ``POST /api/chat/slots`` stamps a create's, with the project
judged by that route's own check; ``archive`` keeps a slot registered and open while
its cancelled turn outlives the wait; and ``send`` drops a ``sendId`` the dashboard's
own check refuses. A spawned backend's platform context is resolved inside the backend
SDK, so its spawn, git hook, scrub and audit names run under the edition's policy
(composed as boot composes it, with only its policy slots installed and none of boot's
registrations, so no edition credential provider) instead of failing on a
non-standalone edition; no name is added for it. Level 21 also adds
``ui.pages[].opensPathParam``: the query parameter an installed or adopted app's page
reads a file path from, which the file viewer's "Open in <app>" hands it.

Level 22 adds backend SDK names, one batch, each by reference to the gateway's own:
``mkdirs_owner_only``, ``owner_only_opener_for`` and ``prepare_owner_only_sqlite``, the
owner-only creation helpers; ``read_json_or``, the tolerant JSON read;
``open_lock_file``, ``open_create_or_existing`` and ``stat_owned_by_current_user``, the
lock-file open and the owner check on a held descriptor; ``node_bin_dirs``,
``find_node_tool`` and ``isolated_python_argv``, the Node search and the Python child
argv; ``awake_now``, the suspend-aware clock; ``reap_stale_tmp_packs``, the reaper for
git's orphaned temporary packs; ``checkout_filter_reason``, the sandboxed checkout filter
refusal; ``configured_sandbox_mode`` and
``effective_sandbox_mode``, the sandbox tier reads; ``publish_denied_reason``,
``gitlab_hosts`` and ``gitlab_ambient_token_allowed``, the publish verdict, the
operator's GitLab list and the ambient GitLab token rule;
``contains_credential_finding`` and ``sanitize_json_values``, the pre-publish verdict
and the hidden-character pass; and ``JobError``, ``UnknownJobKind`` and ``SpawnError``,
the classes ``ctx.job`` and ``ctx.spawn`` raise. It also adds ``ctx.skills_dir``,
``ctx.is_restricted_session`` and ``ctx.refresh_agents``.

Level 23 adds a ``permissions.api`` entry whose inner ``*`` part stands for one path
segment: ``/api/crons/*/enable`` reaches that one route of each job, and the SDK's
scoped client matches it the same way.

Level 24 extends ``ctx.chat_slots`` for an app's own worker slots: ``open`` takes
``agent`` and ``workspace``, the agent resolved by the new-chat route's own resolution
and refused when it would run the session as a Bot's own; ``slots`` lists the app's
live slots and ``status`` answers one with no transcript; a former built-in's pin row
may carry ``legacySlotKeyPrefixes``, under which it keeps reaching the slots it already
holds and creates none; ``set_model`` switches the model between turns through the
deferred session reset; ``revoke_trust`` only removes the slot's trust;
``set_close_hooks`` and ``clear_close_hooks`` register the slot-close pair under the
app's own name; and ``nudge_stop_reasons`` names the gateway's AutoNudge stop reasons.

Level 25 adds ``permissions.mcpInventory`` and ``ctx.mcp_inventory``: the operator's MCP
server and tool names, never a server's command, environment or headers, and a probe of a
server no MCP scope switches off, both checked against the live declaration and the
owner's enable on every call and shown at install.

Level 26 adds the reads and the one-shot the remaining former built-ins took by private
name: ``on_behalf_of`` on ``ctx.turns.run_oneshot``, which charges the one-shot to the
person whose request it answers and starts its session at the priority the dashboard
gives that request; ``ctx.lifecycle.host_exec_granted``, the owner's enable read from the
sandbox-sealed marker; ``ctx.data_home``; ``ctx.model_list`` and ``ctx.agent_roster``,
the dashboard's own model list and agent roster answered for the app's route;
``ctx.entry_point_admission``, the fleet's read-only, fail-closed plugin admission answer
for a package in the app's own entry-point group; and the backend SDK's ``ui_language``,
``normalize_ui_language_tag`` and ``is_model_picker_id``.

Level 27 adds the file, process and cron helpers the remaining former built-ins took by
private name: the backend SDK's ``parent_dir_fd`` on ``atomic_write`` with
``pinned_parent_replace_supported``, the atomic write through a pinned parent;
``current_process_identity`` and ``pid_identity_alive``, the liveness of the process a
record names, keyed on its start identity; and, on ``ctx.cron``, ``list_jobs_async``, the
app's own jobs read fresh from the store, and ``raise_if_store_unreadable``, the store's
unreadable latch, whose class the backend SDK names as ``CronStoreUnreadable``.

Level 28 adds the backend SDK's ``serve_mcp_tools``: an app's own stdio MCP server on the
gateway's loop, each call's arguments checked against the schema it lists and audited
as ``app:<name>``; and ``neutralizeAmbient`` in an agent's ``agent_mcp_policy.json``
entry, which neutralizes every ambient MCP server the entry does not grant.

Level 29 adds the long-lived sandboxed child: ``ctx.start_sandboxed_child`` in-process
and the backend SDK's ``start_sandboxed_child``, ``SandboxedChild`` and
``SandboxedChildRefused`` in a spawned backend, granted by
``permissions.sandboxedChildren`` (shown at install, read with the owner's enable on
every start). The child runs in the ``standard`` or ``strict`` sandbox under the host's
fixed resource ceiling; the handle reads its redacted output in bounded lines, and its
stop ends only the child's own process tree. It has no pid, no signal and no port.

Level 30 adds the crew log of an app's own chat slots to ``ctx.chat_slots``:
``append_log_entry`` appends one entry under the app's own ``app:<name>/`` type
namespace, signed with its name, to the session crew log of a live slot it owns that
runs on its own session, bounded to one log line and a per-app byte budget, and answered
from the writer's own completion of that append; ``read_log`` reads back only those
entries across the units the slot ran under, in their durable succession, with a cursor
that continues a read. A session's crew log takes the app guest for it, and the session
folds pass its entries by as known.

Level 31 adds ``ctx.is_local_internal_caller``: an in-process route's check that the
gateway itself verified its request as a local Kiro Crew process (the internal secret or
an agent-socket capability the token middleware checked, not through an SSM port
forward, on the dashboard's unix socket or loopback), read from what the middleware
recorded and never from a header or an address alone; every refusal writes a denial
row. It also gives the pod CLI's read verbs one JSON document each: ``pod url
--json`` and ``pod logs --json`` are new, and ``pod status --json`` names the pod's
service unit and isolated home, so an app that drives the CLI reads no pod internals.

Level 32 adds ``permissions.githubCli`` and ``ctx.github_cli``: the gateway runs an app's
own ``gh`` commands with the person's ``gh`` login, only the shapes of the frozen catalog
the app declares (shown at install, an added one held for the owner), each call matched
whole, checked against the live declaration, the approved set and the owner's enable,
audited, and answered with redacted output. The token never reaches the app.

Level 33 adds ``permissions.awsCli`` and ``ctx.aws_cli``: the AWS CLI through the
gateway's chokepoint in the standard sandbox, for the operations the app declares from a
frozen table, each with its own flags only and the profile and region set by the gateway;
local files only inside a staging directory the gateway cut for the app, which the child
sees as a private window; and an ``s3`` or ``ce`` call only under a ticket the gateway
issued against the operator's recorded consent, the grant and the live account checked
again right before the call, all shown at install. Level 33 also cuts that staging
directory under core's own root, which the MicroVM control calls use with no app, and
loads the seam providers of a former built-in whose wheel copy is gone from its tree
adopted under pin trust, in every process; neither adds a name.

Level 34 adds the live-target routes under ``/api/gateway/live-target``: ``POST
.../cutover``, the gateway's cutover onto another worktree of the repository it runs
from, which the gateway checks itself and answers to the machine owner alone (an app's
page calls it with the owner's session, through an exact ``permissions.api`` entry it
declares); and ``GET /api/gateway/live-target`` and ``.../removal-lease``, the pointer
state and the removal lease that holds a cutover off, answered only to an app token
whose app holds that route's approved exact entry.

Level 35 adds ``permissions.workflows`` and ``ctx.workflows``: an app runs the Dynamic
Workflows it ships (``workflows/<id>.py``, the ids it declares, shown at install, an added
one held for the owner) as itself, each start checked against the live declaration, the
approved set and the owner's enable, through the workflow service's own validation,
ceilings, Shared Crew admission and audit, with its steps judged under the app's profile
and given none of Kiro Crew's own tools; and it reads and cancels only the runs it
started. The ``/api/workflows/*`` routes keep refusing every app-owned caller.

Level 36 adds ``permissions.members`` and ``ctx.members``: an app creates Bots of its own,
made as the dashboard makes a Bot, runs their turns on a session of the app's own that
starts no other session, and retires them through the dashboard's delete, never a Bot a
person or another app made. A Bot is the app's while its roster record names the app as
its source, the grant is read with the owner's approval and enable on every call, and it
is shown at install and held on an update that adds it.

Level 37 adds the controls an app needs to run an unattended worker loop of its own:
``update`` on ``ctx.chat_slots.nudges()``, which pauses one of the app's own AutoNudge
loops, optionally marked ``app:<name>:<marker>``, and revives one only from a plain
pause or the host's app-disable stop, on the app's own live slot, never as a fresh run;
and ``ctx.auto_approve.holds``, which reads whether the app's worker grant is still live
on its slot, so a grant a person took away is not minted again.

Level 38 adds ``ctx.turns.pool()``, an app's bounded pool of one-session-per-task
turns: each task gated, admitted and asked of ``capabilities.spawn`` as ``ctx.turns.run``
is, in a work dir inside the app's own data directory, at its own model and reasoning
effort, with a redacted tool-event callback, under one per-app bound the app may lower
but never raise past the host's ceiling; it runs only one of the app's own agents.

Level 39 adds ``permissions.hostData``, the gateway's own records an app reads or edits
through the gateway, each an entry of a frozen table shown at install, an added one held
for the owner, and every call checked against the live declaration, the approved set and
the owner's enable: ``ctx.aws_profiles``, the deploy profile registry read
(``awsProfiles.read``) and edited under the registry's own lock (``awsProfiles.edit``);
and ``ctx.artifact_library``, the person's artifact library listed and read, read-only,
every read through a pinned, no-follow open (``artifacts.read``).

Level 40 adds ``ctx.chat_launch`` for an app that declares ``permissions.chatLaunch``:
``prepare`` finds or makes the declared folder and checks a resume of a transcript the
gateway recorded as the app's own pooled turn (``pool.run(..., keep_transcript=True)``,
whose ``PooledTurn.resume`` names that record), and the page's create carries the
checked id as ``resume``, which the create alone applies, only to a new chat it makes.

Level 41 adds ``ctx.host_exports``, behind three more ``permissions.hostData`` entries:
redacted copies of the person's data the gateway makes itself and writes into the app's
own ``exports`` folder through a pinned, exclusive, no-follow create. ``export.snapshot``
is the data-home snapshot, always redacted by the snapshot format's own egress pass;
``export.sessions`` the chat sessions (and kiro-cli's session files on request), each file
redacted; ``export.conversations`` adds kiro-cli's conversation tables, table-scoped and
redacted, under core's own credential-read audit.

Level 42 adds the dashboard SDK's ``ChatPanel`` ``hide`` prop,
the parts of the panel's chat an app can remove (the follow-up option chips); the backend
gains nothing at that level.

Level 43 adds to ``ctx.turns.pool().run`` a tool allowlist that only narrows the app's
own agent's tools, a step cap and a credit cap that stop the task, and the credits and
steps on ``PooledTurn``.

Level 44 adds ``permissions.unattended`` (shown at install, held on an update that adds
it): a pooled task run ``unattended=True`` has a call approved without a prompt only when
its tool is on the allowlist, every path it touches is inside the task's work dir and
``POLICY ∩ PROFILE`` does not deny it, under a grant of its own, and every other call is
refused and never asked.

Level 45 adds the dashboard SDK's ``ChatPanel`` ``onStatus`` prop, which tells the app
whether the panel's chat is opening, shown (with the ``meta.mid`` of each row it drew),
failed or gone; the backend gains nothing at that level.

Level 46 adds two backend SDK reads by reference, neither gated: ``read_prefix_nofollow``,
the gateway's no-follow read cut at a byte count, which refuses a hardlinked file and
judges a link by its real target as the whole-file read does; and
``vetted_executable``, the gateway's provenance check of an executable the app found,
which only refuses and runs nothing.

Level 47 adds the same ``onStatus`` to the dashboard SDK's ``ChatEmbed``; the backend gains
nothing at that level.

Level 48 adds the backend SDK's ``stricter_sandbox_mode``, ungated: the stricter of two
sandbox tiers under governance's own strictness order, the clamp every spawn path
applies to a governed floor, named as the gateway names it (``auto`` as ``standard``).
It only answers.

Level 49 completes the JSON the pod CLI's read verbs print for an app that drives the
CLI: ``pod status --json`` names the checkout the pod's env file pins, opened at its
own name with no link followed and answered ``unreadable``, with no checkout and a
denial row, when the file is there but cannot be read positively, and whether the checkout
``pod up`` would boot has its venv and SPA dist built; each ``pod ls --json`` row names
its service unit and home as ``pod status --json`` does.

Level 50 adds ``permissions.slack`` (shown at install, held on an update that adds it)
and ``ctx.slack``: an app posts and edits only its own messages, only in a channel the
owner configured under ``slack.channels``, and replies only under a thread it started,
each call checked against the grant and governance and audited; and the backend
SDK's ``AppSlackRefused``, ``AppSlackUnavailable`` and ``AppSlackUnrecorded``, the
classes it raises.

Level 51 adds ``harden_bucket`` on ``ctx.aws_cli``: the gateway locks down a bucket the
app's own ``create-bucket`` call just made, once, with steps and parameters it sets
itself (versioning on, then the deploy engine's public access block, ownership
controls, default encryption and the drive's tags), each step audited and the first
that fails stopping the run and naming itself. The four bucket-hardening puts stay off
the ``permissions.awsCli`` table.

Level 52 adds the reads an app that runs its own provider CLI and its own worker slot's
model took by private name, none gated: the backend SDK's
``provider_executable_candidates``, where the gateway looks for ``gh``, ``glab`` or
``az``, which only lists; and ``apply_session_bus_address``, the session-bus pin the
gateway gives a provider CLI's environment, which sets that one variable. And four state
fields on ``ctx.chat_slots.status``, with no content: ``model_pick_generation``, the
count of deliberate model picks on the slot; ``model_pick_by_runtime``, whether the
newest was the gateway's own write; ``model_withheld``, the backend's verdict on the
slot's model; and ``retry_queued``, whether a retry of a message sent with consumption
callbacks waits in the slot's queue.

Level 53 adds ``legacy`` on ``ctx.chat_slots.read_log``: a former built-in whose
adoption pin row names the core crew log entry types its ledger writer appended
(``legacyLogEntryTypes``) reads back, from its own slots' units, the entries of those
types the gateway's own writer signed, beside its ``app:<name>/`` ones, so the record it
held before the seam is not lost. It reads only, and a pin table or row that cannot be
read refuses the read and writes a denial row.

Level 54 adds ``ctx.sealed_record``, one JSON record per app in the data home's
``host-exec-grants/`` folder, which every sandbox seals read-only (the app backend's own
included) and only the gateway writes: an in-process app reads and writes its own record,
atomically and no-follow, under a size cap and with a Security Event Log row on every
write, and a read fails closed on any state it cannot read; and the backend SDK's
``read_sealed_record`` and ``SealedRecordUnreadable``, the read alone, for a spawned
backend's own app.

Level 55 adds five backend SDK reads by reference for an app that pulls and rebuilds a
checkout, none gated: ``locked_console_scripts``, ``installed_package_origin`` and
``venv_not_mapped_to``, the dependency sync's own checks of the venv it would write;
``dep_sync_module_path``, the file the app copies and runs by path in its own sandboxed
spawn; and ``edition_configured``, whether a stock rebuild must leave the dashboard alone.

Level 56 adds ``--expect-checkout PATH`` on ``pod down``: the pod is stopped and its home
reclaimed only when its env file pins that checkout, read fail-closed under the pod's
lock, so the check, the stop and the reclaim are one step; any other pin, none, or one
that cannot be read refuses with a denial row and stops nothing.

Level 57 adds ``ctx.checkout_start_reservation``: an in-process start from a checkout
held against removal leases in the gateway's own lease registry, refused while a lease
names the checkout and refusing a new lease while it runs, reached by the grant the lease
route already takes (the approved exact entry ``=/api/gateway/live-target/removal-lease``).

Level 58 adds ``ctx.slack.link_thread``: an app links a thread it posted to a chat slot it
owns, so a reply there reaches that slot. The link is checked as a post is, recorded as the
app's in the sandbox-hidden post store before the binding is written, and invisible to
both routing directions until that write lands; every turn mirrored into the thread asks
the app's grant and governance again. It adds no backend SDK name: a refusal is
``AppSlackRefused`` with the new codes ``not_own_slot``, ``thread_linked``,
``channel_agent_mismatch`` and ``link_limit``.

Level 59 adds the manifest's ``ownerCeilings``: an app names the data-home file that
holds a setting only the owner may change, and the fields it holds, and the owner edits
them on the app's page in core through the owner-only
``/api/apps/<name>/owner-ceilings`` routes. The app reads its own file and gets no way to
write it; core serves only a first-party app's file that is already on core's floor over
the agent, and every save and every refusal leaves a Security Event Log row. It adds no
backend SDK name and no context seam.

Level 60 adds two backend SDK names by reference, neither gated: ``is_sensitive_write_path``,
the write-side sensitive-path gate the agent's file-edit tool asks, answered as a bool; and
``aws_executable``, the ``aws`` CLI the gateway's own spawns of it run, answered as an
absolute path or ``None``. Both only answer.

Level 61 adds backend SDK names, one batch, each the gateway's own class by reference:
``AWSError``, what ``ctx.aws_cli`` raises for a failed call; and ``ArtifactNotFoundError``
and ``ArtifactValidationError``, what ``ctx.artifact_library.read`` raises. An app catches
them in code that runs before a hook has handed it a context. They grant nothing.

Level 62 adds one backend SDK name by reference, not gated: ``copy_file_nofollow``, the
gateway's descriptor-pinned copy of a file into a new owner-only file in a directory the
app names, refused for a sensitive real target, a hardlinked or non-regular source, or a
link swapped in after the check. It copies only what ``read_bytes_nofollow`` would read,
without holding it in memory.

Level 63 adds ``agent`` on ``ctx.members.create``: an app makes a Bot on one of its own
agents. The Bot is made as every Bot is, on its own file, and then given that agent's
abilities as the Bot editor's Add abilities gives them (its servers, skills, resources and
directions on the Bot's file, its hooks, permissions and tool settings on the Bot's worker
only); an agent that is not the app's own, an add the worker cannot carry exactly and an
add that would grant anything (an approval, or a setting that lets a tool run without a
prompt) are refused, and the Bot made for the add is not kept. It adds no backend SDK name
and no context seam.

Level 64 adds ``require=`` on ``ctx.spawn.run`` and ``ctx.spawn.can_require``: a run that
names a harness guarantee (``tools_allowlist``, granted through the manifest's
``permissions.harnessRequirements``) starts only on a harness that enforces it, is never
moved to one that does not, and is re-checked at every cold start and continue. A refusal
starts nothing and raises ``SpawnError`` whose ``code`` is ``unknown_requirement``,
``requirement_not_enabled``, ``spec_not_bounded`` or ``no_enforcing_harness``. It adds no
backend SDK name.

Level 65 adds ``thinking`` to the slot-detail read (``GET /api/chat/slots/{slot}``): the
running turn's reasoning so far, accumulated from its ``chat_thinking`` frames, bounded to a
background run's ``thinking`` size and always redacted before every reader receives the same
copy, and present only while the turn runs and has some. ``ChatMessageList`` takes it as
``liveThinking`` and draws it as a reasoning row in the turn's steps, and ``ChatEmbed`` passes
it on unless its ``hide`` names ``thinking``. It grants nothing: the read's access check is
unchanged.

Level 66 adds ``ctx.seams.register(seam, provider)``: an in-process app fills one of the
registration seams core declares and asks (``seams.DECLARED_SEAMS``) from its own hooks,
so a provider that runs through the app's context, such as one that asks ``ctx.aws_cli``,
can serve a core feature. It registers under the context's own app id alone, never over
another holder (another app, or the app's own wheel copy or adopted tree), and only for
the load the context was built for: the unload of a disable, an update or an uninstall
removes it. It adds no permission, route or backend SDK name.

Level 67 adds the ``permissions.hostData`` entry ``export.sessions.attachments`` (shown at
install on its own line, held on an update that adds it, declarable only beside
``export.sessions``) and ``attachments=True`` on ``ctx.host_exports.sessions``: the pictures
under each ``sessions/<stem>.attachments/`` folder: a PNG, JPEG, GIF, WebP or BMP image
byte for byte (left out when its bytes also read as text the redactor would change), a
file that decodes as UTF-8 text (such as an SVG) redacted like a transcript, and anything
else left out and counted as not an image, for
exactly the sessions whose transcript the same call archived and whose header the person's
own export lets travel, each read no-follow and within a per-picture and a per-archive
bound. A call that asks without the grant is refused with a denial row and writes nothing;
without it the pictures are left out and counted. It adds no backend SDK name.

Level 68 adds one backend SDK name, not gated: ``blocking_pool(max_workers,
thread_name_prefix)``, a new thread pool of the caller's own of the class behind the
gateway's shared pools, ``EnqueueOnlyThreadPoolExecutor``, whose ``submit`` only enqueues and
never waits on the stdlib's process-wide shutdown lock or a thread start, so an app that
hands blocking calls to it from the gateway's event loop cannot stall the loop on a slow
worker start. Each call builds a new pool, never one of the gateway's shared pools, and
the caller shuts it down. It runs only the caller's own callables.

Level 69 adds one backend SDK name, not gated: ``INSTALL_SANDBOX_MODE``, a ``mode`` the
spawn names (``sandboxed_argv``, ``run_sandboxed``, their async forms,
``start_sandboxed_child`` and ``ctx.start_sandboxed_child``, and ``git_hook_disable_args``
and its async form) take besides ``standard`` and ``strict``. It names no tier: on each
spawn the gateway resolves the install's own one from what it reads itself, the
operator's ``agent.sandbox`` clamped up to the governed ``sandbox.min_level`` floor, then
raised to ``standard`` when looser (``off``), so the child is never outside the sandbox and
never looser than the install's tier. The hidden-path checks, the environment scrub and
the chokepoint are the ones a named tier goes through. A spawned backend already runs in
a sandbox, and a child it starts runs in that one (the nested passthrough, which adds only
the requested tier's environment scrub, never the ``.aws`` or ``.kube`` masks): where the
enclosing sandbox's tier is looser than the install's, or is not known while the
install's is above ``standard``, the spawn is refused with ``SandboxUnavailableError``.
It adds no reach: the tier it resolves to is never looser than ``standard``, which an app
can already name.

Level 70 adds one keyword, not gated: ``git=`` on ``git_hook_disable_args`` and its async
form, the absolute path of the git the app's real call runs, so the listing runs that same
program. It must name an existing regular executable file, or the call raises
``ValueError`` before a git starts, and the listing still runs inside the sandbox at the
caller's ``mode`` and ``env`` through the same chokepoint. A listing the sandbox launcher
did not start, or whose git cannot be started where no launcher wraps it, now raises
``GitHookScanError`` instead of reading as no hooks. It adds no reach: it picks only which
program the sandboxed listing runs.

Level 71 adds ``hide_data_home`` on the backend SDK's four spawn names and on
``start_sandboxed_child`` (``True``, or the app's own ``ctx``): the child's sandbox hides
the whole data home at every root it is reached at, and everything
``hide_data_home_secrets`` hides. Only the four governance ceilings stay readable, never
writable, and the child's working directory stays open, read and write, when it resolves
strictly inside the calling app's own ``data_dir``; its ancestors and siblings stay
hidden. A working directory anywhere else in the data home, one that holds ``..``, leaves
``data_dir`` through a link, or holds or sits in a hidden or read-only leaf, and a host
that cannot carry the mask, refuse the spawn before anything starts. It adds no backend
SDK name and no permission.

Level 72 adds two backend SDK names and one keyword, not gated, for an app that drives
the install it runs under: ``frontend_build_argv(repo, *, npm, git)``, the argv of a child
that runs the gateway's ``frontend.build_and_stage`` on a checkout under its staging lock;
``running_package_dir()``, the resolved directory of the ``kiro_crew`` package this process
loaded; and ``refresh=`` on ``node_bin_dirs``, which walks the Node search again after a
Node install instead of keeping the first answer for the process. The argv is a list the
caller runs through its own sandboxed spawn with the environment it builds; it carries no
environment, and none of the three starts anything. They add no reach: the caller's own
child could already run the same interpreter and import the same functions. The argv of
the gateway's own CLI is ``isolated_python_argv("-P", "-m", "kiro_crew", *args)``, level 22.

Level 73 adds three pod CLI surfaces for an app that drives the CLI. ``pod status --json``
names ``backend_present``, ``false`` only when the backend gate proves no pod can be
started on this host; the pod's status is still read, so one already running reads
``up``, and a gate that could not answer still refuses. ``pod ls --json --orphans``
prints ``{pods, orphans}``, the usual rows and every pod home left with no pod, each with
its ``age`` in seconds and whether it is ``unused``; the bare ``pod ls --json`` array is
unchanged. ``pod up --checkout PATH`` boots that checkout, resolved once to its real
path, and pins it under the pod's lock; a path that does not resolve to a directory, or a
pod already pinned to another checkout or whose pin cannot be read, refuses with nothing
started.

Level 74 adds ``ctx.lifecycle.request_host_exec_grant(request, *, text, purpose,
wait_secs=20)``, for an install that turned an app on before its host-exec grant
existed: the record says on and no grant stands. Under the app's own name only, the
gateway raises one person-only card per app in the calling session's dashboard tab,
while the record says on and governance permits activating the app, and writes the grant
only on an answer the shared-decision record names the owner as giving, after reading
both again under the record lock ``disable_app`` holds. The answer is ``"granted"``,
``"asked"`` while the card waits past ``wait_secs`` (at most 30), or ``""``; the owner's
no is kept until the gateway restarts, and every decision is a Security Event Log row
attributed to the app, the ``allowed`` one fail-closed before the grant. It grants what
the owner's enable of the app grants and nothing else.

Level 75 adds the backend SDK's ``spawn_limited`` and ``tree=`` on its ``kill_and_reap``,
for a backend that streams a long sandboxed run itself. ``sandboxed_argv_async`` now
returns its ``(argv, env, cleanup)`` as a plan only that call issues, and
``spawn_limited(plan, *, profile, stdin, stdout, stderr, cwd, start_new_session)``
starts it once, unchanged, under the ``tool`` or ``build`` resource-limit profile,
returning the ``asyncio`` process; any other value, a changed plan or a second start is
refused with nothing started. ``kill_and_reap(proc, tree=True)`` takes only a process
``spawn_limited`` returned: on POSIX it reads the child's descendants first, each tied to
its start and only while the child's pid still names the process that started, then kills
each one only while its pid still names it, and the child with its group, so one that left the group is ended too; on Windows it drains the tree through
exact process handles. The child
runs in the plan's own sandbox, under a ceiling never above the caller's own; it gains no
reach the plan did not give it.

Level 76 adds two more for an app that removes a worktree after it stops its pod.
``pod down --json`` prints one object whose ``outcome`` is ``stopped``, ``reclaimed``,
``handed_over`` or ``failed``, and the exit status is 0 only for the first two, so a
refusal, a hand-over to a new pod or a stop that did not complete never reads as done.
``pod down --expect-checkout PATH --expect-missing`` also refuses while anything is at
PATH, checked under the same lock after the pin compare and before anything is stopped.
Each ``pod ls --json`` row names ``provisioned``, ``{venv, dist}`` for its pinned
checkout or ``null``, and ``pod ls --json --usage`` adds ``usage``, the unit's memory,
CPU time and task count from one service-manager query on Linux and ``null`` elsewhere.

Level 77 adds one backend SDK name, not gated: ``run_git_isolated(args, cwd, *, env, stdin,
scan_git_stderr)``, the gateway worktree route's own git runner for a repository the app
does not trust. It runs the fixed system directories' git at the strict tier only, with
the ``core.hooksPath`` and ``core.fsmonitor`` overrides ahead of the app's arguments, the
repository's config-defined hooks listed by that same git inside the same sandbox and
switched off, the resource-limit ceiling, the route's timeout and
``GIT_TERMINAL_PROMPT=0``. It takes no tier, and it raises ``SandboxUnavailableError``
with no git started where git would not run strictly sandboxed: no backend (the
unsandboxed-exec opt-in is not read), or an enclosing sandbox below ``strict``. The
environment git starts from, the caller's ``env`` or the process's own, loses the
``GIT_CONFIG_*`` command-line config, ``GIT_TERMINAL_PROMPT`` and every ``KIROCREW_``
name before the scrub, so none of what the gateway sets can be outranked. It adds no reach: an app could already run git at ``strict`` through
``run_sandboxed`` with the hook names.

Level 78 adds ``service`` to the pointer read (``GET /api/gateway/live-target``): the
gateway as a service, ``{manager, active, start_id, reason, manual_restart_command}``.
``manager`` names the backend a restart from the gateway runs through (``systemd``,
``launchd`` or ``foreground``) while one is automatic, else ``null``, and ``active`` says
whether one is; ``start_id`` is the digits-only identity that changes when a replacement
gateway starts, or ``null``; ``reason`` words why a restart is manual, ``null`` while it is
automatic; and ``manual_restart_command`` is the generic ``kirocrew restart``, which names
no file, or ``null`` when it would restart another gateway. The verdict is the
cutover's own restart check, reused for 30 seconds. It grants
nothing: the read's exact-entry gate, action, tier and audit row are unchanged.

Level 79 adds ``permissions.pods`` (shown at install, held on an update that adds it) and
``ctx.pods``, gateway-only: ``api(name, method, path, body=None, *, expected_checkout)``
sends one read (``GET`` or ``HEAD``) to a running pod's API, minting, spending and
dropping the pod's credential in the gateway so the answer carries none of it, and
``mint_token(name, *, expected_checkout, request)`` hands a pod's sign-in token to the
machine owner's own dashboard request alone. Each acts only on a pod pinned to
``expected_checkout``, compared under the pod's lock in the hold the call runs in, is
checked against the grant on every call and writes one audit row. It adds no backend SDK
name.

Level 80 adds the page's ``useGuideTarget``: a page marks a control its manifest
declares in ``contributes.guideTargets``, and an ``app.show`` guide opens the app's
page and points at it. It adds no backend SDK name
and no permission.

Level 81 adds one backend SDK name, not gated: ``nested_repo_driver_reason(repo, *,
mode, git)``, the gateway's own probe for a driver the config of a nested repository
under ``repo`` names (a gitlink with its own ``.git``, whose config a child git that
``add``, ``status`` or ``diff`` starts there reads). Every probe git runs inside the
sandbox at ``mode`` through the chokepoint the hook names use, and ``git`` is checked as
level 70 checks it. It answers ``""`` only when every probe finished and found no driver,
and a refusal otherwise; it raises ``SandboxUnavailableError`` with no git started where
the chokepoint would. It adds no reach: it runs only read-only git subcommands an app
could already run through ``run_sandboxed``, and its answer only refuses.

Level 82 adds ``reap_group=True`` on the backend SDK's ``run_sandboxed_async``: on POSIX,
once the child exits normally, the process group it leads is killed before the call
returns, the same kill a timeout or a cancel already sends, so nothing the child left
running in that group outlives the call. The read ends at the child's exit and then
drains the pipes, so a member left holding one does not turn the answer into a timeout.
It grants nothing: the signal reaches only the group the call's own child leads, and a
descendant that ``setsid()``-ed stays outside it. A value that is not a bool, and
``True`` on Windows, are refused before anything is prepared.

Level 83 adds no SDK name. On every stdio MCP server an app's manifest declares, the
gateway sets ``KIROCREW_APP_NAME`` to the app's installed name and
``KIROCREW_APP_DATA_DIR`` to the app's own data folder, the one ``ctx.data_dir`` names in
its backend, replacing a value the manifest gives either. A ``command: "kirocrew"``
server, a ``url`` server and a python server that runs a ``kiro_crew`` module get
neither. In a server whose data home is the gateway's, the backend SDK names that read
``KIROCREW_APP_NAME`` act for that app, as they do in a backend. Where the data home
differs, so ``KIROCREW_APP_DATA_DIR`` is not the app's folder in it, they refuse as they
do without the name. It adds no reach: the server runs where it ran, and the folder is
its own app's.

Level 84 adds the ``chat.turn.completed`` WebSocket frame: ``{slot, turn, result}``, once
for each turn that started, after the turn's reply is in the chat, to an app that sees
that chat's ``chat_done``.
Level 85 makes the dashboard's ``deriveFollowUpOptions(...).followUpNotes`` offer exactly
the note chip ``note_offer_is_current`` takes, so an app that draws its own chip bar from it
is not refused with ``option_action_stale``; the backend gains nothing at that level.

Level 86 adds the page's ``useClaimChatLinks``: the routed page on screen takes a hover
card's ``/chat?sid=<key>`` link as a session key and shows that chat itself; the backend
gains nothing at that level.

Level 87 adds one backend SDK name, not gated: ``spawn_python(script, args, *, sha256, env,
profile, stdin, stdout, stderr, cwd, start_new_session)``, for a backend that drives a long
run with a Python program of its own. It starts this process's own interpreter in isolated
mode (``sys.executable -I``) through a fixed bootstrap that reads ``script`` once and runs
those bytes only when their SHA-256 is ``sha256``, with ``args`` as the rest of
``sys.argv``, under the ``tool`` or ``build`` resource-limit profile, and returns the
``asyncio`` process, which ``kill_and_reap(proc, tree=True)`` takes as it takes a
``spawn_limited`` child. A file whose bytes changed exits with status 1 and none of it
runs. The environment is ``env``, or ``minimal_env()`` when it is ``None``. The child runs
at the calling process's own confinement: in a spawned app backend that is the backend's,
in any other process that process's own, and no Kiro Crew module calls it. It adds no
reach: the ceiling is never above the caller's own, and the child runs only code the
caller could already run in its own process.

Level 89 adds two backend SDK names, not gated: ``write_tier_home_paths()``, the gateway's
write-only tier as ``$HOME``-relative rows, read from ``security.write_protected_home_paths``
at each call (its own rows, kiro-cli's permission-rule leaves while
``mcp.protect_kiro_permission_rules`` is on, and the rows of every installed app's
``agentReadOnlyDirs``, of a declaration that does not read cleanly, and of each manifest and
retained record that holds an ``agentReadOnlyDirs`` or ``credentialMasks`` fence); and
``harness_permission_leaves()``, each harness's own permission files on that tier
(``native_allow_stores.home_leaves``) and kiro-cli's permission-rule leaves, listed whether
or not the rule-leaf fence is on. ``write_tier_home_paths()`` blocks on the reads the write
gate makes for the same answer (the owner's config and each installed manifest and record).
Each answers a new tuple, and neither writes anything. An app that runs code it does not
trust in a sandboxed child reads both to hide the folders of the first from the child,
leaving out the second, whose folders are whole harness config directories. It adds no
reach: every row is a path the agent's file-edit gate already refuses and the security
posture page lists for the owner, every row under the data home is a file the app's backend
can already read there, and the only SDK input a path list can feed is
``extra_hidden_dirs``, which only hides more.
Level 91 adds ``permissions.crewApi`` and ``ctx.crew_api_token()``: an App lists the Crew
API scopes it wants (each one an installed App's grant may hold, others dropped); they
are shown at install, and one an update adds waits for the owner. When the owner turns
the App on, the gateway gives it a Crew API grant of kind ``installed`` with the approved
scopes (``apps/crew_api_grant.py``). Its backend trades its secret for a 5-minute access
token with ``{"audience": "crew-api"}`` on the token exchange, and its hooks call
``ctx.crew_api_token()``. Turning the App off pauses the grant and removing it revokes it.

Level 92 adds one backend SDK name and one method on the audit writer, neither gated:
``check_mcp_tool_arguments(arguments, input_schema)``, the gateway's own fail-closed
check of a tool call's arguments against the ``inputSchema`` a server lists
(``validation.validate_mcp_tool_arguments``, looked up at each call), which raises the
gateway's ``ValidationError`` and, unlike ``serve_mcp_tools``, turns no argument back
into a string and no missing ``arguments`` into ``{}`` first; and
``record_tool_invocation(tool, outcome, *, server, tool_kind="", request_id="",
error="", critical=False)`` on ``ctx.audit`` and ``audit_log()``, the
``tool_invocation`` row ``serve_mcp_tools`` writes for each call (caller ``app:<name>``,
source ``mcp``, ``<name>:<server>``), for an app that runs its own stdio loop. It
writes only under the name the gateway gave the app, so an MCP server whose data home
is not the gateway's writes no row; with ``critical=True`` it writes synchronously and
raises when the row did not land, and raises ``LookupError`` before writing for a
writer the app named itself. Like every attribution the audit writer mints, this is
cooperative: it closes an accidental misattribution, not a deliberate one. It adds no
reach: the check only refuses, the row is one the app's server can already write
through ``serve_mcp_tools``, a critical row follows ``record_or_raise``'s rule, every
field it takes is redacted by the log's writer, and it takes no caller, agent, source,
session key, resources or metadata.

Level 93 adds ``keep_session_services=True`` on the backend SDK's ``sandboxed_argv`` and
``sandboxed_argv_async``, for a call that starts, stops or reads pods as user units:
that child's plan leaves the user service manager and the session buses reachable,
which Kiro Crew's sandbox keeps from every other sandboxed child. It adds no reach to a
caller already inside a sandbox (a spawned backend, an MCP server), whose child passes
through that sandbox, and gateway-side hook code already runs unconfined.

Level 94 adds the keyword ``hide_kiro_home`` on the backend SDK's ``sandboxed_argv``,
``sandboxed_argv_async``, ``run_sandboxed``, ``run_sandboxed_async`` and
``start_sandboxed_child`` (and ``ctx.start_sandboxed_child``), valid only beside
``hide_data_home``: ``True`` adds kiro-cli's own folders, ``~/.kiro`` and the folder
``KIRO_HOME`` names, to the roots that mask hides, each when it is a directory, and the
four governance ceilings stay readable at every data home inside them, never writable. A
working directory in one of those folders must sit strictly inside the app's own
``data_dir``, a folder that is or holds the home directory refuses the spawn, and a value
that is not a bool, or ``True`` without ``hide_data_home``, is refused before anything is
prepared. It adds no reach: it only hides more.

Level 95 adds the page's ``useDraftReport``: a page holds a draft it keeps for a session
it is not showing, over the dashboard socket's content-free ``shared_crew.kept_draft``
frame, so an app send with ``hold_for_draft`` waits until the page clears it or the
socket closes. ``ChatEmbed`` also reports its composer's draft as the chat page does.
It adds no backend SDK name and no permission.

Level 96 adds the backend SDK's ``redact_log_line``: ``platform.context.redact_log_via_context``
by reference, the pass the gateway runs on its own log lines, so an app's log line is
masked in full whatever the owner's redaction setting, and is withheld rather than raised
on when an installed context's policy cannot be composed. It adds no reach and no
permission.

Level 97 adds ``permissions.pullRequests`` (shown at install, held on an update that adds
it) and ``ctx.source``, gateway-only (``apps/source_sdk.py``): ``pull_request(url, *,
refresh=False)`` and ``pull_request_checks(url)``, a pull request and its checks read
through core's own provider cache for a URL the app names, with the owner's sign-in kept
in core. Each call is checked against the grant, answers a redacted copy and writes one
audit row without the URL. It adds no backend SDK name.

Level 98 adds two backend SDK names, neither gated, for a git call the caller runs in its
own process rather than through ``run_sandboxed``: ``git_hook_disable_args_unsandboxed(cwd,
*, env, git)``, the gateway's own hook listing (``git_config_hooks.config_hook_disable_args``,
looked up at each call) with its default runner, and
``nested_repo_driver_reason_unsandboxed(repo, *, git)``, the gateway's own nested-repository
probe (``update_governance.nested_repo_exec_driver_reason``, looked up at each call) with no
``run=``. Every git either one starts runs in the calling process, at that process's own
confinement, so it reads what the caller's own git reads, and ``git`` is checked as level 70
checks it. The answers are the owners' answers: the listing raises ``GitHookScanError``
where it cannot list the names safely, and the probe answers ``""`` only when every probe
finished and found no driver, or when git cannot list the top repository, which the
caller's own git cannot list either; a probe that timed out, a nested repository git cannot
read and a walk past its bounds refuse. Neither takes ``mode`` and neither resolves the
platform context. They add no reach: each runs only read-only git subcommands in the
caller's own process, which that process could run itself, the listing only returns entries
that turn hooks off, and the probe only refuses.

Level 99 adds ``useComposerSpots`` to the dashboard SDK: a startup component (``ui.startup``)
gets its own box just right of the main chat page's docked composer's send button, with the
session that composer shows, whether its draft is empty and whether its send slot offers a
send. At most two apps get a box, first come, first served. The host clips each box and
names it with the app's name. It adds no permission, route or backend SDK name: the hook cannot send, change the draft or read it, and a startup component that calls it
cannot send through the SDK: ``useHostSessions().send``, the scoped client's send routes
and ``useChatLauncher().openChat`` with a message to send all refuse it.

Every level from 91 up is one file in ``sdk_levels/`` beside this module, named
``<N>.txt`` for the level N it adds, and the level is the highest N there. The same file,
byte for byte, sits in ``website/src/app-sdk/levels/``, which the website build reads; the
copy is what changes the website tree id on every level, so the checks that compare that
id see a built bundle from before the level as stale. A pull request that raises the level
adds the same file in both folders and edits no shared line: its first line is the pull request or issue (``#123``), its second
one line on what the level gives an app. The numbers run from 91 up with none missing
and the two folders hold the same files (``test/test_app_sdk_level_mirror.py``), so a host at level N has every level up to N, and
once a level file is on main it is never removed or renamed, while a pull request may rename
its own file before it merges (``scripts/check_app_sdk_level_files.py``): a revert keeps its
level's file. Two pull requests that claim different numbers do not
conflict, and the higher one stays red until the lower one merges. Two that claim the
same number conflict on that file, and the one that merges second renames it in both folders to
the next free number and changes the number it states. A pull request opened before this
folder that edits the old ``APP_SDK_LEVEL = N`` line takes this file's text from main, adds
``<main's highest + 1>.txt`` to both folders, and changes the number it states if that differs.
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path

logger = logging.getLogger(__name__)

#: The level the ``sdk_levels/`` folder starts at; levels with no file there are described above.
LEVEL_FLOOR = 91
LEVEL_DIR = Path(__file__).with_name("sdk_levels")
LEVEL_FILE_RE = re.compile(r"([1-9][0-9]*)\.txt")


def level_from_names(names: list[str]) -> int:
    """The highest level a name in *names* states, never below the floor, in any order."""
    numbers = [int(match.group(1)) for name in names if (match := LEVEL_FILE_RE.fullmatch(name))]
    return max([LEVEL_FLOOR, *numbers])


def _read_level() -> int:
    # Never raises at import: the level only ever reads lower than the build's when the
    # folder is missing, and an app then takes its degraded path instead of calling a
    # seam this host lacks. The warning names the broken install.
    try:
        names = os.listdir(LEVEL_DIR)
    except OSError as exc:
        logger.warning(
            "App SDK level folder %s is unreadable (%s); reporting level %d",
            LEVEL_DIR,
            exc,
            LEVEL_FLOOR,
        )
        return LEVEL_FLOOR
    return level_from_names(names)


APP_SDK_LEVEL: int = _read_level()
