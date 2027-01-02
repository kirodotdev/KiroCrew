# `kirocrew pod` — isolated worktree test instances

Spin up a **throwaway, full-stack Kiro Crew gateway** for any feature worktree —
its own port, its own `KIROCREW_HOME` (own DB / sessions / memory), no Slack
tunnel, `--no-crons` (unless you pass `--crons`), resource-capped, and reclaimed
by `pod down`. Test a branch's
backend `/api/*` **and** the SPA bundle it serves, all **without touching your
live gateway or your shared `~/.kiro/crew` data**. `--no-embeddings` additionally
boots it without the embedding model, for load tests that must not pay per-chunk
embed compute.

Think **`kubectl` for local worktree test rigs.** This is the *test line*
(multi-active, burn-on-evict); it is orthogonal to the *live line* (a single
gateway serving real data on the canonical port) and refuses to bind the live port.

Pod separation is **operational and state isolation**, not an adversarial security
boundary against arbitrary processes already running as the same Unix UID. Such a
process can modify user-owned pod storage directly; descriptor pinning prevents
path/symlink substitution from accidentally redirecting an approved operation, but
it does not add per-pod UIDs or mount isolation. Controller v1 runs pod operations
host-side (`main/live Kiro Crew -> target test pod`); a pod does not create or control
a child pod.

## Interface

```bash
kirocrew pod install              # lay down the systemd --user template unit (systemd hosts only; a no-op elsewhere)
kirocrew pod provision <wt> [--venv-only]  # build the venv and, unless opted out, the SPA dist
kirocrew pod up   <wt> [--json]   # bring up an isolated pod → {base_url, token, port}
kirocrew pod up   <wt> --provision# provision (if needed) then bring it up
kirocrew pod up   <wt> --checkout PATH  # boot PATH's real path instead of the resolved worktree
kirocrew pod up   <wt> --approval reads  # boot its gateway in an approval mode
kirocrew pod up   <wt> --crons          # boot its gateway with the cron scheduler on
kirocrew pod up   <wt> --no-embeddings  # boot without the embedding model (keyword-search fallback)
kirocrew pod up   <wt> --sign-in api-key # sign in with the saved pod key (host | api-key | host-login | none)
kirocrew pod up   <wt> --wait-secs N    # override the 90s readiness budget
kirocrew pod up   <wt> --seed minimal  # pre-populate its HOME from a named scenario
kirocrew pod scenarios [--json]        # list named scenarios and their descriptions
kirocrew pod api  <wt> GET sessions    # authenticated request → fixed-key JSON
kirocrew pod exec <wt> -- status        # run a kirocrew command in the pod environment
kirocrew pod ls [--json [--orphans] [--usage]]  # what's running (≈ kubectl get pods) + orphaned HOMEs (with age)
kirocrew pod prune [--older-than 3d] [--all] [--dry-run] [--json]  # bulk-reclaim orphaned HOMEs
kirocrew pod status <wt> [--json] # up/down + health; --json also names its unit, home, pin, build state, backend_present and sign_in
kirocrew pod token  <wt> [--ttl]  # (re)mint a dashboard token for a running pod
kirocrew pod url    <wt> [--json] # print its base_url (--json: {name, port, base_url})
kirocrew pod logs   <wt> [-n N] [--json]  # tail its log (the user journal under systemd, log files on macOS, Windows and detached pods); the text form exits 1 when journalctl fails
kirocrew pod down   <wt> [--expect-checkout PATH [--expect-missing]] [--json]  # evict → delete its HOME, verified (zero residue); refuse unless pinned to PATH (and PATH is gone)
# restart, logs, api, token and url take --expect-checkout PATH too: they act only if the pin is PATH, judged and done under the pod's lock
```

`<wt>` is a friendly worktree name. It is resolved to a checkout **git-natively**:
`kirocrew pod up <name>` matches a linked worktree by its directory basename, then its
branch (`<name>` or `feat/<name>`), then an exact path, so a folder named `<name>` wins
over another worktree whose branch is `<name>` — run it from inside any
Kiro Crew checkout (or set `KIROCREW_POD_REPO`). The resolved path is pinned so the
pod's gateway boots without re-consulting git. `pod up <wt> --checkout PATH` names the
checkout instead: PATH is resolved once to its real path, every link followed, and that
path is the one provisioned, pinned under the pod's lock and booted. A PATH that does not
resolve to a directory refuses, and so does a pod already pinned to another checkout or
whose pin cannot be read, before anything is built and again under the lock; `pod down`
clears the pin first.

## The on-ramp (provisioning)

A worktree must be *built* before it can be podded — an editable
`.venv/bin/kirocrew` (`.venv\Scripts\kirocrew.exe` on Windows) and a built SPA bundle (`src/kiro_crew/static/dist`). These
are intrinsic to "a worktree that can run a gateway at all"; pod just surfaces
and collapses them, honoring their very different costs:

| Prereq | Cost | Who builds it |
|---|---|---|
| **venv** | ~1 min, idempotent | `pod up` **auto-builds** it on demand; set `KIROCREW_PROVISION_USE_UV` to build it with `uv` from its shared cache instead of `python -m venv` + pip (opt-in; falls back to pip when `uv` cannot be found) |
| **dist** | minutes (Vite SPA build) | only on **explicit consent** |

The venv is built with the first Python >= 3.12 (the package's `requires-python`)
that can actually build one. Candidates, in order: the interpreter running the
gateway or CLI, so a pod gets the version its operator already runs; then
`python3.N` by name, the gateway's minor first and then 3.12 upward, in the usual
POSIX locations and on `PATH`, then `python3`; on Windows, where python.org ships
`python.exe` and never a `python3.12.exe`, the `py` launcher per minor (`py -3.12`);
finally `uv python find '>=3.12'`, which never downloads.

Each candidate is PROBED rather than trusted because it exists: a venv without pip
is created in a temp dir and that venv's own interpreter must start and import
`ensurepip`, `ctypes`, `ssl` and `sqlite3`. That rejects a version-manager shim with
no install behind it (mise, pyenv, asdf), a relocatable interpreter that only starts
through a launcher that passes its library path (the Builder Toolbox build: a venv
made from it cannot find `libpython`, or `libffi` when `_ctypes` loads), and a
bundled interpreter stripped of `ensurepip` (the desktop app).
Every rejection is printed with its reason; when none passes, provisioning says so
and suggests `uv python install 3.12`.

So plain `pod up <wt>` builds the cheap venv for you but **fails loud** if the
dist is missing — pointing you at the slow build — while `pod up <wt> --provision`
(or `pod provision <wt>`) runs the full chain: venv + `npm run build` in
`website/` staged into the served `static/dist`.

### Dependency install

`provision.ensure_venv` and `provision.build_dist` install the dependencies each
step needs before using them, so provisioning a **fresh** worktree (no
`.venv`, no gitignored `website/node_modules`) does not fail on missing tools:

- **venv (`ensure_venv`)** — builds with `python -m venv` + pip by default.
  When `KIROCREW_PROVISION_USE_UV` is truthy (opt-in; the default flip is
  Phase 2 of [the shared-dependency-cache RFC](../../../docs/request-for-change/rfc-shared-dependency-cache.md))
  and `_find_uv` locates `uv` (`kiro_crew.env.resolve_uv`: `uv.find_uv_bin()` from
  the declared `uv` wheel first, then `PATH` — the one ladder the backend SDK's
  `uv_executable` answers), it runs
  `uv venv --seed --allow-existing --link-mode clone --python <py3.12> .venv` then
  `uv pip install --link-mode clone --python .venv/bin/python --project <checkout>
  --editable <checkout> --group dev`. `--seed` keeps `pip` in the venv (uv omits it
  by default) so `make backend` and ad-hoc `.venv/bin/pip` keep working on a
  pod-provisioned worktree. The explicit clone link-mode makes every worktree venv
  share one global wheel cache (`uv cache dir`) by copy-on-write reflink on XFS
  with reflink, btrfs, APFS or ReFS; on a filesystem without reflink uv falls back
  to a plain copy, so the disk saving is lost but the speed is kept. A write to a
  cloned file copies its block, so an edit in one venv never reaches the cache or
  a sibling venv (hardlink mode, which shares the inode, is refused for exactly
  that reason). `--project` pins `--group` to the worktree's `pyproject.toml`
  whatever the caller's cwd. If uv cannot be located or its install exits
  nonzero, the pip path runs over the existing `.venv` as-is — nothing is
  deleted, so two provisioners racing on one checkout cannot remove each other's
  finished venv, and `python -m venv` takes over a half-built directory exactly
  as it does after an interrupted pip run. The pip path, after `python -m venv`,
  upgrades pip, then runs `pip install --editable <checkout> --group dev` so the
  PEP 735 `dev` dependency-group (pytest, flake8, isort, mypy, …) is present and
  the build gate can run inside the pod venv. `pip --group` needs pip ≥ 25.1; if
  the command exits nonzero (older pip) it falls back to a runtime-only
  `pip install --editable <checkout>` and warns that dev tools were skipped —
  provisioning never hard-fails just because the dev extras could not be
  installed.
- **dist (`build_dist`)** — before `npm run build`, calls
  `ensure_node_modules(website)`: if `website/node_modules/.bin/tsc` is missing
  or its provenance stamp no longer matches `website/package-lock.json`, it runs
  `npm ci` (falling back to a NON-MUTATING `npm install --no-package-lock` on
  lockfile drift — the flag keeps the fallback from rewriting the tracked
  `website/package-lock.json`, so provisioning never dirties the worktree),
  otherwise it skips (fast idempotent path). Without this, a fresh worktree's
  `npm run build` dies with `tsc: command not found`.

### Build-state provenance

`has_venv` / `has_dist` (and the internal `_has_node_modules` guard) mean
**present AND built from the artifact's current build input**, not merely
present. Each is keyed on the **build input**, not on HEAD, so a commit that
changes no input leaves the artifact current and does not force a needless
rebuild:

| artifact | build input | where the built-from id is recorded |
|---|---|---|
| `venv` | `pyproject.toml` + `setup.cfg` oids (deps are dynamic: `pyproject.toml` sets `dynamic = ["dependencies", "optional-dependencies"]` and the real `install_requires`/extras live in `setup.cfg`) | the manifest below |
| `node_modules` | `website/package-lock.json` + `website/package.json` blob oids (`npm ci` installs exactly the lockfile, and refuses one that disagrees with `package.json`) | the manifest below |
| `dist` | `HEAD:website` tree oid | the `build-id.json` the dist already carries (see below) |

**The dist reuses the frontend's own fingerprint — it does NOT get a manifest
key.** `website/vite.config.ts`'s `buildIdPlugin` writes the `HEAD:website` tree
id as `websiteTree` into the dist's `build-id.json` on every `vite build`, and
`frontend._write_build_source_fingerprint` writes the same id beside a synced
dist. `has_dist` reads that record through
`dashboard.stale_bundle_guard.read_dist_tree`, the one reader of the dist's build
stamps (`build-id.json`, then `kirocrew-build-source.txt`), passing the
worktree's own dist directory, and compares it to the checkout's current
`HEAD:website`. A second manifest record would drift: a dist staged by a
`vite build` outside provisioning never touches the manifest, so a
manifest-stamped dist would read stale after every such build.

For the venv and `node_modules`, each build step captures its input oid BEFORE
building and, on success, stamps it into a per-checkout manifest; the presence
check compares that stamp to the input's current oid. Capturing before the build
means a revision that advances during the build leaves the artifact correctly
stale rather than certified against the post-build HEAD.

- **matches the input oid** → provisioned (the common fast path);
- **absent or mismatched** → not provisioned, so the next provision rebuilds once
  and re-records. A worktree with no stamp reads not-provisioned for its venv and
  `node_modules` until its next provision. Any operation that rewrites a build
  input (a rebase or sync pulling a `package-lock.json` bump) changes that
  input's oid, and the probe reports the artifact stale instead of booting a pod
  on it;
- **input unresolvable** (not a git checkout — a tarball install, a test fixture
  — or no trusted `git`) → the probe defers to presence-only, so a tree with no
  resolvable revision keeps reporting what it actually has;
- **a venv provision does not own** → presence-only, through
  `has_venv(path, require_stamp=False)` (the backend SDK's `checkout_has_venv`
  takes the same flag): a primary checkout's venv is rebuilt by `pip install -e .`
  or a dependency-only sync, which never write the stamp, and pods never run
  there. Every other worktree keeps the stamp requirement.

**Provision's own dist check is stricter than `has_dist`.** `has_dist` keeps a
dist it cannot verify (presence-only) so a listing never hides one, but
`build_dist` decides whether to skip the build with
`_dist_serves_current_source`, which also rebuilds when the dist cannot carry the
source a pod would run: `website/` has uncommitted or untracked changes
(`git status --porcelain --untracked-files=normal -- website`, so a repo's
`status.showUntrackedFiles` cannot hide a new file, and a checkout that names a
`filter.<name>.clean` driver reads dirty without running it, per
`update_governance.repo_exec_driver_reason`; the stamp names `HEAD:website`, not the
working tree), or the dist's `build-id.json` carries an empty `websiteTree`,
which `vite.config.ts` writes when it built from a dirty tree. Otherwise a
dist built mid-edit would be kept by every later provision after the edits are
committed, and the pod would serve the old bundle. With no resolvable `HEAD:website`
it keeps the dist, as `has_dist` does.

The venv/`node_modules` manifest lives INSIDE the git directory (`git rev-parse
--git-path kirocrew-provision.json`, a per-worktree private path), not in the
working tree, so it is invisible to `git status` and every dirty-tree check with
no ignore rule, and a provision never dirties a worktree. A stamp or clear
rewrites the manifest from a strict read: only a missing manifest reads as empty,
so a manifest that exists but cannot be read is left as it is rather than
replaced by one that has lost the other artifacts' stamps. `git` is resolved to a
trusted absolute executable (`platform_compat.trusted_git_bin`, run under
`hardened_git_env`), never the service PATH, which leads with agent-writable
directories; an untrusted or absent `git` makes the input unresolvable
(presence-only), it is never spawned.

Staleness is observable from the tree alone (recorded id vs input oid), with no
revision range the caller must hold, so a later probe can re-inspect an artifact
an earlier run left stale.

## Seed the isolated home

```bash
kirocrew pod scenarios
kirocrew pod scenarios --json
kirocrew pod up my-wt --seed minimal
kirocrew pod up my-wt --seed ~/.kiro/crew
```

`pod scenarios` reads the packaged fixture registry and lists names in sorted
order. The default human-readable table shortens each description to the last
complete sentence that fits, falling back to a cut between words with an
ellipsis. `--json`
emits a stable array of `{name, description}` objects containing the complete
description scalar. Literal (`|`) blocks preserve newlines and folded (`>`) blocks
normalize to one paragraph. Extraction uses the fixture manifest's narrow scalar
format and does not require PyYAML at runtime.

A bare name selects a fixture shipped under `kiro_crew/tests_fixtures/<name>/`
and populates the whole isolated home. Anything with a path separator or a
leading `~` or `.` stays the directory form, which contributes only a sanitized
`config.json`. The split is syntactic, so an unknown bare name is refused with
the available names instead of being mistaken for a directory and booting a
blank pod. Spell a bare relative directory as a path, for example
`--seed ./my-state`.

Named fixtures are copied directly into the final home with both fixture and
home traversals pinned by directory descriptors. Config sanitization and
workspace setup run through the same held home descriptor, then the fixture
manifest is copied last as the completion marker. A failed partial copy or
setup therefore stays non-bootable even on systemd's automatic retry, and a
symlink or path-name substitution during the operation cannot redirect writes.
This does not confine an already-open inode against arbitrary same-UID host
processes; that limit is part of the operational-isolation boundary above.
Seeded config forces tunnel/channel enablement off and restores the agent
sandbox floor. A populated home is never overwritten or re-seeded: a
`pod up --seed` request against one refuses before start even when its marker
already matches. Use plain `pod up` to restart that home unchanged. Service
restarts keep the sessions and logs already present. After health succeeds,
`pod up` reads the fixture marker back and fails if the requested scenario did
not land.

## Boot without the embedding model

```bash
kirocrew pod up my-wt --no-embeddings
```

Records `EMBEDDINGS='0'` in the pod's env file, which makes `boot` export
`KIROCREW_SKIP_MODEL_DOWNLOAD=1` into **the pod's env only**. The pod never
downloads the ~610MB GGUF and never computes a vector; memory and knowledge
search answer through the keyword fallback, which is a supported mode rather than
a broken one, so the instance stays usable. Your own home is untouched and keeps
whatever model it already has.

This exists for **load-testing ingestion**. Knowledge ingest embeds per chunk, so
a bundle large enough to exercise a cross-file cost ceiling spends nearly all of
its wall clock inside embedding compute — enough that driving one has hit a
30-minute worker wall. Without the model, chunk count grows while embed compute
does not, so the same bundle is drivable in minutes and any remaining slowness is
attributable to something else.

The setting travels with the pod, so `pod exec` against an embedding-light pod
also sees it and cannot quietly start the download the pod was booted to do
without. It is read once at boot: recording it against a running pod applies on
the next one, and `pod up` says so. It lives as `EMBEDDINGS='0'` in the per-pod
env file — the same hand-editable file that pins `CHECKOUT=` and `PORT=` — so a
pod you keep around for other work can be flipped persistently by editing that
line and bringing the pod up again.

The boot journal names the mode from the env the pod actually runs with, so a
`KIROCREW_SKIP_MODEL_DOWNLOAD=1` the pod merely inherits is announced too (as
"inherited from the boot environment"), and the `pod.up` audit row keys
`embeddings=off` on the merged env file plus that inherited switch rather than on
the flag alone. Any `KIROCREW_EMBED_MODEL_PATH` / `KIROCREW_EMBED_MODEL_URL` in
the inherited environment is dropped from the pod env alongside the switch: the
switch only gates the download, and a custom model path would otherwise load and
embed anyway while the journal says the pod does not.

The switch behind the flag, `KIROCREW_SKIP_MODEL_DOWNLOAD`, is deliberately
subsystem-wide: an embedding-light pod also skips its speech-to-text (whisper)
model download, so do not test or measure voice input in one.

`--no-embeddings` is the only supported spelling. Pointing
`KIROCREW_EMBED_MODEL_URL` at an unreachable mirror looks equivalent and is not:
it spends the downloader's whole attempt budget on requests chosen to fail, and a
value that is not `https://` is ignored in favour of the real CDN — so a typo
downloads the model you were avoiding.

## Sign in with a Kiro API key or this computer's sign-in

```bash
kirocrew pod up my-wt                    # uses the saved pods.sign_in
kirocrew pod up my-wt --sign-in api-key  # this pod: the Kiro API key saved for pods
kirocrew pod up my-wt --sign-in host-login  # this pod: this computer's Kiro Crew sign-in
kirocrew pod up my-wt --sign-in none     # this pod: no sign-in from this computer
```

The machine owner saves a Kiro API key for pods once, through
`POST /api/pods/sign-in` `{"mode": "api_key", "key": "..."}`, and every pod booted
after that is signed in with it. Nobody sets up a pod or runs a sign-in. The key is
`POD_KIRO_API_KEY` in the host data home's `.env` (0600). That file is masked from every
sandbox, and no agent child and no pod inherits `POD_KIRO_API_KEY` itself (it is in the
loader's credential roster and in `sandbox._AGENT_DENIED_ENV_KEYS`). An `api_key` pod's
gateway does receive its value, as `KIRO_API_KEY`, and passes it to the Kiro engine it
signs in with, as it would a key it was started with. Unlike every other `.env` credential it is never put
into the host gateway's own environment (`loader_credentials.UNEXPORTED_CREDENTIAL_KEYS`),
so no helper the gateway starts (a browser, a worker, the MCP daemon) holds a copy. Only
the `.env` line counts: a `POD_KIRO_API_KEY` in the gateway's launch environment is
dropped at boot and signs no pod in, except under Docker, whose entrypoint moves it into
`.env`. No route returns the key. The saved mode is
`pods.sign_in` in the host's `config.json`: `host` (the default), `api_key` or
`host_login`.

**This computer's sign-in (`host_login`).** The owner signs this computer in once
(`kirocrew kas login`) and chooses `{"mode": "host_login"}` from their own dashboard.
That choice records `pods.host_login_allowed` (the owner's consent), and from then on
a pod in `host_login` mode borrows this computer's sign-in without the
`pod_host_sign_in` Feature Preview. The lend works as it always has
(`pod_host_sign_in.py`): the pod's gateway asks this computer's gateway over its own
dashboard unix socket, and is answered with an access token only, never a refresh
token, and only while it is the named pod's running gateway process, in this gateway's
namespaces, with an app holding the `/api/pods/host-sign-in/*` grant. An app token may
switch a pod to `host_login` only after the owner chose it once
(`403 host_login_needs_owner` before), and only the owner withdraws it
(`{"mode": "host", "host_login_allowed": false}`). An LTS build never lends
(`409 locked`). The Feature Preview still lends to every pod, in every mode, for whoever
has it on.

| Mode | What the pod's boot does |
|---|---|
| `host` | Nothing new. The pod signs in as it did before: the host's sign-in when the `pod_host_sign_in` preview lends it, else its own. |
| `api_key` | Reads the saved key from the host's `.env` and hands it to the pod's gateway as `KIRO_API_KEY` in the environment it `exec`s. Turns on `agent.kas_api_key_sign_in` and `agent.kas_api_key_first` in the pod's `config.json`. Drops the host's sign-in socket and any `KIRO_API_KEY` the boot inherited. With no key saved, the pod signs in as with `host` and the journal says so, naming whether `.env` holds none, holds one that resolves to no usable key, or could not be read; so it does when the pod's own `config.local.json` turns `agent.kas_api_key_sign_in` off, or when its `config.json` has a change waiting for review (the boot changes neither). |
| `host_login` | Drops any inherited `KIRO_API_KEY` and gives the pod's gateway this computer's dashboard socket, so it borrows this computer's Kiro Crew sign-in. It never falls back to another sign-in: when the lend cannot work this computer hands the pod no sign-in, the journal says why, and `pod status --json` names it in `sign_in_problem` (`locked`, `not_allowed`, `no_lend_grant`, `no_host_gateway` or `host_not_signed_in`). With `host_not_signed_in` the socket is still given, so the pod's chat names the fix and a later `kirocrew kas login` here works without restarting the pod. |
| `none` | Drops the host's sign-in socket and any inherited `KIRO_API_KEY`, so this computer hands the pod no sign-in. The pod's home, and a sign-in made in it, are not changed. |

`pod up --sign-in` records `SIGN_IN=` in the pod's env file. It wins over the saved
mode and is kept until a later `pod up --sign-in` changes it, as `--approval` is. A
pod with no `SIGN_IN=` follows the saved mode at each boot.

The boot applies the mode, not `pod up`. The boot is what the service manager runs,
outside every sandbox, so it can read the host's `.env`; `pod up` may run inside an app
backend's sandbox, where `.env` is masked, so it reads no key. The boot reads the key
again each time, so `pod restart` (Linux and macOS) keeps the pod signed in and a
replaced key reaches a pod at its next boot.

The key is never written into the pod's home. The pod root (`~/.kirocrew-pods`) is
outside the data home, so no sandbox mask covers a file there, and a key on disk would
survive a crash. `pod down` therefore has nothing extra to remove. Inside the pod, the
key sits in the gateway's environment as a launch-provided `KIRO_API_KEY`, and the
pod's Settings shows it that way. `pod exec` children do not get it.

A boot in another mode takes those two settings out of the pod's `config.json` again,
the ones the `api_key` boot turned on and only those, each back to the value it held
before (kept in the pod home's `pod-sign-in-settings`), so `pod restart` (Linux and macOS)
after switching an existing pod back to `host` boots it as before.

Each mode decides what this computer hands the pod at boot. A sign-in made inside the
pod itself (its own `kirocrew kas login`, or a key saved in its own `.env`) belongs to
that pod and still answers in every mode, as it does today.

**Which mode a pod booted with.** Each boot writes the mode it applied (`host`,
`api_key`, `host_login` or `none`, never a credential) and, for `host_login`, a problem
code, to `<pod home>/pod-sign-in`, owner-only. `pod status --json` and every
`pod ls --json` row report them as `sign_in` and `sign_in_problem` (`null` when none). An `api_key` boot with no key
saved records `host`, because that is what it applied. A pod booted before this record
existed, or never booted, reports `null`. The file goes with the home at `pod down`. The
lend does not read it, because code in the pod can rewrite it: the boot writes the same
mode to `run/pod-sign-in-<name>` in the host's data home, which the pod's sandbox masks,
with the pid and start identity of the process it `exec`s. With the preview off, the lend
answers only the running gateway that record names with `host_login`, so a pod whose
record is missing, could not be written or names another process does not borrow by the
owner's consent alone. The boot writes the records and
the two settings only after its last refusal: a boot that refuses (an engine root that
does not resolve, or a check of it that times out) leaves both as the last boot that went
on wrote them.

**What the pod itself says.** `GET /api/kas-login` and `GET /api/kas-login/sources`
report a stored Kiro Crew sign-in only, so on a pod signed in with the key they answer
`authenticated: false` and `active: "none"` while its chats work. The pod's
`GET /api/kas-bundle` answers the owner `api_key_in_use: true` and `api_key_source:
"launch"` (`agent_sdk/engine_sign_in.engine_sign_in`), which is how to see it from the pod:
`kirocrew pod api <wt> GET kas-bundle`. For `host_login`, `pod status --json`'s
`sign_in_problem` is the boot's answer, and this computer's `GET /api/pods/sign-in` says
whether the lend can answer now (`lend_usable`, `usable.host_login`).

**What the page can tell before a pod starts.** `GET /api/pods/sign-in` answers, with no
credential: `mode`, `has_key` (`null` when `.env` could not be read), `host_login_allowed`, `host_signed_in` (this computer
holds a Kiro Crew sign-in the lend may hand a pod: signed in as `kirocrew kas login`
reads it, able to renew when it is due, and not on a start URL an edition registers), `lend_preview`, `lend_grant` (an app
holds the lend grant), `host_login_locked` (an LTS build), `lend_usable` and
`usable: {"host", "api_key", "host_login"}`, whether this computer hands a pod booted in
each mode now a sign-in (for `host`, the preview's lend; a `host` pod still signs in by
itself as before). The route reads that from
the boot's own decision (`pod/sign_in.py` `offers`, the same lend check the boot runs), so
it cannot say a mode works while the boot would hand the pod no sign-in; no other module
calls the lend's checks (`test_pod_sign_in_one_decision.py`).

**A pod on another host** borrows from that host's own gateway, never across machines:
that host is signed in with its own `kirocrew kas login`, and its owner chooses
`host_login` in that gateway's dashboard.

## Call the pod API without handling its token

```bash
kirocrew pod api my-wt GET sessions
kirocrew pod api my-wt GET '/api/sessions?limit=20'
kirocrew pod api my-wt POST config --data '{"key":"agent.model"}' --allow-write
```

`pod api` makes one request and prints one JSON document with fixed keys:
`{name, method, path, status, ok, body}`. JSON response bodies are decoded into
`body`; other bodies remain text. A non-2xx response prints the same shape and
exits 1. Response reads are capped at 32 MiB and an oversized or truncated body
fails without buffering indefinitely.

GET and HEAD are allowed by default. POST, PUT, PATCH, and DELETE require
`--allow-write`; v1 deliberately has no route-by-route side-effect catalog, so a
safe-method route that mutates state is a server contract defect to fix at that
route. Caller-supplied `token` query parameters are refused without displaying
their value. The command mints its own dashboard token and sends it using the
same `?token=` query contract as the dashboard middleware, never an
`Authorization` header.

The authenticated request travels over the pod's **private dashboard unix
socket** — `<pod home>/dashboard-<port>.sock`, the same file name the gateway
binds, resolved against the pod's isolated home rather than the host's — and
**never over TCP, with no fallback**. The port is only the `Host` the gateway
sees. A pod's port is ordinary loopback: any local user can bind it the moment
the pod releases it, so a pod that exits between the mint and the send would
otherwise hand a live sign-in link to whatever answered next. The socket cannot
be answered by another user, because it sits in a home created owner-only and
is itself `chmod 0600`.

A missing socket therefore **refuses through the envelope** (`status: 0`,
`ok: false`, remediation in `body`) instead of retrying on `127.0.0.1:<port>`,
and it refuses *before* minting, so an undeliverable request never pays for a
credential. The refusal is expected while a pod is starting, after it crashed
without a `down`, and on a checkout whose gateway predates the socket; a
`pod down` plus `pod up` clears all three. Requiring the socket costs no
capability on Linux, where the gateway binds it unconditionally. On **Windows** it
costs the verb: CPython there has no `AF_UNIX`, so `pod api` always refuses
through the envelope. That is deliberate rather than a gap to close with a TCP
fallback — the fallback is exactly what would hand a token to whatever answered
the pod's released port. Use `pod token` plus your own client against the
loopback port when you need an authenticated request on that platform.

Before minting, the control plane reads the gateway PID sidecar from the pod's
isolated home and requires it to equal the service manager's current MainPID.
That agreement is the primary ownership attestation and works on minimal hosts
without `lsof` or `netstat`. Listener attribution is additional corroboration
when available; it is never sufficient by itself. Tokens are scrubbed from
response text and transport failures never include the authenticated URL.

## A pod IS the worktree's gateway (control plane vs payload)

- **Control plane** — the `kirocrew pod` verbs (resolution, port derivation, unit
  management, token mint, boot *prep*). These run from the **stable, globally
  installed** `kirocrew`, so they never break just because a worktree's code is broken.
- **Payload** — the booted pod *is* the worktree's `.venv/bin/kirocrew gateway`. If
  the worktree's gateway can't start (bad import, broken config, unbuilt dist), the
  pod can't come up — **and that is correct**. `pod up` detects the crash fast,
  prints the gateway's own journal, and tells you this is the worktree build failing
  — not the pod tool. It stops a unit it started itself, so a crash-looping gateway
  is not left respawning; it reclaims the isolated home only when it created that
  home too, and a pod it did not start is left alone for `pod down` to retire. A pod
  it created and then removed is named as removed in every failure message, but only
  once its home's entry is gone (read without following links); otherwise the message
  says the teardown left the home in place, or that its removal could not be
  confirmed. Its env file (checkout, port, overrides) stays for the next `pod up`. If
  a stop itself fails the message says so rather than claiming the pod was handled.

Inside this package the control plane is `kiro_crew.pod.runtime`, the one namespace
the verbs and the tests use. It holds the core — names, the per-pod env
file, worktree resolution, the `systemd --user` adapter and platform dispatch, the
lifecycle locks, seed sanitization and the pod environment — and re-exports six
owners that build on it: `runtime_ports`, `runtime_attestation`, `runtime_client`,
`runtime_home`, `runtime_lifecycle` and `runtime_boot`. A patch of a function or
constant as `kiro_crew.pod.runtime.<name>` reaches the module that reads it; a
module the runtime imports is patched by attribute (`runtime.time.sleep`), and
rebinding it there is refused. What each owner
holds is mapped in [Runtime ownership](#runtime-ownership).

## Runtime ownership

The pod CLI and the pod test suite reach the pod runtime as one namespace,
`kiro_crew.pod.runtime`. An app reaches pods through the CLI and the App Kit
context's `ctx.pods`. The runtime module holds the core: pod names and the
pod exception types, the per-pod env file, git worktree resolution, a pod's
identity paths, the `systemd --user` adapter with the launchd / Task Scheduler /
detached dispatch (`require_backend`, `is_active`, `main_pid`, `unit_state`,
`active_names`, `recent_journal`, and `uses_systemd` for the sites that only ask
whether pods here are user units), the lifecycle locks (`pod_name_mutex`,
`pod_plane_mutex`), seed sanitization, `build_pod_env` and `_ensure_pod_dir`. Six
owners build on that core. The core imports them at the end of its own body, once
its own names are bound and before it installs its forwarding, so each owner's
module-level bindings are taken when `kiro_crew.pod.runtime` is imported, and
never later inside a test's patch of the module they come from:

| Owner | Owns |
|---|---|
| `runtime_ports` | `derive_port`, the recorded-claim scan and `allocate_port` |
| `runtime_attestation` | `port_owner`: the gateway PID record against the service manager's `MainPID`, with listener corroboration (`OWNER_FOREIGN` only when listeners exist and none is the pod's) |
| `runtime_client` | `health`, `published_credential`, `mint_token` and `pod_api`, each gated on that verdict. `mint_token` and `pod_api` take an optional `deadline=`, a `time.monotonic()` instant every exchange of the call ends by, `pod_api`'s own mint included: it rides `loopback_http`'s deadline socket, whose every connect, send and receive waits at most the time left, so a pod that sends a byte inside each per-wait timeout still ends the call by then, which raises `PodError`. An error answer is closed with the call, its socket with it, so no exchange outlives the call. Only `ctx.pods` passes one ([app-kit-platform](../../../docs/system-specs/modules/app-kit-platform.md) section 40); the CLI passes none, and each wait keeps only its own timeout |
| `runtime_home` | fixture seeding, the OS home (the pod's MCP OAuth grant tree), `cleanup_home`, `orphan_homes` |
| `runtime_lifecycle` | `start_pod`, `stop_pod` (drain, reclaim, verify), `halt_pod` (stop only, HOME kept) and `install_backend` |
| `runtime_boot` | `boot`, `pod exec` and the terminal-refusal record |

`runtime.<name>` keeps resolving for every name the owners took over (the table
`runtime._EXPORTS_BY_OWNER`): a read is answered by the owner, and a write or
delete — a test's monkeypatch — is forwarded to it. The owner is looked up by its
dotted name through `importlib.import_module` on each access, which answers from
`sys.modules` and waits on the import lock for an owner another thread is still
importing. So `monkeypatch` and `mock.patch` round-trip, nested or mixed.
`__all__` lists every public name, so a star import carries the moved names too.

`mock.patch(..., create=True)` on a forwarded name would delete the owner's binding
when it exits, so `test/test_pod_runtime_refactor_create_guard.py` fails on such a
patch. It reads every test file that mentions `patch` and `pod`, and resolves the
patch callable and target from the file's syntax: import aliases, name
assignments, `importlib.import_module` and `pytest.importorskip` of a known string,
module-name strings, f-strings, concatenation, and the `rt` the pod CLI binds. A
name is looked up first among the enclosing functions' parameters. A target that
is a parameter, a call's result, a name bound only from another call or subscript,
or text it cannot spell fails as `<dynamic>`; a def, a class or a literal is read
as not the runtime.

Owners read core names as `runtime.<name>` at call time, and another owner's names
through that owner's module, so a patch of any of those names through `runtime`
reaches every reader. A module the runtime imports (`time`, `launchd`, `pinned_fs`)
is one shared object: patch its attributes, such as `runtime.time.sleep`. The names
bound to a module once the owners have loaded (`runtime._MODULE_NAMES`) are refused
through `runtime`, both a write of anything else and a delete, because each
importing module holds its own binding; every other name takes any value and gives
it back. The facade is the permanent surface every caller uses, not a migration
step. The core stays in `runtime.py` because repository gates and other specs cite
it there: the spawn-audit allowlist, the subprocess-encoding baseline,
`require_systemd`, seed sanitization and `build_pod_env`. Purging
`kiro_crew.pod.runtime` from `sys.modules` and importing it again is unsupported,
because every owner holds the core module object.

### Pod names

A pod name becomes the pod's home directory, its env file and the branch
`feat/<name>`. The verbs that create a pod's state, `pod up` and `pod provision`,
check it with `validate_new_name`: on every host it also refuses a name whose
lower-cased part before the first dot is a Windows device stem
(`constants.WINDOWS_DEVICE_STEMS`: `nul`, `con`, `com1`, ...), with the same
`invalid pod name` error, before the user-bus check or the worktree lookup. The
verbs on an existing pod keep `validate_name`, so a pod made under such a name
earlier can still be stopped, restarted and pruned.

### Per-pod env file encoding

The per-pod env file is hand-editable, so its readers accept what a Windows
editor saves. `runtime.read_env_file` decodes it with the data home's `.env`
decoder (`config.loader.decode_env_bytes`): a UTF-8 byte-order mark marks the
file as UTF-8 and is dropped, so the first variable keeps its name, and a
UTF-16 or UTF-32 file raises `PodError` telling the operator to save it as
UTF-8. Returning `{}` there instead would launch the pod without the operator's
variables and let `write_env_file` overwrite the file it could not read.
`write_env_file` writes a UTF-8 mark back when the file had one, so a
non-ASCII value keeps decoding as UTF-8 after a merge rather than falling to
the locale decode. The mark is read off the bytes of the merge's one base read,
never from a second open of the name.
`read_env_file` answers `{}` for a file it cannot read, on purpose, for boot
and display. `write_env_file` does not merge onto that answer: it reads its
base strictly (`_read_env_bytes_for_write`). A missing file starts empty; the
read goes through `atomic_write.retry_read_sharing_window`, which rides out a
Windows sharing hold, and any read failure left after that raises `PodError`
before anything is written. Merging onto `{}` would
publish only the update and drop `CHECKOUT`, `PORT`, `SEED` and `APPROVAL`, and
a dropped `APPROVAL` boots the pod on auto-approve. `pod up`, `pod restart` and
the checkout pin stop with that message, and the operator runs them again.
`_parse_env_text` also drops a leading mark, for `runtime_ports._read_peer_env`,
which decodes the bytes itself.

The base read never follows a link at the env file's name. The pods directory
is writable from inside the agent sandbox, and the writer runs outside it (the
pod CLI, or a gateway-side caller of `pin_checkout`), so a `<name>.env` swapped
for a link to a credential file would otherwise be parsed through the link and
published back as a regular file the agent can read. The open is
`platform_compat.open_file_no_reparse` with `links_only`: `O_NOFOLLOW` on POSIX,
the reparse point opened as itself on Windows, where a symlink or junction is
refused and a file whose reparse tag holds its own data (a cloud-files
placeholder) still opens. A refused link raises `PodError` saying the file is a
link and leaves it as it is. After that open, whether it found the file or not,
the resolved path also goes through the seed reader's `is_sensitive_path` gate,
and one that resolves into a protected location is refused the same way.
`read_env_file` keeps its by-name read: its callers read only the fixed keys a
pod defines (`CHECKOUT`, `PORT`, `PORT_AUTO`, `SEED`, `APPROVAL`, `CRONS`,
`EMBEDDINGS`, `MEMORY`, `CPU` and the `--env` allowlist) as boot settings, and
the one value written back from them is a port number the allocator validated.

## Mechanism (Linux `systemd --user`)

`kirocrew pod install` writes a template unit `kirocrew-pod@.service` whose
`ExecStart` re-enters `kirocrew pod _run <wt>` (boot logic lives in
`kiro_crew.pod.runtime_boot.boot`, reached as `kiro_crew.pod.runtime.boot`). Before each start, `pod up` writes a per-instance
drop-in that replaces the template's `ExecStart` with the resolved checkout's
own `.venv/bin/kirocrew`; it refuses to fall back to a global install that may
not understand the requested seed. A venv whose `kirocrew` the OS cannot exec (its
interpreter gone, no shebang, an interpreter without its execute bit) is the same
recorded provisioning refusal as a missing venv, so the unit is not restarted into it.
`pod down` removes that drop-in and reloads
systemd as part of its zero-residue guarantee. `MemoryMax`/`CPUQuota` cap a
runaway pod at 4G and 200% by default; `pod up <wt> --memory 16G --cpu 800%`
records `MEMORY=` / `CPU=` in the pod's env file and the drop-in carries them for
that pod alone. Memory is capped at 80% of host RAM (the agents slice ceiling) and
CPU at the host CPU count. `pod restart <wt>` stops the unit, keeps the HOME, and
starts it again with the current drop-in, so a new ceiling applies without
reclaiming anything. It refuses before the stop when the pinned checkout has no
runnable venv `kirocrew`, and `--memory` / `--cpu` are recorded only once the pod
is stopped, so a refused restart changes nothing. On Windows `pod restart` refuses before stopping anything,
because the Windows start will not boot over the home and run record its stop keeps.
`Restart=on-failure` self-heals.

The unit has **no `ExecStopPost` teardown hook**, on purpose. systemd runs
`ExecStopPost` *before* the final kill of the unit's cgroup, so a hook that
deleted the pod's HOME raced the pod's own surviving subprocesses — they
recreated the directory by reopening their audit log in append mode — and it also
fired on the stop half of a `Restart=`, bringing the pod back on a home stripped
of its sessions and config. So `kirocrew pod down` owns reclamation on every
platform: it stops the service, waits for the unit's cgroup to drain, deletes the
HOME through `runtime.cleanup_home` (defined in `runtime_home`; it re-validates the name and refuses
`..`/absolute/empty, since teardown safety must not rely on systemd `%i`
semantics), then VERIFIES the directory is gone and fails loudly if it is not.
The trade is that a pod which goes away without a `down` — a crash, a raw
`systemctl --user stop`, a reboot — leaves its HOME behind; `pod ls` reports
those with their age, `pod down <wt>` reclaims one, and `pod prune` reclaims
them in bulk — by default only HOMEs whose last activity is older than 3 days
(`--all` sweeps every age; each delete still routes through the same
stop-drain-verify path `down` uses, with liveness re-checked per name).

On Linux nothing per pod says a name is installed (the unit is a machine-wide
template), and a gateway started outside the unit serves with no unit at all. So
for a name systemd is not running, `pod ls` and `pod prune` list its HOME as an
orphan, and `pod down` (the delete `pod prune` uses too) removes it, only when the
pod's own evidence (`home_liveness`) shows nothing using it: no gateway holds its
`gateway.lock`, and no readable process has its working directory or an open
file under it. A lock that cannot be probed counts as in use. A `systemctl stop`
that fails on a unit systemd was not running (it answers `Unit … not loaded` when
there is no template to load the instance from) then just means there is nothing
to stop. A HOME still in use is not listed, and `pod down` refuses and names why.
The text `pod ls` also asks the unit state of each listed HOME named like a pod (a
directory with another name has no unit and stays listed as an orphan): one whose
unit is not `inactive` or `failed` (`activating` in its `Restart=` backoff) is
printed apart, as a unit systemd still holds, with no reclaim line; one whose state
cannot be read is printed in a section of its own, also with no reclaim line. The
`--json` documents do not ask the unit state, so `--orphans` still lists such a
HOME with `unused` `true`.
macOS and Windows have no `/proc`, so there the `gateway.lock` probe alone decides: a
HOME whose lock is held is not listed, and `pod down` refuses to delete one whose lock
is still held once the pod's own service is gone (it asks again for up to 15 s on
macOS and 3 s on Windows, since the pod's own lock can clear a moment late). On Linux a process table that cannot be listed
counts as in use too, so no HOME is deleted on a scan that did not happen.
`pod ls --json --orphans` prints `{pods, orphans}` for a program: `pods` is the bare
`--json` array, unchanged, and `orphans` lists every HOME left behind, the in-use ones
too, each with its `age` in seconds (`null` when it cannot be statted) and `unused`,
`true` for the ones `pod ls` lists and `pod prune` reclaims. Every `pod ls --json` row
names `provisioned`, `{venv, dist}` for the checkout the pod's env file pins (the
`has_venv` / `has_dist` checks `pod up` makes) or `null` when no readable pin names a
directory, and `--usage` adds `usage` to each row: on Linux the unit's
`memory_current`, `memory_max`, `cpu_usage_nsec`, `tasks_current` and `invocation_id`
from one `systemctl --user show`, and `null` on macOS, Windows and for a detached pod, for a pod the query
printed nothing for, or when the query fails. Without `--usage` nothing is asked.
An app backend asks the same two checks of any checkout it names, a worktree no pod pins
included, through the backend SDK's `checkout_has_venv` and `checkout_has_dist`
(App Kit seam level 100), in its own process.

`pod down --json` prints one `{name, outcome, pin, checkout, was_up, had_home, refused,
error}` object for a program that acts after the stop, and nothing else on stdout (the
teardown's own diagnostics go to stderr). `outcome` is `stopped` (it ran;
now stopped, its HOME verified gone, its pin cleared), `reclaimed` (nothing ran; the HOME
it left, if any, verified gone and the pin cleared), `handed_over` (a new pod claimed the
name mid-teardown, so its state was left alone) or `failed` (a guard refused, `refused`
naming `expect_checkout` or `expect_missing`, or the stop did not complete; the env file
is kept). Exit 0 means `stopped` or `reclaimed` and nothing else: `failed` and
`handed_over` exit 1 with the object on stdout, a refusal before the pod is judged exits 1
with no object, and a usage error exits 2. On Linux a failed stop of a name that was not
running and left no HOME is `failed` in JSON, while the text form still prints "nothing
to stop" and exits 0. `--expect-missing` (with `--expect-checkout PATH` only) also
refuses while anything, a link included, is at PATH, judged under the same lock after
the pin compare and before anything is stopped.

### Unit self-heal

The unit template is written once by `pod install`, so a machine keeps whatever it
installed. On `pod up`, the pod CLI re-renders it when the installed unit is one this
build will not boot:

1. Detects a stale unit via `unit.unit_is_current(cfg)`, which fails on any of three
   triggers:
   - the baked `ExecStart` binary no longer exists — `unit.unit_exec_ok(cfg)` reads the
     unit file and checks `os.access(exe, os.X_OK)` on the baked path (typically the
     worktree it resolved into was pruned)
   - the unit carries a directive this build refuses (`unit._REMOVED_DIRECTIVES`:
     `ExecStopPost=`, see the teardown paragraph above)
   - the unit lacks a directive this build requires (`unit._REQUIRED_DIRECTIVES`:
     `RestartPreventExitStatus=`, which makes a boot refusal terminal, `LimitCORE=`,
     which keeps a crashed pod from waiting minutes on its core file,
     `TimeoutStopSec=`, which bounds a stop; see [Stop timeout](#stop-timeout), and
     `SyslogLevelPrefix=`, which stops a logged line that starts with `<N>` from
     setting its own journal priority)
2. Re-renders the unit with a currently-valid binary (`unit.install_unit(cfg)`)
3. Runs `daemon-reload`
4. Audits the self-heal event
5. Proceeds to start the pod normally

The first trigger prevents the permanent EXEC 203 failure loop that occurs when
worktrees are pruned after the unit was installed. The second is the upgrade path: a
unit carrying a teardown hook races the pod's own subprocesses and wipes the HOME on
the stop half of a `Restart=`, and would keep doing so until someone reinstalled by
hand.

### Stop timeout

`systemctl --user stop` returns when the stop job ends, so every wait above it must
outlast what systemd may take. The unit sets `TimeoutStopSec` to
`pod.config.POD_STOP_TIMEOUT_SECS`, the live gateway unit's shutdown budget
(`gateway_shutdown_budget.TOTAL_SHUTDOWN_BUDGET_SECS`). systemd allows that long for
SIGTERM and again for the SIGKILL after it, so `halt_pod` and `stop_pod` wait
`SYSTEMCTL_STOP_WAIT_SECS` (twice that, plus a margin). A caller that runs
`kirocrew pod down` must also allow for the wait on the pod's lock while a `ctx.pods`
read or mint holds it (`pods_sdk.HOLD_BUDGET_SECS`), the unit refresh, the cgroup
drain and the CLI start; a shorter wait reports a pod that is still stopping as a
failed `pod down`. Before stopping, `halt_pod` and `stop_pod` re-render and reload a
stale installed unit even when no teardown hook is loaded, so required directives
such as `TimeoutStopSec=` apply to the stop, and refuse to stop if that refresh
fails.

### Port derivation and allocation

`port = base + (cksum(name) % 199) + 1` (base `7810` → `7811..8009`), unless a
`PORT=` is pinned in `~/.kiro/crew/pods/<name>.env`. `pod up` refuses if a derived
port ever resolves to the live port.

Derivation answers "which port does this name PREFER", and it is a **default hint,
not a contract**. Every reader (`pod url`, `pod ls`, `pod exec`, Dev Fleet) calls it
to agree without coordinating, but 199 slots means two names colliding is ordinary,
and the derived port can equally be held by something that is not a pod. It does NOT
check that the port is free.

Whether the port can be had is asked once, by `pod up`, and the answer is **recorded
as a `PORT=` claim on every allocation** — so after a pod's first `up` its port comes
from that claim rather than from the formula. The formula still picks the
first-preference port for any pod that has never come up, which is why the
degradation is graceful: derivation chooses, ownership is explicit, and readers
follow the claim.

- The pod is already running → nothing is allocated, and the port is re-resolved
  under the lock. Its port is busy because it owns it, and moving a live pod would
  strand every reader.
- A hand-pinned `PORT=` that is busy → refused loudly. A deliberate pin is never
  relocated automatically. A pin outside 1–65535 is refused by name.
- Otherwise the first port that is free, not the live plane, and **not claimed by
  another pod** is taken — walking from just above the preferred slot and wrapping,
  deterministically. It is recorded as `PORT=` plus `PORT_AUTO` (which marks the
  claim as machine-made, so it stays relocatable) and a move is reported on stderr.
- Nothing available → refused loudly, naming the band and the `PORT=` escape hatch.
  A pod that cannot get a port must not appear to start.

Reading other pods' recorded claims is what makes concurrent boots safe: a unit is
`Type=simple`, so `start_pod` returns *before* the gateway binds, and until then a
bind probe reports that port free. Claiming is serialized plane-wide (`pod up` holds
a plane lock across choose → start), and the claim is written before the start, so a
colliding name sees it immediately rather than after the bind.

**A collision that still happens is detected, not mistaken for health.** Allocation
prevents the ordinary cases above, but it cannot prevent all of them: two colliding
names started concurrently can still race inside the window between the service
manager accepting the start and the gateway binding. When that happens whoever binds
first wins and the loser's gateway exits "address already in use", its unit
crash-looping behind `Restart=on-failure`. So reachability on a port is never
evidence that THIS pod is up: `health` and the credential mint both go through
`port_owner`, and `pod status` / `pod ls` print `foreign (port held by another
instance)` when the port belongs to somebody else.

What `port_owner` proves is that the pod's gateway PID sidecar — written into the
isolated home only *after* the bind succeeds — agrees with the service manager's
current `MainPID`. Beside that sidecar the gateway writes its start-time identity in
its own `gateway-<port>.start` file (the pid file itself stays a bare pid, so every
shipped reader keeps parsing it), so a record left behind by a crash cannot attest
once that pid has been recycled onto an unrelated process; a record that cannot prove
its own freshness is refused, and the mint withholds the secret. A record carrying NO
start identity is refused the same way, but it is a different fault with a different
fix: a pod's gateway is its worktree's own venv binary, so a checkout that predates
the sidecar writes no identity and a restart adds none — the mint says so and points
at re-provisioning the worktree rather than at a restart. Listener attribution
(`lsof`) is corroboration on top: a *different* pid holding the `127.0.0.1`
listener is positive proof of a foreign responder and overrides the record, but an
absent, failed, or unattributable lookup is not evidence of anything and leaves the
record's verdict standing. That last case is the norm, not an edge: a minimal Linux
host may ship no `lsof` at all, and an unprivileged caller — which is how `pod api`
runs — cannot see a socket held by a gateway the user's service manager started. `pod up` names the conflict and points at `PORT=` rather than blaming the
worktree build, and pinning a colliding pod's own `PORT=` remains the manual way out.

## Configuration (`PodConfig` plus CLI and service-manager overrides)

| env | default | meaning |
|---|---|---|
| `KIROCREW_POD_REPO` | invoking cwd | repo git is queried from to resolve worktree names |
| `KIROCREW_POD_WORKTREES_ROOT` | (unset) | optional `name→path` fallback root (hermetic planes) |
| `KIROCREW_POD_ROOT` | `~/.kirocrew-pods` | isolated pod HOMEs (reclaimed by `pod down`) |
| `KIROCREW_POD_ENV_DIR` | `~/.kiro/crew/pods` | per-pod `CHECKOUT=`/`PORT=`/`SEED=` files |
| `KIROCREW_POD_ARTIFACTS_DIR` | `<pod root>/.e2e-artifacts` | pod run logs and screenshots |
| `KIROCREW_POD_BASE_PORT` | `7810` | port derivation base; a value outside 1–65336 (so the band BASE+1..BASE+199 stays bindable) logs a warning and uses the default |
| `KIROCREW_POD_LIVE_PORT` | `5476` | the port a pod must never bind; a value that is not a port in 1–65535 logs a warning and uses the default |
| `KIROCREW_POD_UNIT_PREFIX` | `kirocrew-pod` | service-manager unit/task prefix |
| `KIROCREW_POD_BACKEND` | `auto` | Linux only: `auto` runs pods as detached processes when the host was not booted with systemd and as `systemd --user` units otherwise; `systemd` keeps the systemd backend on any host (see [Linux without systemd](#linux-without-systemd-detached)); any other value logs a warning and reads as `auto` |
| `KIROCREW_POD_PATH` | `~/.local/bin`, the user tool-manager bins the host gateway also searches (`env._EXTRA_PATH_DIRS`: mise shims, `~/.volta/bin`, `/opt/homebrew/bin`, ...), then `/usr/local/bin:/usr/bin:/bin` | `PATH` handed to the booted gateway; pinned into the template at `pod install`, so re-run it after an upgrade to pick up a new default |
| `KIROCREW_POD_HEALTH_SECS` | `90` | `pod up` readiness budget: the pod must be serving AND have published a fresh internal-API credential within it. Once ready, a pod `up` or `restart` started also waits, in the same budget, for the mint's ownership proof, which reads the gateway's pid record (under `--no-token` too: the agent pod surface runs both and mints right after); when the budget is spent first, the pod still comes up and the mint says why ownership is unproven. A pod still serving with no credential when it runs out fails with the same advice to raise the budget as a slow boot. `--wait-secs` wins and the result is clamped to 5–3600 seconds |
| `KIROCREW_POD_BIN` | (auto) | binary baked into the Linux template unit; `pod up` replaces it with the worktree binary through a per-instance drop-in |
| `KIROCREW_POD_KIRO_BIN` | (unset) | agent backend pinned into the service definition as `KIROCREW_KIRO_BIN` |
| `KIROCREW_POD_KAS_ENGINE_DIR` | (unset) | KAS engine root pinned into the service definition as `KIROCREW_BUNDLED_KAS_DIR`; the offline seam for KAS chats (`kiro_crew.testing.fake_kas_engine`) |
| `KIROCREW_HOME` | `~/.kiro/crew` | the CLI's data home; set to another folder, it is pinned into the pod's service definition each time the CLI starts the pod (`pod up` of a stopped pod, `pod restart`; on Linux in the pod's drop-in, never the shared template), so the boot's own data-home work and audit rows land there. `pod up` of a running pod leaves it as it was started. A CLI run inside a pod (`KIROCREW_POD=1`) does not pin it, because that home is the pod's own throwaway one. The pod's gateway still gets its own home (`runtime.build_pod_env`) |

The `KIROCREW_POD_ENV_DIR` folder is made owner-only
(`PodConfig.make_owner_only_pods_dir`, `restrict_dir_to_owner`) before the env
file or the Windows wrapper is written into it, and a failed lock stops the write.
A relocated folder may sit on a volume that grants another account write access,
and a new Windows file takes its folder's inherited ACL, so without the lock that
account could edit `APPROVAL` or `CHECKOUT` in the env file, or the `.cmd` and
`.xml` the scheduled task runs. A pod folder shared on purpose with another
account is not supported.

Overriding the prefix + roots + base port yields a fully **hermetic pod plane**
that can't collide with a developer's live pods — used by the test suite.

`KIROCREW_POD_KIRO_BIN` is the offline seam. A booted pod starts from the service
manager's clean environment, so nothing the caller exports reaches its gateway —
including `KIROCREW_KIRO_BIN`, the pin `kiro_cli.py` reads to override the agent
binary. Without a plane-level knob there was no way to give a pod the packaged
fake ACP backend, so an agent turn inside a pod needed a real signed-in
`kiro-cli` and could not run on an offline CI runner. Set it to
`kiro_crew.testing.fake_acp_backend`'s file and both backends pin it: the systemd
unit gets an `Environment=` line, the launchd plist an `EnvironmentVariables`
entry, from the one `environment_vars` selection. Unset, nothing is emitted and a
pod resolves the host's real `kiro-cli` exactly as before.

`KIROCREW_POD_KAS_ENGINE_DIR` covers every pod on the plane and is fixed at
`pod install`. For ONE pod, write a fake engine root with `python -m
kiro_crew.testing.fake_kas_engine DIR` and use `kirocrew pod up <wt> --env
KIROCREW_BUNDLED_KAS_DIR=<the printed path>` (or the `pod_up` tool's `env` field).
Only the keys in `env_overrides.ALLOWED_KEYS` are accepted, and each names a test
seam, never a secret. A root the pod's gateway would not run is refused: the
pod checkout's own interpreter is asked which engine its resolver picks with the
pod's home and that root set, so a root with no complete engine for the
checkout's pin, or one shadowed by an engine already in the package or the pod
home, fails `up` before anything changes (asked with the service's engine pins,
not the caller shell's). `up` and `exec` read the pins the service manager sets
(`pod/manager_env.py`): `systemctl --user show-environment` and the pod unit's
`Environment=` and `UnsetEnvironment=` with its drop-ins, or `launchctl getenv` on macOS
(the caller's launchd domain). `exec` takes engine pins from the loaded unit or the
installed plist's `EnvironmentVariables`, even if the current shell selects a different
plane engine root. `up` reloads a stale unit before it reads it. If the definition is unavailable, `exec` uses the plane settings as
`up` does. A unit's
`EnvironmentFile=` and the Windows task's registry environment are not read. A recorded root that stops resolving later refuses the
boot instead of starting the real engine; clear it with a `pod up` without that
`--env`.
`KIROCREW_KIRO_BIN` is refused with that migration: no chat runs kiro-cli, so a
fake launcher would never start. The value lands in the pod's env file and is
applied after the env scrub at boot. Each `pod up` replaces the overrides, so an
`up` without `--env` clears them, a retired `KIROCREW_KIRO_BIN` line included;
`pod restart` keeps them, and a boot names a retired line it ignores.

## Safety

- A pod runs its own `KIROCREW_HOME` and binds `127.0.0.1` only; it never touches
  the shared `~/.kiro/crew` data and refuses the live port.
- Every pod's `config.json` forces `enabled=false` on the tunnel and on every
  channel that carries a config-level enable (`runtime.SEED_DISABLED_SECTIONS`),
  and `relay_enabled=false` on the tunnel, so a pod never dials the Kiro relay,
  and the booted env scrubs `SLACK_*`, `WECOM_*`, `MICROSOFT_APP_*`, `FEISHU_*`, the loader's
  credential keys and non-AWS names ending in `_TOKEN`, `_API_KEY`, `_SECRET`, `_PASSWORD` or
  `_PAT` (bar two entries a pod keeps: `KIRO_API_KEY`, the pod agent's model credential, and
  `KIROCREW_OWNER_ID`, the dashboard owner's ID, which is not a messaging credential), so a pod can
  never grab a live messaging identity — not even a
  seeded one, which is the point: `--seed ~/.kiro/crew` clones the real config.
  It also drops every inherited temp or scratch variable (`TMPDIR`, `TMP`, `TEMP`,
  `KIROCREW_SCRATCH`, `KIRO_CHAT_LOG_FILE`) that points under the caller's scratch
  root: in an agent session those name its scratch, which the sandbox masks, so a
  `pod exec` child (`eval` builds its workspace there) would hand its agent a
  directory that does not exist. A temp dir outside that root is kept.
  Pod HOME is `0700`; `config.json` is `0600`. Where the config content check
  applies, the seed and restart step endorses the floored config in the pod's own
  data home, so a restart is not shown as an outside edit; a raw edit made in the
  pod home stays pending, and both the file and the copy the pod loads carry the floor.
- A seeded config loses `dashboard.instance_label`, so a pod's tab and its
  session transfers never name it as the gateway it was cloned from.
- No host sign-in is copied into a pod. Its OS home (`<pod home>/os-home`, the
  `KIROCREW_OS_HOME` its MCP OAuth grants resolve under) starts with an empty
  `.aws/sso/cache` and nothing else. An earlier release copied the host's
  kiro-cli identity store there at every boot. The next boot that runs this
  change deletes that copy. On Linux the boot runs from the pod's pinned
  checkout; on macOS and Windows it runs the `kirocrew` the service starts
  (the one on `PATH`). So upgrade both, then `pod restart` on Linux and
  macOS, or on Windows, where `pod restart` is not available, `pod down` then
  `pod up`, which replaces the whole home. `pod prune` removes an orphaned
  home whole.

## Platform

Four backends, one platform-neutral core. Name validation, port derivation and
allocation, checkout resolution and pinning, env scrubbing, seeding, token
minting, `boot` and the `cleanup_home` teardown check are shared; only the
service-manager mechanics differ.

| | Linux | macOS | Windows | Linux, no systemd (detached) |
|---|---|---|---|---|
| Manager | `systemd --user` | `launchd` | Task Scheduler (`schtasks.exe`) | none: a detached process and its run record |
| Definition | one template unit + per-pod drop-in | one plist per pod | one task per pod + a generated `.cmd` wrapper | one run record per pod |
| Elevation | none | none | none | none |
| Logs | `journalctl --user` | files | files | boot files + the gateway's own rotated `gateway.log` |
| Restart on crash | `Restart=on-failure` | `KeepAlive` | **none** | **none** |
| Memory / CPU ceiling | `MemoryMax` + `CPUQuota` (cgroup), per pod via `--memory` / `--cpu` | **not enforced** (recorded) | memory + process cap (Job object, from `resource_limits`; `--memory` recorded, not enforced); **no CPU cap** | **not enforced** (recorded): no memory, CPU or task cap |
| `pod api` / `pod token` | yes | yes | `token` yes, `api` **no** (needs an AF_UNIX dashboard socket) | yes |

Every backend keeps earlier starts' output: launchd and the Windows wrapper
append each boot to the same `pod.out.log` / `pod.err.log`, and the user journal
keeps the unit's past runs. Windows reads those byte logs as UTF-8 with
replacement, independent of the process locale, matching the pod's Python
output. So a failed `pod up` marks where this start begins (the files' sizes, or
the time for `journalctl --since`) before it starts the pod, and shows only what
this start wrote. An earlier start's `FATAL` stays in `pod logs`, not in this
start's failure report.

On a host with none of the four — any platform other than Linux, macOS and
Windows — the verbs that touch a service manager **refuse with a single
actionable line** and exit 1. They never raise a traceback, and `pod install`
writes **no** definition when the host cannot load it.

The gate is `runtime.require_backend()`, which dispatches to
`launchd.require_backend()` on darwin, `windows.require_backend()` on win32,
`detached.require_backend()` where `detached.selected()` says so, and
`require_systemd()` everywhere else. `pod url` is pure port arithmetic and works
anywhere; `pod up` / `provision` fail earlier on their own preconditions
(worktree resolution, venv/dist) before reaching the service manager.

### Linux without systemd (detached)

A container whose PID 1 is not systemd (a plain Docker container, a hosted development
container) has no user manager and no way to start one, so a pod there cannot be a unit.
`kiro_crew.pod.detached` runs it as a detached process instead.

**Selection.** A Linux host takes `detached` exactly when it was not booted with
systemd (`/run/systemd/system` is not a directory, the `sd_booted(3)` test). That is a
fact of the boot, so a host whose user manager is merely down (linger off, a session
that ended) keeps the systemd backend and its refusal, and never loses its ceilings
silently; a host booted with systemd but with no per-user manager (Amazon Linux 2)
keeps today's refusal too. Nothing selects detached pods on a host booted with
systemd, so no host carries pods of both kinds. `KIROCREW_POD_BACKEND=systemd` keeps
even a host not booted with systemd on the systemd backend and its refusal; the test
suite's floor pins it. `kirocrew doctor` reports the detached backend's own gate where
it is selected, before any systemd probe. A `pod up` of a checkout older than detached
pods is refused before anything is pinned, claimed or built.

**Start.** A checkout without `src/kiro_crew/pod/detached.py` predates this backend and
is refused before anything is stopped or started (`detached.DETACHED_BOOT_FILE`): its
boot would not wait for the start gate below, and its gateway would keep an unreaped
predecessor's pid record, so the host could neither stop nor attest it. `pod up` runs the
checkout's own `.venv/bin/kirocrew pod _run <name>`, the
command the systemd drop-in runs, in a session of its own (no controlling terminal, so
no SIGHUP), stdin on `/dev/null`, with the login variables a user manager gives a
service (`HOME`, `USER`, `LOGNAME`, `SHELL`, `LANG`, `LC_*`, `TZ`,
`XDG_RUNTIME_DIR`), the pod plane (`config.environment_vars`), `PATH` from
`KIROCREW_POD_PATH` and `KIROCREW_POD_RUN_ID`, the pod's name and a random part
(`<name>:<hex>`), so a record filed under one name never names another pod's run. Nothing else of the caller's
shell reaches the pod, as under systemd. `boot` copies the run id into the gateway's
exec environment and `exec`s it, so the started pid is the gateway's pid. While the
child is still `pod up`'s unreaped child, `pod up` writes
`<pods dir>/<prefix>.<name>.run` (owner-only, no-follow): the pod's name, pid, start
id, incarnation (start ticks plus the kernel boot id) and run id. A record that cannot
be written stops the child again. The child waits on a pipe (`KIROCREW_POD_START_GATE`)
for one byte `pod up` writes once the record is on disk, so a `pod up` that ends before
then (killed, timed out) leaves no pod running without a record. Both boot logs are
opened without waiting for a reader, relative to the pinned artifact directory (a link
there refuses), and one that is not a regular file refuses the start. The pods directory is `KIROCREW_POD_ENV_DIR`, by default
`~/.kiro/crew/pods` under the account's home whatever `KIROCREW_HOME` names, so a host
gateway with its own data home still keeps its pods' run records, env files and locks
there.

**Locks.** Every verb that changes a pod, on every backend, holds the name's lock file
`<pods dir>/<prefix>@<name>.lock` (`runtime.pod_name_mutex`), and `pod down` takes it for a
name that never had a pod too. The lock file is never deleted, on purpose: unlinking a
lock another process is opening lets two transactions hold two different files under
one name. So the pods directory keeps one empty lock per name ever used, plus
`<prefix>@@plane.lock` and `<name>.provision.lock`. A read-only verb (`pod status`,
`pod ls`, `pod logs`) takes none.

**Identity.** `is_active`, `main_pid` and `unit_state` believe the record only while
the incarnation matches, the process is no zombie, and `/proc/<pid>/environ` carries
the run id. A recycled pid fails the first check and a record edited to name another
process the last; a record that names another pod, or cannot be read, raises
`PodError`, never "down". A record whose
process is gone reads `failed` (restarts 0): the pod went away without a `down`.
`pod host sign-in`'s check that the peer is the pod's main process reads this verified
pid, so it holds as written.

**Stop.** SIGTERM to the verified gateway through a pidfd
(`platform_compat.signal_pid_pinned`), `POD_STOP_TIMEOUT_SECS` (the unit's
`TimeoutStopSec`) for it to end, then SIGKILL. Then every live process whose exec
environment carries the run id gets SIGTERM and, after 3 s, SIGKILL: that set stands
in for the unit's cgroup, and holds a descendant that started a session of its own.
A process whose environment this user cannot read (one that made itself non-dumpable,
such as the browser daemon) and whose command line names a path in the pod's HOME is
not signalled: it is reported, and `pod down` keeps the record until it is gone.
A process that exec'd with a clean environment is not in it, so `pod down` deletes
the HOME only once `home_liveness` sees nothing using it (the gateway lock, or a
process with its cwd or an open file there), waited for over `DRAIN_TIMEOUT_SECS`;
then it verifies the HOME is gone and removes the record. `pod restart` stops, keeps
the HOME and starts again. A stale record (the container restarted, the pod crashed)
is swept the same way at the next `up` or `down`.

**Lifetimes.** The CLI that started a pod exiting leaves it running, reparented. The
gateway that ran `kirocrew pod up` being killed leaves it running too, unless that
gateway runs in a systemd system unit whose stop kills its whole cgroup. A container
restart ends it with everything else; `pod ls` then lists its HOME as an orphan. A
crash or a kill leaves it down, as a systemd unit whose `Restart=` gives up reads
`failed`: `pod status` says `down`, `pod status --json` adds `"process": "died"`
(`"none"` for a pod that never started or was stopped by `pod down` or `pod restart`),
and the text form says the process died. `pod up` or `pod restart` starts it again with
its HOME kept, as `systemctl start` starts a failed unit; the stale record's sweep first
stops whatever of the crashed run is left. Only a boot that dies during `pod up`'s own
health wait makes `up` fail fast with the log, because that is the record `up` itself
wrote.

**Reaping.** A pod's processes are reparented to the container's PID 1, so only PID 1
can reap them. A container started on a plain command (`sleep infinity`, a shell) never
reaps, and each pod process that ends stays a zombie that holds its pid until the
container stops. Pods still work there: a zombie reads as exited everywhere a pod's
identity is checked, including the gateway pid record that proves which process holds
the pod's port. Start such a container with an init (`docker run --init`) so the
zombies are collected.

**Logs.** The boot writes `pod.out.log` / `pod.err.log` under the pod's artifacts
directory, each moved to `.1` at the next start once over 1 MiB. Before the exec,
`boot` points the gateway's stdout and stderr at `<pod home>/gateway.log`, which the
gateway rotates itself (`cli_logging`): at each boot it moves the previous boot's
`gateway.log` to `gateway.log.prev` (older boots go to `logs/gateway-boots/`), so after a
`pod restart` the earlier gateway output is `gateway.log.prev`, and while it runs it rolls
the live file over at 2 MiB, three backups.
`pod logs` and a failed `pod up` read the boot files and `gateway.log`, each opened
without following a link and read from at most its last 256 KiB. `gateway.log` goes
with the HOME at `pod down`; the boot files stay.

**Not enforced.** There is no cgroup scope, so nothing bounds the pod tree's memory,
CPU or task count, and nothing restarts it (the launchd section says why an rlimit is
not that ceiling). `MEMORY=` / `CPU=` are still validated and recorded. Every
`pod up` and `pod restart` prints `pod: note: pods here run as detached processes, not
systemd units: memory, CPU and task limits are not enforced, and a pod that crashes
stays down until `kirocrew pod up` or `kirocrew pod restart`.` on stderr, and
`pod status --json` and each `pod ls --json` row add `"backend": "detached"` and
`"not_enforced": ["memory", "cpu", "tasks", "restart"]`, beside `sign_in`; the other
backends' documents carry neither key.

**Refused.** A kernel without pidfd (before 5.3) refuses with `PodBackendAbsent`: a pod
that cannot be stopped by identity is not started. Inside Kiro Crew's sandbox, `pod up`
and `pod restart` refuse, because the pod would inherit the sandbox and no service
manager can start it outside. Every identity read refuses there too (`is_active`,
`main_pid`, `active_names`, and so `pod status`, `pod ls` and `pod down`): the sandbox is
a user namespace of its own, and the kernel lets a process read another's
`/proc/<pid>/environ` only from the same user namespace or an ancestor, so the run id
cannot be read and "not running" would be a guess that lets `pod down` drop a live pod's
record. `unit_state` reads `unknown`; `pod logs` reads files and works. Run those verbs
from a host shell. An app's pod calls go through `ctx.pods.cli` (App Kit level 107,
`apps/pods_cli.py`), which runs them in the gateway, outside the sandbox, for a fixed
grammar. `pod install` writes nothing.

### Windows (Task Scheduler)

A pod is per-user, disposable, and must never need administrator rights.
`sc.exe create` needs `SeCreateServiceNamePrivilege` and installs a machine-wide
LocalSystem service, so it fails that on both counts. `schtasks.exe` creates a
task as the calling user with no elevation. Task Scheduler keeps one folder tree
per machine, so each pod's task goes in a folder named by the user's SID
(`\KiroCrew\pods\<SID>`), which is the same shape as `systemd --user` and
launchd's `gui/<uid>`. So the Windows backend is Task Scheduler, and
`kiro_crew.pod.windows` states the five consequences:

- **No task-level env vars.** A task carries one command line and the user's
  profile environment, so the pod plane the CLI resolved would be lost. The
  task's action is therefore a generated `.cmd` under `KIROCREW_POD_ENV_DIR`
  that sets the plane from the same `config.environment_vars` selection the other
  two backends serialise, then re-enters `kirocrew pod _run <name>`. Boot logic
  stays in Python; the wrapper is data. A pod-plane path containing a double
  quote or a newline is refused at `pod up`, because cmd.exe cannot express it.
  The task runs in the user's logon session, so a task that ran the `.cmd`
  itself would show a console window for as long as the pod runs, and closing
  that window would end the gateway. The action is therefore `pythonw.exe`
  beside the interpreter that ran `pod up`, which has no console and starts the
  wrapper through the system `cmd.exe` with `CREATE_NO_WINDOW`. The boot and
  the gateway inherit that hidden console, and the wrapper's redirections still
  fill the pod's log files. With no `pythonw.exe` there, or a `%` in its path
  or in `cmd.exe`'s (Task Scheduler expands `%NAME%` in an action and has no
  escape for it), the action is the wrapper, as before, and `pod up` logs a
  warning that the pod shows a window.
  The task is registered from a definition (`schtasks /Create /XML`), because
  only a definition can set its priority: 5, normal. Task Scheduler's default,
  7, is below normal with low I/O and memory priority, and every pod process
  inherits it, so while other programs keep the CPUs busy the boot barely runs
  and `pod up` runs out its readiness budget. The definition also turns both
  battery conditions off: by default Task Scheduler does not start a task on
  battery power and ends it when the power is unplugged, and a systemd or
  launchd pod does neither.
- **No restart policy.** A crashed pod stays down, which removes launchd's
  restart-loop hazard entirely (a terminal refusal keeps its honest exit code —
  no exit-0 translation) but means the crash signal has to be recorded: the
  `pod _run` producer writes the boot's exit code to `<prefix>.<name>.winresult`
  on every exit of a claimed boot (the wrapper writes no sidecar), and
  `unit_state` reports `failed` when that code is non-zero and the supervised
  process is gone.
- **No PID from the service manager, and no `exec`.** `schtasks /Query` reports
  no pid at any verbosity, and CPython's `os.execve` on Windows spawns a new
  process and terminates the caller — which would change the pid and orphan the
  gateway while Task Scheduler reported the task finished. So `boot` supervises
  the gateway as the wrapper's child, records its pid plus its creation-time
  identity in `<prefix>.<name>.winpid`, and waits. That restores the invariant
  `port_owner` rests on: the recorded pid IS the process that bound the port.
  It stays an independent fact from the gateway's own PID sidecar (different
  file, different directory, different writer). A record that cannot be read
  (another program holds it without read sharing), is empty (a rewrite in
  progress) or names no live gateway reads as no process, but it may still be a
  running pod's, so `pod up` refuses while any record is present, before it
  chooses a port; `start` would refuse that pod anyway. The refusal names the
  record and the port: retry while the pod still answers there, retire it when
  nothing does.
- **Restart adoption and reclamation use different evidence.** The supervisor
  keeps the gateway PID sidecar and handoff marker for restart visibility. While
  it waits for a restart successor, the pid record still names the gateway that
  exited, so `is_active`, `unit_state` and `active_names` read the pod as running
  while a handoff marker younger than the adoption window plus 5 s exists and the
  run's supervisor is still that process. The supervisor retracts the marker when
  it stops waiting, before it drains its Job; a marker another program holds open
  so that it cannot be deleted has its time set to the epoch instead. A marker
  older than that bound, or one whose supervisor is gone, reads as stopped, and
  `main_pid` names no process until the successor is adopted. Stop does not use
  their absence, expiry or polling history as proof of writer death.
  Before scheduling, the CLI reserves a unique run in `<prefix>.<name>.winrun`.
  The supervisor claims it once, attaches a mandatory owner-only lifetime Job to
  its suspended child, and publishes the plane, name, generation, publisher and
  initial-process identities before resume. All ordinary restart descendants
  remain in this Job even when an intermediary exits between observations.
  Stop opens the existing Job before `/End`, pins the publisher by exact identity,
  retires it, and requires a successful kernel zero count before task deletion.
  A durable drain receipt survives cleanup failures and is removed only after
  all HOME cleanup sweeps and handoff/PID/result sidecar deletions succeed. A
  sidecar deletion failure reports failure and retains the same-generation receipt,
  so another `pod down` can finish without reopening a vanished Job. A
  missing/unreadable descriptor, incomplete
  publication or an inaccessible Job refuses rather than fabricating an empty
  replacement. Old uncontained pods require verified retirement before another
  start; merely updating their task definition does not establish containment.
- **`schtasks` output is localized, so this backend never parses it.** Both the
  CSV headers and the `Status` values are translated on a non-English Windows, so
  a reader keyed on `Status == "Running"` would report every pod down on a German
  host — the fail-open direction, where teardown deletes a live pod's HOME.
  Liveness, the pid and the last result come from the two files above, and from
  the handoff marker during a restart.
  `schtasks` is used only where the **exit code** is the answer: `/Create`,
  `/Run`, `/End`, `/Delete`, and `/Query` as an existence probe.
- **No cgroups, so the ceiling is a Job object — and it IS enforced when it can be attached, and LOUD when it cannot.**  `supervise_gateway` creates the gateway `CREATE_SUSPENDED`, attaches a Job
  object through `sandbox.apply_windows_resource_ceiling` (the same seam and the
  same `resource_limits` config the agent-subprocess path uses), then resumes it.
  The suspended handshake is what makes it airtight: job membership covers a
  member's future descendants but not ones it already spawned, and a suspended
  child has executed no instructions. Two honest gaps: the process row is looser
  than the cgroup row (`ActiveProcessLimit` counts processes, `TasksMax` counts
  threads), and there is no CPU row, so this is a fork-bomb and memory ceiling
  rather than parity with `MemoryMax` plus `CPUQuota`. A ceiling that cannot be
  installed logs a SECURITY warning and does not fail the boot, matching how an
  unavailable cgroup scope is handled. macOS still has no ceiling at all.
- **No `dir_fd`, so `--seed` is witnessed rather than descriptor-pinned.** The
  Linux and macOS seed copies every fixture entry through a held pod-home
  descriptor, which Windows cannot do at all: `os.open` and `os.mkdir` accept no
  `dir_fd` there, so `pinned_fs.supports_pinned_tree_walk()` is False and a
  destination cannot be addressed relative to a descriptor. `_seed_home_windows`
  is the branch that runs instead, and its guarantee is narrower and stated:
  every component of the home and its ancestors is screened with
  `pinned_fs.is_reparse_point` (which catches a junction, where `os.path.islink`
  does not) before anything is written, the home is created by that call, and a
  handle plus a `pinned_fs.fd_real_path` witness — `GetFinalPathNameByHandleW`,
  the kernel's own name for the inode already open — is taken on it. Each fixture
  file is copied from a pinned source descriptor (`copy_file_pinned`'s `src_fd`
  form, the only pinned source form on this platform) into an
  `O_CREAT | O_EXCL` destination under that witnessed home, so the branch can
  only add entries it created and can never overwrite one. The witness is re-read
  before the completion manifest is published, so a home that changed identity
  mid-seed is refused rather than booted, and the manifest stays the last write.
  The home handle comes from `platform_compat.pin_directory`, which opens it
  through `CreateFileW` without `FILE_SHARE_DELETE`: while the seed runs, the
  home and every directory above it can be neither renamed nor deleted, so an
  ancestor swap is refused by the kernel rather than detected afterwards.
  **Residual, stated rather than claimed closed:** the home's CONTENTS are still
  reached by name under that pinned handle, so a process running as this same
  user could plant a reparse point at a not-yet-written child name; `O_EXCL`
  refuses a planted leaf and the subdirectory screen covers the two directories
  the seed creates, but Windows offers no `dir_fd` to close the rest of that
  window. A pod home lives under a plane root only this user can write, so that
  residual is the same trust domain the OS already grants that user, and the
  same operational-isolation boundary this document records above. Every OTHER
  host without a pinned tree walk keeps the outright refusal; the relaxation is
  win32-only by construction.

`require_backend()` on Windows has three stages: this is win32, `schtasks.exe`
resolves through `platform_compat.trusted_system_bin`, and **the current user can
really create a task**. The third is a create-and-delete probe of a throwaway
task rather than an inspection, because there is nothing to inspect — Group
Policy, a disabled `Schedule` service and a principal without `TASK_CREATE` all
refuse invisibly from the client side, and without the probe each surfaces as a
failed `pod up` blaming the worktree build. The probe result is cached per
process, since the gate sits on the chokepoint every `schtasks` call funnels
through. At a verb's gate, `runtime.require_backend()` turns a probe call Task
Scheduler does not answer within its budget into a `PodError`, never
`PodBackendAbsent`, because no answer is no proof of none; a refused delete of
the throwaway task does not fail the gate but logs a warning naming the task
left behind.

Teardown is `stop`'s job here as on the other two. A separate mandatory lifetime
Job supplies the whole-run proof, independent of the optional resource-ceiling
Job and its existing settings. The kernel preserves descendant membership across
parent exit. The controller retires the exact publisher before spending the
zero-count proof, so asynchronous `/End` and disappearing handoff records cannot
release HOME reclamation early. This is operational containment of ordinary
process descendants, not isolation from arbitrary same-user external launch brokers.

`pod api` does not work on Windows, and that is a fail-closed refusal rather than
a gap in this backend: the authenticated request travels over the pod's private
AF_UNIX dashboard socket with no TCP fallback (see above for why), and CPython on
Windows has no `AF_UNIX`. A missing socket refuses through the envelope
(`status: 0`, `ok: false`) before minting, so no credential is ever paid for.
`pod token`, `up`, `down`, `ls`, `status`, `url`, `logs`, `prune`, `provision`
and `scenarios` all work.

The per-pod `.cmd` wrapper is written in the console's OEM code page, because
that is what `cmd.exe` reads a batch file with (never UTF-8), and the encode is
strict: a plane path with a character that page cannot represent is refused at
`pod up` with the offending text named, rather than handed to `cmd.exe` as
different bytes. Keep `KIROCREW_HOME` and the `KIROCREW_POD_*` roots on paths
the console code page can spell.

The backend is exercised on a real windows-latest runner by the CI job **Pod
Boot Canary (Windows)** (`test/test_pod_windows_boot.py`), which proves task
creation is permitted for the runner's user, round-trips a trivial task through
create, run and delete, then registers a real task on a per-run plane, boots the
pod, mints `pod token` against it, and asserts `pod down` leaves no task, home
or env file behind. The module is opt-in: it skips unless
`KIROCREW_E2E_POD_WINDOWS=1` is set, because a bare `pytest` on a developer's
Windows box must not register scheduled tasks. It is also one of the two entries
on the root `conftest.py` host-service allowlist (defined in
`test/conftest_floor_services.py`), whose guard otherwise refuses
any test that spawns `kirocrew pod up`, `down`, `install`, `prune` or `restart`
as a child process, or `schtasks` with a `/Create`, `/Delete`, `/Run`, `/End` or
`/Change` switch.

### Retiring a legacy Windows pod

A pod started by a build without the lifetime-Job protocol has no `.winrun`
proof. Updating the build cannot retroactively contain that process tree.
`pod down` and a new `pod up` deliberately refuse its remaining task, HOME or
sidecars. This also applies to an unresolved reservation after an uncertain
`/Run`, or when startup cancellation could not be persisted.

A scheduled boot claims its reservation as the producer's first act, before the
checkout, venv and dist checks, so the record names the `pod _run` process (pid
plus creation time). A refusal then ends with that producer writing `.winresult`
and a `finished` receipt; `pod down` retires the generation once the kernel
reports that exact process gone, and `pod up` admits a fresh generation. A
producer still provisioning (`preparing`) is waited for, never killed; one that
has already published its `finished` receipt is given the stop budget to exit
on its own, because the receipt is its last write to the record but the boot's
failure audit is logged after it, and it is ended only if it outlives that
budget. The task wrapper writes no sidecar, so no write can land after the
producer is proven gone. Within one boot session, three shapes still need the
manual procedure: a `reserved` record nobody claimed (the task never launched
Python, or was killed during interpreter start-up), a `preparing` record
whose producer died after creating the HOME without its receipt, because the
boot did not reach the point where it could say what it left running there,
and a `ready` record whose supervisor died: the Job's name died with its
handle, so `pod down` cannot drain the gateway, and `pod up` refuses to adopt
that gateway or mint a token for it.

After a full Windows restart, `pod down` recovers all three. Each record
stores the kernel uptime (`GetTickCount64`) when it is reserved and again when
it is claimed. That counter keeps counting through sleep and hibernation and
starts again from zero only at a full boot, so a current uptime lower than the
stored one proves a restart, and a restart ended every process the record names.
A Fast Startup shutdown resumes the hibernated kernel and keeps the count, so
it proves nothing; use **Restart**.
`pod down` then writes a terminal receipt marked `rebooted` without opening any
recorded pid, which may now belong to an unrelated process, and cleans up. A
record from an older build has no uptime, and a reading that is higher, equal
or unreadable proves nothing, so those keep the refusals above. The check can
miss a restart: when the new session has already run longer than the old
session had at the claim, the uptime is higher, and `pod down` still refuses. A
`finished` receipt is that statement: the boot spawned no gateway and ended on
its orderly refusal path, so its HOME is reclaimed. The boot starts no agent
child before the lifetime Job exists, so the only residual is the one the ready
path's Job proof accepts for outside launch brokers. Deleting only `.winrun` is neither
safe retirement nor sufficient to clear the other evidence. By contrast, a
persisted `cancelled` start has never attempted `/Run`: fix the reported cleanup
error and repeat `pod up` to finish its generation-checked cleanup and retry.

For an uncontained or otherwise unprovable run, use this conservative manual
procedure. It deletes the disposable pod's data, not the checkout. Save anything
you need first. Do not run these steps concurrently with any pod controller,
Dev Fleet action, `pod up`, or manually launched wrapper.

1. In the same Windows account and with the **same `KIROCREW_POD_*` overrides**
   that created the pod, resolve the exact paths in PowerShell. Replace the
   example name with the canonical pod name (not a checkout path):

   ```powershell
   $name = 'my-worktree'
   $p = python -c 'import json,sys; from kiro_crew.pod.config import PodConfig; from kiro_crew.pod import windows as w; from kiro_crew.pod import _windows_run as r; c=PodConfig.load(); n=sys.argv[1]; print(json.dumps(dict(task=w.task_name(c,n), old_task=w.legacy_task_name(c,n), home=str(c.home_dir(n)), sidecars=[str(f(c,n)) for f in (w.task_script_path,w.pid_record_path,w.result_path,w.handoff_marker_path,r.path)]+[str(c.env_file(n)),str(c.refusal_file(n))])))' $name | ConvertFrom-Json
   $p | Format-List
   ```

   Defaults are task `\KiroCrew\pods\<your SID>\kirocrew-pod\my-worktree`, HOME
   `%USERPROFILE%\.kirocrew-pods\my-worktree`, and sidecars under
   `%USERPROFILE%\.kiro\crew\pods`: `kirocrew-pod.my-worktree.cmd`, `.winpid`,
   `.winresult`, `.handoff`, `.winrun`, plus `my-worktree.env` and
   `my-worktree.refused`. The isolated OS home is inside the pod HOME; do not
   delete the host's `%USERPROFILE%\.kiro\crew` or the checkout. Overrides
   replace these defaults; inspect the resolved values and the task action.
   A pod started by a build from before the SID folder has its task at
   `old_task` (`\KiroCrew\pods\kirocrew-pod\my-worktree`). If Task Scheduler
   shows only that one, run `$p.task = $p.old_task` before the next steps.

2. In Task Scheduler, locate that exact task and disable it. Equivalently, for
   a task confirmed present:

   ```powershell
   & "$env:SystemRoot\System32\schtasks.exe" /Change /TN $p.task /Disable
   if ($LASTEXITCODE -ne 0) { throw 'Task disable failed; preserve all pod data' }
   & "$env:SystemRoot\System32\schtasks.exe" /End /TN $p.task
   ```

   `/End` is only a stop request, not proof that every descendant exited.
   Verify the task is disabled in Task Scheduler; if it is absent, verify that
   absence there rather than interpreting an arbitrary query error as absence.
   Keep the data if Task Scheduler cannot be inspected or the task cannot be
   disabled. Ensure no other launcher will restart this pod.

3. Save other work and perform a full Windows **Restart**. This retires the
   unknown process tree without a PID-based kill. Sign-out, a missing PID file,
   an empty process snapshot, or a stopped task is not equivalent evidence.
   After the machine has restarted, before running any pod action, re-establish
   the same overrides and repeat step 1. Verify the task remains disabled (or
   absent) and no launcher has restarted the pod. If any of this is uncertain,
   stop here and preserve its files. If the pod has a `.winrun` record, run
   `kirocrew pod down <name>` now: when it proves the restart it deletes the task,
   HOME and sidecars itself and nothing below is needed. If it refuses, continue.

4. Only after that verified retirement, delete the exact disabled task, if
   present, and verify its absence in Task Scheduler:

   ```powershell
   & "$env:SystemRoot\System32\schtasks.exe" /Delete /TN $p.task /F
   if ($LASTEXITCODE -ne 0) { throw 'Task deletion failed; preserve all pod data' }
   ```

   If the task was already verified absent, skip that command. Then remove only
   the resolved pod HOME and the listed per-pod sidecars:

   ```powershell
   if (Test-Path -LiteralPath $p.home) {
       Remove-Item -LiteralPath $p.home -Recurse -Force -ErrorAction Stop
   }
   foreach ($file in $p.sidecars) {
       if (Test-Path -LiteralPath $file) {
           Remove-Item -LiteralPath $file -Force -ErrorAction Stop
       }
   }
   ```

   Stop on any access/sharing error and retry only after resolving it. Do not
   remove plane-wide directories or lock files, and never use a wildcard or
   `taskkill /PID ... /T` as a substitute for the retirement proof. Pod logs in
   `KIROCREW_POD_ARTIFACTS_DIR` are not admission evidence and can be retained.
   With the task and listed evidence gone, `kirocrew pod up my-worktree` may
   create a fresh, contained generation.

### Session bus (Linux only)

`systemctl --user` locates the per-user systemd instance through
`XDG_RUNTIME_DIR` + `DBUS_SESSION_BUS_ADDRESS`. A process descended from a
systemd **system** unit — which is how `kirocrew service install` runs the
gateway — inherits no login-session environment and therefore neither variable,
so pods used to fail with a bare `Failed to connect to bus: No medium found`.

`runtime._systemctl_env()` backfills both when the socket
(`$XDG_RUNTIME_DIR/bus`, else `/run/user/<uid>/bus`) actually exists; an
explicitly-set value always wins. When the socket is genuinely absent the refusal
depends on whether this host can have a per-user manager at all. With a manager
unit installed — the template `user@.service`, or a hand-installed
`user@<uid>.service` — the cause is a missing login session and `Linger=no`, so
`require_systemd()` names the fix (`loginctl enable-linger <user>`). With no
manager unit anywhere on systemd's load path, that remedy cannot work: there is
no unit for linger to start, which is the case on Enterprise Linux 7 derivatives
(RHEL 7, CentOS 7, Amazon Linux 2). `require_systemd()` then names the platform
limit and points at `./dev-backend.sh` instead. Which case applies is the SYSTEM
manager's answer (`systemctl show --property=LoadState user@<uid>.service`, no
user bus needed), so a masked unit counts as absent and systemd's own unit path is
honoured; only when that call cannot answer does a walk of the documented load
path decide. Either way the refusal is `PodBackendAbsent`, decided by the missing
socket alone. `kirocrew doctor` checks for the
manager unit BEFORE probing bus reachability, because a stray session
`dbus-daemon` can create a socket on a host that has no manager behind it. With a
manager unit present, doctor retains the shared probe's reachable / no-session /
sandboxed-away / unclassified-failure diagnostics, and warns when linger is off.

An explicitly-set `DBUS_SESSION_BUS_ADDRESS` stays trusted as an availability
hint, because a stale address is never proof that no backend exists and that
proof is what authorizes destructive Dev Fleet worktree removal. What changes is
the **remedy**: when the socket the address names holds nothing, the failure is
reported as a stale address with the stopped-manager fix, rather than an
instruction to rerun the command that just failed. A login session exports the
address and a `Linger=no` manager then stops at logout and deletes the socket,
which is the usual state on a Cloud Dev Desktop. `USER_BUS_NO_SESSION` and that
stale case share one remedy naming `loginctl enable-linger <user>`, the
privileged `sudo loginctl enable-linger <uid>` form, and `./dev-backend.sh`,
because `loginctl` needs the system bus and so is not self-service on a host that
cannot reach one. Refusals name the path actually judged.

A unit query that times out (`systemctl()` gives each call its own timeout) raises
`PodError`, never `PodBackendAbsent`: a manager that did not answer is no proof that
no pod runs. The failure tail `pod up` prints comes from `recent_journal()`, which
reports an unreadable journal in its text instead of raising, so `up` still stops
the unit it started.
