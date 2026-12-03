# AWS Control

AWS Control is the builtin account portal and S3-backed drive. It registers
selected local AWS profiles, groups their live identity probes by AWS account,
and exposes Drive, Library, Backup, cost, share, and IAM-policy views. The
builtin is declared by `kiro_crew.apps.builtins` and mounted by
`aws_control.backend.routes.register_routes`; the dashboard surface is
`website/src/apps/aws-control/`.

## Repository boundary

The whole app is meant to leave this repository intact: `backend/`, `hooks.py`,
`crew/packaging/` (the bundle builder), `crew/runtime/` (the container runtime) and
`crew/scripts/` (the image producers and planner). Kiro Crew core does not import any
of it. The core features that need the app's code ask the seams in
`kiro_crew.apps.seams` (`app-kit-platform.md`, "A core feature that needs an app's
code asks a seam"), and `seams.py` at the package root fills them: `crew_runtime` from `crew/runtime/` and `crew/packaging/build.py`,
and `aws_account_policy` from `backend/accounts.py`. It also registers
`transfer_staging` from `backend/storage.py`, which no core caller asks any more: the
MicroVM lane cuts its staging directory under core's own root
(`deploy/transfer_staging.py`), the generic `transfer-staging` leaf. Once the copy is
deleted, the adopted tree's `backend.seams:register` hook registers the same providers in every
process, under pin trust (`app-kit-platform.md` § 33, row 5). Each provider method looks its target up on the owning module at
call time, so a patch of that module reaches core's callers. The package `__init__`
serves `register_routes` lazily, so importing `seams.py` does not load the backend.

`test_core_aws_control_decoupling.py` keeps it that way. No core module or script
imports the app. The core string constants that still name the package are pinned in
`KNOWN_NAME_REFERENCES`, and each is deleted in the change that removes the app. They
are the `aws_control.conversation_export` row of the sensitive-store read allowlist in
`hooks.py`, and the `security_posture*.py` rows that exempt or classify the app's
files. Neither is a seam: an app must not add itself to the read allowlist, and the
posture tables are core's audit of the app's code.

**Adopted onto its own repository.** The wheel pins the app (`apps/adoption-pins.json`,
[app-kit-platform.md § 33](app-kit-platform.md#33-former-built-in-adoption)) at
`KiroCrewCaptain/kirocrew-app-aws-control` with `minAppSdkLevel` 2, the level of the
`ctx.lifecycle` enabled switch every route checks first, so a host whose record is
builtin-owned swaps it in place onto that tree at a restart, keeping `data/` (the drive, the library and the
backup state), `.app_secret`, the approved grants and `enabled`; the rail keeps
`/aws-control` and the `Cloud` glyph. The repository's `app.json` declares the same
`permissions` as the wheel copy (its own namespace, `storage`, `network`, `jobs`, `awsCli`
and `hostData`), so E9 holds nothing back. `hostData` lists `awsProfiles.read`,
`awsProfiles.edit`, `artifacts.read`, `export.snapshot`, `export.sessions` and
`export.conversations`: the accounts pane's deploy profile registry, read and edited only
inside the registry's own lock, the Library pane's read-only artifact listing and read, and
the backups' redacted snapshot, sessions and conversation exports the gateway writes into
the app's own folder, through `ctx.aws_profiles`, `ctx.artifact_library` and
`ctx.host_exports`
([app-kit-platform.md § 55](app-kit-platform.md#55-the-gateways-own-records-an-app-reads-or-edits-the-profile-registry-and-the-artifact-library-seam-level-39)),
in place of `deploy.profiles`, `deploy.iam`, `artifacts`, `snapshot`, the session paths and the
conversation store reader by private name. The exports always redact, so a backup made through
them no longer carries the unredacted bundle the operator's upload switch allowed. The adopted tree's own seams module fills the three seams above while
it is loaded, and an unload (disable, update, uninstall) hands each back to the provider
the wheel copy registered (`seams.release_app`). A fix to the app lands in that
repository first; a change to the wheel copy needs its `App repo:` line.

These leave with the app, and until then this repository runs them at the app's paths:

* `.github/workflows/crew-image-build.yml`, which runs `crew/scripts/crew_image_build_plan.py`
  and the producers it derives. A recipe cites its producer as `scripts/<name>.sh`, and
  the planner resolves that against the crew tree, so the recipes' text is unchanged.
* The `ci.yml` crew-container lane (`container_tests/`, `container/requirements.txt`) and
  the `--cov` rows for `crew/packaging`.
* The `setup.cfg` `package_data` rows and the `MANIFEST.in` rules that ship the crew
  runtime in the wheel, and the `.gitignore` rule for a wheel staged in `vendor/`.

These stay in core because they protect a path on disk, not app code. They are keyed by
the app's name and are correct only while the app is installed as `aws-control`: the
`apps/aws-control/data` and `aws-control-staging` sandbox leaves (`sandbox_leaves.py`,
`security/paths_lists.py`, `sandbox_precreate.py`, `sandbox_aliases.py`), and the `s3` and
`ce` services in `aws_consent.GATED_SERVICES`. Core's own staging is the generic
`transfer-staging` leaf; `aws-control-staging`, which the app's copies stage under, keeps
exactly the same disposition beside it (masked, fenced from the file tools, made before
every spawn) until a later change confirms no host still holds data there, so the rename
unmasks nothing (`test_sandbox_absent_ceiling_seal.py::TestMaskableDirsAreMaterializedBeforeTheSpawn::test_files_already_under_the_legacy_staging_leaf_stay_masked`).

Two core test files still load the app's planner for its Dockerfile reader
(`logical_instructions`): `test_docker_wheel_layer_contract.py` and
`test_docker_kas_bundle.py`, which also check the gateway's own `docker/Dockerfile`.
Those checks need a core copy of the reader before the app leaves.

## Access boundary

Every AWS Control route passes `routes._guarded`. It refuses a disabled app and
any caller that is not the dashboard owner, and records either denial in SEL.
`test_aws_control_app.py::TestRouteGates.test_every_route_refuses_non_owner_when_enabled`
pins the owner boundary.

Every mutating route additionally passes `routes._mutating`. It refuses
restricted sessions and emits an SEL outcome for success, refusal, or an
`AWSError`; this is load-bearing because a restricted or non-owner session must
not turn an ordinary dashboard request into an AWS mutation. The mutating route
registrations in `routes.register_routes` cover profile registration, drive
operations, shares, library publication, and backup operations.

Account-targeted operations resolve the registered profile and then re-probe
its live identity in `routes._account_target`. A profile that has been repointed
to another account is refused instead of being used for the account named in
the URL. `test_aws_control_storage.py::TestFindDrive.test_a_bucket_owned_by_another_account_is_refused`
pins the related storage ownership check.

## Credentials and paid-service consent

The profile registry in `deploy.profiles` stores profile metadata, not keys or
tokens. It discovers names through the AWS CLI and writes only its allowlisted
configuration keys through `aws configure`; `credential_process` is a stored
command, not credential material. This separation is load-bearing because the
gateway passes profile names to the CLI provider chain rather than persisting
AWS secrets itself.

`aws_consent.GATED_SERVICES` includes S3 and Cost Explorer. A grant is scoped
to service, profile, region, and the account returned by the identity probe.
`aws_consent.authorize` consults a short-cached live identity probe before it
allows a gated call and withdraws a mismatched grant; unreadable, absent,
changed, or unresolved grants refuse the operation.
`test_aws_control_app.py::TestConsentExtension` pins the AWS Control service
registrations, and
`test_aws_control_app.py::TestDriveGuards.test_consent_refusal_answers_409_before_any_aws_call`
pins refusal before the drive handler calls AWS.

The confirmation surface and the operations resolve the same key, through one
policy. `accounts.resolve_default_account_profile` is the strict form: the
registry default picks the ACCOUNT, and `accounts._pick_profile` picks the key
within it — healthy first, the default preferred only among the healthy ones,
which is exactly what `_resolve_target` gives a request-driven operation. The
nightly backup loop (`hooks.py::_run_once`) calls it and skips the wake on None,
because a caller about to spend money must read "no working key" as "not now".
When a nightly IS scheduled (any account has the snapshot or sessions grant on),
that skip is not silent: the loop records an INSTALL-GLOBAL
`nightly.record_nightly_no_key_skip` entry the accounts read serves as
`nightlyNoKeySkip`, and warns once per skip STREAK rather than once per
half-hourly wake. The record is install-global, not account-keyed, because the
skip is decided before any account resolves, so there is no account to key it
under; it carries `since` (the day the streak began), `at` (the latest wake) and
`consecutive`, and `nightly.clear_nightly_no_key_skip` drops it the moment a key
resolves again. An install with no nightly scheduled stays silent, and a no-key
wake there also clears any standing record, so a nightly turned on later starts
a fresh streak that warns.
`accounts.resolve_consent_target` is the DISPLAY form the consent handler
(`dashboard/handlers/aws_consent.py::_effective_target`) calls for S3 and Cost
Explorer: same resolution, but with no working key it names the registry default
anyway so the card reports the credential error instead of rendering nothing.
That fallback reads the agent-writable registry directly, so it is `_safe_field`
scrubbed on the resolver's side of the return — the profile charset admits the
shape of an access key id, and the handler emits `profile` and `region` in its
JSON. If the resolver itself raises (it spawns the AWS CLI), the handler degrades
to the empty profile and `DEFAULT_REGION`, both module constants, rather than to
an unscrubbed read.
Resolving the default directly is a dead end: the card bound to an unhealthy
default has no account to confirm, `Confirm and enable` requires one, and the
account's healthy sibling key keeps serving every operation — a working account
with no way to authorize it. The same read in the unattended loop is worse than a
dead end, because the grant names the healthy key while the loop resolves the
broken one, so the backup skips on every wake. That skip is recorded and warned
once per streak (above): the gateway log carries one WARNING per skip streak and
the accounts read reports it as `nightlyNoKeySkip`, so an owner who enabled a
nightly can learn of it before the host loss the backup exists to survive. No
console panel renders `nightlyNoKeySkip`; the surface is HTTP only.
`test_aws_control_app.py::TestConsentTargetTracksTheOperation` pins the shared
resolution as an equality against `resolve_account_profile`, the key the nightly
loop gates on, the fallback scrub, and each degraded state.
The surface stays one grant per service, so the account the default names is
still the account a confirmation applies to; a grant recorded for one account
and used under another fails closed in `aws_consent.is_granted`, and the gate's
own row names the account it would bill so the mismatch is visible.

Registration is reversible from the same surface. `POST /profiles/unregister`
drops the named profiles from the registry and nothing else: it never reaches
`deploy.profiles.create_aws_profile` (the module's one `aws configure` writer)
or the AWS CLI, so the operator's AWS CLI configuration and every AWS resource
the account holds, the drive bucket included, are untouched. Names are checked
against the shared profile pattern but not against the machine's profile list,
so an entry whose profile was already deleted from the CLI configuration is
removable. Because grants are keyed by service, `aws_consent.revoke_for_profile`
sweeps the gated services under one consent lock and withdraws every grant
naming a removed profile, so a later re-registration under the same name starts
unconsented; the sweep runs BEFORE the registry write, so a request that fails
between the two leaves a registered-but-unconsented profile (the operator
retries) rather than an unregistered profile still holding an authorization
(`consent_unwritable` is the 500 that reports the former). The share,
library, and backup ledgers are account-keyed and are left alone: they describe
the bucket, which still exists and still bills, and must render unchanged when
the key is registered again. `test_aws_control_app_profiles.py::TestProfileUnregister`
pins the registry-only boundary, the default re-pick, and the grant sweep.

AWS Control reaches AWS through deploy-engine helpers: account inspection uses
`deploy.engine.run_aws`, while storage uses `deploy.engine._checked`. The engine
constructs fixed AWS CLI argument vectors with a profile name and runs the CLI
through the standard subprocess sandbox. The app does not import an AWS SDK.

The CLI is found on the inherited `PATH`, then in `/opt/homebrew/bin` and
`/usr/local/bin`. A fallback directory reaches a credential-bearing child's
`PATH` only when a resolver walk verifies its complete component and link chain
under the provider executable trust policy; the child receives the verified
canonical path. Missing, uncheckable, or refused fallback directories stay off
the child `PATH`. This lets the CLI find a bare `credential_process` helper by
name when a desktop-launched gateway's minimal `PATH` holds neither fallback.
Per-user dirs such as `~/.local/bin` are reached only through the inherited
`PATH`. The child gets none of the gateway's Python interpreter settings
(`sandbox.without_python_env`), because aws-cli v1 is a Python program.

## Drive and destructive operations

`storage.find_drive` discovers a drive by its managed tags, validates the bucket
name, and verifies bucket ownership against the requested account. Ambiguous or
unverifiable discovery refuses. The result is deliberately not cached: a bucket
identity is an authorization decision, not a display value.

`storage.create_drive` creates a bucket only after the bootstrap handler's
preview-plus-confirm flow. `routes._handle_drive_bootstrap` rechecks the
account target and S3 consent after confirmation and serializes creation so
concurrent confirmations cannot create competing drives.
`test_aws_control_app.py::TestDriveGuards.test_bootstrap_without_confirm_previews_and_creates_nothing`,
`TestRound3Hardening.test_concurrent_bootstrap_confirms_create_exactly_one_drive`,
and `test_aws_control_app_profiles.py::TestBootstrapReauthorizes.test_consent_withdrawn_mid_create_refuses_and_creates_nothing`
pin those guarantees.

A created drive is ownership-checked before it becomes discoverable. The storage
layer enables versioning and then calls `deploy.engine._harden_bucket`, which
sets S3 Block Public Access, bucket-owner-enforced ownership controls, default
SSE, and the discovery tags. The order is load-bearing: a partially configured
bucket is left untagged rather than becoming a usable drive without versioning.
`test_aws_control_storage.py::TestCreateDrive.test_versioning_is_enabled_before_hardening_tags_land`
pins the sequence.

Before the discovery tags, `storage.ensure_tls_only_policy` merges a `KiroCrewDenyInsecureTransport` statement (`aws:SecureTransport=false`) into the bucket policy. It rewrites only a statement under its own Sid and keeps every other statement as written, so an owner's own transport rule, however strict, is never removed. It runs in `create_drive` rather than in the shared `_harden_bucket`, because deploy-web later replaces its bucket policy with `put_oac_bucket_policy`. It is best effort: the recommended drive IAM tier deliberately has no `s3:PutBucketPolicy`, since with it the same principal could grant itself reads of the write-only `backup/` prefix, so a denied call is logged and the drive is still created (`TestCreateDrive.test_a_failed_tls_policy_still_creates_the_drive`). A drive created before this statement existed gets it on its first upload in each gateway process; that check runs once per process, is best effort, and never fails the upload. `TestCreateDrive.test_a_new_drive_gets_a_tls_only_bucket_policy_before_its_tags`, `TestEnsureTlsOnlyPolicy` and `test_aws_control_routes.py::TestDriveUpload.test_an_upload_confirms_the_tls_only_policy_once_per_drive` pin this.

Drive objects live beneath the `artifacts/`, `drive/`, and `backup/` prefixes.
`storage.validate_key` rejects paths that could escape a section. Folder deletion
uses a validated, slash-anchored prefix, so it cannot target an empty section,
the bucket root, or a sibling with a common name prefix.
`test_aws_control_routes_folders_shares.py::TestDriveFolderDelete.test_delete_rejects_an_empty_path`
and `test_aws_control_storage.py::TestDeletePrefix.test_deletes_every_object_and_returns_the_count`
pin that guard.

At the API layer, object and folder deletion do not require a `confirm`
parameter. The dashboard shows a confirmation strip before either deletion, and
`routes._handle_drive_delete` and `routes._handle_drive_folder_delete` then
execute after the owner, restricted-session, S3-consent, and key-scope guards.
On the versioned drive, `storage.delete_key` writes an S3 delete marker rather
than purging historical versions. This is the current recovery property, and it
is also why a delete on this path reaches no billing-zero. `storage.list_object_versions`
and `storage.delete_object_versions` are the version-aware pair that does erase
bytes; the Drive's own object and folder deletes deliberately do not use it, so
the operator keeps the S3-layer recovery. Backup retention is its one caller.

`routes._handle_drive_move` moves one object as a server-side copy followed by
a delete, both through `storage` (`storage.copy_object`, then
`storage.delete_key`), with the source deleted only after the copy succeeded —
a failed copy leaves the drive unchanged. Two invariants are load-bearing: a
move never silently overwrites (an existing destination refuses with 409,
pinned by
`test_aws_control_routes.py::TestDriveMove.test_move_existing_destination_answers_409_and_deletes_nothing`),
a destination key that still has an unexpired share link refuses with 409 `destination_share_active`, because that link would start serving the moved file (`TestDriveMove.test_move_onto_a_key_with_an_unexpired_share_is_refused`),
and the section is restricted to `drive` (the `library` and `backup` sections
are managed surfaces whose objects carry ledger state a move would orphan;
pinned by
`test_aws_control_routes.py::TestDriveMove.test_move_rejects_a_non_drive_section`).
Both keys pass `storage.validate_key` before any AWS call, the source must
exist (404), and the copy-before-delete order is pinned by
`test_aws_control_routes.py::TestDriveMove.test_move_copies_before_deleting`
and `TestDriveMove.test_move_copy_failure_issues_no_delete`. The copy carries
both `--expected-bucket-owner` and `--expected-source-bucket-owner`
(`test_aws_control_storage.py::TestCopyObject.test_copy_object_is_owner_pinned_on_both_ends`).
The dashboard reaches this route two ways with one mutation behind both: a
pointer drag of a file row or tile onto a folder, and a "Move to folder…" item
in the file's own overflow menu that opens a picker of the folders the current
listing can see (the top level, the parent, and the sub-folders on screen) —
the keyboard and touch path, since a drag is a convention only a pointer user
discovers. Moves are serialized: while one copy runs the source row is dimmed
and marked busy, other rows are not draggable and their "Move to folder…" item
is disabled, so the busy marker and any refusal always belong to the one move
in flight. A refused move (409 conflict, live share) is reported in the picker,
which stays open for another choice. The picker can be dismissed at any point,
including mid-move: the copy keeps running, the row stays busy until it lands,
and a refusal that arrives after dismissal is reported on the pane's own error
strip.

`routes._handle_drive_preview` is the gateway-proxied read behind the dashboard's
text preview: the browser cannot fetch a presigned URL itself (the bucket has no
CORS configuration), so the gateway reads a bounded head of the object through
`storage.get_object_head_bytes` and returns it decoded. The CLI only writes to a
path, so the bytes stage through a fresh per-call directory under
`storage.STAGING_DIR_LEAF` (`aws-control-staging`), a top-level leaf of the data
home that every agent sandbox bind-masks and the shared file-tool gate refuses —
a same-UID agent cannot swap the destination for a link between the gateway's
create and the CLI's open. Top-level on purpose: a mask covers the leaf, not its
ancestors, so a leaf under `apps/aws-control/` would leave agent-writable
directories that a rename could swap out from under a transfer; at the top level
the only ancestors are the data home and `$HOME`, the residual every other
fenced leaf already stands on. That same mask would hide the directory from the
sandboxed CLI, so the per-call directory is granted to that one fixed-argv spawn
through `engine.run_aws(extra_visible_dirs=...)`. That grant cancels any mask
CONTAINING the path it names, so the transfer first asks
`sandbox.carveout_shadowed_by_foreign_mask` about the staging ROOT: on a data
home relocated beneath another masked tree (`KIROCREW_HOME` under `~/.gnupg`)
the grant would hand that whole tree to the CLI child, and the transfer raises
before the spawn instead — a refused preview, never an unmasked credential
directory. The root is the entry the grant cancels and is exempt from its own
check; a default layout is unaffected. The mask is a Linux/macOS
mechanism; on Windows, which has no sandbox, the destination is pinned by
identity instead — the whole path, not just the file. The staging root and then
the per-call directory are each opened and held through
`platform_compat.pin_directory` (a handle without `FILE_SHARE_DELETE`, which
refuses a link or reparse point at the name and, while held, lets neither that
directory nor anything above it be renamed or deleted); inside the pinned
directory the gateway creates the file itself with `O_EXCL` (a pre-planted name
— a hard link to a sensitive file included — fails the create), holds that
handle across the CLI call, re-checks device, inode and link count against it
once the CLI returns, and reads the bytes back through the handle rather than by
reopening the path; the directory is removed before the call returns. A
0-byte object makes the byte range unsatisfiable (S3 answers 416
`InvalidRange`), which reads as the empty preview it is, not as a failure. The head
is fetched with an 8 KB look-ahead past the 256 KB window, redacted whole, and
only then cut to the window at a whitespace boundary, so a secret straddling
the window's end is masked rather than shipped as an unrecognised prefix. The
response carries `truncated` (the object continues past the window) and
`redacted` (the egress redactor masked at least one value), and the dashboard
shows a one-line notice for each — the redaction notice at body weight, since
it changes the meaning of every byte below it — so a masked value is never read
as the file's own bytes. The window is a byte budget: the redacted text is cut
to `_PREVIEW_MAX_BYTES` of UTF-8, not characters, so a multibyte file cannot
carry the look-ahead past it. The dialog header names the file and, for a
nested key, its folder muted beside it, so two same-named search hits stay
distinguishable once open. `routes._handle_drive_download` returns the stored `contentType`
from the same HEAD that gates the presign, and the dashboard routes a `.pdf`
key whose stored type is not `application/pdf` (an object uploaded before
content types were set, served as octet-stream) to the "cannot be previewed"
fallback instead of an empty sandboxed frame.

`routes._handle_drive_search` matches FILE NAMES only (the full section-relative
key, case-insensitively), never contents, and the dashboard's search box says
so ("Search by file name or path…" — the match runs over the whole
relative key, folder segments included, but only files are returned). While a search is active the folder view, its
crumbs, the folder-scoped write controls (Upload, New folder) and the grid/list
toggle are all withdrawn together: results span the whole section and always
render as a table, so a write would land in a folder the reader cannot see and
the toggle would visibly do nothing. The section's drop zone goes inert rather
than absent — it still swallows a dropped OS file (the page's only
`dragover`/`drop` `preventDefault`, without which the browser navigates the
tab to the file) but uploads nothing. A refinement keeps the previous query's
rows on screen (`keepPreviousData`) and marks them busy with a "Searching…"
line while the new walk runs, so stale rows are never read as the new answer.
Each hit carries the same overflow menu as a file row (Download, Rename, Share)
plus "Open containing folder", with Delete alone below a separator; rename and
delete run in place against the hit's own path (the delete confirmation names
the full relative key, since same-named files from different folders sit side
by side in results) and re-run the search. "Open containing folder" clears the
search, navigates to the hit's directory, and marks the hit's row (or grid
card) for a few seconds counted from the moment the row appears — the listing
is a CLI round-trip, so a clock started at the click could expire before there
is anything to mark — scrolling it into view and moving keyboard focus onto it
as it mounts (the menu trigger the reader activated unmounted with the search
view, and the ring alone is a cue assistive technology never announces), so the
reader does not re-find by eye the file they just searched for; a hit that sits
past the first listing page is paged in automatically until its row mounts (or
the folder runs out), and navigating to any other folder retires the marker.

Rename (rows, grid cards, and search hits) is a same-directory call to the move
endpoint, so every move guarantee applies and only the refusal wording is
rename's own. Its completion is scoped to the row that started it: the in-place
editor may have moved to another row while the request was in flight, and the
name being typed there survives — a success closes the editor only if it still
belongs to the renamed row, and a failure lands inline only there; when the
editor has moved on, the failure is reported in the page-level notice naming
the file (`rename_failed_named`), never dropped. Delete follows the same rule:
its inline notice lives in the confirmation strip, and a rejection arriving
after that strip is gone (`delete_failed_named`) goes to the page-level notice.
A query change closes every in-place editor with the view it belonged to, in
flight or not — the request finishes regardless, and its outcome takes the
page-level route above.

On Linux the staging root is created empty before every namespace spawn
(`sandbox._CREW_PRECREATE_HIDDEN_DIR_LEAVES`, materialised by
`sandbox._materialize_maskable_dirs`): the launcher's mask loop only binds over
a directory that exists, so a root created lazily on first preview would be
visible to every sandbox already running. The materialisation is fail-closed:
a non-directory squatting the name, a creation failure other than `EEXIST`, or
a data home that cannot be resolved at all refuses the spawn
(`SandboxCeilingUnsealable`) rather than launching the agent with the directory
unmasked.

### Storage composition and source ownership

`backend.storage` is the storage engine's only import path and patch surface, and it keeps
the object operations: the listings, `put_file` and `get_file`, copy and delete, folders
and `delete_prefix`, `object_exists`, `head_object_meta`, `presign`, `usage` and
`search_keys`, with `validate_key`. Three owners sit below it, lowest layer first:

| Owner | Holds |
|---|---|
| `backend/storage_drive.py` | the bucket naming scheme and tags, `SECTION_PREFIXES` and `section_key`, `find_drive`, `_assert_owned_by`, `create_drive` and `ensure_tls_only_policy` |
| `backend/storage_staging.py` | `STAGING_DIR_LEAF`, `staging_root`, `pinned_staging` and `get_object_head_bytes` |
| `backend/storage_versions.py` | `validate_version_id`, the batched delete helpers, `DeleteObjectsPartialFailure`, `list_object_versions`, `PartialVersionDelete` and `delete_object_versions` |

`storage` is a mirrored facade on the same terms as `routes`, so a patch of
`storage._checked` or `storage.find_drive` reaches every reader, and the two
partial-failure errors keep `storage` as their `__module__`. `storage.py` keeps
`list_section` and `search_keys`, the two listings its row in
`security_posture.NON_EGRESS_REDACTION_MODULES` covers, and the link-screen baseline
declares `staging_root` as a site of `storage_staging.py`.
`test/test_storage_owners_facade.py` pins the owners, the patch reach and the error homes.

## Publishing and sharing

`routes._publish_gate` applies the shared fail-closed publish-governance decision
before a library push, a download presign, or a share presign. This guard is
load-bearing because each operation makes bytes reachable outside the local
machine.

The share implementation is a presigned URL and a local metadata ledger only.
`storage.presign` clamps the requested lifetime to the S3 signing limit, while
`shares.record_share` stores metadata and expiry but never the URL. A presigned
URL cannot be revoked by this app before it expires; `shares.forget_share` only
removes its ledger record. Backup objects are not shareable.
`test_aws_control_app.py::TestBackupNotShareable.test_share_of_backup_section_is_refused_outright`
and `test_aws_control_routes_folders_shares.py::TestSharesListForget.test_forget_removes_a_known_share`
pin those boundaries.

The share ledger is CURRENT STATE, not an audit log: `shares._prune` drops every
expired entry on both the read and the write path, and `record_share` keeps only
the newest `_MAX_SHARES`. The audit trail of minted URLs is the SEL event
`routes._audit` writes per grant, so nothing is lost by this file forgetting.
The state it holds is a GRANT — a URL was minted for this key and has not
expired — and NOT a claim that the object is still there.

That distinction decides how a deleted object is handled. `GET /shares` reads the
account's drive (`storage.list_object_keys`) and `shares.mark_missing_objects`
sets `objectMissing` on every row whose `section/key` the drive does not hold; no
row is removed and nothing is written. Dropping the row would be wrong on both
counts: a presigned URL signs bucket, key and expiry but no version, so
recreating the key makes an unexpired URL resolve again — the grant is dormant,
not dead — and dropping the record is exactly the `forget` the app documents as
the user's decision. The mark is not persisted for the same reason: it is a fact
about the bucket at render time, which recreating the key would make stale in the
under-reporting direction. This is a deliberate divergence from
`library.reconcile`, which does prune, because that ledger claims a cloud copy
exists and the bucket can settle that claim.

The listing is best-effort and its outcome is reported, never implied: `checked`
says whether the rows were compared against the drive, because an absent
`objectMissing` otherwise reads as "the object is there" on a render where the
drive was never read. WHY the check did not run is logged rather than sent — the
reason is a backend-authored English sentence and the console is rendered in
every production locale plus the development pseudolocale (the set is owned by
[website/docs/i18n-catalog.md](../../../website/docs/i18n-catalog.md)), so it shows a
translated "not checked" line gated on `checked`,
the same resolution the Library's `remoteError` reaches.
`storage.list_object_keys` raises rather than degrading to an empty set, and
per-row `storage.object_exists` is deliberately not used — it answers `rc == 0`,
so a throttle or a timeout is indistinguishable from a 404, which is correct when
refusing to mint and would mark live shares dead here. The ledger is read BEFORE
the listing is taken, which is what makes an `observed_at` cutoff unnecessary: no
row in hand can postdate the listing.
`test_aws_control_routes_folders_shares.py::TestSharesListForget` pins the mark, the read order,
the unmarked degradation, the logged reason, and the empty-ledger case that takes
no listing at all.

A stranded row in `shares.json` is corrected on the next render; there is no
migration over the file.

AWS Control does not create bucket-policy account grants or public CDN shares.
The IAM-policy endpoint renders `deploy.iam.policy_json` for the operator to
apply; it does not write IAM policy.

## Library, costs, and backup

`library.push_artifact` copies a selected artifact through the Drive storage
layer after the route's S3-consent and publish-governance checks. It refuses
credential-bearing artifact content; `test_aws_control_app.py::TestLibraryScan.test_credential_bearing_artifact_is_refused`
pins that egress boundary.

`library.library_remove` deletes the whole `artifacts/<slug>/` prefix and then
forgets the slug's ledger record. The order is load-bearing rather than
transactional: a local file and a remote bucket cannot be committed as one, and
objects-then-record leaves at worst a record the bucket does not back, which
`library.reconcile` repairs. The reverse order would leave objects that no
surface lists. Removal writes delete markers on the versioned bucket, so it
empties the listing rather than reaching billing-zero; the version-aware purge
`storage.delete_object_versions` provides is deliberately not used here or by the
Drive's own deletes, which keep the S3-layer recovery those surfaces promise.

`library.reconcile` is the direction that makes the ledger's "display state, not
truth" claim hold: it drops records the bucket does not back and never invents a
record for a cloud copy it finds, because version and push time live in that
copy's sidecar. It prunes only what the bucket has had a chance to disprove — a
record stamped at or after the listing it is judged against is left alone, since
that listing predates the record — so a push completing mid-render does not lose
its record. `routes._handle_library_list` reconciles before joining local
artifacts, and reports whether the bucket was actually read — a failed, absent,
or unconsented read leaves the rows rendering as an unverified ledger claim
rather than as an authoritative empty. It reads the prefix through
`storage.list_library_folders`, which is unredacted and completely paginated
because a reconcile reasons about absence; the paged, redacted display listing
cannot answer that question. `library._update_ledger` is the ledger's only
writer, so push, removal, and reconcile cannot drop each other's records.

`routes._library_lock` serializes the three Library operations on one drive —
push, removal, and the reconcile read. Each is a network round trip followed by a
ledger write, and interleaving two of them corrupts state neither half can
detect: a push completing between the reconcile's listing and its prune, or a
push racing a removal of the same slug past the delete sweep. The ledger's file
lock cannot serve this — it covers a sub-second read plus rename by design.

The two mutations wait on that lock unbounded — they are user-initiated actions
that may legitimately queue — but the render path waits only
`_LIBRARY_RECONCILE_LOCK_WAIT_SECS` and then reports `reconciled: false`. A push
holds the lock across an upload allowed up to 600s, and a page render must not
hang for that; skipping loses nothing durable because the reconcile is
self-correcting, so the next render performs it. Errors on this path already
degrade rather than failing, and slowness degrades the same way.

Because that lock makes a caller WAIT, all three operations re-run their
authorization inside it via `routes._reauthorize_in_lock` — app enabled, then live
identity still resolving to the requested account, then S3 consent, then the drive
bucket re-resolved and compared, plus publish governance for the push. This is the
same re-check `_handle_drive_upload` runs after its spool and for the same reason:
the wait sits between the checks that authorized the call and the call itself. The
bucket is included because tag discovery can return a different bucket while the
identity is unchanged, and this module keeps no bucket-name cache precisely
because that identity must not be stale. The reconcile read is included because a
listing is still a call into a paid service; on the read path a failed re-check
degrades to "not reconciled" rather than an error, so the local half still
renders, and so does a ledger that cannot be written — the rows are renderable,
they are merely unverified. The degraded identity denial is SEL-audited even
though the route does not fail on it: a permission decision reaches SEL whether or
not it becomes an error response.

`library_remove` CONFIRMS the prefix is gone before touching the ledger.
`delete_prefix` deliberately degrades on an unreadable listing page — it stops the
walk and reports the count so far, so it can under-delete — and forgetting a record
on that would drop a copy still in the bucket while reporting the removal as done.
A slug still present raises instead, leaving the record intact.

The lock is per-process, so a second gateway sharing the data home is still a
racer. `library._recorded_at_or_after` is that cross-process guard, one rule
asked by both operations: reconcile will not prune, and removal will not forget,
a record written at or after the remote observation each is acting on. Both
cutoffs are read BEFORE their observation begins, never after — a cutoff that
postdates its own observation protects nothing, because a record written in the
gap compares as older than it. Reading early only widens the set of records left
alone, and a record left behind whose objects were really removed is merely
stale, which the next render repairs.

Soundness also depends on `pushedAt` being stamped when the record is WRITTEN —
inside the ledger lock, after the uploads have succeeded — not when the push
began; a pre-upload stamp would read older than a listing that ran during a slow
upload. The metadata sidecar keeps its own pre-upload stamp, which is what remote
metadata should say about when the push started.

Cloud copies with no local artifact row are reported to the caller as
`remoteOnly` rather than being hidden: `list_pushable` walks the local store, so
a copy pushed from another machine has no row to carry it and would otherwise be
unreachable from the console that must be able to remove it. The dashboard keeps
that promise through the Library folder's listing rather than through this field:
the folder renders one card per listed prefix and offers removal on all of them,
so a copy with no local row is reachable by construction rather than by a second,
separately-derived set.

`costs.fetch_month_costs` calls Cost Explorer for the requested linked account
and groups results by service. `routes._handle_costs` serves a fresh local cache
without a new consent check; a stale cache is returned with its stale state when
Cost Explorer consent is absent or a refresh fails. This keeps the Bill view
available without misrepresenting a cached value as fresh.

The backup engine's one import path is `backend.backup`, a facade over private owners
in `backend.backup_parts`; "Backup composition and source ownership" below maps which
owner holds each rule. `backup.run_snapshot_backup` uploads a generated snapshot archive, and
`backup.run_sessions_backup` archives session material only when descriptor-based
traversal pinning is available. `backup._authorize_upload` requires the app to
remain enabled, the S3 grant to still name the target account, and shutdown not
to be in progress before upload. `backup.restore_download` stages an archive
locally; it does not restore it into live gateway state.
`test_aws_control_app_hardening.py::TestRound17Hardening.test_restore_refuses_a_symlinked_destination`
pins the staged restore safety boundary.

Both runs build their archive and then decide whether to send it.
`backup._tree_fingerprint` digests one row per archive member -- path, kind, permission
mode, size and a content hash -- in sorted path order, read from the packed payload.
The comparison is over that entry set rather than the archive's bytes because a
`tar.gz` embeds per-entry
mtimes and a gzip stamp, so two runs over an identical tree produce different bytes and
an archive-level comparison reports "changed" every night. Reading it from the payload
rather than by a second walk of the source also means it cannot disagree with what would
actually be sent, and that a redaction switch changes the fingerprint.

**Every read of the finished archive comes from ONE descriptor, and so does the
upload.** Re-resolving the staged archive by name for each of the entry-set digest,
the recorded size, the AWS CLI `--body` open and the body digest would let a same-UID
process that replaced the file between two of those resolutions make the upload carry
bytes nothing checked, off-host and unrecallable. So the app opens the finished archive
ONCE through a checked descriptor and reads the size, both fingerprints and the upload
body all from it, and no step re-resolves the name.

Both kinds build the archive BY NAME in a private staging directory this app cuts and
PINS (`storage.pinned_staging`: `mkdtemp` 0700 under the masked staging root, then a
pinned directory handle), then take hold of it with `backup._open_pinned_archive_fd` --
an `O_NOFOLLOW` open relative to that directory handle, plus an `fstat` requiring a
singly-named regular file this process owns (`S_ISREG` + `st_nlink == 1` + owner), and a
deny-write open on Windows. From that descriptor `backup._read_at` reads the archive by
EXPLICIT OFFSET (`os.pread` where the platform has it, otherwise a seek that restores the
caller's position in a `finally`, since Windows has no `pread`), so the two fingerprints
and the upload share one descriptor without an `os.dup` sharing the file offset.

`storage.put_file` carries the other half. The archive callers hand it `body_fd` -- the
checked descriptor -- and it streams THAT descriptor to the AWS CLI as `--body
/dev/stdin` with the descriptor passed as the child's stdin (`engine.run_aws`'s
`stdin_fd`), so the child resolves no path at all. Windows has no `/dev/stdin`, so it
passes the name held by the pinned directory handle and re-verifies the inode against the
held descriptor afterwards (`_assert_same_file`, a detect-not-prevent backstop). A caller
with no descriptor of its own (the label sidecar, the library push, the drive spool)
still passes a bare name -- those bodies are not held by a descriptor.

So the archive bytes that are CHECKED are the bytes that are
UPLOADED, on every platform the backup already ran on -- Linux, macOS, the BSDs, Windows.
The inode pin fixes WHICH file the descriptor reaches; it does not hold the file's CONTENT
unrewritable in place against a same-UID writer for the whole (minutes-long) transfer. A
producer that writes the body into a descriptor it never lets a name reach -- so the
content is held from creation -- is not built, for either the sessions or the snapshot
producer (`backup.py` says so at both call sites). The sessions kind keeps its
descriptor-pinned-traversal requirement (`run_sessions_backup` refuses where the traversal
cannot be pinned); no other capability gate is added, so no platform
loses a backup it had.

Two normalizations are part of the digest's definition, each measured against the real
engine rather than assumed. `_VOLATILE_MANIFEST_FIELDS` drops `created_at` from
`MANIFEST.json`, the one field `snapshot_build.py` rewrites on a rebuild of an unchanged tree;
the member's other fields stay, because `purpose`, `staging` and `version` are not
derivable from the file set. The snapshot bundle's root directory carries a timestamp, so
snapshots pass `volatile_root=True` while the sessions archive passes `False` -- its
`crew` and `cli` roots are meaningful. `test_aws_control_backup_unchanged.py::TestRealBundleAssumption`
builds real bundles and pins that assumption, so a second volatile field turns CI red
instead of the skip quietly never firing again.

`backup._unchanged_baseline` decides the skip, and returns the matched run record rather
than a boolean so a skip can carry the baseline's own key, fingerprint and version
forward. It skips only when the previous archive is PROVEN still in the drive at its
recorded key, its recorded length and its recorded version; every other branch uploads,
including a moved tree, a missing object, an unanswerable `head-object`, an unreadable
archive, and a version id that identifies no single version. `backup._is_provable_version_id`
is that last rule: the empty string names nothing, and `"null"` is the id S3 gives every
object written to a key while the bucket's versioning is SUSPENDED, where an overwrite
replaces that version rather than adding one. Both the recorded id and the stored one run
through it, so the skip never fires on an unversioned or suspended drive and those
accounts keep uploading in full.

The `head-object` that proves the baseline is a request on the operator's account, so it
passes `backup._authorize_upload` under its own operation, `SEL_OP_BASELINE_PROBE`,
distinct from the gate that guards bytes leaving. It is taken after the local checks, so a
run that could not skip anyway spends no round trip discovering it.

A run record persists `tree` (the fingerprint, which is what tomorrow compares against)
and `uploaded`. A skip writes `uploaded: false`, keeps the matched run's key, fingerprint
and version so the baseline survives, and takes a fresh `at` so `due_for_nightly` does not
rebuild on the next wake. It writes that record only when `runs[kind]` is still the very
record the baseline was read from, identified by its `(process, sequence)` pair, under the
state lock. `sequence` is bumped on every run-record write and `process` carries the pid,
so no two records an install writes share the pair; `_run_is_newer` already requires that
same pairing, because a bare sequence counts one process's own writes and two processes can
both sit at the same number. Neither `at` nor `key` can stand in for it and neither is
compared: `datetime.now` resolves to the platform's clock tick, so two writes on a coarse
clock share one `at` value, while a skip carries the matched run's own `key` and so cannot
be told from a second skip by key. Both collisions can occur at once on a coarse clock, and
then a second skip would be accepted against a baseline the first had already replaced. A record predating these
fields carries neither, so the skip is refused and a full copy uploads -- the direction
every other proof here fails toward, and the reason there is no fallback to `at` alone.
`test_aws_control_backup_unchanged.py::TestRecordSkipCompareAndSet` pins each term with a
case no other term can see, including the coarse-clock collision reproduced by hand; the
two sequence type guards cover each other on a record with no sequence, so they are pinned
as a pair. If the slot is absent or moved while the archive is
being built, the skip is refused, the refusal leaves the newer record in place, and the
run logs the reason before uploading the archive. The scheduled run's
`backup.make_job_runner` runner reads `uploaded` and audits a skip as `unchanged`
rather than as a push; a record without the field reads as a push. Neither the label publish nor the retention sweep runs on a successful
skip. Labels follow a push, so a local rename reaches the drive on the next real upload
rather than on a skip. An unchanged night cannot consume a keep slot or prune the archive
the next skip depends on.

Both push keys carry a timestamp, so nothing is overwritten and the drive would
otherwise only grow. `backup._prune_remote_archives` runs as the last step of a
successful push unless that run reported a conversation-export gap, and by default it
retires nothing: retention is OFF unless this
account's `backup.json` holds a usable count under `RETENTION_KEEP_STATE_KEY`. That
key is the whole switch. Absent, or holding anything that is not an integer, means
keep every archive, so a fresh install and an upgraded one both behave exactly as
before and no first run after an upgrade deletes anything. There is deliberately no
count that applies without being configured: a default would perform permanent
deletes on a value the operator never wrote, and while shipping off costs storage
they can see in a listing and reclaim with one command, shipping on destroys archives
somebody was deliberately keeping and leaves nothing to restore from. It is also the
house shape rather than a new policy — `nightly` ships off, reads fail-closed, and is
never inferred from an adjacent grant.

The shape is the one this repository already recorded, not one chosen here.
`docs/request-for-change/rfc-s3-backup.md` O5 ("retention, partly answered") observes
that a lifecycle rule can express "delete older than N days" but never "keep the newest
N", so on a host that stopped backing up such a rule "would delete the last surviving
copy of its memory exactly when it is needed"; it concludes that unbounded growth is the
cheaper failure and frames the remaining question as "whether operators want an opt-in,
count-based remote prune, which needs a lister and a deleter rather than a lifecycle
rule". Opt-in, count-based, a lister and a deleter is what this module implements, and
the by-name protection of the newest archive is that document's own reason. The RFC is
`status: partial`, and its retention question (O5) is still open, so it is cited for
SCOPE rather than as an approval; the question it
leaves open is whether operators want the prune, which is exactly what shipping off
leaves open.

`backup._retention_keep_for_sweep` reads it fail-closed and returns the count with
the reason when there is none, because the two roads to off need different handling:
nothing configured is the ordinary state of an unconfigured install and audits as a
successful sweep with nothing to do, while a state file this process could not read
keeps everything too but audits as failed, since an operator who DID configure a
count is silently not getting it. "Could not read" includes bytes that are not valid
UTF-8, not only a refusal from the OS: `read_text` raises `UnicodeDecodeError`, which is
a `ValueError`, so the reader catches it explicitly rather than letting it escape past
the sweep -- which runs outside its own best-effort handler, so an escaping decode error
would report a backup already off-host as failed and skip the audited unreadable branch
entirely. The read-modify-write treats the same bytes as unreadable too, and abandons the
mutation rather than publishing over them: repair-on-write is justified for a document
that DECODED and then failed to parse, and bytes that are not UTF-8 never reached the
parser. Overwriting them would replace every account's toggles, retention count and run
history -- including the `upload_versions` records the ownership test reads -- on the
strength of a document nobody read. The abandoning error stays an `OSError` subclass, so
`set_nightly`'s existing handler needs no change. A leading UTF-8 byte-order mark (a
Windows "UTF-8 with BOM" save) is not content, so both readers parse past it
(`user_json.loads_user_json`): such a file is read whole, the mutation carries every
account forward, and the sweep applies its configured keep count. Neither reader catches the wider
`ValueError`,
so a surprising one stays loud. Neither is ever derived from `nightly` in either
direction: authorizing unattended uploads is not authorizing permanent deletes, and
turning the nightly off does not withdraw a configured count. The two ends of the
range are NOT treated alike, because the two directions are not alike. Zero and
negatives clamp UP to `RETENTION_KEEP_MIN` rather than reading as off, because a typo
must not silently stop doing what the operator asked for, and that direction deletes
FEWER archives than the stored number named. There is no ceiling. A count larger than
the number of archives that exist keeps all of them, which is not a harm worth refusing
an operator over, and both alternatives were worse: clamping down would delete archives
the stored number named, and reading it as off would ignore what they configured. The
write path validates the floor only, for the same reason. Once on, turning it on is the whole
consent and the sweep prunes to the count without asking again.

A key that is PRESENT and does not resolve to a usable count -- a string, a float, a
`bool` -- keeps everything and reports the same reason as a
state file that could not be read, which audits as a failure. Only an ABSENT key is the
ordinary off state that audits as a success. Somebody wrote the unusable value, so
reporting it as "not enabled" would audit a clean sweep and leave them believing a
count they set is in force.

`POST /backup/{account}/retention` is the shipped way in, beside the nightly toggle
and guarded the same way. It takes the COUNT rather than a flag, because a count is on
and `null` is off, and `null` is what turns retention back off -- a switch that can
only be turned on would leave an operator hand-editing state to stop it. The value
authorizes permanent deletion, so the route validates and never coerces: a `bool` is
refused rather than read as `keep=1`, and an out-of-range count is refused rather than
clamped, so nobody configures `0` and is later told they configured `1`. A large
hand-edited count is honoured as written, by the route and by the sweep alike: there is
no upper bound for either to police. A state
write that fails returns `state_persist_failed` and does not echo the value, because
reporting a setting the next read contradicts is worse than an error. The status read
reports `retentionKeep` as the EFFECTIVE count the sweep would use, or `null` when
retention is off, `retentionUnclaimed` as the last sweep's per-kind count and bytes
of archives no sweep can ever retire, and `retentionUnrecorded` as its per-kind count and
bytes of objects under this install's folder that it holds no record of -- a number that
claims neither ownership nor reclaimability -- and `retentionLastSweep` as how each kind's
last sweep ended. No console control ships for any of them: the
count is set and read over HTTP
only, and the status field exists so an operator who wrote one can confirm what was
stored instead of trusting the write. A renderer is a separate surface and is not part
of this module.

The count is read again at the moment of deletion, not carried over from before the
listing. That final check and the delete are held under TWO locks: an in-process one so
another thread's write cannot interleave, and the state file's own sidecar lock so
another PROCESS's write cannot either. Both are required, and a thread lock alone would
have been the weaker half of the pair: this module treats a second install sharing one
bucket and one state file as a designed-for case, so a count cleared over there has to
be ordered against this delete too. The cost is that a state write in any process waits
for the purge, which is one batched delete rather than the whole sweep. `list_object_versions` is a network round trip that follows a build which may
have taken minutes, so an owner who switches retention off inside that window has chosen
to keep the versions the sweep already selected. A count that GREW protects keys the
candidate set was built to delete, so the set is stale and the sweep refuses; a count
that shrank authorizes every key in the set and more, so the set stays valid; unreadable
refuses. This is the same rule the consent gate beside it follows: a check is good for
the call that follows it, not for a later one. The re-read is deliberately not a lock
held across the deletion, because `_run_lock` also serializes the status read, which
would then stall for the length of a purge.

One archive is never retired, and that guarantee is separate from the count rather
than a consequence of it: the key this run just uploaded is removed from the
candidates by name, whatever the count says, including `1`. The floor at
`RETENTION_KEEP_MIN` also spares the first entry of the age order, but that is a
different claim — the run's own key is only first while nothing else carries a later
timestamp, and a co-writer with a skewed clock is enough to move it, which is exactly
the case the by-name guard exists for. If the listing does not show that key the
sweep deletes nothing at all, because a view missing the newest object cannot be
trusted about which objects are old. That refusal is the cloud form of the guard
`snapshot`'s local `--keep` already carries.

The sweep is scoped per kind and per install prefix, so one kind's cadence cannot
evict the other's last copy. Scoping alone is not ownership, though: the drive is
shared by design, so an object can sit under this install's prefix without this
install having written it. Candidates are therefore intersected with
`backup.uploaded_keys` — what `_record_run` wrote down — and anything outside that
record is neither retired nor allowed to occupy a `keep` slot, since a co-writer's
upload filling a slot would push one of ours over the edge. That record proves the
KEY, though, and a key can carry versions this install never wrote, so ownership is
settled at the VERSION: `storage.put_file` returns the `VersionId` S3 assigns and
`_record_run` stores it per key, and the sweep erases only a version id present in
that record and present in the listing. A key absent from the version record is not
retired at all, which is the fail-closed direction — an unversioned bucket and a
response naming no version both land there, and erasing bytes nothing proves are
ours is the worse outcome. A co-writer's version riding on one of our keys survives
while ours is erased, so the key still reaches billing-zero for the bytes we paid
for. A version the record names and the listing lacks is skipped as well: ours is
already gone, so whatever remains under that key belongs to someone else. Delete
markers carry no version in the record and are left alone; they carry no bytes
either, so leaving them costs nothing billable. Ownership also decides which keys
COUNT, not just which bytes may be erased. A key is a restorable copy of this
install's while the version the record names is the current one, which is what
`backup._current_version_is_ours` answers. A key failing that holds no `keep` slot
and is not retired either -- its current version is a delete marker, whose
noncurrent bytes belong to the manual delete path, or it is a co-writer's, in which
case our bytes are on the drive as a noncurrent version. Those bytes are reachable:
`storage.get_file` takes an optional version, and when the current object fails the
body fingerprint `backup._recover_recorded_version` makes one further read of the
version the record names, accepting it only on that same fingerprint re-taken over
the bytes that arrive. Retention still declines such a key,
which is now the CONSERVATIVE reading rather than a forced one: it retains more,
never less, and counting a recoverable-but-noncurrent copy toward `keep` is a
decision about what may be DELETED and is not taken here.
Erasing them would also be this sweep deciding a key someone else is
actively writing is finished with. Because the rule is about the CURRENT version
rather than the newest by timestamp, a live key also carries our version as its
newest, so `_newest_first` orders by the age of the archive we wrote with no second
rule to drift from. Two harms fall out of it. A co-writer overwriting an older
recorded key would otherwise inflate that key's apparent recency, push it into the
`keep` newest and displace a genuinely newer archive of ours into the candidate set
to be erased. And an overwrite of the key this run JUST uploaded would leave the
sweep trading older backups against an archive that is no longer restorable, so that
case aborts under its own reason, distinct from a listing that omits the upload
entirely -- an auditor needs to tell those apart. One consequence
is worth stating
plainly rather than leaving a reader to derive it: an archive uploaded before the
version record existed has no id in it, so it is kept PERMANENTLY, not drained
gradually. Retention therefore bounds forward growth and reclaims nothing already
on the drive. Adopting those archives would mean proving ownership another way --
downloading each version and matching it against the body fingerprint `uploads`
already stores -- and that migration, like a one-shot reclaim, is a separate
change. The restore path draws
the same line for a cheaper operation, and a permanent delete is held to at least
that standard. It deletes object VERSIONS, not objects: on this versioned bucket a
plain delete leaves a marker and the bytes keep billing, so a count-based
retention built that way would empty the listing and save nothing. The keep count
is read fail-closed — an unreadable or corrupt `backup.json` yields no number
rather than the default, and the sweep then deletes nothing, because a default
silently replacing a configured 50 would erase the 47 archives the owner asked to
keep. `_authorize_upload` runs under its own `SEL_OP_RETENTION` operation TWICE:
once before the listing and again immediately before the delete, since a listing
round trip separates the two and consent withdrawn in that window must not reach
an irreversible call. The sweep is best-effort throughout — a cleanup that fails
logs one line and leaves the successful backup reported as done.

Every terminal outcome of the sweep files one `SEL_OP_RETENTION` event, because
this is the app's only permanent version-erasing path and a purge with no entry
reads exactly like no purge: `successful` when it completed, with or without
anything to delete, and `failed` for an AWS error, for the refusal to act on a
listing missing the newest key, for an unreadable keep count, and for an
authorization failure that never reached the gate's own record — an expired
credential raises before `_refuse_upload`, so without that the commonest failure
on this path filed nothing at all. A refusal BY the gate is not filed twice: it is
already recorded as `denied` where the decision is made, and the exception type is
what separates the two. The event carries the counts (`keep`, `live`, `retired`,
`versions`) that say which outcome happened, and a delete that fails partway
through its batches reports the versions it had already erased rather than zero,
because a half-finished purge recorded as nothing is the one shape an auditor must
not be handed. `Quiet` is set on every `delete-objects` call, so a 200 response
names only the entries it could not remove and the rest of that batch is counted
too — otherwise a first batch that half succeeded would still report zero. The audit is best-effort
like the sweep, so a SEL write that fails cannot reach the backup. The failure LOG
line follows the same rule as the audit entry: when versions were already erased it
names that count instead of saying nothing was deleted, because a line claiming
nothing happened beside an audit entry carrying a nonzero count contradicts the
record and points a reader at a purge that did not happen. Only the version count is
named there -- batches are filled to the API's limit without regard to key
boundaries, so a number of retired KEYS is not something that failure measured.

Every sweep also reports what it CANNOT own: the count and total bytes of keys this
install wrote but recorded no version for. Those hold no `keep` slot and no sweep
can delete them, so their bytes are billed permanently, and the report is what makes
that cost visible in the audit trail instead of only on an invoice. The total is
over every version under such a key, because every version is billed. It is
reported even when the sweep aborts on an untrustworthy listing, which is the case
most likely to carry a large one.

The retention suite (`test_aws_control_backup_retention*.py`) pins the keep-newest
rule, the default-off
switch including an unconfigured install deleting nothing, every unusable stored
value reading as off, the refusal to infer the count from `nightly` in either
direction, a garbled count beside intact upload records still deleting nothing, the
failure log naming the erased count in one direction and saying nothing was deleted in
the other, the two off reasons staying distinguishable with their different audit
outcomes, and `test_aws_control_routes_backup.py` pins the enablement route: registration,
the write, `null` clearing it, a `bool` and a string and an out-of-range count all
refused, a missing field refused rather than read as off, and a failed state write
reporting the failure rather than the value. The retention suite also pins the writer
end to end -- setting a count turns the next sweep on, clearing it turns the next sweep
off, clearing removes the key rather than storing a sentinel, and the nightly grant is
untouched either way. It further pins the per-kind and
per-install scoping, the ownership record down to the version id, the refusal to
retire a key with no recorded version, the refusal to count a foreign current
version, the overwritten-upload abort, the live gate at the delete, the
fail-closed keep count, the version-pinned deletes, the client-side paging that
bounds one listing response, the refusal to answer a folder whose history is too
large to hold rather than returning the part that fits, the unclaimed-archive count
and bytes reaching the audit event AND the status read, the unrecorded-object count
beside it, the refusal to persist either pair -- or to prune a version record -- from a
listing the sweep would not act on, the survival of a version record past its key
leaving the panel history, every terminal sweep state reaching `retentionLastSweep`
with the refusals included and a later refusal replacing an earlier success, the audit
events including the
partial-purge count, and the best-effort contract.

What the sweep measures is the keys this install still REMEMBERS whose recorded version
id is missing: an archive pushed before the version record existed, an unversioned
bucket, or a put response that named no version. `_current_version_is_ours` is false for
all of them, so they hold no `keep` slot and no sweep will ever delete them, and the
status read serves the last sweep's pair per kind as `retentionUnclaimed` so that floor
appears beside the count that will not collect it rather than only in audit events.
Letting the sweep adopt an archive it has no record for would weaken the one property
the ownership test exists for, so that choice is tracked separately in issue 12274
rather than settled here; the disclosure does not reclaim anything.

A version record's lifetime is the ARCHIVE's, not the panel listing's. Trimming it to
the keys `uploads` still holds under `MAX_REMEMBERED_UPLOADS` would let a number chosen
for a 20-per-kind panel decide what retention is able to retire: with retention shipping
off, an install pushing nightly passes that bound on its 201st push, and a `keep` count
enabled afterwards would reach nothing behind that point -- no recorded version, so the
ownership test refuses the archive and its bytes are billed for as long as the bucket
keeps it. That bound would MINT the floor rather than only inherit legacy data. So
`upload_versions` is bounded separately: a record is dropped when a listing the
sweep TRUSTED proves its object is gone (`_prune_recorded_versions`), and
`MAX_RECORDED_VERSIONS` (5000) is a backstop under which a pathological document stays
bounded rather than a horizon. It is the one path left that can still drop a version
record without a listing having proved anything, so its overflow is COUNTED before
anything is dropped and reported with that count at both trim sites -- the persisted map
and the recovery map, named apart in the message. Silently it would read exactly like a
population that never held those records, and with retention off the sweep returns before
any listing, so nothing else would ever measure them. The retained value needs no length
bound of its own: it is a version id S3 issues under S3's own limit and a key this app
mints, and truncating either would be worse than unbounded, since a shortened version id
is not the version and would fail the ownership test it exists to pass. The sweep's ownership set is `retention_owned_keys` --
`uploads` union the recorded versions -- because a recorded version id is strictly
stronger evidence than an `uploads` entry, and reading only the weaker one would discard
the record that makes an older archive retireable. Nothing is retired on weaker proof: every
admitted key still has to pass `_current_version_is_ours`, so the version erased is the
one a restore would fetch. `classify_key` and the restore path deliberately keep reading
`uploads` alone, because their question is whether this install vouches for these BYTES,
which the fingerprint answers and a version id does not.

Three bounds make the prune's absence a proof rather than a guess: it runs only past the
gate that accepted the listing, and `list_object_versions` walks the whole token chain
and RAISES rather than returning a partial answer, so partial data arrives as an
exception and never as a short list; only records under `<kind subpath>/<install id>/`
are eligible, since the listing is evidence about that folder alone; and only records
that existed BEFORE the listing began are eligible, so a push landing while the listing
is in flight -- a manual run racing the nightly loop -- cannot have its record pruned.
The prune deletes STATE and never an object, and its two failure directions are not
symmetric: a record wrongly kept costs document space, while a record wrongly dropped
returns its archive to the unreclaimable floor. Neither can erase data.

The prune's deletion is also FINAL, which takes one more release than the bound above.
`_unpersisted_versions` holds a version whose state write failed, and `_merge_pending`
copies that map whole into the next successful update -- so a held entry the state
already carries would be written back on every later update, re-adding precisely the
records the prune deleted. It is therefore released on its own contract as well as with
the fingerprint it arrived with: `_release_persisted_versions` drops a held record once
the document just written carries the same id for the same key. Equality with the
persisted id is the release condition, never the key's presence, because a different id
under one key is exactly the record the state does not have. The two maps are bounded
differently, which is why one release cannot cover both: a held version outlives its
`uploads` counterpart, and after that eviction the paired release can never reach it.

`retentionUnclaimed` still does NOT cover every unretirable archive, and that is the
contract rather than an oversight: it counts keys in `retention_owned_keys` whose
recorded version is missing, so an object with neither an `uploads` entry nor a version
record is filtered out before the measurement and reads 0 there however many bytes it
holds. It is read against the `keep` count to say what retention will collect out of the
set it can SEE, and absorbing an object nothing has a record of would make it a figure
that answers neither question. Those objects are counted separately and claim nothing:
`retentionUnrecorded` (`{kind: {objects, bytes, at}}`) reaches the same status read and
the same audit event, holding what the listing showed under this kind's install folder
that the install has no record of. Two unlike things land in it and this code cannot
separate them -- archives of this install's own for which its state holds no record,
and another writer's objects under a prefix that is co-writable by design
-- so the leaf is `objects` rather than `archives`, because the install id in a key is a
string any co-writer can type. A key the listing shows only as a delete marker is not
one of them: it holds nothing and is billed nothing, so counting it would put a phantom
in the floor that no later listing can remove, and the same reading
`_current_version_is_ours` already applies to a marker is applied here. A key that also
carries a real version still counts, on that version's row, because those bytes are
billed whatever sits on top of them. The prune's own set is deliberately WIDER: a marker
adds its key there, because that set decides whether a RECORD survives and a record
wrongly dropped is unrecoverable proof where one wrongly kept costs document space.
Nothing acts on the count: those keys are skipped before
ownership is tested, hold no `keep` slot, and are never deleted. Whether any of them
could be PROVEN this install's and reclaimed is a separate design owing its own argument
about proof, tracked in issue 12274 rather than settled here; a count erases nothing, so
it needs no such proof.

`retentionUnclaimed` is written only from a listing the sweep accepted as showing the
archive it just uploaded, and `retentionUnrecorded` and the version-record prune share
that gate for the same reason. Before it the sweep has already declined to trust the
listing about age, so it cannot be trusted about how many keys it omitted either, and
an undercount published as the floor would read as no floor at all. The audit event
still carries the number on that path, where its `failed` result says how much to trust
it. One write covers every later path because deletion draws only from `live` and an
unclaimed key is absent from `live` by construction. The value is stamped rather than
live: refreshing it would need the bucket listing this payload keeps opt-in, and
without the stamp a reader cannot tell a measurement taken before a manual delete from
one taken after. A measured zero is stored like any other count, so an absent kind
means only that no sweep has measured it.

`retentionLastSweep` (`{kind: {result, skipped, retired, versions, at}}`) is how each
kind's last sweep ENDED, and it is written on every terminal path, the refusing ones
included -- the one place it differs from the pair above. Without it every ending
reaches only the audit event and a log line, so a status read shows a configured
count and nothing about whether any sweep has acted on it, and a sweep refused every
night looks identical to a working one. `result` is `successful` when the sweep did
what its configuration asked (retired what `keep` allowed, found nothing to retire,
had retention off, or saw the owner change the count mid-sweep), `refused` when an
authorization gate decided against it before anything was deleted, and `failed`
otherwise -- an unusable setting, a credential or cloud error at a gate, the gate's
teardown refusal during a shutdown, a listing it would not act on, a declined sessions
sweep, or a later cloud error, after which
`versions` says what was already erased. The refused/failed split is the audit event's
own, so the two never disagree about one ending. `skipped` is the
sweep's own fixed reason text and never an exception message: the error text stays
in the audit event. A later sweep replaces the kind's record, so a success never
outlives the refusals after it, and the record is stamped with when the sweep ended
for the same reason the pair above is stamped.

`run_sessions_backup` always archives the crew half (the display transcript under
the data home). It archives the kiro-cli half -- Layer B, the byte-exact
unredacted model context window -- only when the operator has granted it for that
account; the default is withhold, and an unreadable or non-boolean stored value
also withholds. The permission is read once, before the archive is opened, and
the resulting run record carries `layer_b` so whoever inspects the run can tell
which layers the archive holds rather than inferring it from an absent key. That
value is taken from what the archive actually received -- kiro-cli files added, or
conversation rows carried under `conversations/` -- not from the
permission: a granted run whose kiro-cli directory is absent or empty adds none,
and a record is written once, so reading the permission there would state a
fidelity the object does not hold with nothing afterwards to correct it. Either
source alone sets it, because either one alone puts model context in the archive.
The two differ in redaction: the `cli/` half is byte-exact and unredacted, while each
text cell of a conversation row is egress-redacted (`_redacted_row` through
`_redact_egress`) before it is written, and a cell whose redaction fails or that is
over its ceiling carries nothing and records a `conversations_skipped` reason.
Nothing reads the field programmatically -- `restore_download` does not consult
it -- so it is a record for a human or an incident review, and the two archives
it distinguishes are otherwise identical by name.

Under the same permission the archive also gains a `conversations/` root: the kiro-cli
terminal conversations, exported from that CLI's own SQLite store. This payload's REACH
differs from the `cli` half's even though its sensitivity class is the same: the `cli`
half is this product's own session files, while the conversation store records every
interactive kiro-cli use on the host, including work unrelated to this product's
sessions. One permission covers both because the gate is priced by the payload's class,
and the grant's own description names both so an operator does not price the narrower one
and receive both. The store file itself is never archived, because it holds the account
tokens beside the conversations. The
export is table-scoped instead, copying an ALLOWLIST of conversation tables row by row,
so a credential table added to that store upstream is not carried. The boundary is the
table set: within an allowlisted table every column the source declares is copied, so
the allowlist fails closed one level up rather than per column. The store is opened
read-only through the sanctioned credential-read audit, and the export is dropped if that
audit cannot be recorded, because the audit is owed for opening a token-bearing file
rather than for what is taken out of it. Only fixed, home-anchored store locations are
consulted: a location named by the environment falls outside the agent-file-tool fence,
where an agent could author the rows this archive then uploads off-host.

`conversations_skipped` carries the reason when that export carried less than the host
holds, and is absent from the record when there is none. A skip nobody can see is the
failure the field answers: without it an operator reads a complete-looking record and
believes they hold conversations the object does not contain. Which exits set it follows
one rule rather than a list the code has to stay in step with: every exit meaning the
export tried to reach this host's store and did not carry what it holds sets a reason,
and only a run that read everything or one the operator declined may leave the field
empty. That covers a store refused for a redirection or unreadable or absent, a value the
export could not sanitise or wider than its per-cell ceiling, a scratch file that failed
validation, and an audit that could not be recorded. None of them fails the run: the crew
transcripts and the kiro-cli files are still correct, and discarding a good archive over a
missing member is the worse trade.

Any reason in that field also suppresses the retention sweep for that run, which is the
condition on `_prune_remote_archives` above. The sweep protects only the key the current
run uploaded, so at a keep count of one it would retire the previous archive -- and an
earlier archive may hold conversations this one does not, since none of those states is
pinned from one run to the next. `delete_object_versions` erases versions outright, so
the retired object has no recovery while the gap recovers on the next successful run. The
suppression stops the DELETION and not the audit: a declined sweep still files its
retention event, with the reason, because this is the one path in the engine that erases
object versions permanently and that function's contract is that every terminal outcome
files one. That event is also what makes the accepted cost observable -- while such a
state persists the archives accumulate past the keep count, and one event per run naming
the reason is how an auditor sees that rather than inferring it from a sweep that
silently never ran.

The grant is stored PER ACCOUNT as `sessionsIncludeLayerB` in the app's state
document, `backup.json`, which sits inside the `apps/aws-control/data` directory
registered in `security._CREW_SECRET_LEAVES` -- the read+write keystone floor,
beside the `nightly` bit. It is deliberately NOT a `config.json` key.
`config.json` is an ordinary settings file: the sandbox seals it read-only against
an in-sandbox agent shell, but every general settings writer (the config PATCH,
`kirocrew config set`) still reaches it without an owner gate, so a permission
honoured from there is one settings edit away from being granted by something other
than the owner, and an unredacted archive already in a bucket cannot be recalled;
an authorization that lives beside ordinary settings is not an authorization. The sole writer is the owner-gated
`POST /api/apps/aws-control/backup/{account}/layer-b`, which opens the state file
directly rather than through the agent file gate; no console control renders the
grant or its scope, so that route is also the only way to set them. The grant is per account
because the risk it prices is the destination bucket, so granting it for one
account must not grant it for another.

The grant also carries a SCOPE marker, `sessionsLayerBScope`, in the same account
entry. The permission stays one boolean and the operator gains no second control; the
marker records which payloads the recorded decision covers, because the grant means more
for an archive that also carries the conversation export. A grant carrying `cli+conversations`
covers both. A grant with no marker, or with any value this code does not recognise,
covers the `cli` half only -- reading it as covering the conversation store would ship
host-wide terminal context off-host on a consent that named this product's session
files, and an object already in a bucket cannot be recalled. `set_sessions_layer_b`
stamps the marker only when the CALLER NAMES that scope, through an optional `scope`
field on the same `POST /backup/{account}/layer-b` request. The route keeps its shape
and its meaning: `enabled` is still the only required field, a bare `{"enabled": true}`
records the narrower grant, and there is no new endpoint and no new control.

Naming it is required because the act of enabling carries no evidence of what the
operator was shown. An idempotent retry, an automation, and a client still rendering
older copy all send the same bare body as a deliberate re-consent. A transition test --
stamp only when the grant goes from off to on -- closes the retry but not a FIRST enable
from a stale client, where the operator reads the narrower description and the grant
covers the whole host. The request is the only place the decision can travel.

An enable whose scope field is ABSENT never widens. It keeps the stored marker only when
the grant was already exactly `true`, so a retry from an older client does not revoke a
real consent; an off-to-on (or corrupted-to-on) enable with no scope clears the marker,
because a fresh consent that named nothing covers the narrower half only. An enable
that NAMES a scope this code does not recognise is a different request and CLEARS the
marker: the caller said what it wanted and it was not the conversation export, so an
already-wide grant must not stay wide for it. A disable removes the marker with the
grant, so a later enable cannot inherit a scope from a decision that was withdrawn. The
response echoes the resulting scope whenever one was named, so a caller cannot believe it
consented to the wider payload.

Both directions of a grant write file a SEL event naming what was decided --
`_audit_layer_b_grant`, carrying the direction and the resulting scope. The route's own
event records the operation and the path, not which way the decision went, so learning
what the grant became would mean reading the state file, which is the on-disk dependency
the decision audit exists to remove. A narrowing is filed on the same footing: a review
reconstructing what an archive was allowed to carry needs the revocation as much as the
grant.

The scope is rechecked immediately before the upload, beside the grant itself. The grant
staying on does not mean it still covers this payload: a disable followed by an enable
naming no scope leaves the permission on with the marker gone, so the grant recheck
passes while the conversations already written into that archive are no longer consented
to. Only the withdrawn direction refuses, matching the grant's own recheck, since a
scope granted mid-build leaves an archive without the conversations and that is the
withholding default.

A run whose grant does not reach the export records `layer_b_scope` in the run record
and NO `conversations_skipped`. That split is deliberate. The skip field suppresses the
retention sweep, so using it here would freeze retention on every install that granted
Layer B before the export existed, which is the unbounded accumulation the suppression
exists to prevent rather than an instance of it. An out-of-scope grant is the operator's
own decision, so it belongs with the other policy-declined exit: recorded as state.

That leaves a second question the skip field cannot answer, and the sweep answers it
separately. A narrowed scope produces a run whose archive carries no conversations with
nothing wrong, so no skip reason is set -- while an EARLIER archive, uploaded when the
scope did reach them, may be the only copy and would be retired at a keep count of one
with no recovery. So the account records one persisted fact,
`sessionsConversationsRetained`, set whenever a run uploads an archive carrying a
`conversations/` root, and the sweep is declined when this run carries none while that
fact holds. TWO independent conditions feed one decline: this run's export coming up
short, and an older retained archive holding what this one does not.

The fact is one boolean read through a predicate rather than a list of archives, for the
same reason the skip suppression is a predicate: a second list to keep in sync is a place
to forget one, and the cost of forgetting is a permanent delete. It only ever goes true,
which is correct rather than lazy -- while it holds the sweep is declined, so the archive
it refers to is never retired, so the fact stays true. A run that DOES carry
conversations prunes normally, because the newest archive holds them and retiring older
ones loses nothing, and that is what lets retention resume. An install that never carried
them has nothing to protect and prunes exactly as it did before this feature existed.

The fact is carried on the run record as well as on the account, because the account-level
key does not survive a failed state write: the recovery path holds the run record alone and
merges back records, uploads and versions. Held only on the account, the fact would vanish
on a full or read-only filesystem while the archive it protects stayed in the drive, and
only another conversation-bearing run could set it again -- which a narrowed scope makes
impossible. It is also set for a run whose record was superseded, since which record wins
the slot says nothing about what the drive holds, and the recovery merge only ever sets it:
a record carrying no conversations cannot lower it.

The fact is read through the SAME unpersisted overlay as the sweep's own ownership and
version sets, and re-read inside the lock hold that already re-reads the keep count. Two
same-account sessions runs can overlap, because the owner-triggered path does not pass the
upload gate and so is not serialized against a nightly run in flight. Without the shared
overlay the two halves of one decision came from different snapshots by construction: the
other run's key was already a live candidate while the fact protecting it was invisible.
The in-lock re-read then covers the cross-process ordering, since the sidecar file lock is
what orders processes, and a refusal there costs a kept archive until the next sweep rather
than the only copy.

One residue remains and is not closeable by any reader: a run held UNPERSISTED by another
process has its fact in that process's memory alone, so no lock and no overlay can observe
it. Closing it would mean ordering the upload, the marker write and the remote delete in one
cross-process protocol, which rewrites shared retention and locking machinery well beyond
this module.

The conversation export's scratch file is read through a DESCRIPTOR, not re-derived from
its name. It is written into a ``TemporaryDirectory`` and then opened relative to a pinned
directory descriptor with ``O_NOFOLLOW``, and the descriptor is checked for a regular file
and a link count of one before any byte reaches the archive; the member's size comes from
that same ``fstat``. Mode 0700 on the directory excludes other users, not the same-UID
agent this product's threat model assumes, so a private directory is not on its own a
reason to read by path. A substitution is refused as
``scratch_export_unsafe``, which carries a reason and so suppresses the retention sweep,
and it is detected before the first tar write so the archive is never left damaged.

The scratch file is written under the agent-masked app data root, not the system temp
directory, and that ordering matters: descriptor pinning cannot rescue a shared temp root,
because a same-UID agent that replaces the temp directory before the open hands over a
directory of its own in which every pinned check passes on a file it chose. The masked root
removes the reachability; the pinning is depth behind it. The root is guarded against a link
planted at it, and the resolve is re-checked after the ``mkdir`` because ``exist_ok`` accepts
a pre-existing link. On a platform without descriptor-pinned open the export reports
``scratch_pinning_unavailable`` rather than degrading to a weaker read, which costs nothing
in practice because the sessions kind is already refused there.

The SEL decision event carries the scope too, not only the permission.
`_audit_layer_b_decision` records `layer_b` and `conversations` as separate allowed or
withheld values, because that event exists so a consent question has an answer that does
not depend on the run record still being on disk. An event naming only the permission
would describe a run that shipped the terminal conversations identically to one that
withheld them, and reading the scope back from the run record would put the audit on the
very dependency it removes.

A revocation landing while an archive is being built refuses the upload:
`run_sessions_backup` re-reads the permission immediately before the PUT and
raises rather than shipping bytes under a permission the operator has withdrawn.
On the permitted path that re-read, the live authorization checks, and the PUT all
run inside one acquisition of the state file's sidecar lock, taken before
`_authorize_upload` through `_upload_lock`. Taking it after authorizing put a
blocking wait between the consent check and the PUT: a concurrent account's backup
can hold this lock across its own upload, and consent withdrawn during that wait
was never re-read, because the Layer B re-read does not cover consent. This is the
same rule `routes._reauthorize_in_lock` already states for `routes._library_lock`
-- a lock that makes a caller wait must re-run the authorization inside it, because
the wait sits between the checks that authorized the call and the call itself.

ONE shape takes no lock: an owner-initiated WITHHELD run. Which shape may skip it
is decided by what is RE-READ inside the block, not by the Layer B decision alone.
The Layer B re-read is `layer_b and not sessions_layer_b_enabled(account)`, which
short-circuits on its first operand when the half is withheld, so it contributes
no read there. But the crew display half rides on EVERY run, withheld or not, and
for a scheduled caller that half is authorized by the unattended grant, which
`_authorize_upload` re-reads inside this block and `set_nightly_sessions` writes
under this same sidecar lock. So a scheduled withheld run still holds it: unlocked,
a revocation committing between that read and the PUT is not ordered against the
PUT, and the transcript ships after the grant was withdrawn, which no later action
recovers.

An owner-initiated withheld run has neither read. Both scheduled-only re-reads are
skipped -- an owner who clicked the button is present and authorized the run by
clicking -- the Layer B re-read short-circuits, and what remains
(`is_app_enabled`, `aws_consent`, STS) is not stored in this module's state file,
so an exclusive hold would order nothing. Taking none serves the
`_authorize_upload` rule above directly rather than by holding something -- with no
blocking acquisition in the block, the authorization and the PUT are adjacent.
Taking one would cost what an exclusive hold costs: the lock file is
`_state_path()`'s sidecar, `backup.json` in the app data directory, one path for
every account rather than one per account, so every state writer of every account
-- `_record_run`, `set_sessions_layer_b`, `set_retention_keep`, and the nightly
loop -- waits out one account's upload up to `_STATE_LOCK_TIMEOUT_SECS`. That is
the cross-account stall this module already removed from the status read, one layer
down. The predicate is written so that only this one proven shape skips the lock
and any other caller holds it, because the exposure it prevents has no recovery.

`_upload_lock` takes ONLY the sidecar file lock, deliberately not `_run_lock` --
the same shape `_delete_under_the_retention_gate` composes, and for the same
reason. `_run_lock` also serializes `last_runs`, which the dashboard's backup
status read goes through (`routes_parts/backups.py`), so holding it across a PUT allowed up to
`_PUSH_TIMEOUT_SECS` stalled every account's status surface for one account's
upload. The revocation guarantee does not need `_run_lock`: the setter
(`set_sessions_layer_b` -> `_locked_state_update` -> `_state_lock`) takes this
same sidecar file lock exclusively, so an exclusive hold across the upload already
orders a revocation wholly before or wholly after it, across processes as well as
threads. Dropping `_run_lock` therefore keeps the guarantee.

Dropping it there is necessary and not sufficient. The stall arrives through the
contending WRITER, not through the upload: `_state_lock` took `_run_lock` before
parking on the sidecar file lock, so a writer meeting an in-flight upload -- a
mid-upload revocation, or any second account's `_record_run` finishing -- held
`_run_lock` for the upload's whole duration and `last_runs` queued behind the
writer. So the engine has ONE acquisition order, stated in the lock-order note above
`_state_lock` in `backup_parts/state.py` and pointed at from `_run_lock`'s own
definition beside it:

    _RETENTION_GATE -> state sidecar FILE lock -> _run_lock -> leaf locks

Nothing may hold `_run_lock` while waiting for the file lock. `_state_lock` takes
the file lock first, and `_record_run` and `_record_skip` do not wrap it in
`_run_lock` at all -- `_record_run_locked` takes that lock only for the
`_run_sequence` bump, which cannot park. The bump has to stay under it: the
callers' outer hold was the only thing serialising it, and `(process, sequence)`
is the identity the compare-and-set inside `mutate` reads, so a shared sequence
would let a stale baseline pass a check it must fail.

The in-lock failure handoff runs INSIDE that lock rather than after it. When a
run's state update fails at ANY step taken after the sidecar lock is acquired --
the read, the pending merge, `mutate`, or `write_state` -- `_record_run_locked`
holds the completed upload's record in process memory (see below) via
`_remember_unpersisted`. The upload happens BEFORE `_record_run` is called, so that
completed-upload record exists whichever step raises, a read failure included:
publishing over an unread document strands the run just as a failed write does.
`_locked_state_update` releases the sidecar lock the instant any of those steps
raises, so if that handoff ran from the outer except -- after the block released --
a second run-record writer could take the sidecar lock in the gap, `_merge_pending`
in nothing (the first run is not held yet), and persist only its own record; the
first upload would then live in memory alone and be forgotten on restart, reopening
the unattended re-upload. `_locked_state_update` takes an `on_in_lock_failure`
callback and invokes it while the sidecar lock is still held, then re-raises, so the
record is held before any other writer can read the state it is missing from -- no
second lock, no serialization of the happy path (two same-kind runs still contend on
the file lock and resolve by `(process, sequence)` supersession, and the status read
stays non-blocking). The callback takes only `_unpersisted_lock`, a leaf below the
two locks the block holds, so the acquisition order stands. It fires on any such
failure and never on success. A failure to ACQUIRE the sidecar lock itself cannot
run an in-lock callback. The outer handler still holds that record in process
memory, preventing another upload while this process lives, but it cannot promise
immediate disk convergence: a peer may already hold the sidecar lock and commit
state that does not include this run, and no callback can execute under a lock this
caller never acquired. A restart may therefore re-upload that archive, which is
the fallback for an unavailable state lock. Only the UNCONDITIONAL run
write passes the callback: the conditional (`expected`) path re-uploads a full copy
on failure and remembers nothing.
The sidecar lock is taken with a ceiling derived from that hold rather than
`file_lock`'s 300s default, which is sized for a sub-second read plus a rename.
A shorter ceiling would refuse a contender that is only waiting, and that refusal
arrives as the `OSError` `_record_run` absorbs by keeping a completed upload's
record in memory alone -- so a short-lived process that exits first loses the
record and leaves the nightly loop due. `frontend._STAGING_LOCK_TIMEOUT` derives
its ceiling the same way, for a lock spanning a frontend build.
Nothing is uploaded and no run record is written, so the archive-and-record
agreement above is preserved -- rebuilding without Layer B instead would be the
torn state the read-once rule exists to prevent. Only the withdrawn direction
refuses; a grant arriving mid-build leaves an archive without Layer B, which the
next run picks up.

`test_aws_control_backup_layer_b.py::TestSessionsArchiveLayerBGatePermission` and
`test_aws_control_backup_layer_b_mid_build.py::TestSessionsArchiveLayerBGateMidBuild`
pin both directions,
that a permitted upload holds the setter's lock, that a scheduled withheld one holds
it too, and that an owner-initiated withheld one does not, that
no `config.json` key can grant it, that a grant does not cross accounts, and that
the store stays inside the fenced directory.

This decision is separate from the file export's
`dashboard.export_include_layer_b`: a downloaded file can be handed to another
person, while this archive lands in a bucket the operator owns, so the two are
different risk decisions and enabling one must not enable the other.

### Run identity and failed state writes

A run's `at` is the observed UTC wall time, not a unique identifier or a
monotonic clock. `process` (a random process token plus PID) and `sequence`
distinguish and order this process's completed run records even when wall time
ties or moves backwards. The in-lock failure handoff -- when a completed upload's
state update fails at any step after the sidecar lock is acquired (read, merge,
`mutate`, or `write_state`), `_record_run_locked` holds the run in process memory
via `_remember_unpersisted` -- runs INSIDE the sidecar lock (`_locked_state_update`'s
`on_in_lock_failure` callback), so a second same-process record writer cannot read
state in the window after a failed update releases the lock and before the run is
held; the sidecar lock still serializes disk writes across processes.
A newly recorded run unconditionally replaces its kind's prior state under the
sidecar lock, including prior-process or legacy records with equal or later wall
times. Only best-effort overlay/recovery comparisons use local sequence or the
other-process/legacy wall-time fallback; that fallback does not establish global
newest when a process's state was unobservable.

A successful upload stays successful if its state read or write fails. Memory
holds one last run per account/kind and at most `MAX_REMEMBERED_UPLOADS` pending
key/fingerprint pairs per account, not full run history. `last_runs` and the
restore proof read that memory. The next successful state update considers the
pending runs and merges their fingerprints under the sidecar lock. Its final
run slot can supersede a pending run rather than storing that run as history;
only after the write succeeds are the exact processed pending records cleared.
Failed recovery acknowledges nothing. Same-time acknowledgement of a different
run cannot clear the current one. The existing durable fingerprint bound still
applies, and a restart before recovery loses process-only metadata.
No API ordering envelope or UI state is added.

### Several installs, one drive

Drive discovery is by tag, so every install pointed at the account finds the same
bucket and writes to it. This is supported rather than refused, and the archive
keys carry the distinction: `backup/snapshots/<install>/...` and
`backup/sessions/<install>/...`, where `<install>` is a random 32-hex id held at
the top level of the app's own `backup.json` and minted on first use by
`backup.install_identity`. It is deliberately NOT `beacon.install_id()`, which is
the telemetry egress identity and is only materialised under telemetry consent;
minting it from the backup path would create a telemetry identity on a host that
opted out. An unwritable state file degrades to a process-local id rather than
refusing the backup, because refusing would stop a backup that works today.

The nested prefix is what lets one delimited listing answer two questions at
once: `storage.list_section` on `snapshots/` returns every install id present as a
folder and every pre-namespace archive as a file, so attribution and "another
install writes here" arrive together. A second call reads this install's own
prefix. Enumerating the OTHER installs' prefixes is opt-in
(`list_remote_backups(include_others=True)`, capped at
`backup.MAX_OTHER_INSTALLS`) because it costs a list call and a label read per
install; it exists because a replacement machine owns no archives, so a view
limited to its own prefix would show it nothing on the one occasion the bucket
holds the only surviving copy. Each of these file listings follows `nextToken`
(`_section_files`, at most `_MAX_LISTING_PAGES` pages of 500): archive names sort
oldest first, so a prefix read one page deep loses exactly its newest archives. A
kind whose walk stops at the cap with keys left is named in the answer's
`archives_truncated` list, beside `truncated` and `max` for the install roster,
so a capped listing never reads as complete. The Backup pane says so: each named
kind it knows gets a line above the archive rows saying its newest archives may be
missing, and an answer without the field (an older backend) reads as complete.

An install also publishes a human-readable label beside its own archives at
`<kind>/<install>/_label.json`, written from the upload path and under BOTH kind
prefixes on every backup, so a rename followed by a backup of one kind cannot
leave the other prefix serving the old name. Each S3 write carries its OWN
`_authorize_upload` immediately before it, with no other network call in between:
whichever of the two writes ran second would otherwise be running on a decision
taken before the first one's transfer, and since the archive upload can last
minutes, ordering the pair differently only moves which write is exposed. The gate
therefore lives inside `_publish_label` rather than at its call site, so the
authorization cannot be separated from the write it guards. The label is **display only**. The id
in the key is the identity S3 itself recorded and no writer can restate;
`backup.classify_key` and every decision that follows read that and nothing else.
A label read from the bucket is foreign-authored text, so it is control-stripped,
run through the same egress redactors `storage.list_section` applies to object
names, and length-bounded by `backup.sanitize_label`; the transfer is
range-bounded through `storage.get_object_head_bytes`, since the object's size is
another install's choice. The dashboard renders a foreign label in quotation marks
beside the owning id so the self-asserted part is visibly self-asserted.
`test_aws_control_backup_ownership.py::TestLabelIsDisplayOnly.test_a_published_label_cannot_make_a_foreign_archive_restorable`
pins that the gate never reads it.

`backup.restore_download` refuses every archive it cannot PROVE is this install's
own -- a co-tenant's, one under this install's own prefix with no matching entry in
the upload record, and one predating install ids -- unless the caller passes
`foreign_ok`. `routes._handle_backup_restore` answers `409 foreign_install_archive`
carrying both the refused origin and the owning id, because the three cases need
different words. The rule is uniform on purpose: refusing only the foreign case and
leaving the other two to a confirmation dialog would put a safety property in one
client, so any caller that did not open the dashboard would restore a planted archive
with no override. `ORIGIN_SELF` is the only origin that
needs none, and it is the one the local upload record can vouch for.

An `ORIGIN_SELF` key whose downloaded bytes fail the recorded body fingerprint is
the one case where this install's archive can still be ON the drive: a co-writer
overwrote the key, so our bytes are the noncurrent version. `storage.get_file` takes
an optional version, and `backup._recover_recorded_version` uses it for exactly one
further read, of the `VersionId` `uploaded_versions` records for that key. It accepts
that read on the same evidence the current-version read uses and nothing more -- the
same body fingerprint, re-taken over the bytes that arrive. A match settles
provenance: those ARE the bytes this install uploaded. Whether they still open as a
`tar.gz` is not asked, because the current-version read does not ask it either and the
upload side pushes payloads it cannot read, so an own archive can legitimately be
malformed; refusing one only on the recovery path would hand the operator their own
file when nobody overwrote the key and a refusal when somebody did. An absent,
deleted or mismatched version returns the same `ORIGIN_UNVERIFIED` refusal, and so
does a staged copy that cannot be hashed -- reading the bytes back is part of
fetching them, so it sits inside the same guard as the transfer rather than escaping
a helper whose every non-matching outcome is that refusal. The recovery can only
find bytes that already pass; it can never widen what a restore accepts.

A successful recovery still means a co-writer overwrote the key, and that outlives
the restore: the next upload to it can be overwritten the same way. The reply
therefore carries `recovered` (true only when the bytes handed back are the recorded
version, false on every other success, including one under `foreign_ok`), and the
Drive page's restore success block shows `backup_restore_recovered_note` when it is
set. Neither the overwritten-copy confirm nor its refusal sentence can say it, since
both are reached only through the refusal the recovery removes.

The extra read is also the one AWS call in a restore the caller did not ask for, so
`backup._authorize_recovery_read` authorizes it again immediately before it is made,
asking the same four questions `backup._authorize_upload` asks of the paid upload and
in the same order: the live caller identity must still name the requested account,
the app must still be enabled, S3 consent must still hold for this profile and
region, and the recorded grant must name THIS account. The network round-trip runs
FIRST and the cheap local decisions LAST, so no window sits between a check and the
read it guards. The first read can take minutes, and the route's pre-flight cannot
speak for a decision made after it ran -- a withdrawn grant, a disabled app, or a
profile repointed at another account. The stored grant is read ONCE and its profile,
region and account all checked against that one snapshot: grant reads are unlocked
while writes take the consent lock, so checking profile and region against one read
and the account against a second would let a re-grant landing between them satisfy
each half from a different record, turning a refusal into an allow. The parity between
the two gates is in the four questions they ask, not in the mechanism underneath them.
They differ in what a refusal does -- the upload raises, because a refused upload is a
failed run, while this returns a reason, so the recovery does not run and the caller
keeps exactly the refusal it already had. Both gates read the grant once: the upload
gate passes that one record to `is_granted` for profile and region, then checks its
account.

That further read is authorized against `s3:GetObjectVersion` rather than
`s3:GetObject` -- S3 treats a version-pinned `GetObject` as a distinct action -- and
`storage.get_file` reports whichever of the two matches the request it made.
`engine._checked` uses that name twice: as the failure label on every error, and, on an
`AccessDenied`, as the permission its remediation hint tells the operator to add.
Neither GetObject action appears in `_ACTION_STATEMENT_HINTS`, so the statement Sid
inside that hint falls back to the generic policy pointer; the action name in it is
still whatever the call passed. Naming the unversioned action on a pinned read would
send a denied operator to add a permission they already hold. The recommended drive
tier grants neither on `backup/*`: that prefix is write-only there on purpose, so any
restore already needs rights beyond it.

The recovery runs only where the mismatch would REFUSE. Under `foreign_ok` the caller
has already said it will take whatever is current at the key without proof, so there
is no refusal to rescue, and reaching past the current object would hand that caller
different bytes than it accepted, labelled `ORIGIN_SELF` instead of
`ORIGIN_UNVERIFIED`. Gating on the override keeps its meaning intact.

Retention is deliberately not taught about this: `_current_version_is_ours` stays a
question about the CURRENT version, so a recoverable-but-noncurrent key still holds
no `keep` slot. That errs toward retaining more, and counting it is a decision about
what may be DELETED.

The override is mandatory rather than optional: restoring onto a replacement
machine means nothing in the bucket is provably this install's, which is what
disaster recovery is, so a hard wall would block the one case the backup exists
for. `POST /install/label` renames this install and reaches no AWS service.

A shared drive is not shared state. Each backup is an opaque point-in-time
archive, and a restore only downloads it: the operator applies it themselves with
the gateway stopped. The panel copy says exactly that, because "share memory
between my laptop and my cloud desktop" is the request that leads people here.

The nightly toggle records whether an account is eligible for a scheduled
snapshot. `aws_control.hooks._run_once` resolves the account, checks S3 consent, and
checks for the drive; it skips an unavailable account or an absent drive rather than
creating resources, so when there is nowhere to push it CLAIMS no run at all (as the
loop did before it went through the SDK — a claimed-but-empty `done` run would clear
an owner's last failure on the Backup row). Otherwise, for each due kind it claims a
Job SDK run through the same `start_async(kind, dedupe_key=account, …)` call the
owner's manual backup uses — so a scheduled and a manual backup of one account dedupe
on one key and the run shows on the Backup row. The run's `backup.make_job_runner`
runner SEL-audits invocation, success, the `unchanged` skip, and failure, and feeds a
failed scheduled run into the backoff `due_for_nightly` reads (minus a
`ScheduledUploadWithheld` policy refusal, which is audited `withheld` and recorded
nowhere — see the adopted-caller rule above). A drive lookup that
RAISES (not one that returns no drive) is a fault that happens in the loop before any
run is claimed, so the runner never sees it; `hooks._nightly_setup_failure` records and
SEL-audits it per due kind there, the same two writes the runner makes after a claim,
so a setup fault backs off exactly like a push fault. When the runner sees
another install's prefix (checked once, on the snapshot kind only) it logs and
SEL-audits the observation and then PROCEEDS. It does not take ownership of the
schedule: with the keys namespaced there is nothing left to collide, and a
single-owner schedule would leave one machine silently un-backed-up, which is
discovered at restore time and is worse than the state it replaced.

Because a scheduled and a manual backup of one account share one `(kind,
dedupe_key)`, an owner's "Back up now" click DURING a nightly adopts the in-flight
scheduled run: the SDK returns the first caller's run and `start_async` does not
merge params, so the adopted run keeps `CALLER_SCHEDULED` and still runs the
scheduled-only re-checks in `backup_parts/uploads.py`. The caller an adopted run
keeps is therefore the SCHEDULED one, by construction — and the rule that keeps that
honest for the owner is the backoff split below: a scheduled-only precondition the
OWNER controls — the per-kind unattended grant withdrawn, or scheduled transcripts no
longer allowed because outbound redaction was turned on mid-build — raises
`uploads.ScheduledUploadWithheld` rather than a bare failure, and the runner audits it
`withheld` and does NOT call `record_nightly_failure`. Without that split, an owner
who clicked during a nightly and surfaced one of those gates would see a failure they
did not cause and watch the backoff grow. The unregistered-kind fail-closed (no grant
DEFINED for a kind) stays a fault that backs off: it is a configuration error, not an
owner declining the upload.

The scheduled runner re-resolves the drive per run, but it reads `(profile, region)`
differently from the owner path. `accounts.resolve_account_profile_cached` serves only
from the warm snapshot and returns `None` once it is past `accounts._PROBE_TTL_SECS`,
and `start_async` is fire-and-forget, so the runner thread resolves LATER than the
loop's live `probe_identity`. A gap longer than the TTL would resolve a nightly the
loop JUST verified to `None` and audit it as failed. So the loop names the
`(profile, region)` it freshly probed (`use_cache=False`) under `JOB_PARAM_PROFILE` /
`JOB_PARAM_REGION`, and a scheduled run falls back to that pair when the cache has
expired. This cannot operate on the wrong account: `_authorize_upload` still re-checks
the LIVE account with `sts:GetCallerIdentity` before any byte leaves. The owner path
carries neither param and keeps the cache-only resolve, because its route pre-flight
has just warmed the snapshot. The bucket is always re-discovered either way.

### A failed unattended attempt is recorded, so the loop can back off

The half-hourly wake is a due-CHECK interval and never a retry interval. If only
completed runs were recorded, a deterministic fault — an unreadable file, a disconnected
mount, a payload database that cannot be shown free of credentials — would leave the
state file unable to distinguish "never ran" from "keeps breaking": `due_for_nightly`
would take its never-ran branch on every wake, re-stage the whole data home into a fresh
temporary directory, and repeat the same traceback roughly every half hour for as long as
the fault lasted.

A failed unattended attempt is both SEL-audited and recorded in two honest places —
`backup.make_job_runner`'s post-claim handler for a fault during the push, and
`hooks._nightly_setup_failure` for a drive lookup that raises before any run is
claimed — so the backoff cannot depend on which way the run broke. Both make the
same pair of writes (the `failed` SEL audit under `backup/<subpath>` and
`record_nightly_failure`), filed under one subject spelling per kind so a setup
failure and a push failure for one kind never land apart.

It closes that for a fault that leaves the state file writable, which is not every
fault. A full disk fails the failure-write as well, so nothing is recorded and every
wake is due exactly as before. That residual is deliberate rather than overlooked:
`record_nightly_failure` never raises, because a state file it cannot write must not
turn a logged backup failure into an unhandled one, and a count that did not persist
leaves the loop retrying as it does today. So a full disk is still a repeated-traceback
case; what this closes is the larger class where the disk is fine and the backup is not.

Cancellation does not reach it: a cancelled attempt is teardown, and
counting it would let a clean shutdown push the next night out. Neither does a
`ScheduledUploadWithheld` refusal: the owner withdrawing an unattended grant, or
turning redaction on, is a policy decision not to upload, not a fault, so counting it
would let the owner's own setting grow the schedule's backoff.

The record lives under `backup.NIGHTLY_FAILURE_STATE_KEY`, per account then per
kind, as `{"at": iso8601, "since": iso8601, "consecutive": int, "error": str}`. It is a SEPARATE key
from `runs`, because `runs` is read by `uploaded_versions`, `_unchanged_baseline`
and the retention sweep as proof an archive exists — a failed attempt filed there
would hand each of them a baseline to compare against and a version to retire for
an upload that never happened.

`backup.NIGHTLY_RETRY_BACKOFF_SECS` maps consecutive failures to a wait, indexed by
N-1 with the last entry as the ceiling: 0, 1 h, 2 h, 4 h, 8 h, then 12 h. The first
entry is zero, so a single failure is retried on the next wake exactly as before —
one failure is not yet a pattern. A module-level assertion pins the ceiling below
`NIGHTLY_WINDOW_SECS`, which is what keeps this a backoff rather than a second way
for a backup the owner enabled to go quiet.

`_backoff_withholds` answers DUE for every unusable reading — a corrupt count, a
corrupt or absent stamp, a stamp in the future from a backwards clock step. That is
the rule `_a_day_since_last_run` already states for an unparseable success stamp,
and a failure record is a new place for the same silence to appear.

A success by a CURRENT run clears the count, atomically inside `_record_run_locked`'s
mutate rather than as a second write beside it, so no wake can land between the run
record and the clear. A run whose own record is refused as stale leaves the count
standing: the clear shares the run write's condition, because a record this document
has already superseded is not evidence that a later failure is over. Only the
SCHEDULED path records a failure, while a success from anywhere clears one: an owner
pressing the button is present and has just
demonstrated the fault is gone, which is the line `_unattended_sessions_redaction_gap`
already draws. The status read serves the record as `nightlyFailures` so an operator
can see the count and the day it started; no console renderer ships with it.
When the success itself cannot write the state file, its process-local run overlay masks
the older persisted failure from that status projection immediately, and the retry
backoff reads the same projection, so a superseded row withholds nothing. A held run
masks a row only when it is newer than both the persisted run and the row itself; a
failure stamped after it (another process's later attempt) stays visible and keeps its
backoff. The next successful state mutation persists the held run and removes the row on
disk; until then `runs`, `nightlyFailures` and the retry schedule still describe one
latest outcome rather than success and stale failure at once.

The status read also serves `rememberedArchives`, a per-kind count of the `uploads`
keys this install holds under each kind's subpath. It exists because `runs` keeps ONE
record per kind: a second nightly overwrites the first while both archives stay in the
drive, so a surface reading only that record reports one archive for a prefix holding
several and an operator cannot see anything accumulating there. Like `nightlyFailures`
it is derived from the state document this payload already loads, so it is local and
free and rides on the unpolled half rather than the opt-in remote listing.

It is a count of RECORDS, not an inventory, and it misses in both directions. It reads
low because the record map is bounded by `MAX_REMEMBERED_UPLOADS` and covers only this
install's own pushes. It reads HIGH because of the pruning asymmetry above: retention
deletes the object and the prune clears only the `upload_versions` entry, so the
`uploads` key outlives the archive it names -- the same direction as "a held version
outlives its `uploads` counterpart", read the other way round. Only a listing can say
what the drive holds, which is why the console line carrying this count is worded as a
record count and opens the stored-archive disclosure instead of standing in for it. It
renders only when the count exceeds what the run line already implies, so a row whose
two lines would agree shows one.

The clear alone is not enough, because the two writers serialize under the sidecar lock
but each mutate re-reads fresh state. An unconditional failure write can therefore land
AFTER a concurrent manual success cleared the count and record a failure against a kind
that just succeeded. So `nightly_run_witness` reads the run slot's `(process, sequence)`
identity BEFORE an attempt starts, `record_nightly_failure` requires it, and the write is
refused when the slot moved during the attempt. Absent compares equal to absent, which is
what keeps a nightly that has never succeeded recording its count normally; only an actual
move refuses. That identity is the one `_record_run_locked`'s `expected` parameter
already established for this compare-and-set, because neither `at` nor `key` can stand
in for it: the clock resolves to a platform tick and a skip copies the matched run's key.

What the raced write costs was measured, not assumed, and the obvious claim is wrong: it
restarts the count at 1, `nightly_retry_delay_secs` answers 0 there, and the fresh run
record already holds the account not-due for the window, so it withholds no attempt. What
it produces is a false `nightlyFailures` row for an account that just backed up, plus a
one-step skew on the next genuine failure. That false row is what the guard prevents:
the failure row exists to make this state readable, so it must not report a failure that
did not happen.

A run record reaches the document by TWO paths, so the clear sits on both, and on both it
carries the same condition as the run write beside it. `_record_run_locked` gates it on
`not superseded`, the same-process comparison; `_merge_pending` gates it on
`_run_is_newer`, the best-effort recovery comparison that also weighs wall time. The two
spellings are one question -- whether this record is the current one -- and a record that
loses it is too stale to write a key and so too stale to retire a count a later failure
accumulated. `_merge_pending` carries a run whose own state write raised and was held in
memory; a stale count that outlives the success which should have ended it withholds one
nightly, after a restart, for up to the ceiling on an account that had already backed up.

`run_witness` is a required keyword with no default, so a call site added later cannot
opt out of the protocol silently -- which is the shape of the bug it closes. Each hooks
call site reads it at the top of its own attempt, never in the handler, because by then
the window it has to witness has closed. A refusal returns `None` and is logged as the
good case it is: skipping a real failure costs the extra attempts the loop already makes,
while writing a false one misreports a healthy account, so this ambiguity resolves toward
attempting the backup like every other one here.

The row carries TWO stamps. `at` is the latest attempt and is what the backoff measures
from; `since` is when the current run of failures began, carried forward while the streak
continues and cleared with the row. Both are needed because an operator has to see that
the nightly has been failing since a particular day -- and one overwritten stamp cannot say both. A stored `since` is carried only when it
PARSES as a timestamp, not merely when it is a non-empty string: it is published in an
operator-facing row and each write carries the previous one forward, so an unparseable
value would otherwise be rendered as the day the failures began for the whole life of the
streak. Anything unusable restarts the streak, so corruption can only ever under-report the
outage. The backoff never reads `since`, so a corrupt value there cannot affect scheduling
in either direction.

### The nightly sessions archive is a second, separate grant

`backup.nightly_sessions_enabled` authorizes the scheduled SESSIONS archive and
is never `nightly`. The two answer different questions -- one about memory and
workspace, one about every conversation the agent was ever shown -- so an
operator who enabled nightly snapshots has said nothing about transcripts. The
key is absent by default and an absent key reads False, so no install begins
uploading transcripts by being upgraded. Both read fail-closed: an unreadable
state file answers False, because a corrupt file must never be the reason an
unattended upload starts.

Due-ness is keyed per kind (`backup.due_for_sessions_nightly` against
`KIND_SESSIONS`), so a snapshot that ran an hour ago does not make the
transcripts look backed up, and a wake proceeds when EITHER kind is due. Each
kind is claimed through its own `start_async(kind, dedupe_key=account, …)` call
in `hooks._run_once`, and `backup.make_job_runner`'s runner gives each its own
try/except and its own audit subject (`backup/snapshots`, `backup/sessions`), so
one kind failing costs the other nothing and an incident review can tell which
bytes left the host. A platform without descriptor-pinned traversal is never due
for the archive: `run_sessions_backup` refuses there, so scheduling it would
record a failed run every wake for a payload that platform cannot produce.

The grant is settable on every registered account while the loop runs for the one
`resolve_default_account_profile` names, so "granted" and "will run" are separate
answers and `backup.scheduled_sessions_blocked_code` carries the second. Its
`scheduled_account` argument is the part only a per-account surface can answer:
the status route compares its target against `accounts.default_account_id` -- the
account half of the loop's own resolution, so the two cannot disagree about which
account is scheduled -- and reports `other_account` when they differ. The console
renders that beside the switch, which keeps reading back exactly as the owner set
it. Without it a grant recorded on a second account is authorized and unreachable
at once, and the operator learns which at the host loss the feature exists to
survive. The loop never sees that code: it reads the scheduling answer for the
account it just resolved, where the condition is false by construction, which is
why `scheduled_sessions_blocked_reason` covers only the other two conditions.
A host that cannot produce the archive outranks the account, because naming the
account would send the operator to a page carrying the same notice.

The snapshot kind carries the same "granted vs will run" split through
`backup.scheduled_snapshot_blocked_code`, reported as the `nightlyBlocked` status
field beside the snapshot grant. It has only the account condition -- no
capability or redaction gate applies to the snapshot payload -- so its
`scheduled_account` argument is required rather than defaulted: `due_for_nightly`
reads nothing here, so the only caller is the per-account status route, which
always answers explicitly.

The scheduled path calls `backup.run_sessions_backup` unchanged, with the same
arguments the owner-triggered job passes and `CALLER_SCHEDULED`. So the
archive's CONTENTS, its redaction posture and its size behaviour are not
decided here and are not changed by scheduling: both session halves ship as they
are, byte-exact and unredacted, exactly as the owner-triggered archive already
ships them, and the push shares the one `_PUSH_TIMEOUT_SECS` budget. Whether
that posture is right for the archive at all is a question about the archive,
tracked on its own; the scheduler inherits whatever that path decides, because it
is the same function. What scheduling adds is one consent bit that is strictly
narrower than the owner-triggered route's gate, never wider.

### Backup composition and source ownership

`backend.backup` is the backup engine's only import path and its only patch surface.
`routes_parts/backups.py`, `hooks.py` and the engine's tests reach it as `backup.X`,
private helpers included; only the composition-contract test imports a part directly.
The rules it composes live in the private package `backend.backup_parts`, one owner
per responsibility, lowest layer first:

| Owner | Holds |
|---|---|
| `backup_parts/egress_text.py` | `_redact_egress` and `sanitize_label`, the one redaction sequence for published labels, rendered foreign labels, recorded failure text and exported conversation rows |
| `backup_parts/state.py` | `backup.json`, its reads and the read-for-update split, `_state_lock`, `_upload_lock`, `_locked_state_update`, the lock-order note, and the recovery overlay (`_unpersisted_runs`, `_merge_pending`, `_release_persisted_versions`); also the two facts a run record carries into the document (`_set_conversations_retained`, `a_retained_archive_carries_conversations`, `_clear_nightly_failure`) |
| `backup_parts/identity.py` | `install_identity`, `set_install_label`, the key namespace (`KIND_SUBPATHS`, `KEY_SEP`, `_stamp`), `classify_key` and `UnprovenArchive` |
| `backup_parts/fingerprints.py` | `_body_fingerprint`, `_tree_fingerprint`, `_manifest_digest` and `_is_provable_version_id` |
| `backup_parts/traversal.py` | the descriptor-pinned descent `_add_pinned`, `_CAN_PIN_TRAVERSAL`, and `kind_unavailable_reason` |
| `backup_parts/ledger.py` | `_record_run`, `_record_skip`, the run identity (`_run_process`, `_run_sequence`), and the projections `uploaded_objects`, `uploaded_versions`, `retention_owned_keys`, `last_runs`, `remembered_archives` |
| `backup_parts/layer_b.py` | the Layer B grant and its scope marker, `set_sessions_layer_b`, and both Layer B audits |
| `backup_parts/nightly.py` | the `nightly` and `nightly_sessions` grants, `_NIGHTLY_CONSENT_READERS`, the failure record and its witness, the backoff, both due checks, and the `scheduled_sessions_blocked_code` / `scheduled_snapshot_blocked_code` reporting predicates |
| `backup_parts/uploads.py` | `_authorize_upload`, `_refuse_upload`, `_authorize_recovery_read`, the teardown stop, and `_unchanged_baseline` |
| `backup_parts/catalog.py` | `list_remote_backups`, `_section_files`, `other_install_ids`, `_install_folders` and `read_remote_label` |
| `backup_parts/retention.py` | the keep count and its writer, `_delete_under_the_retention_gate`, `_prune_remote_archives`, its audits and measurements |
| `backup_parts/archive_inputs.py` | `_open_pinned_archive_fd`, the pinned staged archive both builders fingerprint and upload, and `_add_tree`, the screened walk of one session tree |
| `backup_parts/conversations.py` | the terminal conversation export: the store lookup `_kiro_cli_conversation_db`, the scratch directory `_conversation_scratch_parent`, the table-scoped copy (`_copy_table`, `_redacted_row`) and `_export_cli_conversations` |
| `backup_parts/restore.py` | the staged restore `restore_download`, its staging name `_staging_name`, and `_recover_recorded_version` |

`backend/backup.py` keeps what those owners are composed into: both archive builders and
every outbound archive and label PUT (`run_snapshot_backup`, `run_sessions_backup`,
`_publish_label`) and the Job SDK runner `make_job_runner`. Two gates pin constructs to
a file by path, so moving one is a change to the gate as well as to this spec: the
link-screen baseline declares `_add_tree` as a site of `backup_parts/archive_inputs.py`,
`_conversation_scratch_parent` and `_kiro_cli_conversation_db` as sites of
`backup_parts/conversations.py` and `restore_download` as a site of
`backup_parts/restore.py`, and the redaction-sink registry names `backup.py` as the
backup push boundary. The four owners whose text reaches the redaction call-site scan
are registered as internal partitions behind that one boundary in
`security_posture.NON_EGRESS_REDACTION_MODULES`, which adds no posture row:
`egress_text` defines the sequence, `conversations` applies it to each exported
conversation row, `nightly` applies it to the failure text the status route serves (the
scan matches its read of the outbound-redaction switch), and `retention` redacts its
gate-side log lines and SEL audit text. The conversation export's three errors keep
`backup` as their `__module__`, which `test/test_backup_conversations_part.py` pins.

A part imports only parts below it and never the facade, so the graph is acyclic and
the facade is the one hop between a caller and an owner. `test_aws_control_backup_composition_contract.py`
pins that order against the package on disk.

A read through the facade answers with the object the owner holds. A name the facade's
own functions use is bound in it by an ordinary import, as each part binds what it
imports from a lower part. Every other name is not bound in the facade at all: the
module-level `__getattr__` reads it from its first holder on each access, through
`sys.modules`, and the parts that import it hold that same object. That lazily resolved
half follows the one-storage rule `test_mirrored_owner_storage.py` enforces on any
module of this shape -- owners are held as dotted names, never module objects -- and
the names are declared to the type checker under `TYPE_CHECKING`, so a misspelled or
mis-called `backup.X` stays a type error.

A write through the facade -- `monkeypatch.setattr(backup, ...)`, `mock.patch.object`,
shadowing a builtin -- reaches every module that holds the name, because a part
resolves a name through its own globals and a patch that landed on the facade alone
would leave the code under test running the unpatched object. So the engine keeps one
namespace for writes, and a test patches the facade, never a part: a write into one part
reaches no other holder. `mock.patch` undoes a name the facade does not bind by deleting
it and writing the original back -- under `create=True` it only deletes -- and the delete
reaches every holder, so such a patch never passes `create=True` and a thread started
inside it is joined before the patch ends. The contract test pins
that every module holding a name holds the same object, that a write, a delete and
their undo reach all of them, that `mock.patch` and `monkeypatch.setattr` nested up to
four deep, in any mix, unwind on every holder as they do on a flat module, that no test
passes `create=True` to a patch of a name the facade forwards to a part except the one
allowlisted premise case, that every name in its frozen inventory resolves, that a star
import carries exactly the inventory's public names, that `_run_sequence`, the one
name an owner rebinds through `global`, is read live from `ledger`, and that no test
module writes into a part's namespace apart from the contract test's own premise cases.
Every part logs through the facade's logger name, and each lock object has one identity,
so log routing and the lock order above hold across the parts.

## Dashboard surface

The app opens on an Overview pane, not on a listing: a strip of metric cards
(accounts, keys healthy of total, drive used, month-to-date spend, live share
links, backup schedule), each restating a fact one of the other panes owns and
carrying a one-line reading under the number, then an Accounts card and a Cloud
drive card side by side, then a Paid services card. The Overview adds no
mutation of its own beyond the two paid-service gates. Its account rows are the
same `AccountRow` component the Accounts pane renders (a `variant` prop decides
density), so the remove flow, the Reconnect disclosure and the hand-off gating
exist once. A row carries two controls, the select surface and its overflow
menu; Reconnect (offered on a degraded resolved row) and Remove are items in
that menu, and the health word on the row is the cue that the menu holds
something to do. A failing key's Reconnect leads with that key's own probe
error (`profiles[].detail`, redacted server-side) as an `AwsErrorNotice`, so
the cause is on screen before any generic guidance. The Refresh button on the
Overview and Accounts panes re-probes every key (`GET /accounts?refresh=1`,
which also skips the identity probe's 30-second cache) into the list's one
cache entry: a plain read is answered from the five-minute snapshot, so a key
fixed after the page loaded would keep its failure. The bare
`/aws-control` path and an unknown pane segment both land on
Overview; every named pane path is unchanged. The month-to-date figure shares the
Usage pane's cost cache entry and, like it, settles to a dash with a visible
reason (consent missing, or the read failed) rather than a tooltip. A read that
fails (drive, bill, share links, backup schedule) renders an `AwsErrorNotice`
with a retry under the metric strip, and its card holds a dash. The one
rejection that is not a failure is the `aws_consent_required` 409, the reader's
own pending decision, which routes to the setup action or the consent gate; a
stale connection's 409 (`account_unavailable`, `account_mismatch`) is told apart
by its code and renders as the failed read it is. Neither the Cloud drive card
nor the Usage pane's storage meter repeats the byte total its metric card
already prints; each owns the split, drawn once as `StorageBar`.

Paid-service consent renders in two shapes from one component. `AwsConsentGate`'s
default mode is the full card the settings panels use; its `compact` mode is one
row per service in every state (receipt, ask, error) with no container of its
own, so the Overview and Usage panes lay those rows in a single `divide-y` list
inside their Paid services card. The Usage pane's month-to-date, storage and
object figures are metric cards; the storage split (one bar, one legend, one
tile per section) is the shared `StorageBar` from `shared.tsx`, drawn once and
placed by both the Usage pane's `StorageMeter` and the Overview's Cloud drive
card, so the two readings cannot drift. Health is encoded the same way on every
row (account, key, backup, share): a dot plus a `Badge` word, never colour alone,
and the word is never hidden at any width.

Every list on the app's panes (accounts, keys, backups, share links, library,
files) sits inside a `Card` with a `PanelSectionHeader`, empty states render
through the shared `EmptyState` (a filtered-to-nothing state through
`FilteredEmpty`, which offers the clear action in place), loading states mirror
the row box they replace, and the three file dialogs keep their hand-rolled
overlays because `DriveSectionView` restores focus to a remembered opener that
the Radix dialog would fight. The App Store card and detail page carry hero
art declared in `app.json` (`heroImage`, `heroImageDark`, `heroImageDetail`,
`heroImageDetailDark`), authored in the same palette and restraint as the other
builtins' art.

### Drive page composition and ownership

`website/src/apps/aws-control/DrivePage.tsx` is the drive page's only import path:
`AwsControlPage.tsx`, `ConsoleView.tsx` and the specs import its panes from it, and it
re-exports each pane from the owner that defines it. It keeps the page's own section
map (`SECTION_TILES`, `SECTION_LABEL_ON_PAGE`), the Usage pane's `StorageMeter`, and
the share ledger `AccessSection`, which reads that map. Owners never import the
facade, and nothing outside the page but a spec imports an owner
(`DrivePage.owners.test.tsx`).

| Owner | Holds |
|---|---|
| `DrivePageControls.tsx` | what more than one pane draws: the `</>` CLI drawer (`CliDrawer`), the grid/list toggle and the per-section choice it persists (`ViewModeToggle`, `useViewMode`), and the inline confirm strip `TileConfirm` |
| `DrivePageLibrary.tsx` | the Library pane (`LibrarySection`): the `artifacts/` listing, its cards and rows, removal, and the Add from Artifacts picker (`AddFromArtifactsDialog`) |
| `useDrivePageFiles.ts` | the Files pane's state (`useDrivePageFiles`): the restored folder (`DRIVE_VIEW`), the paged listing, search, the upload, delete, folder, move, rename and download requests, drag and drop, and the menu-to-dialog focus hand-back |
| `DrivePageFiles.tsx` | the Files pane (`DriveSectionView`): its toolbar, notices, breadcrumb, empty state and dialogs, around one view |
| `DrivePageFilesViews.tsx` | the Files pane's three views: search hits, the folder grid and the folder table |
| `DrivePageFileDialogs.tsx` | the preview (`PreviewDialog`), Move (`MoveDialog`) and share-link (`ShareDialog`) dialogs; the preview fetches its own URL or text and the share dialog mints the link |
| `DrivePageBackup.tsx` | the Backup pane (`BackupSection`): one row per kind, both nightly switches, the install label, and the stored-archive list with restore |

`DriveSectionView` calls `useDrivePageFiles` as its one hook and the Files pane's views
call none, so the pane registers its hooks in one fixed order. New work for a
responsibility in the table goes to its owner; work that belongs to none of them
starts in the facade.

## HTTP surface

`routes.register_routes` exposes owner-gated reads for accounts, available
profiles, reconnect guidance, drive status/list/download/preview/search, costs,
library, backup status, share metadata, and rendered IAM policy. Its mutations
are profile registration and unregistration; drive bootstrap, upload, delete,
move, folder create/delete, and share; share-ledger removal; library push and
library removal; backup run, the snapshot and sessions nightly toggles,
the sessions-archive Layer B grant (`POST /backup/{account}/layer-b`, see the
Layer B paragraphs under the sessions backup), retention-count updates, and staged
restore; and renaming this install (local,
display only -- see "Several installs, one drive").

Drive bootstrap is the only API-level preview-plus-confirm flow. Upload, move,
profile registration, library push, library removal, share creation, and backup
mutations have no separate confirmation request; the dashboard separately
confirms object deletion, folder deletion, library removal, and account
removal. Account removal lives in an overflow menu beside each account row on
the Accounts pane, outside the row's select button so opening it cannot select
the account; the menu item reveals the same inline Cancel-plus-danger strip the
Files and Library folders use, naming the account (or, for the unresolved
pseudo-row, the keys it will forget) and stating that nothing in AWS or in the
AWS CLI configuration changes, and it posts every key the row holds; the menu
item itself carries that reassurance as a muted second line, since the strip
sits behind a click a cautious reader would otherwise refuse. Library removal
is offered on the Library folder's own listing — one overflow menu per listed
cloud copy, in both the grid and the list view, the same `⋮` shape the Files
folder's cards and rows use — and never on the "Add from Artifacts" picker. That
placement is the correctness boundary, not a layout preference: a picker row is a
LOCAL artifact joined to the `account -> slug` ledger, and because
`ArtifactStore.delete` does not prune that ledger and a new artifact starts at
version 1, a reused slug lends a never-pushed artifact another one's push record,
so a removal offered there empties a different artifact's copy under the wrong
name. No predicate available on such a row separates the two, and naming the
bucket folder in the confirm narrows the blast radius without fixing it — the
reader is still asked to vouch for an identity this machine cannot establish. A
folder row comes from the bucket listing, so removing it empties the object that
was LISTED rather than one inferred from the ledger. That fixes the target, not
the name: the card's label still comes from the slug-keyed join, and the folder
named in the confirm is built from that same shared slug, so under slug reuse the
reader can be shown one artifact's name over another's bytes with nothing on
screen able to separate them. Establishing whose copy it is needs the pushed
`meta.json` sidecar, which this card does not read; the same slug-targeted removal
is offered from the picker, so this placement neither introduces that gap nor
closes it. Removal is therefore not gated on local state
at all, which is
what makes a copy pushed from another machine (`remoteOnly` above) removable
rather than stranded. It is gated the way folder deletion is: the menu item
reveals an inline Cancel-plus-danger strip that names both the item and the
`artifacts/<slug>/` prefix it will empty, and that strip stays open until the
request resolves — it is the only place the outcome can render, so neither its
Cancel nor an early close may discard an in-flight answer. Every mutation is
owner-gated, restricted-session
refused, and SEL-audited. Account-targeted AWS operations additionally enforce
live identity and service consent, and egress paths enforce publish governance.
Library removal is deliberately outside that egress set: it sends no bytes out,
so a profile that denies publishing can still empty a bucket it is paying for.

### Routes composition and source ownership

`backend.routes` is the routes' only import path and patch surface, and it keeps the
registration table, `register_routes`. The handlers and what they share live in the
private package `backend.routes_parts`, lowest layer first:

| Owner | Holds |
|---|---|
| `routes_parts/common.py` | the surface's limits, the in-process locks (`_bootstrap_lock`, `_library_lock`, the per-key and per-section drive write locks), the error responses with `_safe_error`, the SEL audit, the `_guarded` and `_mutating` wrappers, the request plumbing (`_body`, `_account_target`, `_consent`, `_drive_bucket`, `_valid_section`), and `_reauthorize_in_lock` |
| `routes_parts/accounts.py` | the account list, reconnect plans, profile registration and unregistration, `_handle_costs` and `_handle_iam_policy` |
| `routes_parts/drive.py` | drive status and bootstrap, `_require_drive`, and list, download, preview (with `_redact_preview`) and search |
| `routes_parts/drive_writes.py` | upload, delete, move, folder create and delete, share creation, and the share-ledger list and forget routes |
| `routes_parts/library.py` | `_reconciled_remote_slugs` and the Library list, push and remove routes |
| `routes_parts/backups.py` | `_account_jobs`, backup status and run, both nightly toggles, retention, Layer B, restore and the install label |

`routes` is a mirrored facade (`kiro_crew._facade_mirror`): a read of a name is served by
the owner that binds it, and a write through `routes` -- `monkeypatch.setattr`,
`mock.patch.object` -- reaches every owner holding the name, so a patch of
`routes.is_app_enabled` or `routes._require_drive` reaches every handler that reads it.
A test patches `routes`, never an owner. An owner imports only owners listed before it
and never the facade, and every owner logs through the logger named for
`backend.routes`. `routes.py` stays the registered redaction sink for the HTTP surface;
`routes_parts/common.py` (`_safe_error`) and `routes_parts/drive.py` (`_redact_preview`)
are internal partitions behind it in `security_posture.NON_EGRESS_REDACTION_MODULES`.
`test/test_routes_parts_facade.py` pins the owner order, the patch reach and the logger.

## Error surfaces

Every failure the dashboard shows for this app renders through one wrapper,
`shared.AwsErrorNotice`, over the dashboard's shared `ErrorNotice` — never an
ad-hoc red paragraph, and never nothing. The wrapper exists because of a
mismatch the shared notice cannot bridge on its own: `ErrorNotice` recovers an
error's context from the error journal by matching the message it renders, and
this app renders a LOCALISED sentence keyed off the backend `code`, not the
backend prose, so that lookup can never match here. The client closes the gap
at the transport instead. `api.request` journals every non-ok response
(`utils/errorReport.recordError`: status, machine-readable `code`, path-only
endpoint, raw body) and hands the resulting entry to the thrown
`AwsControlError` as `report`; a transport-level rejection is journaled by its
own message and rethrown unchanged. `api.errorReportOf` is the one reader of
both paths, and `AwsErrorNotice` passes what it returns to the notice as the
structured report — so the "ask the agent" hand-off carries the endpoint, the
status, the code and the body, while the reader sees the sentence.
`api.test.ts::request error contract` pins the journal entry's shape, the
query-string strip, and that an error built outside the client (as tests do)
degrades to the sentence alone rather than throwing.

The hand-off keeps `ErrorNotice`'s opt-in default and is stated at every call
site in this app. The safety argument for leaving it off is an unsaved draft the
navigation would destroy, so the three notices rendered beside unsaved input —
the folder-create failure under the folder-name field, the share failure under
the share note, and the register failure under the Add-accounts checkboxes —
leave it off; the refusal is journaled regardless. Two panes go further and
gate every notice they render on their one draft being absent, because all of
those notices share the screen with it: the Files pane on the folder-name
disclosure being closed, and the accounts pane on no profile being ticked in
the Add-accounts form (`AddAccounts` reports that through `onDraftChange`; the
row and connections-card Reconnect notices and the orphaned-consent rescue all
take the pane's `handOff`). A
client-side name check (a rejected folder or file name) leaves it off too: no
request was made, so there is no report and nothing for the agent to read.
Every other notice opts in. `AwsConsentGate` is shared with settings panels
that DO hold drafts, so it takes the decision as an `askAgent` prop, off by
default, which this app sets. Every READ notice this app renders itself offers
a Try-again button under the notice (`onRetry`), because a transient read is
the one failure the reader can clear alone; a mutation's retry is the control
that fired it, which is still on screen. `AwsConsentGate`'s own status-read
failure carries that button itself, because with the grant and withdraw
controls gone the notice is the whole card. The page-level accounts failure words
a 403 as a permission answer (sign in as the owner) rather than as a transient
read, because a retry cannot clear it. A confirm strip that already holds
Cancel and Delete renders its inline notice on its own line (`basis-full`), so
the hand-off never becomes a third action in that row.

Two classes of failure render a notice rather than nothing:
every read whose query had no error branch (the Files listing, drive status
outside the consent 409, the permissions drawer, backup status, the share
ledger, the local profile scan) and every mutation whose error was never read
(drive create-confirm, share creation, nightly toggle, restore, share removal).
A failed read must not fall through to the surface's empty state — a failed
listing is not an empty folder, a failed profile scan is not "nothing left to
add" — and the tests for each state assert the empty state's absence alongside
the notice. A profile scan that fails because the gateway's `aws` is AWS CLI v1,
which has no `configure list-profiles`, is answered 501 `unsupported_aws_cli_v1`
by both the listing and the register route (`deploy.profiles.aws_cli_is_v1` asks
`aws --version` once the scan failed), and its notice names the version and the
remedy, AWS CLI v2 first on the gateway's PATH, with no Try again, because no
retry clears it; `kirocrew doctor` names the same cause on its profiles line.
Two states are deliberately NOT errors: a 403 whose code is
`app_disabled` renders the disabled-app copy (any other 403 — a non-owner
caller's `dashboard_owner_required` — is an error to diagnose and goes to the
notice), and a costs 409 `aws_consent_required` is answered by the Cost Explorer
ask, not a banner beside it. A reason the backend reports inside a 200 (the
backup archive's `remoteError`) travels as the notice's message under the
localised lead, so the hand-off carries the text AWS returned.
`DrivePage.errorSurfaces.test.tsx::error surfaces reach the agent`,
`AwsControlPage.test.tsx::edge states`, and `ConsoleView.test.tsx` pin these.

## The crew bundle builder

`crew/packaging/` curates an owner's local crew into the four-entry bundle the crew image
copies in: `agent.json`, `mcp.json`, `manifest.json` and `skills/`. It runs as
`python -m packaging.build` with the crew directory on the import path (the
`crew/__init__.py` docstring records why that package file has to exist), and it imports as
`kiro_crew.apps.builtins.aws_control.crew.packaging.build`. `plan` writes a deny-by-default
review template into `--out` and prints the decision set; `build`, the default verb, writes
the bundle and prints `SMC_BUNDLE_JSON=<report path>` as its last line. Every refusal is an
`ExportRefused`, printed as `refused: <reason>` with exit status 2.

The build fails closed. It refuses at its entry on a platform with no descriptor-relative
no-follow open (Windows, feature-detected rather than named). It refuses a read when
`kiro_crew.hooks` -- the hard-link, sensitive-path and UNC authority -- is not importable, and
it refuses an external prompt reference when `kiro_crew.security.is_sensitive_path` is not. It
ships a skill or MCP server only when a
signed plan selects it and its content still matches the pin the review recorded. And it
refuses, rather than skips, anything it cannot read, scan or hash.

### Builder composition and ownership

`packaging.build` is the builder's only import path and patch surface. What it runs lives in
the private package `packaging.pipeline`, one owner per responsibility, lowest layer first:

| Owner | Holds |
|---|---|
| `pipeline/contract.py` | the bundle, plan and report versions, `PLAN_FILENAME`, the staging top-level names, the read ceiling, `ExportRefused` |
| `pipeline/scan.py` | `scan_text` and its detectors: the local hard patterns, the canonical detector and redactor when importable, the bounded base64 decode pass, the bare-secret detector. A finding never carries the matched bytes: a pattern finding shows at most four characters and the length, a repo-redactor finding carries the redactor's length-only warning, and a decode-budget overflow carries a not-scanned notice |
| `pipeline/sensitive.py` | `refused_by_name`, `refused_by_location` and the standalone floor `_looks_sensitive_standalone`, checked with the shared validator and never instead of it |
| `pipeline/pinned.py` | the platform predicate and the entry refusal, redirect detection, the reparse-safe walk, per-component no-follow directory pins, the leaf readers |
| `pipeline/destination.py` | the `--out` UNC screen, the parent check before a `mkdir`, and the one no-follow writer every plan, marker, report and staged leaf goes through |
| `pipeline/hashing.py` | the skill content pin `_tree_hash`, that pin over the staged copy, and `bundle_digest` |
| `pipeline/crew.py` | `_validated_crew_name`, `_refuse_unless_launchable`, `resolve_crew`, and the agent-spec read |
| `pipeline/candidates.py` | skill and MCP candidate enumeration; a candidate carries its pin or the reason it can never be included |
| `pipeline/plan.py` | the review template, the guarded `--allow` read, `merge_plans`, `verify` and the decision set |
| `pipeline/prompt.py` | the `file://` persona read: the UNC and redirect screens before resolution, the fences on the one resolution, the read bound to the pinned anchor's identity |
| `pipeline/spec.py` | `build_spec`: the inlined prompt, the dropped keys, the approved and cleaned MCP servers, the narrowed tool grants |
| `pipeline/layout.py` | the staged leaf writes with their last-chance scan, and the selected-skill copy |
| `pipeline/staging.py` | the per-run staging marker, the ownership proof by path and through a held descriptor, and the private-aside disposal that deletes only the tree that proof verified |
| `pipeline/report.py` | the report schema, the check that an existing report is this tool's, the hard-link capability probe, the no-replace publish |
| `pipeline/transaction.py` | `build_bundle` |
| `pipeline/cli.py` | the two verbs and `main` |

`build_bundle` is one transaction. It claims staging beside `--out` with `mkdir` and a marker
naming this run, writes every staged leaf relative to the retained staging descriptor,
re-hashes each selected skill's staged copy against its reviewed pin, and carries the
operator's plan across. The previous bundle is moved into a run-private directory under the
pinned parent and verified there before it is kept or deleted, the staging inode is confirmed
before the pinned-parent rename that promotes it, and the report is published by exclusive
hard link only after promotion. A refusal before promotion releases this run's staging tree
and marker and leaves the previous bundle and report in place. The one partial success is a
promoted bundle whose report did not publish: the report is then absent, and a previous
report is removed only while its bytes are the ones this run read at the start.

A read through the facade answers from the owner that defines the name, on each access,
through `sys.modules`: no owner-defined name is bound in the facade, the one-storage rule
`test_mirrored_owner_storage.py` enforces, and the names are declared to the type checker
under `TYPE_CHECKING`. A write or a delete through it lands on that owner. Inside the pipeline
an owner calls a function another owner defines through that owner's module, never through a
copy imported by name, so `monkeypatch.setattr(build, ...)` reaches every caller the way it
did when the builder was one module. Classes and constants are imported by name, so a write
of one through the facade reaches no owner that imported it; neither does a write of a name
the facade does not forward (such as `os`, which each owner binds for itself), and a write
that may create the name cannot be undone, because its undo only deletes.
`test_pipeline_composition.py` reads every test module under `test/` and every `tests`
directory under `src/` that can reach the builder, resolves each write's target and attribute
from the syntax tree, and refuses those shapes. It resolves `mock.patch`, `patch.object` and
`patch.multiple` reached through any import alias, called or used as a decorator, with
positional, keyword, f-string or concatenated targets; `monkeypatch.setattr` and `delattr`
in the object and dotted-string forms; the `setattr` and `delattr` builtins; and assignment,
augmented assignment and `del` of an attribute. The facade it recognises is an import of it,
a `load_build` copy, a fixture or helper returning one, a helper parameter its callers fill
with one, or an assignment chain to any of them. A write passing `create` as anything but
`False` or `raising` as anything but `True`, or naming an attribute the source does not fix, is
refused, and one deliberate demonstration is exempt by file and enclosing test. The
standard-library names the one-module builder bound stay bound in the facade, so each still
resolves there. Importing the facade imports every owner at the end of its body, not on a
first read: an owner binds what it imports by name when it first runs (`pipeline/scan.py` takes
`redact_credentials` from `kiro_crew.security`), and a first read inside a test's patch of that
source would leave the owner holding the patched value for the rest of the process. Run as
`python -m packaging.build` the facade is `__main__`, so it resolves its owners against
`__package__` rather than `__name__`; run by file path (`python .../build.py`) it has no package
to resolve them against, so it imports none and refuses with exit status 2, naming the
`python -m` entry.

The suites in `crew/packaging/tests/` load a throwaway copy of the whole package
(`test_producer.load_build`) so a mutation test can disable one guard in whichever owner holds
it; an anchor has to occur in exactly one builder file, and a copy leaves `sys.modules` when
the next test loads one, never from a garbage-collection callback. Source rules read every
builder file. `test_pipeline_composition.py` pins the frozen name inventory, the export table
against the owners' own definitions, that the facade's own code reads no forwarded name as a
bare global, that a loaded owner is read and written without calling
`importlib.import_module`, the layer order, the late-binding rule and the write rule above.
`test/test_packaging_build_refactor_facade.py` pins, in a fresh interpreter, that importing
the facade has loaded every owner before a test can patch `kiro_crew.security`, and that both
entries above still hold.

## The crew container runtime

`crew/runtime/` is the source of a Linux container image, not code the owner's
gateway runs. It is what a remote crew runs AS: a supervisor that orders and
watches the task's processes, a front process that receives a turn, and Kiro
Crew's own backend executing it. The design of record is
[rfc-remote-instance-on-fargate](../../request-for-change/rfc-remote-instance-on-fargate.md).

The tree is a docker build context and deliberately not a Python package:
`crew/runtime/` has no `__init__.py`, its modules import each other as top-level
`container.*` because that is what they are inside the image, and
`test_spawn_audit.py::test_container_image_assets_are_not_imported` pins that the
gateway never imports it. Three repo-level audits exempt it by shape for that
reason: the spawn audit (`_is_container_image_asset`), the MCP secret-caller scan,
and the hardcoded-agents-dir ratchet.

Its tests live in `container_tests/`, run only by the `backend-test-crew-container`
lane in `ci.yml` (see [ci-and-reviews](../../ci/ci-and-reviews.md)), and are
excluded from `setup.cfg`'s `package_data` and from `MANIFEST.in`, so a user's
wheel and DMG carry the image's build context and not its test suite.
`test_crew_runtime_payload.py` pins both directions.

The image's two review-sensitive fetches are pinned to what was reviewed: the
base image by manifest-list digest on the explicit `-bookworm` tag (a bare tag
can move -- `3.12-slim` follows newer Debian releases;
the digest names the multi-arch index, from which the builder's platform
selects the per-arch manifest) and the kiro-cli tarball by a per-arch sha256
recorded in the Dockerfile. The host publishes checksums beside the tarballs,
but a checksum served by the same host it protects verifies transport, not
review, so the reviewed values live in the repo. A moved tag or a re-published
tarball fails the build instead of silently changing the image. The remaining
fetches are bounded but not content-addressed:
`container/requirements.txt` pins direct versions yet carries no `--hash`
entries (pip's hash-checking mode is all-or-nothing per invocation and the same
install includes the locally built `vendor/*.whl`, whose hash cannot be
recorded ahead of the build -- transitive resolution can therefore still
drift), and apt packages are unpinned, since bookworm point releases drop
superseded versions and a pin would break on every security update.

### Four processes, one task

| Process | Owns | Exposure |
|---|---|---|
| Supervisor | process order, the crew bundle install, the container's own config, the restore phase, teardown | no listener; it is the task's init process |
| Front | receiving a turn, stripping any route prefix, forwarding over loopback | the only listener, port 8080 |
| Kiro Crew backend | sessions, conversations, transcripts, MCP, subagents, skills, memory | loopback only (`127.0.0.1`, not configurable) |
| Backup sidecar | copying transcripts, archived segments and the two authority files to S3 | no listener; started only when a bucket is configured |

Nothing serves a user interface. `config_dir` equals `data_home`: the gateway's
`config_dir()` and `data_home()` resolve to the same directory, so
`session_map.json` and `open_slots.json` sit at the home root, and the supervisor
refuses to start when the two disagree, because a backend writing to one path
while the deployment points at another loses the record of which conversations
existed.

The startup order is a correctness requirement rather than a preference:

1. Gate the environment (path layout, model credential, sandbox), point the task's
   kiro home at `<data home>/kiro`, and install the crew bundle. Nothing has started.
2. Write the container's own configuration. It must land after the bundle, because
   a bundle may ship config and the container's posture has to win on the keys it
   sets, and before the backend, which reads the file at boot.
3. Claim writer ownership in the bucket, when one is configured. Before it restores
   anything, the task bumps the committed pointer's incarnation in place, same generation
   id, marked as a provisional claim, under a compare-and-swap on the pointer's ETag, so a
   predecessor that is still serving is fenced from that instant. A bucket with no pointer
   writes nothing and the task mints a base token. The claimed token is exported as
   `SMC_CLAIMED_INCARNATION` and the sidecar adopts it instead of minting its own. A task
   that aborts before it is serving (a restore, spawn or readiness failure, or a stop
   signal) releases the claim by restoring the committed owner's pointer under a
   compare-and-swap, which is a no-op once a newer claimant has written the pointer.
4. Restore the two authority files from the bucket, when one is configured. This
   must finish before the next step: the backend's periodic flush persists its
   in-memory slot table, so a flush landing before the restore completes writes an
   empty set over the record of which conversations existed. A restore that fails
   for any reason other than the objects being absent refuses the boot, because
   reading a denial as absence is that same empty flush by another route.
5. Start the backend. `wait_until_ready` returns only when the port answers **and**
   the boot secret file exists; process-alive is not ready.
6. Start the front process.
7. Start the backup sidecar, last, because its first cycle should see a task that
   is already serving.

**The task owns its agent-spec directory, and that is what lets the backend write
it.** `KIRO_HOME` is set to `<data home>/kiro`, so the crew's spec and Kiro Crew's own
`kirocrew.json` share one directory under the volume. The default is wrong here and
fails in a way nothing reports: with `KIRO_HOME` unset the specs resolve to the process
HOME's `~/.kiro/agents`, which every instance under that `$HOME` shares, and a backend
on a non-default data home (`KIROCREW_HOME=<data home>`) REFUSES to rewrite a shared
agents directory -- the specs it writes pin the writer's data home into every managed
MCP server entry, which breaks strict session identity for a default-home gateway.
The refusal is correct and stays. Its consequence in the container was that the
supervisor's crew spec landed in the shared directory carrying no ownership provenance,
the backend read it as another home's, declined, and never wrote the default spec at
all; the boot looked healthy and every turn died at `DerivedSpecStale: the default agent
spec .../kirocrew.json is missing`.

`<data home>/kiro` is that guard's own private-target case: `<data home>/kiro/agents` is
exactly `config.paths.isolated_agents_dir(data home)`, a directory this task's teardown
owns and shares with nobody, so the guard stands aside without being relaxed. The match
is EXACT rather than by ancestry -- "anywhere beneath the data home" would read the
machine-wide directory as private whenever the data home is an ancestor of it -- so the
`kiro` segment is load-bearing and no other nesting works.

Two processes have to agree on that one directory and they reach it by different routes:
the supervisor's installer mirrors kiro-cli's own `$KIRO_HOME`-or-`~/.kiro` rule from the
environment (it imports no `kiro_crew`), while the backend goes through Kiro Crew's
resolver. So the value is exported into the supervisor's environment *and* set on the
backend's from the settings, and the export then asserts that the installer's resolver
answers the same path -- a rename on either side fails at boot instead of installing the
crew where nothing serves it. A directory that cannot be created is a refusal too, since
the alternative is the backend declining for a second reason minutes later with the
failure attributed to the guard.

#### What durability covers, and what it does not

Transcripts, archived segments under `sessions/archive/` and the two authority
files. Each object is copied from ONE open descriptor with the length that
descriptor's file had when it was opened, so a copy is coherent without a lock and
without staging a second copy on disk. Nothing is skipped for being large: an
object above the restore side's read ceiling is uploaded with a warning naming it,
because the alternative is silent loss. `SMC_BACKUP_INTERVAL_SECS` sets the cadence
and refuses only a value of zero or less, which is a busy loop rather than a faster
cadence.

Artifacts are NOT covered: that set is unbounded and the agent writes into it, so it is
outside the backup set.

**Where it lands.** Keys sit under ``<SMC_BACKUP_PREFIX>/<SMC_CREW_NAME>/``, each part
optional. The pointer is ``authority_generation.json``. A generation is ``gen/<id>/``
holding ``session_map.json``, ``open_slots.json`` and ``transcript_index.json``, a
``stem -> sha256`` map of the live transcripts. A live transcript is
``data/blob/<sha256 of its bytes>``, written create-only, so two writers of different
bytes never share a key and identical bytes converge. An archived segment keeps its path
under ``data/sessions/archive/`` with the digest of its bytes appended, so the owner's
control plane can still list a conversation's segments by prefix. The cycle carries
forward the committed index's mappings for every conversation the captured pair still
names, so a replacement that has not yet fetched a conversation does not drop it from the
next generation. A merged index above 50,000 entries or half the read ceiling (32 MiB) is
not published: the pair is withheld, the cycle fails loudly and the previous generation
stays committed; a sessions directory holding more than 50,000 transcripts is withheld
the same way.

`session_index.db` is deliberately excluded: it is a search index the backend
rebuilds, and its own module documents it as safe to be absent, stale or empty.

A cycle uploads in two phases: every transcript, then the two authority files. The
authority files are the INDEX -- a replacement reads them to decide which
conversations exist, and the front fetches each named transcript lazily -- so an
index newer than the bytes it names sends the front to an absent object, which it
reads as a conversation that never had history: a live conversation served empty,
with nothing raised. The opposite skew is harmless, because every slot an older
index names already has bytes in the bucket. For the same reason the authority phase is
skipped entirely when the transcript phase REFUSED anything -- a refusal is a file that
should be in the bucket and is not yet, so a later cycle can still put it there, and the
pair must not name it meanwhile; the pair in the bucket then stays at the last cycle that
completed, which is older and coherent. An UNREACHABLE entry does not withhold the pair:
it is a name no cycle will ever upload, so an index that omits it is not an index running
ahead of its bytes, and withholding on it would freeze the pair for as long as the entry
stays unreachable. A refused ROOT is a refusal, not an unreachable entry, because nothing
under it was reached and a later cycle may well reach all of it. A third verdict sits between
the two. The pair is captured BEFORE the enumeration, so it still names a conversation deleted
during the cycle; the skew argument says an older index is harmless, but only because every
slot it names already has bytes in the bucket, and a conversation created and deleted inside
one interval was never uploaded by any cycle. So a transcript that vanishes between the
listing and its open withholds the pair when the captured index NAMES it and the bucket does
not hold it -- membership being the test, since an index that never named it cannot send a
reader to it, and an owner deleting a conversation is ordinary use. This cannot freeze the
index the way an unreachable entry would: the verdict is a race within one cycle rather than a
shape on disk, so a file that is really deleted is not listed by the next cycle at all. A
captured index that cannot be READ counts every candidate rather than none, because guessing
"names nothing" would commit an index this cycle could not read against bytes it knows are
absent.

A cycle that put the WHOLE pair in the bucket then commits ONE pointer object as the last
thing it does: a single object naming the generation whose pair was just published whole.
Each cycle publishes into a WRITER-UNIQUE, immutable generation id (``gen/<id>/``),
so the pair a cycle uploads never overwrites another generation's pair, and a publication
interrupted halfway damages only an id nothing yet points at. There is no shared ``a``/``b``
slot and no ``list``: the durability process holds only ``get`` and ``put``, so no cycle
ever surveys the bucket for an orphaned pair. The pointer is settled by COMPARE-AND-SWAP on
its ETag -- a cycle writes it ``If-Match`` the ETag it read (or ``If-None-Match: *`` for the
first pointer) -- so two writers racing to commit cannot both win, and the loser re-reads
and retries. An INCARNATION fence rides alongside the CAS: the pointer records the incarnation of the
task that wrote it, and a commit is refused when the committed counter is strictly greater
than this task's, or equal with a different token. A pointer that carries a provisional
claim refuses the predecessor's commit as retryable, so a replacement that aborts cannot
fence a healthy predecessor; once a replacement makes a real commit, the predecessor's
commit is refused as superseded and its sidecar exits non-zero, which the supervisor
treats as the end of the task. The sidecar exits non-zero for a configuration it cannot
work with (2, no bucket), a bucket that cannot be written (3), a committed pointer it
cannot read at startup (4) and a superseding replacement (5); a failed ordinary cycle is
logged and retried at the next interval.

The restore reads only the committed generation, by the id the pointer names, and decides
FOUR cases. (1) No pointer: the bucket is empty and both authority files are absent, which
is a first boot. Nothing else in the bucket is consulted -- there is no pre-protocol
``data/`` layout to read and no survey of generation ids, because the durability process
holds only ``get`` and ``put`` and never a ``list``. A file already on local disk is still
read, validated and loaded by the backend. (2) A pointer whose generation holds every name
it was committed with: the ordinary restore, fetched by that id. (3) A pointer whose
generation is MISSING one committed name: refused, because the pair lost a member, and the
next complete cycle mints a fresh generation and commits it, repairing the bucket. (4) A
pointer present but UNUSABLE (unreadable, unparseable, or carrying a malformed
incarnation): refused, since unusable is not absent. A read that fails for any other
reason, including a denial, is failure too: reading a denial as absence is the same route
to booting with an empty slot table.

The ARCHIVE root is the one root whose refusal must not withhold the pair. A link or a
non-directory there is a SHAPE, so every later cycle meets the identical error and a withholding
started there never ends: the index would freeze at the moment the name appeared while live
transcripts keep uploading past it. It buys nothing even once, because the front deliberately
never fetches archived segments -- finding them would require listing -- so the published pair
cannot send a reader into the subtree that went unenumerated. Such a refusal is recorded as
unreachable instead: the cycle still fails loudly and names the entry, and the pointer is free to
advance. The live root keeps withholding, because the pair does name the transcripts a reader
fetches. Every error the archive walk itself meets is collected on that same permanence rule
rather than skipped, since a directory the task's uid cannot open otherwise contributed no
segments, no refusal and no log, and the archive lives on an ephemeral disk.

One more place the two sides speak different languages. The index names a conversation by its
SLOT KEY while its transcript file carries a ``dashboard_`` prefix plus a character substitution,
so anything comparing a filename with an index entry maps the slot keys FORWARD through the
function that names the file, rather than stripping the prefix off the filename a second time.

Teardown drains the front first, then the backend so it flushes what it holds, then
the sidecar, whose final cycle BEGINS after it is signalled and must complete before
the process returns. That ordering is what makes an orderly replacement lossless:
a cycle already in flight when the signal arrives started before the backend's
flush, so it cannot contain what that flush wrote. That final cycle's verdict reaches
the task's exit code, because it is the only copy of the turns in the flush.

An overlapping deployment -- one that starts the replacement task before the old
task has finished draining -- is outside the lossless guarantee. The replacement claims
writer ownership before it restores, which fences the old task: its commits are refused as
retryable while the pointer carries the replacement's provisional claim, and as superseded
once the replacement makes its first real commit, at which point its sidecar exits
non-zero. Generations and transcript blobs are writer-unique, so neither task overwrites
the other's objects, but the turns the old task takes after the replacement's restore are
in no committed generation. The loss is bounded by that window rather than total, and the
deployment driver is expected to serialize stop before start; where it cannot, this is the
residual.

The cycle is `container/sidecar/backup.py`, the module the sidecar's entrypoint and the
container suite import. It keeps the enumeration, the data phase and `run_cycle` -- the code
that reads the names the suite patches on that module -- and three sibling owners hold the
rest: `backup_record.py` (the plan and result records and their sample caps),
`backup_durable.py` (snapshots, fingerprints, the lifetime state map, the reads through a
snapshot's descriptor and the drain-window gate) and `backup_commit.py` (the authority phase,
the transcript index and the incarnation fence). New work goes to the owner of its
responsibility. The module forwards nothing: a patch of `backup.<name>` reaches only code that
reads the name from `backup.py`, so a function that reads a patched name stays there or reads
it as `backup.<name>` at call time, and `test/test_backup_sidecar_facade.py` pins that.

### The front layer

Two customer routes and nothing else. Everything is classified once, on the path
AFTER any configured route prefix is stripped, because classifying the prefixed
path would let a control route read as a customer route:

| Route | Auth | What it does |
|---|---|---|
| `POST /v1/chat/completions` | none of its own | one turn, forwarded to the backend |
| `GET /health` | none of its own | liveness; `{"status": "ok"}` and no internals |
| everything else | `SMC_CONTROL_SECRET` in `X-SMC-Control-Secret` | 404: no control operation is served yet |

Both outcomes of the control-authorization decision are recorded before the response is
sent -- the grant as well as the deny, because a trail holding only grants records exactly
the events nobody needed to investigate, and the deny is what answers who tried. **A
decision that cannot be recorded is not acted on**: the request gets a 503
`control_audit_unavailable` rather than the 403 or the 404 it would otherwise get, because
serving the grant would be the unaudited grant the record exists to prevent, and serving
the deny would leave a denial nobody can later account for. 503 rather than 403 says the
failure is the container's, not the caller's.

The record mirrors `kiro_crew.sel` -- the `SecurityEvent` field names, its `event_type`
vocabulary (`tool_approval` / `tool_denial`), and the audit-or-deny discipline
`log_tool_invocation(critical=True)` exists for -- and is mirrored rather than called
because of the SINK, not importability. The wheel is installed in this image, so
`kiro_crew.sel` would import; what does not survive the move is where SEL keeps its log.
`sel._default_dir()` resolves under `config_dir()` with the HMAC key in `trust/` beside
it, which here means the persistent volume, and the supervisor and the model worker run as
the same user -- so the audited party could delete both and write a self-consistent
replacement, and there is no trust root in the container to anchor a chain. Nothing
harvests that file either: the container's only writer to the owner's bucket is the
transcript store. So the record goes to the process log stream, which leaves the task as
it is written. It carries no `prev_hash` or `entry_hash`, because claiming SEL's integrity
fields for an unchained line would assert a property the record does not have. Durability
of that stream is the task definition's log driver, which belongs to the deploy track
rather than to this image.

No header value is ever recorded -- not the control secret, not any other header -- so
what the record says is only whether the header was presented.

**The sink is the container's own, and `emit` refuses when a record would not be
delivered.** This is a different shape of defect from the rest of this document: the guard
above is present, its logic is right, and it does refuse when it should -- but under
uvicorn's own logging configuration a module logger in this process resolves to an
effective level of WARNING with no reachable handler, and `logging.lastResort` sits at
WARNING too, so an INFO audit call writes zero bytes. A dropped record is not an error, so
nothing raised, the audit-or-deny path never fired, and every control decision was acted
on with no record -- in production only, since a test session has a root handler. A guard
that is live only where it is not needed cannot be told from no guard.

Two halves, both load-bearing. `configure_sink()` attaches an INFO-capable handler that
this module owns, called from `build_app` rather than from the process entrypoint so that
an app which can serve a request has one -- a lazy "configure on first emit" would let
whichever request arrives first decide whether the audit works. And `emit` checks that a
record would actually reach a handler before writing it, which is what stops a later
logging change from switching the audit off silently. The check is not
`logger.hasHandlers()`: that ignores the logger's effective level and every handler's own
level, so it answers yes for a logger whose only reachable handler is at WARNING, which is
exactly the arrangement that drops an INFO record.

`/health` is registered twice, prefixed and bare, so liveness can be probed
without knowing the crew's prefix. The route prefix is optional and empty by
default; nothing in this repository sets `SMC_ROUTE_PREFIX`, and a wrong value
fails closed because a path that does not strip to one of the two customer routes
is control and is refused.

The control gate sits IN FRONT of the 404 rather than behind it. Adding a control
route is then adding a handler rather than also remembering to authorise it, and
an unauthorised caller cannot learn which control paths exist by reading which
ones 404. `_control_authorized` fails closed when no control secret is configured
and compares in constant time, on bytes rather than `str`, because
`hmac.compare_digest` raises `TypeError` on a non-ASCII `str` and a caller could
otherwise turn a 403 into an unhandled 500.

**How an endpoint gets added.** Decide first whether it is a customer route or a
control route, because that decision is the security boundary and not a detail of
registration. A customer route is added to the allowlist that `gateway` checks and
inherits no authentication of its own, so it must be safe for anyone who can reach
the port; a control route needs only a handler, since the gate already refuses
without the secret. Either way the path is matched on the STRIPPED path, and the
turn path stays the only route that accepts a caller-supplied conversation id.

**Authorisation, and what this process cannot do.** Reaching port 8080 is an
authorised call in the owner's own account, decided before the request arrives; the
task is not published to the internet and has no external DNS name. That decision's
result is not passed through to the front process, so it has no caller identity to
bind a forwarded conversation id to, and a binding written against an absent
identity would fail open. What it does instead is refuse to serve customer turns at
all unless the deployment has declared `SMC_SINGLE_PRINCIPAL`, which is the RFC's
one-owner invariant made explicit and enforced at startup rather than assumed. The
refusal is at startup for the reason `require_model_identity` refuses at startup: a
container that answers its port while mixing two callers' conversations looks
healthy and is not.

### The loopback hop

The front forwards to the gateway's own `POST /v1/chat/completions` with
`{model, messages, id, stream}`, returning one JSON completion or an SSE stream.
`model` is derived from the DEPLOYED crew and never copied from the payload, and
`id` is the slot id, which is what continues a conversation.

The value it carries is the crew's AGENT ID -- `crew-<crew_name>`, the name inside the
crew namespace the supervisor installs the crew's spec under -- rather than the bare
crew name. The bare name resolves to whatever else in the agents directory declares it,
and for a crew sharing a name with one of Kiro Crew's own derived specs that is the
derived spec. The namespace does not leave this process in either direction: a customer
addresses the crew by its own name, and the front puts that name back into the `model`
of the completion it returns and of every projected chunk, so a client that reads the
field and sends it again addresses the same crew.

Facts the front must respect, each established by reading the gateway's source and
each wrong once in a way that produced no error:

- **Authenticate with `X-Internal-Secret`, read from disk on EVERY attempt.** The
  boot secret is `os.urandom(16)` per boot and is never persisted, so a cached copy
  works until the backend restarts and then 403s on every request in a way that
  looks like a client fault. On a 403 the front re-reads the secret once and retries
  once, then relays the failure.
- **Do not forward the client's `Origin` or any `X-Forwarded-*` header.** Loopback
  with no Origin is trusted by the gateway's CSRF check and a forwarded foreign
  Origin trips it. Outbound headers are built from scratch rather than copied and
  stripped, so a header the caller sends cannot reach the backend by accident.
- **A busy slot answers 409.** Requests for one slot id are serialised in the front
  process rather than surfacing 409 to the caller.
- **The stream is OpenAI-format, not ACP.** Completion chunks, keepalives, a
  terminal sentinel and an error object, with no event names at all. The ACP
  `sessionUpdate` vocabulary lives on the owner control stream, which this process
  does not serve, so the projection is keyed on frame shape and is fail-closed: a
  kind added later is dropped rather than relayed.
- **Readiness proves less than it looks like.** A backend with no model credential
  answers its port and then returns `503 kiro_prerequisite_required` on every turn,
  so a usable stored identity is not a working one and only a real turn establishes
  that it is.

A restored transcript is bounded by SIZE as well as by shape. The bytes come from the
bucket and are held in memory for the length of a turn, so without a ceiling one stored
object decides how much memory the task uses. `ContentLength` is checked first and then
not trusted -- a header is a claim by the source -- and the read is streamed in chunks
against the same 64 MiB ceiling, one chunk past it so an object of exactly that size can
be told from a larger one. The refusal is a `TranscriptUnavailable`, so an oversized
object fails that turn rather than letting the backend serve one with the conversation
missing.

The front finds a conversation's transcript through the committed generation: it reads the
pointer, then that generation's transcript index, then the one blob the index names for
the slot's stem, three single-key reads and never a listing. A bucket with no pointer is
empty and a stem the committed index does not name is a new conversation, so both serve
fresh; no per-stem key is tried. A pointer or index that does not parse, an index the
pointer references that is absent, or a blob the index references that is absent fails the
turn with `TranscriptUnavailable`, because serving the conversation empty would let the
next cycle replace its history. A local transcript is never overwritten by a fetched one.

### Launching the backend

Verified names only, because the plausible ones are read by nothing:
`KIROCREW_BIND=127.0.0.1` (the published image sets `0.0.0.0`, and a deployment
that does not override it puts the backend on the network while every local test
still passes); `KIROCREW_HOME` equal to `SMC_DATA_HOME`, which is what makes the
boot secret path resolve; `KIROCREW_TELEMETRY_DISABLED=1` to silence the beacon;
`--no-crons`, because arming the scheduler fires any overdue job immediately; and
`--approval yolo`, which the gateway refuses unless `KIROCREW_HOME` is explicitly
non-default. Nothing in the container is there to click Approve, so an interactive
prompt would be an indefinite stall rather than a question, and the cost is stated
plainly: every tool the crew carries is auto-approved for whatever a caller's
message causes it to do. The boot update check cannot be disabled by config; it is
recorded as an outbound request the deployment makes rather than suppressed.

**The container serves no messaging channel, and disables them positively.** Before
the backend starts, the supervisor writes `<config dir>/config.json` with every
channel section's `enabled` false, merged over anything already there so a shipped
file cannot outvote it, and the launch environment carries no channel credential.
Both halves are required and neither covers the other's case: `imessage` and
`whatsapp` carry no credential in the gateway's channel registry, so they start on
their config flag alone, and `slack` has no `enabled` key at all, so it starts on
its tokens alone. Both name lists are ratcheted against that registry in both
directions by `test_crew_container_config_isolation.py` -- a channel the gateway
can start that the container does not disable fails, and so does a name the gateway
does not have, because that reads as coverage while doing nothing.

**The backend environment drops what the worker must not hold.** The task role
(`AWS_CONTAINER_CREDENTIALS_RELATIVE_URI` and its peers) and the front's
`SMC_CONTROL_SECRET` are removed: the backend spawns the model subprocess with this
environment, that subprocess auto-approves every tool, and a turn could otherwise
read the task role from its own environment and act as it. The model credential is
removed on the same grounds, in both of its shapes: the identity reaches the engine
from the crew's vault through the host auth callback, so the worker needs none in its
environment.

**The crew's spec is installed inside a namespace the derivation cannot own.** It lands
at `<kiro agents>/crew-<crew_name>.json` and DECLARES `crew-<crew_name>`; `mcp.json` and
`skills/` go to the data home unchanged. Kiro Crew derives specs of its own into the same
agents directory -- `kirocrew.json`, `kirocrew-lite.json`, and the `kirocrew-worker.json`
mirror it rebuilds from the default -- and rewrites them without reading who wrote what,
so a crew occupying one of those names is installed, digest-checked and then replaced
before the first turn. A crew called `kirocrew-worker` is not hypothetical: it is a
crew the deployment ships.

The namespace covers the declared name as well as the filename because only one of them
dispatches: kiro-cli and the gateway's snapshot of dispatchable agents both enumerate
agents by the spec's declared `name`, so a file renamed without its name is reachable
under no id at all -- the bare name is then declared twice and refused as ambiguous,
while the namespaced one is declared by nothing and falls back to the default agent. The
declared name is therefore the one field the install rewrites; every other key is the
bundle's own, and the digest still covers the bundle's bytes in the image layer. A crew
name whose namespaced id cannot fit the gateway's 64-character agent-name grammar is
refused at boot rather than answering 400 per turn. `crew-` is free of every name Kiro
Crew manages, and because the container imports no `kiro_crew` that claim is pinned by a
test that imports both rather than by a comment.

The derivation holds the other end: it refuses to overwrite a `kirocrew-worker.json` that
does not carry the marks every derived mirror carries -- its declared name and a
reference to the `kirocrew-work` server -- on the boot path and on the spawn path alike.
Provenance, not existence, which is what covers a spec placed by hand or by an older
exporter, neither of which the namespace reaches.

**A reinstall replaces the bundle's own files and prunes nothing else.**
`install_bundle` runs at every boot and the data home may be a persistent volume, so
the skills install has two jobs that pull against each other: a skill a later bundle
DROPPED must not stay active, and a skill the running crew created must not be
deleted. Replacing the whole tree satisfies the first and violates the second, so the
two sets are separated. The bundle-managed set is derived from the tree in the image
layer, which needs no trust and cannot be forged by the crew; the marker records that
set so the NEXT install can prune exactly what this one installed. Pruning is per
FILE, not per directory, because a directory can hold both the bundle's file and the
crew's. When the marker is absent, hand-edited or from an older build, the previous
set is unknown and NOTHING is pruned: a stale skill an operator can delete is a
smaller harm than the crew's work disappearing silently, and the log says which of the
two happened. A symlink at a bundle-managed path is unlinked before that file is
written -- a pointer is not work, and its target is never opened -- while a link at the
skills ROOT is still refused outright, since that one redirects the whole install.

**The install marker is authenticated, because it lives where the crew can write.**
The record the prune reads sits in the data home, so its contents are an INPUT and not
state this code owns; constraining what the list may contain does not change that. It
carries an HMAC tag keyed on `SMC_CONTROL_SECRET` -- the one value the supervisor holds
that the worker provably does not, since `build_backend_env` removes it from the
environment the backend is launched with and the worker inherits that environment.
Relocating the marker instead is not available: the image runs the supervisor and the
worker as the same user, so no directory on the persistent volume is writable by one and
not the other, and a location in the read-only image layer cannot record what a previous
task installed, which is the marker's whole purpose. Every untrusted case -- no tag, a
tag that does not verify, no control secret to verify with -- prunes nothing and is
logged as itself, because "the tag is wrong" and "there is no marker" are different
things to be told.

**Every directory the container creates on that volume refuses rather than crashes.**
`mkdir(exist_ok=True)` raises `FileExistsError` when a regular file holds the path, and a
previous task can leave one where a skill directory belongs. Uncaught, that crashes the
supervisor, ECS restarts the task, and the next boot hits the same file on the same
volume -- a boot loop that spends the owner's money and never says what is wrong. A boot
loop is worse than a refusal for the reason a crash is worse than a refusal, so each
directory goes through one helper that names the path it could not create.

**The prune's bound is in the code, not in the record.** The marker lives in the data
home, which the crew can write, so what it says is an INPUT: an absolute entry, a
non-normalised one, one carrying `..`, or a clean-looking one whose parent is a symlink
would each turn "delete the bundle's own file" into "delete a file of the entry's
choosing". Pruning from a recorded list is narrower than replacing the tree and would
be strictly worse if the list decided where the deleting happens.

So the bound is enforced twice. Any entry that is not a plain relative path is refused
by name, and one bad entry discards the WHOLE record rather than only itself: a
malformed entry means the record is corrupt or hostile, which says nothing good about
the entries beside it, so the install falls back to pruning nothing and logs an error.
It does not fail the boot, because refusing to start over a corrupt bookkeeping file
would be a worse outcome than the residue. Then each deletion walks descriptors from
the skills directory with `O_NOFOLLOW | O_DIRECTORY` and unlinks relative to the last
one, so a component swapped for a symlink is refused by the kernel as it is traversed
and the directory verified is the directory deleted from -- there is no window in which
the path is re-resolved by name. A resolved-containment check runs first as well, not
because the walk needs it but because it turns "this entry leaves the tree" into its
own named refusal instead of a bare `ELOOP`. The leaf's own type is read by `lstat` on
that descriptor, so a link at the recorded path is left alone rather than followed.

**A transcript entry that is not a file is refused, not opened.** Boot restores no
transcripts, so what is on disk was put there by an earlier turn or by the restore,
and the restore's bytes and keys come from the backup bucket -- names and files from
outside the container. Before the backend is handed a path it will open and append to,
the entry's shape is checked: a directory, a FIFO, a socket, a symlink or a
hard-linked file is refused by name with `TranscriptUnavailable`, which fails that one
turn. A crash mid-turn on whatever `open()` raises would be worse, because a refusal
is auditable and a crash is not.

Shape is decided on the DESCRIPTOR, never on the name. `Path.exists()` follows a
symlink, answers true for a directory, and is a separate resolution from the open that
follows it, so a check by name plus an open by name is the check-to-use gap every
finding in this area lives in. The probe opens with the link refused and `O_NONBLOCK`
(a FIFO open would otherwise wait for a writer and hang the turn rather than answer),
then `fstat`s that descriptor, so the entry validated is the entry that was opened.
`st_nlink > 1` is refused as well as a non-regular type, because a hard link is a
regular file and the backend appends to this path. This mirrors
`hooks.safe_read_file_bytes_nolink`, which the container cannot import, the way
`supervisor/bundle.py` mirrors the agents-dir resolver. The write side refuses a
symlinked sessions directory for the same reason `mkdir(exist_ok=True)` cannot be
trusted, and still installs by `os.link` so an existing target is never clobbered.

A publish COLLISION goes through the same check. `os.link` failing means the entry the
turn will use is not the one just written and has had none of these checks applied to
it, so the winner is validated by the same helper before it is accepted. Keeping it is
still right when it is a transcript -- whoever wrote it has the newer history -- and a
shape that fails the check fails that turn rather than being handed to the backend.

**The container writes the sandbox settings rather than inheriting them.** The
gateway reads `agent.sandbox` and two unsandboxed-fallback flags from the same
`config.json`, so a file supplied to the task could turn the sandbox off while the
supervisor's refusal reported nothing wrong. All three are forced -- `sandbox` to
`auto`, both flags to false -- and forcing rather than defaulting matters because
`sandbox_allow_unsandboxed_exec` resolves an undeclared value through a platform
default, so silence is not a constant. The rule is by PREFIX rather than by that list
of three: `test_crew_container_config_isolation.py` requires every `AgentConfig`
field whose name begins with `sandbox` to appear in `FORCED_AGENT_SETTINGS`, with the
value checked as well as the key, so a sandbox knob added to the gateway reds CI
until the container decides what to write for it.

**The config is published atomically.** The file's failure is in the future: nothing
reads it during the write, and a truncated write is read at the NEXT start, on a
container that boots on a config it cannot parse and with the run that produced it
already gone. So the write is a sibling temp in the destination's own directory
opened `O_EXCL | O_NOFOLLOW`, fsynced, then one `os.replace`, with the directory
fsynced after so the rename itself survives a power loss. A symlink at the
destination is refused rather than replaced: `rename` would unlink the link rather
than follow it, so nothing would be written through it, but a link there means
something else chose the path and consuming it silently hides that.

**A link planted where the boot secret goes stops the task.** The gateway writes
`run/gateway-<port>.secret` itself, with an ordinary link-following open, and
truncates it on every start; the model worker can write inside the data home and
what it writes is driven by prompt content. Nothing in the container can make the
gateway's writer link-safe, so the supervisor refuses to start when the run
directory or the secret path is a symlink, or when the secret path is not a regular
file. The checks are `lstat`-based, because `exists()` follows the link they are
looking for. The container's own writes into the data home already refuse a link at
the destination (`bundle._write_nofollow`); this is the same guard for a file
another process writes.

### Sandboxed by default, and why removing the credential does not change that

kiro-cli runs the model subprocess inside an unprivileged user namespace, and
without one `wrap_argv` fails closed. This container is sandboxed by default: the
supervisor refuses to start on a host that cannot provide one, loudly, rather than
answering its port and failing every turn. The one exception is a deployment that
declares the internal-only trust boundary (`SMC_INTERNAL_ONLY`, derived from
`cloud.json` `fargate.internal_only`; see [cloud](cloud.md#security-model)): there a
DENIED verdict starts the model subprocess unsandboxed, and
`INTERNAL_ONLY_AGENT_SETTINGS` sets `sandbox_allow_unsandboxed_exec` to `true`.

The credential is nevertheless kept out of the worker's environment, because that is
worth doing on every host. `build_backend_env` withholds both shapes. The delivered
identity arrives in the SUPERVISOR's environment as `KIRO_IDENTITY`, is written into
the crew's encrypted vault by `seed_model_identity`, and is then popped along with
`KIRO_API_KEY`, which nothing delivers. `acp_backend` is forced to `kas` for the same
reason: the harness strips the key from the relay's environment and the relay asks the
host for a token over `_kiro/auth/getAccessToken`, answered by
`acp/kas_host_auth.answer_get_access_token` inside the backend process.

Seeding the vault is necessary and not sufficient. `kiro-cli acp` validates its OWN
credential store before it offers an ACP handshake, so on a store it has never signed
into it exits `rc=1` "You are not logged in" and that token request is never reached:
the container answers `/health` 200 and every dashboard turn with
`503 kiro_prerequisite_required`. So `kiro_login.seed_kiro_cli_login` runs after
`require_model_identity` and after `write_backend_config` -- which program owns the
sign-in is a property of the WRITTEN config (a crew bundle may ship one), so the seed
reads that file first (`kiro_login.kas_bundle_route`). It empties that store's `auth_kv` table
(`DELETE FROM auth_kv`; `$XDG_DATA_HOME/kiro-cli/data.sqlite3`, falling back to
`$HOME/.local/share/...`, plain JSON), writes one row, and then requires
`kiro-cli whoami` to accept it; a non-zero exit is a startup refusal. Emptying the
table first means the check passes on this row and no other.

**That row is a non-secret sentinel, not a copy of the credential.** It carries a
labelled placeholder access token, no refresh token, and a fixed far-future expiry;
nothing in it comes from the vault, and it takes no argument, so nothing in it is
worth reading. That is sound because Crew is the auth owner: the engine raises its
credential request on the wire and `answer_get_access_token` answers it from the
vault, which the shipped binary confirms by logging `Auth: --auth=acp-callback
(host-mediated refresh via _kiro/auth/getAccessToken)` with this exact row in the
store. The row answers only "has this store been signed into".

A real identity here would be strictly worse, and the reason is the same threat model
as `build_backend_env`'s: this store is pinned OUT of the sandbox masking tiers on
purpose, so a raw `open()` from a spawned shell reads it, and the model worker
auto-approves every tool it calls on untrusted prompt content. A sentinel's expiry is also a fixed
far-future constant rather than the vault's, so a long-lived task's later spawns pass
the same check as its first, and an aged delivery the vault can still renew does not
become a startup refusal.

It is written in the container supervisor and nowhere else, which is what keeps it
internal-only: a desktop host signs kiro-cli in by itself. Every failure inside it is
a startup refusal, because the alternative is the 503 above with a healthy-looking
task in front of it.

**On the KAS bundle route none of this runs.** When the written config names the KAS
harness with `agent.kas_bundle` on -- positive on both halves, the shape
`kiro_prerequisite_service._kas_bundle_route` reads -- the backend spawns the installed
engine directly: there is no kiro-cli in the task, no login check in front of the
engine's credential request, and so no store to seed. The vault `seed_model_identity`
fills is the engine's only credential there, exactly as on a bundle-route desktop
([kas-auth.md](kas-auth.md)). Whether the engine is installed is not re-checked here:
the gateway's own readiness gate (`kiro_prerequisite_service`) names a missing engine on
every turn, and the image this spec describes pins kiro-cli and ships no engine, so the
route is reachable today only by a crew bundle or data home that carries one. A config
that cannot be read answers "relay route", the one the image was measured on.

**That is defence in depth, not a licence to drop the sandbox.** What decides whether
an auto-approved worker is safe is whether it can REACH a credential, not whether one
is resident in its own environment, and the vault is a route the container cannot
close. The backend answers the token request from the vault, so the backend's uid must
be able to decrypt it, and the worker is a child of the backend under that same uid. A
uid-1000 process reads and decrypts that vault directly. So a clean environment cannot
be traded for the sandbox: `sandbox_allow_unsandboxed_exec` stays false unless the
deployment declares the internal-only boundary, and that declaration accepts exactly
this exposure — an unsandboxed worker that untrusted content can inject can reach the
vault and read the model credential. It is the operator's statement that these are their
own crews and that they bear that risk.

`verify_sandbox` therefore does two separate things, and the split matters. It ASSERTS
that the environment handed to the backend carries no credential, refusing on any
verdict, because that withholding is an invariant this code maintains rather than a
property of the host — and a value there means it was removed or defeated. It then
DECIDES on the host's sandbox verdict alone. Taking the posture decision from the
environment it was handed would be the builder confirming itself: the code that fills
that dictionary is the code that empties it, so the check could never fail.

The probe returns an available verdict, a denied verdict, or an `undetermined: <why>`
verdict. Available proceeds; denied proceeds only under the internal-only boundary,
because it is a definite answer that boundary can accept. Undetermined refuses on every
deployment and names what could not be
determined, and so does any verdict the guard does not recognise. Reading "could not
determine" as "probably fine" fails open as new hosts appear, which is the same defect
as reading the environment through a denylist.

Consequence for Fargate: unprivileged user namespaces are not available there
([aws/containers-roadmap#2102](https://github.com/aws/containers-roadmap/issues/2102)),
Fargate offers no `privileged` flag and no custom seccomp profile, and
`linuxParameters` admits only `CAP_SYS_PTRACE` — so no task-definition field can
supply one. The crew container runs on Fargate only under the internal-only boundary,
unsandboxed. Closing the remaining route is not something this module can do: it needs a user namespace, a worker under a
different uid from the BACKEND (the gateway's own spawn path, not this container's), or
a credential not worth stealing — short-lived and narrowly scoped, issued to the task
rather than to a process. Tracked in
[#9355](https://github.com/kirodotdev/KiroCrew/issues/9355).

### Shutdown

A kiro-cli worker spawns with `start_new_session`, so it `setsid`s into its own
process group and ESCAPES a `killpg` on the backend. Only the backend's own SIGTERM
handling reaps it, which makes the drain window load-bearing rather than a
courtesy: too short a drain SIGKILLs the backend before it finishes reaping and
orphans a worker that goes on to finish its turn. Teardown order is front, then
backend, then the backup sidecar -- stop new turns arriving, let the backend drain and
flush, then let the writer's final cycle upload what that flush produced -- and anything
still alive afterwards is an escaped worker, which the teardown sweeps by
process group over bounded rounds, because a killed process's children reparent to
PID 1 and surface in the next round.

The drain windows are 5 s for the front, 25 s for the backend and 75 s for the sidecar,
declared in the image's `container/common/config.py`. The platform must wait for all of
them plus a 10 s reap margin before it SIGKILLs the supervisor, so the task definition
sets `stopTimeout` to their sum, 115 s, which stays under Fargate's 120 s cap; Fargate's
30 s default would kill the writer before its final cycle starts. The gateway's
`CREW_STOP_TIMEOUT_SECS` is a deliberate copy of that total, because the image tree
cannot be imported there, and a test pins the two equal.

A child in the supervisor's OWN process group is withheld from that discovery. The sweep's
remedy is a group signal, and on its own group that SIGKILLs the supervisor -- so the
remaining rounds never run and every real orphan is left alive. One such child is enough,
and it is a reachable shape: a library the supervisor itself uses can hold a pool of helper
children (the sensitive-path resolver keeps several), and those are its children in its own
group. Nothing the sweep exists to reach is lost, because every one of those is in a group of
its own -- an escaped worker by `setsid`, the front and backend by being spawned into theirs
-- and a same-group child dies with the supervisor when it exits, which is the next thing to
happen. The group is read from the same `/proc` line the parent is, so a candidate has one
source of truth and no second syscall on a pid that may already be gone.

The exit code distinguishes the reasons, because it is the only thing the
platform reads: a stop signal and a spent task lifetime are the success cases, and
any other reason, including one this code cannot account for, exits non-zero.
Reporting all of them as 0 told ECS that a crash loop was a clean shutdown.

The lifetime is a cost bound the launcher derives into `SMC_TASK_TTL_SECONDS`, and
the supervisor's wait carries the deadline: an unattended task then stops billing
with no scheduler and no further launch, which is the case the launcher's own sweep
cannot reach. Zero, and an absent variable, mean unbounded. A stop on that deadline
is ORDERLY -- the task ran for as long as it was allowed -- so it exits 0 and says
why in the log, rather than sitting on the console beside a crash.

An orderly reason is success only when the sidecar's final cycle also committed. That
cycle runs after the backend's flush and holds the only copy of the turns in it, so a
non-zero status from it -- a refused upload, or a kill when the drain window elapses
mid-upload -- exits non-zero, and so does a status that could not be read. This applies
to a spent lifetime as much as to a signal: both stop a task that was serving turns a
moment earlier. A task with no bucket has no sidecar and nothing to weigh.
