# Release Reference

The single reference for how a Kiro Crew release is cut, what CI does at each
step, where the artifacts land, and how to verify one.

Ownership boundary: this file owns the whole release process — the **human**
steps (cutting a release branch, numbering RCs, promoting, back-merging, bumping
the in-code version) together with their exact git commands, and what the
**pipeline** does once a tag exists. [CONTRIBUTING.md](../../CONTRIBUTING.md) →
"Releasing New Versions" only points here.
macOS signing mechanics and notary-credential rotation live in
[signing-runbook.md](signing-runbook.md); desktop packaging lives in
[desktop-app.md](desktop-app.md); the PR-time quality gates live in
[../ci/ci-and-reviews.md](../ci/ci-and-reviews.md).

## The three channels

| Channel | Trigger | Version shape |
|---------|---------|---------------|
| `nightly` | `nightly.yml`: cron `0 6 * * *` (06:00 UTC) plus manual dispatch, from `main` HEAD | `<base>-nightly.<YYYYMMDD>t<HHMMSS>` |
| `insider` | `release.yml`: push of a prerelease tag (`v0.2.0-rc.1`) | `<x.y.z>-rc.N` |
| `stable` | `release.yml`: push of a bare semver tag (`v0.2.0`) on the cleared candidate's commit; the run REBUILDS from that commit under the bare version. Byte-for-byte republication of the candidate's artifacts happens only when `vars.STABLE_PROMOTE_BYTES` names that exact base | `<x.y.z>`; under `STABLE_PROMOTE_BYTES` the republished artifacts retain the candidate's embedded `<x.y.z>rcN` version |

The channel name is a literal path segment everywhere (`cli/insider/...`,
`feed/insider/...`, the `:insider` image tag), so there is no name-to-prefix
mapping to get wrong. `test_publish_feed_contract.py` pins the channel set
against `publish-cli.yml`, and `cli.sh` rejects anything outside it before
touching the CDN.

Every build runs KAS on Kiro Crew's own pinned engine, a source checkout
included (`acp/kas_route.py`): neither the distribution
`scripts/stamp-distribution.sh` bakes nor the lane decides, so nightly, insider
and stable behave alike.

Channel is derived from the tag, and nothing else. `release.yml`'s `version` job
treats **any** prerelease label as insider and maps it to a PEP 440 `rcN` wheel
using the label's trailing number. Cutting the branch, numbering the RCs,
deciding to promote, and merging back are human steps the pipeline knows nothing
about, which is why there is no cut/promote/rollback workflow (see "Deliberately
not built").

## Stable release: a fresh build by default, with explicit byte reuse

The ordinary stable path must ship bytes whose own embedded version is a bare
`X.Y.Z`, with no prerelease suffix in the artifact, its filename, or the feed.
That rules out republishing candidate bytes by default: they were stamped from
the prerelease tag, and nothing downstream can re-stamp them without invalidating
the recorded digests and macOS signatures. A bare tag therefore rebuilds from
the commit the candidate cleared. The explicit byte-reuse escape hatch below is
the documented exception and preserves the candidate's prerelease stamp. The
mechanism:

- **A successful prerelease run clears the candidate commit.** After every
  publish lane succeeds, and after the insider-only `release-candidate-tests`
  matrix has run all eight whole-file shards on the exact tagged SHA,
  `record-promotion` assembles the wheel/sdist, all six
  Linux artifacts, all three notarized macOS zip/DMG pairs (universal,
  arm64-only, x86_64-only), the optional Windows installer pair, and
  the attested OCI manifest digest into a
  `stable-promotion-<x.y.z>` GitHub artifact (90-day retention) whose manifest
  (`scripts/release_promotion.py create`) carries per-file SHA-256/SHA-512/size
  plus the source SHA, tag, run id, and versions. Its primary role is evidence
  that this commit shipped clean on insider; the bytes it carries are only
  consumed by the byte-reuse escape hatch below.
- **A bare `vX.Y.Z` tag rebuilds that commit at the bare version.** `stable-gate`
  confirms a **successful** same-commit prerelease run exists, so stable still
  only ships code that soaked. Then the ordinary build path runs on the stable
  channel — `build-wheel.yml`, `build-desktop.yml`, `build-windows.yml`,
  `sign-and-notarize.yml`, the OCI builder — receiving `X.Y.Z` exactly the way an
  insider build receives `X.Y.Z-rc.N`. What a stable release gives up is byte
  identity with the binary insiders ran; what it never gives up is that the
  commit soaked.
- **Byte-for-byte reuse remains available, and names its own cost.** Setting
  `vars.STABLE_PROMOTE_BYTES` to exactly the base version being released takes
  the promotion path instead: `resolve-promotion` verifies the recorded bundle
  and the publish lanes move stable pointers to those exact bytes. Use it when
  stable must run the identical binary that was validated. The cost is the whole
  reason it is not the default — those bytes advertise the candidate's `rcN`
  stamp in the wheel name, the feed, `pip show`, and `kirocrew --version`. The
  variable is scoped to one version so it cannot be left switched on, and the
  gate prints a warning naming the consequence.
- **Everything fails closed.** No successful same-commit prerelease run, an
  undocumented version, or a release branch still declaring the RC spelling all
  abort the release before any lane publishes. On the byte-reuse path a missing,
  expired, ambiguous, or digest-mismatched record aborts it too. The one
  deliberate exception is the repository variable `vars.STABLE_GATE_OVERRIDE`:
  set to exactly the version being released, it turns the stable gate's unmet
  preconditions into a warning and lets that one release proceed. Like
  `STABLE_PROMOTE_BYTES` it is scoped to one version, so it cannot be left
  switched on for the next release.
- **The bare version is stamped in at build time, not patched afterwards** (see
  "Version stamping"). There is no metadata-rewrite step to trust. `stable-gate`
  additionally compares the tag against all three declaration files, because a
  rebuild would otherwise paper over a release branch that never landed its
  drop-RC-suffix PR: the artifact would be right while every source install and
  every later RC on that branch still read the stale spelling. The 0.4.0
  promotion was nearly tagged in exactly that state, because only the tag name
  was checked.
- **A stable wheel installs without `--pre`**, because its own version carries no
  prerelease suffix. A wheel published through the byte-reuse hatch does need it.
- **The display fold still exists, and stable is no longer its main job.** A
  rebuilt stable has nothing to fold — its stamp is already bare. The fold
  remains load-bearing for insider and nightly, where the prerelease number is
  meaningful information, and for any install shipped before this policy that is
  still running promoted RC-stamped bytes. It is a CONTRACT over every surface,
  not a fix at two spots — the 0.4.0 promotion shipped with only the
  running-version fold wired, and users then reported the raw stamp on four other
  surfaces one by one (the About panel's available-update line, the version chip,
  the Settings footer,
  and the update popup, since removed), each needing its own hotfix.

  The contract:

  - *Fold rule*: `_display_version()` in
    `src/kiro_crew/dashboard/handlers/updates_verdict.py` folds a version to its bare
    `X.Y.Z` on the **stable** channel only (insider/nightly keep the full
    stamp, where the prerelease number is meaningful information). The SPA
    mirror for desktop-reported versions that never cross the gateway is
    `website/src/utils/displayVersion.ts` — keep it the ONLY TypeScript
    spelling.
  - *Every RAW version field is functional and must never be folded in place*:
    `__version__` and the status frame's `version` (the SPA compares it across
    pushes to force a reload over a gateway upgrade), `latest_version` /
    `update_latest_version` (the arm target `verify_shadow_venv` compares
    byte-for-byte),
    Electron's `info.version` (`versionLooksPrerelease` derives the update lane
    from the `-` suffix, an edition's numeric `-N` build excepted), and every
    `_is_newer` / floor comparison. Folding one of these in place broke the
    entire stable in-app apply path once (caught in review).
  - *Display therefore always reads a folded SIBLING field, never the raw one*:
    `version_display` and `update_latest_version_display` on the status frame,
    `latest_version_display` on `/api/update/check` and the channel-switch
    response, `current_version` on the check response. **Any NEW surface that
    prints a version to the user must consume one of these (with a raw
    fallback for older gateways) or add its own sibling — never render a raw
    field directly.** A UI review that sees `status?.version`,
    `update_latest_version`, or `info?.version` in display JSX should treat it
    as a bug.

  `test/test_stable_version_display.py`, the `version_display` /
  `update_latest_version_display` tests in
  `test/test_dashboard_status_snapshot.py`, and the AboutPanel / UpdatePill /
  SettingsPage frontend tests are the regression gates.
  **A display change still wants to land before the RC is cut**, so the surface
  it fixes is exercised during the soak rather than first appearing in the
  release. It is no longer unrecoverable if it does not: stable is rebuilt from
  the commit, so a fold landed on the release branch before the bare tag does
  reach stable. Under the byte-reuse hatch the original constraint holds in
  full — those bytes are the RC's, so a fold added after the RC was cut can
  never reach that release.
- **Hot patches follow the same rule**: at least one recorded RC before the
  bare patch tag. A hot patch is the NEXT three-segment version (`0.4.0` →
  `0.4.1`): the release workflow's Derive-Version step rejects a four-segment
  base like `0.4.0.1` outright, and re-using the shipped version is impossible —
  its published keys are immutable.
- **A hotfix RC never moves the insider channel backward.** The channel feeds
  are mutable last-writer-wins pointers, and the insider line is usually AHEAD
  of the line being hotfixed — when `v0.4.1-insider.1` published while insider
  served `0.5.0-insider.1`, the feed rolled back and every insider client was
  offered a downgrade (electron-updater accepts one whenever the installed
  version carries a prerelease suffix). Every publish workflow now runs
  `scripts/check_feed_advance.py` before its pointer writes: the versioned
  assets and the GitHub release always publish (that is what the stable gate
  and promotion consume), but the feed, the legacy mac feed, and the `latest/`
  aliases are rewritten only when this run's version is the newest the channel
  has seen — judged against the live feed (via the public CDN; the publish
  role is Put-only on `feed/*`) AND the repo's tags, which close the CDN's
  `max-age` staleness window. Equal versions advance, so re-running a
  half-finished publish stays idempotent. A stable release is unaffected either
  way: whether it rebuilds or republishes the candidate's bytes, its version is
  newer than everything the stable feed has served.
  `test/test_check_feed_advance.py` pins the verdicts and the wiring.
- **The insider update feeds catch up to stable.** A stable `X.Y.Z` is
  newer than every `X.Y.Z-rc.N`, yet an RC run is the only thing that moves the
  insider pointer by itself, so insiders would stay on the last RC that reached
  their feed until the next one is cut. The insider guard also counts a bare tag
  as the insider level, so an RC still running when its stable tag is pushed
  holds its insider pointer (`v0.11.1-rc.3` did). Each desktop lane (macOS,
  Linux, Windows) therefore copies a stable release's channel file to
  `feed/insider/...` as its last pointer write, behind the same guard run for
  `--channel insider`:
  insiders on an older RC are offered the stable build, and an insider line
  already ahead of it keeps its pointer. Only the electron-updater channel file
  is copied — not the legacy `latest-mac.json` bridge and not the `latest/`
  download aliases. The CLI feed cannot be copied: its manifest is signed for
  one channel and names a wheel under that channel's `cli/` prefix. So a stable
  `publish-cli.yml` run signs a second manifest for insider and, as its last
  step and only when the same guard advances, stages the same wheel under
  `cli/insider/<version>/` and writes that manifest to
  `feed/insider/latest-cli.json`. The same run also lists the stable wheel in
  the insider PEP 503 index, with no guard: an index only adds a version and
  pip installs the newest one listed, so an insider line already ahead still
  resolves to its own build. `publish-docker.yml` moves `:insider` to a stable
  release's digest as its last alias write, behind the same guard run against
  the repo's tags, which are pushed before any run publishes them. Its own
  channel alias (`:insider`, or `:stable` and `:latest`) moves behind the guard
  too, so a hotfix RC publishes its version tag and leaves `:insider` alone.

### Runbook: promoting an RC to stable

The constraint that shapes the whole timeline: **the stable tag must name the
exact commit that already shipped successfully on insider**. The default path
rebuilds that commit at the bare version; the `STABLE_PROMOTE_BYTES` escape hatch
republishes the candidate's exact bytes instead. Neither mode may add unsoaked
code.

1. **Before the RC is cut — bake the fix in.**
   - *Version drop PR*: merge the PR that changes `__version__` from
     `X.Y.Z-rc.N` to the bare `X.Y.Z` in all three version files — step 1 of
     the three-step sequence in "Version numbering policy". **This PR is what
     makes the next RC a promotion candidate**; the 0.4.0 promotion was nearly
     tagged before it existed because this step lived only in the policy
     section, not here. The checklist in step 2 below verifies it landed.
     This PR has no tracking issue, so the maintainer opening it applies the
     `issue-gate: waived` label; `Issue Gate` (see
     [CI and reviews](../ci/ci-and-reviews.md)) is otherwise red on it.
   - *CHANGELOG*: the release branch already carries `## [X.Y.Z] - <date>` (no
     `[Unreleased]`, enforced by the changelog gate). Confirm at cut time.
   - *Version display*: keep the base-version fold above on `main` and
     `release/X.Y` before the RC is cut. Rebuilt stable bytes already carry the
     bare stamp, but insider, legacy promoted installs, and the byte-reuse escape
     hatch still depend on the display contract.
   - *kiro-cli pin (the Kiro CLI harness's tested release; no image, app or
     cloud box installs kiro-cli)*: `packaging/kiro-cli-version` names the
     release the Kiro CLI harness was tested against
     (`acp/client_turn_control.py`, `test/test_real_adapter_fixture_pins.py`).
     Compare it with the version the release manifest names today
     (`https://desktop-release.q.us-east-1.amazonaws.com/latest/manifest.json`)
     and bump it only after testing the harness against the newer release.
     Whether or not you bump it, compare the trigger alias table of the engine
     the newest kiro-cli release runs with Kiro Crew's, as the paragraph after
     "Bumping:" in `src/kiro_crew/acp/kas_pin.py` describes, and open an issue
     for any difference no open issue already tracks and no `docs/decisions/`
     entry settles: that engine can be newer than the pin, and a spelling Kiro
     Crew lacks is a spec hook it refuses.
   - *Installer tool pins*: the source installers download mise
     (`scripts/lib/pinned-mise.sh`) and the AWS CLI and Session Manager plugin
     (`packaging/pins/aws-tools.env`) at pinned versions and refuse a sha256
     mismatch. Compare each pin with upstream and bump the stale ones: pick a
     release at least 7 days old, record each artifact's sha256 (mise: its
     release `SHASUMS256.txt`; AWS: two downloads that match), keep
     `AWSCLI_VERSION` equal to the crew runtime Dockerfile's and the plugin
     pins equal to the copy in `src/kiro_crew/cloud/ssm.py` (the gateway's own
     installer), and run
     `test/test_installer_tool_pins.py`. The procedure is in each file's header. A
     stale pin is not a failure; the pinned artifacts stay downloadable.
2. **Cut the RC — verify content, not PR status.** On the target commit confirm:
   `github-release` has an `if:`; `CHANGELOG.md` line 5 is `## [X.Y.Z]` with zero
   non-bare-release `##` headings; no `### Contributors` (the GitHub Release
   page renders its own); no em or en dash anywhere in the new section;
   `__version__ = "X.Y.Z"` **in all three version files** (`src/kiro_crew/__init__.py`,
   `pyproject.toml`, `website/electron/package.json` — the 0.4.0 promotion was
   nearly tagged on a commit still declaring `0.4.0-rc.9` because only the tag
   name was checked); the display-fold
   contract above is fully present (run the regression gates:
   `test_stable_version_display.py` + the `version_display` tests — a stamped
   stable build must show `X.Y.Z` on the version chip, the Settings footer AND
   the available-update line); no existing bare
   `vX.Y.Z` tag. Also run `cd website && npm ci && npm run gen:ui -- --check`
   on the target commit: release builds are strict about the committed find_ui
   index (`ui_index_strict: true`), while `main` and nightly only warn, so a
   release branch cut from a `main` that merged past a regen fails every build
   lane. If it reports stale, run `npm run gen:ui`, commit the two regenerated
   files to `release/X.Y` and target THAT commit, all before tagging the RC:
   step 3 allows no pushes between soak and release. Then tag `vX.Y.Z-rc.N`.
3. **Soak.** Ship the RC on insider and let real users run it. **Do not push any
   change to the release branch between soak and release** — stable is rebuilt
   from this commit, so a commit that lands after the soak ships code nobody ran.
4. **Release (bare tag).** Confirm the `vX.Y.Z-rc.N` run at the target
   commit is SUCCESS — `stable-gate` requires it, so a candidate whose run was
   cancelled or failed cannot be released. Push a bare `vX.Y.Z` tag on that
   commit. The build lanes RUN: stable is rebuilt from this commit with `X.Y.Z`
   stamped in, so the shipped wheel is `kirocrew-X.Y.Z-py3-none-any.whl` and
   `kirocrew --version` prints `X.Y.Z`. Expect the full build time, not a
   pointer move. `Create GitHub Release` runs (the `if:` fix) and renders
   GitHub's own contributor block, so the body must not carry a second one —
   see "What the release body must not contain" below, because the body is
   ASSEMBLED, not written, and the duplicate arrives on its own. The page appears
   as a **draft** and becomes public only once `record-stable-promotion` has
   written `stable-publication.json` onto it, so a release still drafted means a
   required lane failed -- read that job, not the page. Verify: the release is
   published and carries the marker asset, stable feed carries the bare `X.Y.Z`,
   the wheel filename has no `rc`, About shows `X.Y.Z`, CHANGELOG shows no draft
   heading.

   To ship the candidate's exact bytes instead — the only mode where stable runs
   the identical binary that was validated — set `vars.STABLE_PROMOTE_BYTES` to
   exactly `X.Y.Z` before pushing the tag, and unset it afterwards. That release
   will advertise the candidate's `rcN` version everywhere its bytes are read,
   and the gate warns about it in the run log.

## Workflows in the release path

Every one of these exists on `main`. Two trigger workflows (plus `release-lts.yml`,
see "LTS edition releases") call the same set of
reusable ones, which hold all of the build, sign, and publish logic so the
recipe exists exactly once; the triggers carry only their trigger, their
concurrency group, and their version derivation.

| Workflow | Kind | Role |
|---|---|---|
| `nightly.yml` | trigger (schedule + dispatch) | Derives the date stamp, then calls everything below. `concurrency: nightly-build`; only a scheduled run cancels the run in progress (`cancel-in-progress: ${{ github.event_name == 'schedule' }}`), so a manual dispatch waits behind the scheduled nightly instead of cancelling it. |
| `release.yml` | trigger (`push` on `v*` tags) | Derives version + channel + wheel version from the tag. A prerelease tag builds, publishes to insider, and records the immutable promotion bundle. A bare tag verifies the same-commit successful prerelease run, then rebuilds under the bare version by default; `STABLE_PROMOTE_BYTES` opts one base into exact-byte reuse. Then it creates the GitHub Release. `concurrency: release-publish` with `cancel-in-progress: false` (queued). |
| `dependency-vulnerability.yml` | reusable gate | `scripts/check_npm_audit.py`. On a release every build job needs it; on a nightly every **publish** job needs it and no build job does, so a slow registry delays publication rather than failing the build. Its own daily `schedule:` run at 22:00 UTC gates nothing: it is the early warning that files a `scheduled-failure` issue eight hours before the nightly. |
| `build-wheel.yml` | reusable build | Stamps the PEP 440 version into `pyproject.toml` and `__init__.py`, stamps the distribution channel, builds the frontend and stages it into the package, then `python -m build`. Uploads artifact `cli-wheel` (wheel + sdist). Credential-free. |
| `build-platform-wheels.yml` | reusable build | Turns the `cli-wheel` pure wheel into one `py3-none-<tag>` wheel per host the pinned KAS engine runs on, each leg on its own host, and gates each (`scripts/kas_platform_wheel.py verify` + a clean install + `pip check`). Uploads `cli-wheel-<tag>`. Credential-free. |
| `build-desktop.yml` | reusable build | Matrix `macos-15` (universal macOS app) and `ubuntu-22.04` / `ubuntu-22.04-arm` (AppImage + deb + rpm) via `packaging/build-desktop.sh`, then a `smoke-linux-packages` job that installs the deb and rpm in Ubuntu 24.04 and Amazon Linux 2023 containers. Deliberately credential-free (`contents: read` only, pinned by `test_workflow_permissions.py`), so it builds **unsigned** and hands the `.app` downstream. `nightly.yml` passes `soft_fail_arm64: true`, which marks the arm64 leg alone `continue-on-error` so a failed arm64 build cannot skip the x64 publishers; the smoke never carries it, so a package that will not install still holds both arches. A second macOS job, `build-desktop-mac-single-arch`, builds arm64-only and x86_64-only DMGs behind the `mac_single_arch` input (`nightly.yml` and `release.yml` both pass true). It is `continue-on-error` only under `soft_fail_mac_single_arch: true`, which `nightly.yml` passes and `release.yml` does not: on release both DMGs are required promotion-bundle roles, so a failed single-arch build fails the aggregate before any publisher writes an immutable key. Each DMG is then signed and fed by its own `sign-and-notarize.yml` call (`mac_variant`), and the universal call excludes both artifact names when flattening, so the universal DMG stays the only mac bytes the universal leg signs and feeds. |
| `build-windows.yml` | reusable build | `kirocrew-windows-4-core` on this repository and `windows-latest` on a fork, an NSIS `Setup.exe`. Separate from `build-desktop.yml` because Authenticode signing has to happen *inside* the build (the installer compresses its own already-signed executable), so this job holds an AWS Signer identity and `build-desktop.yml` can stay credential-free. Callers pass `soft_fail: true`, so a Windows failure cannot skip the mac/Linux lanes. |
| `publish-windows.yml` | reusable publish | Publishes the signed x64 installer and blockmap, then `feed/<channel>/latest.yml` and the `latest/` installer alias. It probes the soft-failed build artifact and skips when none exists; stable uses the fresh build by default or the optional candidate pair in byte-reuse mode. |
| `publish-cli.yml` | reusable publish | Wheel + `SHA256SUMS` + KMS-signed `cli-manifest.json` to `cli/<channel>/<version>/`, the same signed manifest to `feed/<channel>/latest-cli.json`, and a PEP 503 index under `feed/<channel>/simple/`. A stable release repeats the first two for insider with an insider-signed manifest when the insider guard advances, and always adds its wheel to the insider index. |
| `publish-linux.yml` | reusable publish | One Linux artifact to `desktop/<channel>/<version>/`, its channel file under `<feed prefix>/latest-linux[-arm64].yml`, then the `latest/` alias. Invoked ONCE PER (ARCH, FORMAT) PAIR — `arch: x64\|arm64` × `format: appimage\|deb\|rpm`, six callers — each with its own keys and feed, so no two ever share one. |
| `sign-and-notarize.yml` | reusable publish | Four chained jobs (`sign`, `notarize`, `blockmap`, `publish`) covering the whole macOS trust chain and the mac feed write. `blockmap` holds no credentials and builds the differential-update blockmap from the notarized zip with the pinned electron-builder; `publish` writes it beside the zip before the feed, only when it was built from the bytes the CDN serves, and goes on without it when it is missing (that version's updates are then full downloads). Called THREE TIMES by each trigger: once for the universal DMG (`feed/<channel>/latest-mac.yml`) and once per single-arch DMG with `mac_variant: arm64 \| x64` + `mac_artifact`, which suffixes every shared key, artifact and in-artifact zip name with the arch and writes `feed/<channel>/<arch>/latest-mac.yml`. All three are required lanes on `release.yml`, and the promotion bundle carries all three zip/DMG pairs (`mac_zip[_<arch>]` / `dmg[_<arch>]` roles). |
| `publish-docker.yml` | reusable publish | Multi-arch (`linux/amd64,linux/arm64`) image built from the same wheel, pushed to `ghcr.io/<owner>/kirocrew`. A stable release also moves `:insider` when the insider guard advances. |
| `publish-installer.yml` | independent publish | Publishes `cli.sh` to the distribution bucket root. Triggered by a push to `main` touching `cli.sh` (path-filtered), plus manual dispatch. **Not** part of a channel release. |
| `publish-helm.yml` | reusable publish | Packages `deploy/helm/kiro-crew` and pushes it to `oci://ghcr.io/<owner>/charts/kiro-crew`, attests the digest and checks an anonymous pull. `release.yml` calls it after `publish-docker` on every insider and stable release: the chart version and `appVersion` become the release version and `image.digest` the digest `publish-docker` pushed or promoted, so the chart always pins its own release's image; the stamp also rewrites the chart README's `--version` commands. The release page and both promotion records require this lane, as they require `publish-docker`. Manual dispatch from `main` (or a GitHub Release a person publishes) packages the chart under its committed `Chart.yaml` version; `publish=false` is a dry run. A chart version already in the registry is never pushed again. |
| `publish-crew-sdk-ts.yml` | independent publish | Builds `packages/crew-sdk/typescript`, checks the tarball and publishes it to npm as `@aws/kiro-crew` with npm trusted publishing (`npm` environment, no stored token, with provenance). Triggered by a pushed `kiro-crew-ts-v<version>` tag that matches the package's `package.json` version, plus manual dispatch on such a tag. **Not** part of a channel release. |
| `publish-crew-ui-ts.yml` | independent publish | Builds `packages/crew-ui/typescript`, checks the tarball and publishes it to npm as `@aws/kiro-crew-ui` the same way, in its own file because npm's trusted publisher names one workflow file. Triggered by a pushed `kiro-crew-ui-ts-v<version>` tag that matches the package's `package.json` version, plus manual dispatch on such a tag. **Not** part of a channel release. |
| `publish-client-py.yml` | independent publish | Builds `packages/kirocrew-client-py` and uploads it to PyPI as `kirocrew-client` with Trusted Publishing (`pypi` environment, no stored token). Triggered by a pushed `kirocrew-client-v<version>` tag that matches the package's `pyproject.toml` version, plus manual dispatch on such a tag. **Not** part of a channel release. |
| `publish-crew-sdk-rs.yml` | independent publish | Tests and packages `packages/crew-sdk/rust`, checks the `.crate` and publishes it to crates.io as `kiro-crew` with crates.io trusted publishing (`crates-io` environment, no stored token). Triggered by a pushed `kiro-crew-rs-v<version>` tag that matches the crate's `Cargo.toml` version, plus manual dispatch on such a tag. **Not** part of a channel release. |

Release-adjacent, deliberately outside the release path:

| Workflow | Role |
|---|---|
| `ota-test.yml` | End-to-end macOS auto-update proof: builds two real app versions signed with one throwaway self-signed identity in a temp keychain, serves a local feed, drives consent over the Chrome DevTools Protocol, and asserts the on-disk bundle version flips and the app relaunches. A second leg pads the update ZIP past 1.1 GiB with incompressible bytes, the size at which the macOS updater once crashed mid-install. A `prepared` leg carries a Python in place of the backend, so the app itself puts the update in, as in a real build; the other legs have none and prove Squirrel's way. Nightly at `40 8 * * *` plus dispatch. A `universal-to-arm64` leg installs the universal build and asserts the local feed log shows a `feed/<channel>/arm64/latest-mac.yml` request and none for the channel root, and the swapped binary is arm64. Proves the **swap mechanism**, not Gatekeeper acceptance. Needs no secrets. |
| `docker-smoke.yml` | PR gate on the container contract (amd64, load-to-daemon, no push). |
| `pages.yml` | Deploys the marketing site in `site/` to GitHub Pages on `main`, path-scoped to `site/**`. |
| `ship-report.yml` | Daily (3am PDT) merged-PR summary to Slack. Not a release step. |
| `kas-al2-build.yml` | Manual dispatch only. Builds the Amazon Linux 2 KAS pieces (`packaging/kas-al2/`: Node and onnxruntime, linux-x64 and linux-arm64), runs their `verify` checks on amazonlinux:2 and amazonlinux:2023, and uploads the outputs, sha256 files, provenance and wall times as run artifacts. No credentials and no upload. |
| `build-ffmpeg-decoder.yml` | Builds the minimal audio-only ffmpeg decoder the desktop app ships, per platform; manual dispatch publishes it as its own GitHub release, which the desktop build pins by size and SHA-256. Cut once per ffmpeg bump, never on a schedule. |

## Where artifacts land

### Two S3 buckets, two trust domains

The **signing bucket** is private working space and never public:

```
pre-signed/<channel>/<version>/     unsigned uploads from the sign job
signed/<channel>/<version>/         CDSigner output (CI cannot write here)
notarized/<channel>/<version>/      stapled, Gatekeeper-verified archive
```

The **distribution bucket** is private with BLOCK_ALL and served only through
CloudFront with Origin Access Control. Two advertised hostnames alias the same
distribution: `updates.crew.kiro.dev` for pointers and
`download.crew.kiro.dev` for artifact bytes. Splitting the URL classes across
hostnames means future protective policy on the byte surface can never touch the
availability-critical feed path.

```
cli/<channel>/<version>/kirocrew-<version>-py3-none-any.whl  immutable
cli/<channel>/<version>/SHA256SUMS                           immutable
cli/<channel>/<version>/cli-manifest.json                    immutable
desktop/<channel>/<version>/KiroCrew.zip                     immutable
desktop/<channel>/<version>/KiroCrew.dmg                     immutable (universal)
desktop/<channel>/<version>/KiroCrew-{arm64,x64}.{zip,dmg}   immutable (single-arch)
desktop/<channel>/<version>/KiroCrew[-{arm64,x64}].zip.blockmap immutable (optional)
desktop/<channel>/<version>/KiroCrew-x86_64.AppImage         immutable
desktop/<channel>/<version>/KiroCrew-aarch64.AppImage        immutable
desktop/<channel>/<version>/KiroCrew-x86_64.deb              immutable
desktop/<channel>/<version>/KiroCrew-aarch64.deb             immutable
desktop/<channel>/<version>/KiroCrew-x86_64.rpm              immutable
desktop/<channel>/<version>/KiroCrew-aarch64.rpm             immutable
desktop/<channel>/<version>/KiroCrew-Setup.exe               immutable
desktop/<channel>/<version>/KiroCrew-Setup.exe.blockmap      immutable
desktop/<channel>/latest/KiroCrew.dmg                        pointer, max-age=300 (universal)
desktop/<channel>/latest/KiroCrew-{arm64,x64}.dmg            pointer, max-age=300 (single-arch)
desktop/<channel>/latest/KiroCrew-x86_64.AppImage            pointer, max-age=300
desktop/<channel>/latest/KiroCrew-aarch64.AppImage           pointer, max-age=300
desktop/<channel>/latest/KiroCrew-<arch>.deb                 pointer, max-age=300
desktop/<channel>/latest/KiroCrew-<arch>.rpm                 pointer, max-age=300
desktop/<channel>/latest/KiroCrew-Setup.exe                   pointer, max-age=300
feed/<channel>/latest-mac.yml                                pointer, max-age=300 (universal)
feed/<channel>/latest-mac.json                               pointer, max-age=300 (legacy bridge)
feed/<channel>/{arm64,x64}/latest-mac.yml                    pointer, max-age=300 (single-arch)
feed/<channel>/{arm64,x64}/latest-mac.json                   pointer, max-age=300 (legacy bridge, inert)
feed/<channel>/latest-linux.yml                              pointer, max-age=300 (x64 AppImage)
feed/<channel>/latest-linux-arm64.yml                        pointer, max-age=300 (arm64 AppImage)
feed/<channel>/{deb,rpm}/latest-linux.yml                    pointer, max-age=300 (x64 package)
feed/<channel>/{deb,rpm}/latest-linux-arm64.yml              pointer, max-age=300 (arm64 package)
feed/<channel>/latest.yml                                    pointer, max-age=300 (Windows)
feed/<channel>/latest-cli.json                               pointer, no-cache
feed/<channel>/simple/ + feed/<channel>/simple/kirocrew/     pointer, no-cache
cli.sh                                                       pointer, no-cache (only root object)
```

Every `latest-mac.yml` also carries `minimumSystemVersion`, which electron-builder
never writes but electron-updater enforces: a client whose `os.release()` is below it
declines the update instead of installing a build it cannot launch. The publish job
reads it from the notarized ZIP's own `Contents/Info.plist` (`LSMinimumSystemVersion`,
which Electron stamps from its deployment target) through
`scripts/feed_min_system_version.py`, and writes it as the Darwin kernel version the
updater compares (macOS 13.0 is `22.0.0`), so an Electron major that raises the real
floor raises the declared one. The step fails closed when the ZIP names no floor, or
one with no exact kernel version (a non-`.0` macOS 11+ floor).

Every channel file, on every platform, also carries `releaseNotes`: the version's
`CHANGELOG.md` section, which the desktop app shows for a pending update before the
user installs it. `scripts/feed_release_notes.py` picks the section the way the release
notes in Settings > About do (`0.4.0-insider.14` reads `## [0.4.0]`) and prints it as
one ASCII YAML double-quoted scalar on one line, so no changelog text can break the
file. It is the JSON string form, except that a character past U+FFFF (an emoji) is
written `\UXXXXXXXX`: JSON's surrogate pair is refused by strict YAML parsers,
libyaml (Homebrew's livecheck) and go-yaml (yq). A version with no section, in
practice a nightly, gets `""`.

Every public URL is exactly one of two classes, and the class decides the cache
policy:

- **Immutable versioned keys** are written once with `--if-none-match '*'` and
  cached `public, max-age=31536000, immutable`. Republishing one with different
  bytes leaves stale copies on some edges while a no-cache pointer is already
  fresh, so clients hit checksum mismatches. Every lane therefore treats a 412
  (`PreconditionFailed`) as a retry: it fetches the published object through the
  CDN, compares sha256, continues when identical, and **fails** when the bytes
  differ. The version string is burned at that point; cut a new version.
- **Mutable channel pointers** are plain overwrites with a short cache. Flipping
  a feed is the go-live action.

The `feed/*` CloudFront behavior is `CACHING_DISABLED`, so the edge never caches
a feed. That is not sufficient on its own: a cache policy governs CloudFront's
own storage and does **not** emit a `Cache-Control` response header, and nothing
else in the distribution injects one. A feed served with no freshness metadata
gets *heuristically* cached by clients (roughly 10% of the object's age, so a
day-old feed earns itself hours of "fresh"). Both mac feed writes therefore
assert the served header through the public CDN with `curl -I` immediately after
the write, and fail the job if `max-age` is missing. The check goes through the
CDN rather than `s3api head-object` because the publish role is Put-only on
`feed/*`; a read-back would `AccessDenied` and abort *after* the feed was already
published, failing on permissions instead of on the condition it guards.
`max-age=300` bounds pointer staleness at five minutes; the CLI feed uses
`no-cache` instead because it is polled far less often, so revalidating always
costs nothing.

### GitHub Container Registry

`ghcr.io/<owner>/kirocrew`, resolved from `github.repository_owner` so forks
publish into their own namespace. Tag discipline mirrors the CDN keys: the
**version** tag is immutable (a re-run that finds it present skips the build,
verifies the existing digest already carries this repo's provenance via
`gh attestation verify --signer-workflow`, and does **not** move the alias), and
the **channel** alias (`nightly` / `insider` / `stable`, plus `latest` for
stable) moves only after the version tag and its attestation exist. GHCR needs
no AWS credentials: the push authenticates with the workflow's own
`GITHUB_TOKEN`, so this lane also works on forks.

The GHCR package is public, so `docker pull ghcr.io/kirodotdev/kirocrew:stable`
works with no login. That is not automatic: GHCR creates every package private
and inherits only *access permissions* from the linked repository, never
visibility — a public repo does not imply a pullable image, and the flip is
one-way (a public package cannot be made private again). Both canonical callers
pass `require_public_access: true`, which arms the logged-out-pull gate proving
anonymous consumers can resolve the image; a visibility regression fails the
lane instead of shipping an unpullable tag. The input itself still defaults to
`false` and the step is scoped to `kirodotdev`, so forks keep private packages
and authenticate with a token carrying `read:packages`.

### GitHub Releases

`release.yml`'s `github-release` job attaches the wheel, sdist, all six Linux
artifacts, the available Windows installer, per-build symbols manifests, and
three gated macOS zip/DMG pairs renamed
`KiroCrew-<version>-{universal,arm64,x64}-mac.zip` and
`KiroCrew-<version>-{universal,arm64,x64}.dmg`. All three pairs are required:
the three `sign-and-notarize` callers are required lanes. It accepts macOS bytes
**only** from the exact name-bound artifacts the notarize jobs attached after the Gatekeeper gate, and re-validates them structurally
before publishing (ZIP CRC plus exactly one top-level `.app`; DMG `koly` UDIF
trailer). The unsigned electron-builder zip and DMG are inter-job handoffs and
never become release assets. Windows remains optional: when present, exactly one
installer is attached as `KiroCrew-<version>-Setup-x64.exe`; its blockmap stays
on the update feed path rather than becoming a human download. The release is
marked `prerelease` when the channel is insider, and notes are generated.

The `Create GitHub Release` step uploads the assets one at a time
(`preserve_order: true`) rather than all at once, the action's default. The
three macOS pairs make the set several GB, and with `overwrite_files` (also the
action's default) a rerun deletes each asset just before it re-uploads it, so a
parallel rerun would first empty the page; serially, at most one asset is missing
at any moment. `fail_on_unmatched_files: true` fails the step when `release/*`
matches nothing, and the job's `timeout-minutes` is 60 to fit the serial upload.
`test_release_promotion_contract.py::test_release_assets_upload_one_at_a_time`
pins all three.

`github-release` and `record-stable-promotion` are the two jobs that need
`contents: write`, and they are the only ones that have it: the signing jobs hold
AWS credentials but never `contents: write`.
`test_workflow_permissions.py` pins that split.

**The release page is the publication boundary.** Every publish lane gates on
`stable-gate`, which is a pre-flight (the version is documented in
`CHANGELOG.md`; for a promotion, bytes insiders actually received), so the lanes
then publish independently of one another. `github-release` therefore waits on
the complete required set -- `publish-cli`, all six Linux format/arch lanes,
`publish-docker`, `publish-helm`, `sign-and-notarize`, `sign-and-notarize-arm64` and
`sign-and-notarize-x64` -- rather than on macOS alone, so a
version cannot become publicly visible while a required lane failed. It is the
same set `record-promotion` requires, and
`test_release_promotion_contract.py::test_the_promotion_record_and_the_release_page_require_the_same_lanes`
keeps the two from drifting into two different definitions of "published".

What this does and does not buy: nothing in the workflow can un-publish an OCI
tag or an immutable versioned CDN object, so the boundary withholds the
**announcement**, not the bytes. A partial run leaves the already-published
lanes in place and no release
page; a rerun after the failing lane is fixed reaches `github-release` again with
the same immutable artifacts, which is what makes the retry deterministic rather
than a second, differently-composed release. `build-windows` stays outside the
condition on purpose -- it is waited on so the installer artifact exists, but its
result is soft-failed and must not gate the page.

**A stable page is created as a draft, and `record-stable-promotion` completes
it.** `github-release` is itself a publishing lane: it creates the release and
uploads every asset in one action call, so a page published on create is visible
from its first asset onward, and an upload that dies halfway leaves a live release
offering some platforms and silently missing others. On the stable channel it
therefore starts the page as a draft, and one further job -- gated on the same
required lane set plus `github-release` itself -- writes the completion marker and
then flips the draft visible, in that order. Insider is unchanged: those pages are
prereleases, and `record-promotion` is already the record the promotion path
consumes.

**Nothing in this workflow writes to a release the public can already see.** That
one rule is what the draft mechanism reduces to, and it is stronger than the
individual failures that produced it: `draft: true` on an update withdrew a live
page, a swallowed API error made a live page look absent, a rerun re-uploaded over
bytes a marker already certified, and an interrupted re-upload left a mixed asset
set visible on a public page. None of those can be undone by a later run.

So a stable page is only ever **created**, as a draft, and only while the public
cannot see one. A probe step reads the release's own state and answers `create`
(absent or still a draft) or `skip` (already published, marked or not); the upload
action carries `if: steps.page.outputs.action == 'create'`, which is why `draft` is
a constant on the create path rather than a decision. A rerun of a finished stable
release therefore touches nothing remote. Only gh's own "release not found" reads
as absent -- any other API error fails the step, because a run that publishes
nothing is recoverable and a wrong guess is a write to a live page.

The marker is `stable-publication.json`, attached to the release it certifies. A
release asset rather than a workflow artifact, because an artifact expires and
"did this version publish completely?" outlives any retention window. It carries
the tag, the version and base version, `promote_mode`, the OCI digest, the source
commit and run id, and the required lane set -- so a complete publication is
checkable rather than inferred from green job bubbles. If any required lane
failed, the draft stays unpublished and no marker exists; there is no state where
one is present without the other.

Reruns reconcile against the release's own state, not against a record of what
the run did -- and the question asked is whether the **marker** is on the release,
not whether the page is visible, because those can disagree. A draft carries a
"Publish release" button, so a half-populated page can be made public by hand, and
releases published before this job existed are public with nothing certifying them
either. Reading visibility alone would call both states complete and leave them
uncertified forever. So: published **and** marked is a no-op that
logs a notice; still drafted completes normally; and published-but-unmarked
**fails the job**, because marking it would certify an asset set the run never
uploaded and rebuilding it would rewrite a page users can already see. The error
names the two ways out: delete the release page (keeping the tag) and re-run the
tag, or accept the version as one published before the marker existed.

Do not publish a stable draft by hand. It announces a release no marker certifies,
and it is the state that failure exists to surface rather than repair.

Windows is carved out here exactly as it is on the page -- absent from both
`needs` and the condition, since a soft-failed result reports `success` regardless
and this job downloads no artifacts to race.

### The `@aws/kiro-crew` package is on npm

The TypeScript Crew API client in `packages/crew-sdk/typescript/` is published
to npm as `@aws/kiro-crew` by `publish-crew-sdk-ts.yml`. A maintainer releases it
by pushing a `kiro-crew-ts-v<version>` tag; the run fails unless the tag version
equals the `version` in `packages/crew-sdk/typescript/package.json`. The `build`
job, which holds only `contents: read`, runs the offline tests, copies the
repository's `LICENSE` into the package, packs it, and fails unless
the tarball holds only `package.json`, `README.md`, `LICENSE`, `NOTICE` and the
built `dist/src` files, with `LICENSE` byte for byte the repository's own,
`NOTICE` byte for byte the package's own and no source maps. Each client
package keeps its own `NOTICE` beside its manifest. It names only what that
package ships, and `test/test_client_package_notices.py` checks it. The `publish` job holds only
`id-token: write`, runs in the `npm` environment, never checks out code, and
publishes that tarball with `--provenance`. npm keeps the README that the
package page shows only from a publish to `latest`; a publish to another
dist-tag, or a later `npm dist-tag add`, leaves the page without one. So while
npm has no stable version of the package, every version, a prerelease
(`1.0.0-preview.0`) included, goes to `latest`. Once a stable version exists, a
version with a prerelease part goes to the `preview` dist-tag, so `latest` does
not move. The `publish` job reads the published versions from the registry
right before it publishes, after the environment approval, and fails when it
cannot read them. A `workflow_dispatch` run on the same tag retries a failed
publish.

npm lets a trusted publisher be added only to a package that already exists,
so the first version goes out by hand from the tarball this workflow checked.
Setup, once:

1. A repository admin creates the `npm` environment, limits its deployments to
   tags matching `kiro-crew-ts-v*`, and adds required reviewers, so a tag push
   alone does not publish.
2. A maintainer pushes the first tag, `kiro-crew-ts-v1.0.0-preview.0`. The
   `build` job passes and uploads the `kiro-crew-ts-tarball` artifact. The
   `publish` job has no trusted publisher to use yet, so the reviewer rejects
   its deployment (or lets it fail).
3. An npm account that may publish to the `@aws` scope downloads that artifact
   and publishes it with two-factor authentication:
   `npm publish ./aws-kiro-crew-1.0.0-preview.0.tgz --access public --tag latest`.
   This first version has no provenance.
4. On npmjs.com, under the package's Settings, Trusted publishing, that account
   adds a GitHub Actions publisher: organization `kirodotdev`, repository
   `KiroCrew`, workflow `publish-crew-sdk-ts.yml`, environment `npm`, with
   `npm publish` allowed (a new configuration allows only `npm stage publish`
   unless that box is ticked).
5. npm drops a configuration that has no successful publish within 2 days, so
   the next version is tagged within 2 days, or the configuration is created
   again before that tag. From then on every version goes out from the
   workflow, with provenance.
6. Optional, once trusted publishing has worked: under Publishing access, set
   "Require two-factor authentication and disallow tokens".

### The `@aws/kiro-crew-ui` package is on npm

The React hooks and components in `packages/crew-ui/typescript/` are published
to npm as `@aws/kiro-crew-ui` by `publish-crew-ui-ts.yml`, which works the same
way as `publish-crew-sdk-ts.yml` above. A maintainer releases it by pushing a
`kiro-crew-ui-ts-v<version>` tag; the run fails unless the tag version equals
the `version` in `packages/crew-ui/typescript/package.json`. The `build` job
also type-checks and builds the package, and its tarball may hold only
`package.json`, `README.md`, `LICENSE`, `NOTICE`, the built `dist/*.js` and
`dist/*.d.ts` files and `dist/styles.css`. The example app in `example/` is
not in the tarball. The dist-tag rule is the same: `latest` while npm has no
stable version, `preview` for a prerelease after that.

The `npm` environment accepts deployments from tags matching
`kiro-crew-ui-ts-v*`, and the `release-tags-admin-only` ruleset covers those
tags, as it does the client's. The first version goes out by hand, with the
same steps as above and these names:

1. A maintainer pushes `kiro-crew-ui-ts-v1.0.0-preview.0`, and the reviewer
   rejects the `publish` deployment.
2. The `kirocrew` npm account, which may publish to the `@aws` scope,
   downloads the `kiro-crew-ui-ts-tarball` artifact and runs
   `npm publish ./aws-kiro-crew-ui-1.0.0-preview.0.tgz --access public --tag latest`
   with two-factor authentication.
3. That account adds the trusted publisher: organization `kirodotdev`,
   repository `KiroCrew`, workflow `publish-crew-ui-ts.yml`, environment `npm`,
   with `npm publish` allowed. The next version is tagged within 2 days.

### The `kirocrew` CLI is not on PyPI

Nothing in the repository publishes `kirocrew` to PyPI, and `pip install
kirocrew` from PyPI is not a supported path. `publish-cli.yml` builds a **private static PEP 503
index** per channel under `feed/<channel>/simple/`. The channel index carries
only `kirocrew`, so an install still needs PyPI for the dependencies, and a
different project named `kirocrew` is on PyPI. pip pools candidates across every
index it is given and takes the highest version, so the documented installs never
hand pip the channel index beside PyPI. They use uv with the channel index first
(uv's default `first-index` strategy takes `kirocrew` only from it), or install
the signed wheel by direct URL with `#sha256=`
([install guide](../guides/install.md#installing-a-published-wheel-with-pip)):

```bash
# kirocrew-uv.toml: [[index]] url = ".../feed/stable/simple/"
uv tool install --config-file kirocrew-uv.toml kirocrew
```

The CDN answers 404 for a project the index does not host (a CloudFront Function
on `feed/*`; S3 alone would answer 403), so uv moves on to PyPI for the
dependencies. Each link carries a `#sha256=` fragment that the installer
verifies, giving the same fail-closed integrity as the feed. Because CloudFront with OAC does not resolve directory
indexes, the workflow uploads both `.../simple/kirocrew/index.html` and the
literal trailing-slash key `.../simple/kirocrew/` that pip requests, using
`s3api put-object` (an `s3 cp` to a trailing-slash destination silently writes a
different key). The project page is merged with the live one so prior versions
stay installable, and a non-200/non-404 fetch aborts the step rather than
truncating the version history.

Every link carries `data-requires-python`, so pip on an older interpreter refuses
with "Requires-Python >=3.12" instead of falling back to a release from before the
floor was raised. A new link takes the wheel's own `Requires-Python`; the merge
keeps each link's attributes, and stamps any link published before the attribute
existed with `>=3.12`. That stamp is deliberate even where a pre-0.6 wheel's
METADATA says `>=3.10`: this index serves only the supported 3.12+ line
([decision](../decisions/2026-11-09-pip-older-than-3-12-is-refused-not-given-a-pre-0-6-release.md)).
`pip install --ignore-requires-python` is the escape hatch.

Every branch that can tag a release must merge the page the same way, because a
tag runs the workflow from its own commit. A release branch whose merge still keeps
only bare links would publish a page holding just its own link and drop the
channel's whole version history. So a release branch cut before links carried
attributes takes the attribute-keeping merge pattern before its next tag.

### The `kirocrew-client` package is on PyPI

The standalone Python client in `packages/kirocrew-client-py/` is the one
package this repository publishes to PyPI from a tag, as `kirocrew-client`.
The install lines in the docs pin the version (`kirocrew-client==<version>`),
so a release bumps them with `pyproject.toml`;
`packages/kirocrew-client-py/tests/test_packaging.py` checks they match.
`publish-client-py.yml` runs on a pushed `kirocrew-client-v<version>` tag, and
fails unless the tag version equals the `version` in
`packages/kirocrew-client-py/pyproject.toml`. It copies the repository's
`LICENSE` into the package, beside the package's own `NOTICE`, builds the sdist
and the wheel, fails unless both carry those two files unchanged, runs `twine check --strict`, and uploads them with PyPI Trusted
Publishing from the `pypi` environment. No API token is stored. To retry a
failed upload, a maintainer uses "Re-run failed jobs" on the original run, which
reuses the files the `build` job checked. The upload sets `skip-existing`, so a
rerun skips the files already on PyPI and uploads the rest.

A tag push runs the workflow file from the tagged commit, so no check inside the
workflow can stop a tag on an unmerged commit. Setup, once, before the first
`kirocrew-client-v*` tag, in this order:

1. A repository admin extends the tag ruleset `release-tags-admin-only` to
   `refs/tags/kirocrew-client-v*`, so only admins can create such a tag.
2. A repository admin creates the `pypi` environment, limits its deployments to
   tags matching `kirocrew-client-v*`, and adds required reviewers.
3. Only then, the Trusted Publisher for `kirocrew-client` is added on PyPI:
   owner `kirodotdev`, repository `KiroCrew`, workflow `publish-client-py.yml`,
   environment `pypi`.

Done the other way round, there is a window in which PyPI trusts this workflow
while any user with push access can still push such a tag, and so publish a
version of `kirocrew-client`.

### The `kiro-crew` crate is on crates.io

The Rust Crew API client in `packages/crew-sdk/rust/` is published to
crates.io as `kiro-crew` by `publish-crew-sdk-rs.yml`. A maintainer releases it
by pushing a `kiro-crew-rs-v<version>` tag; the run fails unless the tag version
equals the `version` in `packages/crew-sdk/rust/Cargo.toml`. The `build` job,
which holds only `contents: read`, runs the offline tests, copies the
repository's `LICENSE` into the crate, beside the crate's own `NOTICE`, fails
unless that copy is the only uncommitted file, writes the spec stamp
(`src/generated/spec.sha256`, the SHA-256 of the bundled spec), fails unless the
crate holds only the library sources, the spec stamp and the top-level files,
packages it (which also builds the packaged copy), and records the `.crate`'s SHA-256. The `publish` job runs in the
`crates-io` environment with `id-token: write`. It packages the same commit
again, stamp included, with `--no-verify`, so no build script runs, fails unless
the SHA-256 matches, and only then trades its OIDC token for a 30-minute crates.io token
through `rust-lang/crates-io-auth-action` and runs `cargo publish`. The action
revokes the token when the job ends. crates.io refuses a version it already
has, so a `workflow_dispatch` run on the same tag retries only a publish that
failed.

crates.io lets a trusted publisher be added only to a crate that already
exists; `kiro-crew` 0.0.0 holds the name. Setup, once, before the first
`kiro-crew-rs-v*` tag, in this order:

1. A repository admin extends the tag ruleset `release-tags-admin-only` to
   `refs/tags/kiro-crew-rs-v*`, so only admins can create such a tag.
2. A repository admin creates the `crates-io` environment, limits its
   deployments to tags matching `kiro-crew-rs-v*`, and adds required reviewers.
3. Only then, an owner of `kiro-crew` on crates.io opens the crate's Settings,
   Trusted Publishing, adds a GitHub publisher: repository owner `kirodotdev`,
   repository name `KiroCrew`, workflow filename `publish-crew-sdk-rs.yml`,
   environment `crates-io`.
4. A maintainer pushes the first tag, `kiro-crew-rs-v1.0.0-preview.0`, on the
   merged commit, and a reviewer approves the `crates-io` deployment.
5. Optional, once trusted publishing has worked: on the same page, tick
   "Require trusted publishing for all new versions", so an API token can no
   longer publish the crate.

Done the other way round, there is a window in which crates.io trusts this
workflow while any user with push access can still push such a tag, and so
publish a version of `kiro-crew`.

### Platform wheels carry the KAS engine

Beside the pure `kirocrew-<v>-py3-none-any.whl`, every fresh build publishes one
wheel per host the KAS engine runs on (#39623): `kirocrew-<v>-py3-none-<tag>.whl`
for `manylinux_2_28_x86_64`, `manylinux_2_28_aarch64`, `macosx_11_0_arm64` and
`macosx_11_0_x86_64`. Each is the pure wheel plus the pinned engine and its Node
at `kiro_crew/_kas_engine/<pin>/`, so install and update need no engine download
and code and engine switch together. Windows and every other host keep the pure
wheel and `kirocrew kas install`, which stays the fallback and migration path.

- **Build.** `build-platform-wheels.yml` (after `build-wheel.yml` in the same run), one leg per tag on the host
  it is for: `scripts/kas_platform_wheel.py build` stages the engine with the
  backend's own installer (every byte against the pinned manifest, the staged Node
  run once) and `trim_for_shipping`, writes the engine's notices into the tree
  (`packaging/kas_notices.py`, as the desktop staging does; a package with no
  license text fails the leg), then writes the wheel. Each leg is also its
  wheel's gate: `verify` fails unless the wheel holds the pinned engine with the
  manifest's digests and a Node for its tag, and a clean install must report
  `(built into the wheel)` with nothing downloaded and pass the same
  `python -I -m pip check` the update runs before it promotes a new venv
  (`pip install` reads only the filename's tag, `pip check` reads the WHEEL
  headers). A failed leg fails the
  reusable workflow, so the release publishes nothing.
- **Publish.** `publish-cli.yml` re-runs `verify` over all four (a missing tag
  fails the job), attests them, and for each writes `<prefix>/<wheel>`,
  `<prefix>/cli-manifest-<tag>.json` and, when the pure feed advanced,
  `feed/<channel>/latest-cli-<tag>.json`: the same signed schema as
  `latest-cli.json`, naming that tag's wheel. `latest-cli.json` itself is never
  changed, because released clients refuse any field they do not know. The
  checksums go to `<prefix>/SHA256SUMS-platform`, and the channel's PEP 503 page
  lists the platform wheels too, so an install from the channel index takes the
  platform wheel by tag on its own.
- **Clients.** `wheel_engine.fetch_verified_manifest` and `cli.sh` read
  `latest-cli.json` first: it names the channel's version. On a host with a tag
  (`wheel_engine_platform.host_wheel_tag`; Linux needs glibc 2.28) they then read
  `latest-cli-<tag>.json` and use it only when it names that same version; absent
  (403/404) or another version leaves the pure wheel. A pinned `cli.sh --version`
  installs the pure wheel.
- **Promotion.** A stable promotion republishes the RC's bytes from the promotion
  bundle, which carries no platform wheels yet, so a promoted stable publishes the
  pure wheel alone. Its platform manifests keep naming the previous version, which
  the same-version rule above ignores, and its clients get the engine from
  `kirocrew kas install`. The stable-to-insider mirror is the same case.
- **Engine guarantee.** No supported install runs without its engine: the platform
  wheels are gated above, a desktop build in CI refuses `BUNDLE_KAS=0`
  (`packaging/build-desktop.sh`), an update refuses to switch when the new
  release's `kas install --if-in-use` fails whatever `agent.kas_bundle` says
  (`platform/release_apply.py`), and a pure-wheel install that has no engine gets
  it at the first gateway start (`acp/kas_engine_startup.py`), which reports a
  failure loudly (`kirocrew kas status` and `kirocrew doctor` fail).

### The CLI bundle

A machine that can reach only the download host cannot fetch Python or the
dependency wheels (#56946). For the newest nightly, `publish-cli-bundle.yml`
publishes one bundle per Linux CPU type that holds both. Nothing reads it yet.

```
cli/nightly/<version>/kirocrew-bundle-<version>-<tag>.tar.gz   immutable
cli/nightly/<version>/cli-bundle-manifest-<tag>.json           immutable
feed/nightly/latest-cli-bundle-<tag>.json                      pointer, no-cache
```

`<tag>` is `manylinux_2_28_x86_64` or `manylinux_2_28_aarch64`.

- **It is not part of the nightly.** The lane has its own schedule and starts from
  the nightly the public feed already serves, so a red bundle build, gate,
  signature or upload cannot fail, delay or change a release. A version whose
  bundle failed is tried again on the next tick while the feed still serves it. A
  nightly replaced in the feed before a tick gets no bundle.
- **Build.** `build-cli-bundle.yml` runs `packaging/build-cli-bundle.sh` on each CPU
  type with no secret and no cloud role: Python from
  `packaging/pins/python-standalone.env`, and every wheel a default install with the
  `memory-index` extra takes. The same workflow runs on a pull request that changes
  the build.
- **Gate.** `packaging/verify-cli-bundle.sh` installs Crew from the bundle in a glibc
  2.28 container with the network off, and checks that a changed wheel is refused.
- **Publish.** The `prod` job refuses a bundle whose sha256 is not the one the gate
  passed, then signs with the CLI manifest key. The manifest is the platform wheel's
  own signed fields plus `wheel_size`, `bundle_url`, `bundle_sha256` and
  `bundle_size`, under the schema `kirocrew-cli-bundle-manifest-v1`
  (`packaging/signing/cli-bundle-manifest.py`).
- **What the hashes prove.** `requirements.txt` pins every wheel by sha256. Only
  `usearch` and `numkong` are held to a lock in this repository
  (`accelerator_locks/memory-index.txt`). The rest are resolved from PyPI when the
  bundle is built, among files uploaded by the wheel's signed `pub_date` (so
  newer releases do not change a rebuild), and hashed as downloaded:
  those hashes prove the bundle did not change afterwards, not that PyPI served a
  good file.

## The macOS trust chain

`sign-and-notarize.yml`, four jobs, called with `write_feed: true` by both
triggers. Nothing about it is caller-specific: the trigger files carry only
version derivation and `uses:` calls. Both triggers call it three times — once
for the universal DMG and once per single-arch DMG (`mac_variant: arm64 | x64`,
`mac_artifact: unsigned-build-darwin-<arch>`); with the variant empty every
name below is the literal it always was, with it set every shared name carries
`-<arch>` and the channel file moves to `feed/<channel>/<arch>/latest-mac.yml`.
The zip inside the gated artifact is `notarized-<arch>.zip` on a single-arch
leg (`notarized.zip` on the universal one) because the stable promotion bundle
holds all three legs' files in one flat directory: on a byte promotion every
leg downloads that one bundle and picks its own zip and DMG out of it by name,
the same name the fresh path wrote into its own gated artifact. On `release.yml`
the two single-arch callers are required lanes beside the universal one:
`record-promotion`, `github-release` and `record-stable-promotion` all wait on
all three, and the release page carries `KiroCrew-<v>-{universal,arm64,x64}.dmg`
with the matching `*-mac.zip`. `nightly.yml` and `release-lts.yml` each split
their three calls in two with the `stage` input: `sign-and-notarize*`
(`stage: prepare`: `sign` and `notarize`, nothing public) starts as soon as
`build-desktop` is done, and `publish-macos*` (`stage: publish`: `blockmap` and
`publish`, reading the same run's gated artifact) waits for it and for the
caller's publish gate: the nightly's publish gates on `nightly.yml`,
`release-candidate-tests` on `release-lts.yml`. That takes signing and Apple
notarization off the back of the macOS test suite and of the LTS candidate
suite. Only `release.yml` leaves `stage` empty and runs the four jobs as one
call.

1. **sign** (ubuntu). Flattens the build artifacts, attests SLSA provenance for
   the wheel, sdist, and AppImages (not the mac zip or DMG, whose bytes are not
   final yet; each Linux publish lane also attests its own artifact), uploads
   everything to `pre-signed/`, extracts the `.app` from the
   `*-mac.zip`, and submits it to CDSigner with a manifest generated at sign
   time from the actual bundle contents by
   `packaging/signing/generate-manifest.py`. `packaging/signing/sign.sh` polls
   every 30s with a 45-minute ceiling. `awscurl` is installed **before** AWS
   credentials are configured, so a drifted release of it can never observe the
   signing credentials.
2. **notarize** (macos-15). `packaging/signing/notarize.sh` submits and polls
   within a 60-minute budget (`NOTARIZE_BUDGET_SECS` in `sign-and-notarize.yml`),
   retrying transient status errors; `stapler staple`
   then runs before a
   fail-closed `spctl --assess` that must report `Notarized Developer ID`. On an
   `Invalid` verdict the itemized Apple log is printed. The branded
   electron-builder DMG is then converted to a writable layout template; its
   unsigned app is removed and replaced with the stapled app before the image
   is shrunk and recompressed. This preserves the Finder background and icon
   positions while ensuring no unsigned app survives. The resulting DMG is
   signed by a second CDSigner task with a `type: "app"` manifest that names the
   DMG as its output, notarized,
   stapled, and held to the same `spctl` gate. The DMG signature is load-bearing
   twice over: an `hdiutil` DMG carries an adhoc signature that the Apple notary
   accepts but Gatekeeper treats as "no usable signature" ("app is damaged" on
   drag-out), and an unsigned DMG cannot be stapled at all (`stapler` Error 73),
   so first-install verification would need network. The stapled DMG is attested
   after stapling, because stapling changes the shipping bytes. The job ends by
   attaching the gated artifact, which is the sole input of everything
   downstream. The Apple credential is fetched from AWS Secrets Manager at
   runtime, masked, scoped to single steps in this job, and never written to
   `GITHUB_ENV`, a file, or a log.
3. **blockmap** (ubuntu, no credentials). Builds the differential-update
   blockmap from the notarized zip with the pinned electron-builder. A failure
   here costs that version's differential updates, not its publication.
4. **publish** (ubuntu). Copies the gated zip and DMG to the distribution
   bucket, writes the blockmap beside the zip when it was built from the bytes
   the CDN serves, writes `latest-mac.yml`, writes the legacy `latest-mac.json` bridge,
   then the human `latest/KiroCrew.dmg` alias. Separate from notarize so a
   transient S3 failure retries as a two-minute ubuntu job instead of repeating
   two Apple submissions, and so the expensive macOS runner never burns minutes
   on uploads. Its custom `if:` uses `always()` and checks the dependency result
   explicitly: an ordinary publish requires successful notarization, while the
   byte-reuse path requires that sign/notarize was intentionally skipped.

Linux publishing is deliberately not in this workflow: the AppImage takes no
part in the macOS trust chain, so `publish-linux.yml` is its own lane. Linux has
no Gatekeeper equivalent and the AppImage is not code-signed by design; it ships
with its own in-lane SLSA provenance, attested before anything reaches S3, so a
CDN-served AppImage always carries verifiable provenance even when the macOS
workflow fails or is cancelled.

### Go-live ordering

Within every lane the order is fixed: versioned immutable bytes first, then the
feed, then the convenience `latest/` alias. A feed written before its artifacts
would hand clients a 403; an alias written before the feed would point ahead of
the go-live switch. Before writing a feed, the mac and Linux lanes re-fetch the
just-published object **through the public CDN** and compare its sha512 against
the digest the feed is about to advertise, failing closed on a mismatch. That is
what makes the tolerated 412 safe: a same-version re-run whose artifact differs
byte-for-byte would otherwise leave the old object published while the feed
described the new one, and every client would refuse to install.

Ordering **across** runs has two layers: the trigger workflows' `concurrency`
groups (a scheduled nightly cancels an in-flight older run, a manual nightly
and a release queue), plus
`scripts/check_feed_advance.py` before each mutable pointer write. The guard
compares the candidate with both the live CDN feed and repository tags; older
runs still publish immutable versioned assets but do not move feeds or aliases.

## Version stamping

The in-code `__version__` in `src/kiro_crew/__init__.py` is the source of truth
for non-tag builds. A tagged release overrides all three manifests at build
time. [Runbook: promoting an RC to stable](#runbook-promoting-an-rc-to-stable)
names the three files and why the base must stay a bare `X.Y.Z`.

| Channel | Desktop / semver stamp | CLI wheel (PEP 440) |
|---------|------------------------|---------------------|
| nightly | `0.2.0-nightly.20260708t061155` | `0.2.0.dev20260708061155` |
| insider | `0.2.0-rc.1` | `0.2.0rc1` |
| stable | `0.2.0` | `0.2.0` |

A bare stable tag rebuilds the cleared commit and stamps the bare version by
default. If `vars.STABLE_PROMOTE_BYTES` names that exact base, the build jobs are
skipped and the recorded candidate artifacts are reused unchanged; only that
escape hatch retains the candidate's `0.2.0-rc.N` / `0.2.0rcN` stamps.

Two stamps exist because the consumers disagree: Squirrel and electron-builder
need semver, the wheel needs PEP 440. `nightly.yml` reads the clock **once** and
slices it, because three separate `date -u` calls can straddle UTC midnight and
pair an old-day date with a new-day time, which would move the version backward.

The nightly semver shape is not cosmetic. Date and time are **one alphanumeric
identifier separated by `t`** (`<YYYYMMDD>t<HHMMSS>`), never a bare 14-digit run
and never two dot-separated numeric identifiers. One constraint forces it:
SemVer forbids leading zeros in a purely numeric prerelease identifier, and the
06:00 cron yields `HHMMSS=060000`. Inside an alphanumeric identifier the leading
zero is legal. (The Int32 digit-run overflow Squirrel.Windows imposed on a bare
timestamp no longer applies: the Windows target is NSIS, and `nightly.yml`
records the retired constraint.) The `t` separator is kept so the stamp stays a
single fixed-width identifier.

Ordering still works: the identifier is fixed-width and semver compares
alphanumeric identifiers lexically, which for a zero-padded `YYYYMMDDtHHMMSS` is
chronological. The `-nightly.` prefix is load-bearing (`auto-update.js`
`channelForVersion`, the instance guard's `identityFamily`, and
`packaging/build-desktop.sh`'s `*-nightly.*` glob all match on it).
`test/test_nightly_version_contract.py` pins every property above.

Seconds precision exists so no published key is ever overwritten: a date-only
stamp let two nightlies on one UTC date collide on the same
`signed/`, `notarized/`, and `cli/` keys.

**One collision trap:** any two prerelease tags sharing a base and a trailing
number collapse onto the same PEP 440 wheel version, because `release.yml` maps
by trailing number alone. `v0.2.0-rc.1` and `v0.2.0-insider.1` both map to
`0.2.0rc1`, and the second publish fails as a republish of an immutable key.
Stick to one convention (`-rc.N`) per base version.

### Version numbering policy

`__version__` in `src/kiro_crew/__init__.py` is the branch's DECLARED identity.
A tagged build overrides all three manifests from the tag (the table above), so
the in-code value is what a non-tag build reports and what the promote sequence
manipulates — the final byte stamp is decided by the tag, not this value.

- **On an insider release branch, `__version__` carries the RC suffix, and the
  tag matches.** The branch reads as what it is: `__version__ = "X.Y.Z-rc.N"`,
  tags `vX.Y.Z-rc.N`. Do not leave a release branch declaring a bare
  `X.Y.Z` while it is still cutting RCs. All three version files
  (`src/kiro_crew/__init__.py`, `pyproject.toml`,
  `website/electron/package.json`) use the **same dual-valid spelling**
  `X.Y.Z-rc.N` — valid SemVer and valid (non-canonical) PEP 440. The canonical
  PEP 440 form (`0.4.0rc4`) is forbidden in `__init__.py`:
  `packaging/build-desktop.sh` feeds `__version__` verbatim to
  electron-builder, which requires SemVer.
- **Promoting an insider line to stable is a three-step sequence:**
  1. **Drop the RC in a PR** — change `__version__` from `X.Y.Z-rc.N` to the bare
     `X.Y.Z`. This is the release commit; it also sets the base the stable
     display folds to (`_display_version`, see "Client auto-update").
  2. **Cut one more RC tag** (`vX.Y.Z-rc.<N+1>`) on that commit and let it
     soak. This bare-`__version__` commit is the promotion candidate.
  3. **Tag the bare `vX.Y.Z`** on the same commit. Stable rebuilds that
     cleared commit under the bare stamp by default; set `STABLE_PROMOTE_BYTES`
     only when exact-byte reuse is worth retaining the RC stamp.
- **`main` (nightly) is always one MINOR ahead of the active insider line.**
  While `release/0.4` stabilizes on insider at `0.4.x`, `main`'s `__version__`
  is already `0.5.0`. The release branch owns the version being shipped; `main`
  owns the next one. This keeps every nightly strictly newer than any RC of the
  shipping line, so a nightly user is never offered what looks like a downgrade
  to an RC.

**Why the display still folds even after step 1.** The candidate build stamps
from its RC tag, so its desktop and wheel bytes still carry `0.4.0-rc.N` and
`0.4.0rcN` even though the branch declares bare `0.4.0`. An ordinary stable
rebuild replaces those stamps with the bare version. The fold remains required
for insider display, legacy promoted installs, and the `STABLE_PROMOTE_BYTES`
path, where the candidate bytes are reused and cannot be re-stamped.

## CLI channel and the signed manifest

The wheel is a first-class channel target, not a byproduct: a Linux or EC2 host
tracks nightly, insider, or stable and installs from the same feed shape the
desktop uses. `publish-cli.yml` depends only on the built wheel and its own
KMS key, never on Apple or CDSigner, so a macOS signing failure cannot block a
CLI release. The same independence holds for `publish-linux.yml` (needs only
`build-desktop`) and `publish-docker.yml` (needs only the wheel).

Per-ARCH independence is narrower than that, and only the nightly lane has it.
`build-desktop`'s caller job aggregates all three build legs, so its result
cannot say which one failed. `nightly.yml` therefore passes
`soft_fail_arm64: true`: a failed arm64 build leaves the x64 publishers running
on their own artifact, and the arm64 publishers go red on their missing one
rather than skipping. `release.yml` keeps the coupling, because its run records
the stable promotion candidate and all three arm64 Linux roles are REQUIRED in
`scripts/release_promotion.py` -- an x64-only publish there burns immutable keys
for a version that can never be promoted.

`SHA256SUMS` sits beside the wheel for legacy tooling, but it is only a
corruption check. Authenticity comes from a canonical JSON artifact manifest
signed with a non-exportable RSA KMS key:

```json
{
  "algorithm": "RSASSA_PKCS1_V1_5_SHA_256",
  "channel": "insider",
  "key_id": "sha256:<SubjectPublicKeyInfo DER digest>",
  "pub_date": "2026-07-18T06:15:00Z",
  "python_requires": ">=3.12",
  "schema": "kirocrew-cli-artifact-manifest-v1",
  "sha256": "<wheel digest>",
  "signature": "<base64 RSA signature over canonical JSON without this field>",
  "version": "0.2.0rc1",
  "wheel_url": "https://download.crew.kiro.dev/cli/insider/0.2.0rc1/kirocrew-0.2.0rc1-py3-none-any.whl"
}
```

The signature covers sorted compact UTF-8 JSON of every field except
`signature`. The four signature fields are additive to the six legacy ones, so
older installers stay parse-compatible while a strict installer authenticates
the same object.

`cli.sh` embeds the public key and its expected `key_id` (the SHA-256 of the
PEM's DER encoding). Before any network I/O it requires OpenSSL, refuses an
unconfigured pin, materializes the key, and checks that fingerprint. It then
reconstructs the canonical bytes and verifies the signature, applies bounded
sizes plus duplicate-key and exact-field-set rejection, and validates the
authenticated channel, version, digest and canonical wheel URL against what was
requested, so even a valid signer cannot redirect the installer to another
origin. Only then does it fetch wheel bytes, and it re-checks them against the
signed digest. Missing key, missing signature, malformed or duplicate fields,
wrong key id, bad signature, redirect metadata, and digest mismatch all refuse
installation. There is no unsigned fallback.

Publication is configured as one unit: `publish-cli.yml` fails **before any
upload** when exactly one of `secrets.AWS_SIGNING_ROLE_ARN` and
`vars.CLI_MANIFEST_SIGNING_KEY_ARN` is set, rather than publishing an unsigned
manifest, and skips entirely when neither is (fork or feature branch). It also
refuses when `CLI_DIST_BUCKET` or `CLI_CDN_BASE` is unset, because the origin
bucket is private and a manifest must never advertise a raw S3 URL.
`pub_date` is derived from the source commit's timestamp rather than wall clock,
so a retried job produces a byte-identical manifest and the immutable write
still succeeds.

**The optional advance notice, `announce.json`.** Beside `latest-cli.json` the
feed may carry `feed/<channel>/announce.json`, which the gateway reads to draw
the About page's "Upcoming update" block (field schema and failure rules:
[learn-cron-dashboard](../system-specs/modules/learn-cron-dashboard.md), "Upcoming
update notice"). It is unsigned display text. No workflow in this repository
writes it; without the file the gateway draws no block.

Key provisioning, the `kms:GetPublicKey` + `kms:Sign` grant, and the rotation
procedure (dual-trust, never an in-place swap, because schema v1 pins exactly
one key) are in [../../packaging/signing/README.md](../../packaging/signing/README.md).

**The pinned key has three consumers, not two.** `cli.sh` and the gateway's
update-feed reader verify `cli-manifest.json` against it, and the gateway's
feature-video manifest (`src/kiro_crew/feature_videos_manifest.py`, schema
`kirocrew-feature-videos-manifest-v1`, using the shared verify core in
`src/kiro_crew/platform/feed_trust.py`) verifies against the same key. A rotation therefore
moves `cli.sh`, the feed publisher and the feature-video manifest publisher
together, and every hosted manifest a release still reads back (this release,
this minor's `.0`, and the `.0` of up to three earlier minors) must be re-signed
under the new key, or those installs lose their clips until the next publish.

`publish-installer.yml` mechanically enforces the rollout order rather than
trusting it. It publishes only from `main` (checked explicitly, because
`workflow_dispatch` lets a maintainer pick any ref and `environment: prod` does
not constrain that), checks out `main`'s tip rather than the event SHA (one live
copy, whose only correct content is latest reviewed `main`), fails loudly on
missing configuration instead of skipping green, refuses to publish an installer
that still pins `CLI_MANIFEST_KEY_ID="UNCONFIGURED"` or whose pinned id does not
match its embedded key, and refuses unless **every live channel feed** verifies
against that pinned key using the same `cli-manifest.py verify` checks the
installer runs. A channel serving no feed at all is skipped with a warning,
since publishing is not a regression for it.

### Breaking releases: the forced-update floor

A release that older clients must not keep running against (a feed-schema
break, a protocol break, a data migration without back-compat) declares a
**minimum supported version** in [`packaging/MIN_VERSION`](../../packaging/MIN_VERSION):
one bare release version on its own line (comments and blank lines are
ignored; more than one value line fails the publish). Every CLI feed manifest
published from a commit carrying that value embeds it as the optional signed
`min_version` field.

What each consumer does with it:

- **Running gateways** compare the floor against their own version on the
  normal feed check — after verifying the manifest's signature against the
  same pinned key the installer uses (`platform/feed_trust.py`), because the
  floor coerces the UI and a tampered feed must not be able to hold every
  dashboard hostage. Versions are folded per channel first (a promoted
  stable build's `0.3.0rc13` stamp IS the `0.3.0` release). Below the floor,
  `update_required` turns true on the status frame and
  `GET /api/update/check`. The gateway itself keeps running, and every
  verification or parse failure degrades to an ordinary update: the floor fails
  toward freedom, never toward coercion.
- **Desktop bundles and containers** take no update verdict from the CLI
  feed, and read it for this one field. Neither has a channel file, so the
  lane is the one the running build was cut from (an LTS desktop reads
  `lts`; a promoted stable build with an rc stamp reads stable). The gateway
  verifies that lane's `latest-cli.json` the same way and keeps the floor
  only when it is below it. A desktop bundle's offer and bytes stay the
  app's own feed's, which is published apart from the CLI's. A container keeps
  the floor only once the newer image can be pulled from GHCR.
  Before the image is published the container shows nothing, because a floor
  with nothing to pull asks for what nobody can do. The signature check runs
  `openssl` from fixed folders only: on Windows, which has none in its system
  folders, first the copy Git for Windows installs in its default Program
  Files folder, then the system folders; elsewhere the system folders. Any
  other Windows host drops the feed floor like any unverified one; the policy
  floor does not depend on it. The upgrade command `kirocrew update` prints for
  a plain `pip` install checks the same document itself and does not use the
  Git for Windows copy yet, so on Windows it gives the manual install steps
  instead of a pinned command.
- **The installer** verifies the field's format and otherwise ignores it — it
  always installs the signed version, which is exactly how a floored install
  gets satisfied.
- **The enterprise governance pin** (`updates.min_version` in
  `security_policy.json`) is independent and OR'd with the feed floor;
  either alone makes the update mandatory.

Rules for setting the floor:

- Set it to the first version old clients can safely land on — usually the
  breaking release itself.
- Never set it in the same release that introduces floor support: clients
  only learn to read the field after updating once, so a floor only moves
  clients that already run a floor-aware build.
- The floor locks a desktop app's prompt only once the app's own feed offers
  a build that reaches it. After a floored release, check that feed as in
  [Verifying a release](#verifying-a-release).
- Clear or lower it only to roll back a mistake; installs above the floor are
  never affected. `cli-manifest.py` refuses a floor above the manifest's own
  version and any non-bare-release value at publish time.

### Raising the Python floor

A managed-venv install updates with the engine of the version it already runs
(`platform/wheel_engine.py`), which builds the new tree on its current
interpreter and cannot provision another. That engine refuses, before any
download, a release whose signed `python_requires` its interpreter fails, and
the gateway then sends one notice per release instead of retrying a build that
cannot succeed. Builds without that precheck fail late, after downloading and
building, on every update cycle. The installer is the only way such a host moves
onto a newer Python, and it provisions the one series its own pin names
(`UV_PYTHON_SERIES` and the `python3.X` candidate order in `cli.sh`). So a floor
is raised in a fixed order:

1. Ship the precheck in a release first.
2. Bump `cli.sh`'s `UV_PYTHON_SERIES` and its candidate order to a series that
   satisfies the new floor, on `main`. `cli.sh` is one root object every channel
   reads (`publish-installer.yml`), so this reaches every channel at once.
3. Only then raise `requires-python` in a later release.

### Installing and switching channels

The user-facing install commands, channel persistence, exact-version pinning,
managed interpreter/venv layout, and source-update behavior live in the canonical
[install guide](../guides/install.md). For release engineering, the distinction is
that a channel install reads the mutable signed feed, while `--version` resolves
the immutable `cli/<channel>/<version>/cli-manifest.json`; source-checkout updates
do not consume either channel feed.

## Client auto-update

The desktop updater is `electron-updater` in `website/electron/auto-update.js`.

**Raising the `electron-updater` version is a deliberate re-verification event.**
The updater's error attribution compares error *objects* — it tells a check's own
failure apart from an install's by identity — and that works only because
`AppUpdater.checkForUpdates()` hands the SAME object to the `error` event and to
its own rejection. Nothing in the library documents that pairing, so
`website/electron/test/electron-updater-error-identity.test.js` asserts it against
the installed source rather than a mock. It fails, rather than passing vacuously,
when `CI` is set and the library is not installed, and is skipped elsewhere. If
that test fails after a bump, it is not flaky and it is not the test's problem: the library rewrapped the error, and
the attribution scheme in `runtime/update/feed-lane.js` and the check lifecycle it reads from `runtime/update/freshness-gate.js` — not one line of it —
needs re-reading before the bump lands. The same file pins the premise the Download
click rests on: `downloadUpdate()` fetches only what `doCheckForUpdates()`, the
event-emitting check, stored in `this.updateInfoAndProvider`, and
`getUpdateInfoAndProvider()`, the read that emits nothing, never sets it. That is why
the click's freshness gate in `runtime/update/feed-lane.js` runs a real
`checkForUpdates()` rather than a read; when that test fails, re-read that gate before
the bump lands. The pre-install gate in `runtime/update/freshness-gate.js` is the one
that reads: `isUpdaterActive()`, then `getUpdateInfoAndProvider()` judged by
`isUpdateAvailable()`, the rule `doCheckForUpdates()` decides with.
`electron-updater-error-identity.test.js` also asserts that none of the three emits an
event and that a check still decides with that rule; when that test fails, re-read the
pre-install gate. The version range stays a caret on purpose: `npm ci` builds
from `package-lock.json`, so resolution is already exact in CI, and the canary is
the general guard for both premises rather than a frozen version number.

It runs in packaged macOS, Linux and Windows builds: `SUPPORTED_PLATFORMS` is
exactly `{darwin, linux, win32}`.
On macOS electron-updater's `MacUpdater` downloads the archive itself and serves
it to Electron's built-in `autoUpdater` (Squirrel.Mac) over a loopback proxy, so
the atomic bundle swap is unchanged and `NSURLCache` is no longer in the feed
path. That way is for an update the app could not prepare; see "A macOS update is
unpacked before the quit" below. On Linux the install shape decides: an AppImage is replaced in place (so
the directory holding it must be writable, which `bundle-location.js`'s
`canUpdateLinuxInstall` gates on; how a power cut is kept from damaging it is under
"An AppImage update is on the disk" below), while a deb or rpm is handed to
`dpkg`/`rpm` behind an elevation prompt by electron-updater's `DebUpdater` /
`RpmUpdater`. `classifyLinuxInstall()` picks the shape from three positive
signals — `resources/package-type`, `$APPIMAGE`, and an `/opt` install path —
and a package whose FORMAT cannot be named is refused rather than pointed at
another format's feed. On Windows `NsisUpdater` reads
`latest.yml` and runs the NSIS installer, verifying the download's Authenticode
signature **fail-closed** against the `publisherName` pinned in
`website/electron/package.json`. That verification is why `publish-windows.yml`
refuses to publish an installer whose signature or signer does not check out: a
bad publish would not degrade updates, it would fail every client's update at
once.

**An AppImage update is on the disk before the restart is offered.** electron-updater
deletes the running file, moves the download to its place with `mv -f` and starts it, and
syncs none of it. The new name can be on the disk minutes before the bytes, so a power cut
in between would leave a piece of the new AppImage and no old one.
`runtime/update/appimage-disk.js` therefore syncs the verified download and its folder, and
the lane reports `downloading` until that is done; nobody waits at the restart. The move is
then a rename: a power cut leaves the old AppImage or the whole new one, or, in the
milliseconds between the delete and the move, the whole download in the update cache. When
the AppImage is on another file system than that cache, `mv` copies the file and deletes the
download, and a separate `sync -f` that outlives the app writes the copy. Only a power cut
before that `sync` ends can still damage it. A disk that refuses a sync costs one line in
the launch log, not the update. A deb or rpm is the package manager's to write.

Two Windows details do not generalise from the other platforms:

- **Windows has exactly one channel file, whatever the arch.**
  `Provider.getChannelFilePrefix()` appends an arch suffix for linux alone and
  returns `""` for win32, so `NsisUpdater` always requests `latest.yml`. A second
  Windows arch is a second entry inside that one file, never a second feed, and
  it also has to contend with `Provider.findFile()` disambiguating entries by
  matching `process.arch` against the URL path.
- **A Windows update is unpacked before the quit and switched in by it.** After
  `update-downloaded` the feed lane has the verified installer unpack the new version
  beside the running one (`runtime/update/win-prepare.js`, `--prepare`) and reports
  `downloaded` when that is done; until then it reports `downloading` with
  `stage: "preparing"`, and the page says that the update is prepared. The quit then
  runs it with `--updated /S`: two renames and no window. An all-users install cannot be
  prepared, because the app may not write its folder. The quit passes `/allusers` for it: by
  itself the installer would update a person's own install that is there too. When nobody
  consents to the administrator prompt, the run ends there: no box, and the app stays closed. The app knows from the file
  `resources\INSTALLED-FOR-ALL-USERS`, which the installer puts there, also when `--prepare`
  has not answered yet or failed. Without the file, exit code 4 of `--prepare` says so. Every
  other Windows update goes through `quitAndInstall` with `isSilent=false`: an installer that
  does not carry the `KiroPrepare` mark, or one whose preparation could not even be started. For
  these, for all users and after a preparation that failed `build/installer.nsh` skips the
  Welcome, install-mode and Finish pages, shows the unpacking and ends by itself. The app
  comes back after every quit that puts one in (`--force-run`; for `quitAndInstall`
  `autoRunAppAfterInstall` decides it, see "Updates install on the user's quit" below): in
  front after a restart, and after a plain quit behind the other windows (`--open-behind`,
  `opened-behind.js`). An update that could not go in brings back the version that is there,
  once in a row. Two runs do not carry that option: `quitAndInstall`, which cannot pass it,
  and that of an older installer, which does not know it. The app then opens as after a
  restart. After an update that did not go in, the start with `--updated` and the record of
  the install tell (`noteWithoutUpdate`), and the plain quit after that leaves the app closed
  with these two, whether the update goes in or not. An older app does not give `--force-run`
  at a plain quit and stays closed. `/S --updated` from a released app also gets the visible
  form.
  The downloaded installer owns this contract: one from before it, after a downgrade
  or a channel switch-back, shows its own older flow.

**A macOS update is unpacked before the quit too, and the quit exchanges the two
versions.** After `update-downloaded` the feed lane reports `stage: "preparing"` as on
Windows while `runtime/update/mac-prepare.js` unpacks the zip into a new folder
`~/Library/Caches/<app>-update.noindex/unpacked-*`, checks the unpacked app the way Squirrel
does (`codesign --verify --deep --strict --all-architectures` against the running app's
designated requirement, then the version), and only then runs its main program once as Node
with an empty script. That run is what the preparation is for: macOS looks through a new app
for malware before its first program runs, 5 s for a copy of this one on a fast disk and
17 s on a slow one, and keeps the answer by volume and file id (`policy_scan_cache` in its
`ExecPolicy` database). A rename keeps the file id. A copy does not, and Squirrel's ShipIt
installs a copy, so an update that goes in through ShipIt waits for that look at its first
start whatever was done before. For the run the folder is called `.app`, or macOS looks at
the one program only; after it the folder is called `next`, so that LaunchServices never
opens the waiting version for a link. Somebody can have changed the program since its check,
an agent in its sandbox too, so it runs where it can do nothing (`apart()` in
`mac-switch.py`): in a sandbox (`sandbox-exec`) that lets it read itself and the system and
denies everything else, without the environment of this app, which can hold a key, and as an
app of its own (`responsibility_spawnattrs_setdisclaim`),
because macOS counts any other child as a part of the app that starts it, with the person's
leave for the microphone and the screen. A macOS that cannot do this leaves the update to
Squirrel. All of it runs with the `utility` clamp of
`taskpolicy`, so the person's own work goes first. `-b` made it four times longer, and 15
times on a busy Mac, for a person who has clicked Download.

The quit checks the signature again beside the gateway stop, because the folder is the
person's own and hours can lie between. That takes 2 to 3 s, and 4 to 6 s from a fast disk
when the files are no longer in memory; after 60 s it is ended and Squirrel installs the
download. Then the quit starts
`runtime/update/mac-switch.py` in the running app's bundled Python. It waits for the app's
process to end, exchanges the two bundles with one rename (`renamex_np`, `RENAME_SWAP`), so
there is an app at every moment, opens the app again, and deletes the
old version half a minute later. Nothing is armed before
the quit: an app that is quit, killed or crashes without the install stays as it is, and a
withdrawn update is deleted. A quit ends an unpacking that still runs. After a crash it goes
on, which is why every attempt has a folder of its own; the next one deletes the others.
The folder's name also has the zip's in it, which says for which processor the update is.

**What goes in is what that check saw.** Any program of this person can write to the folder,
so just before the check the quit takes a stamp of the unpacked app: the name, the file id and
the change time of everything in it (`stamp()` in `mac-switch.py`, 0.2 s). Every write sets a
file's change time, and no program can set it back. `mac-switch.py` compares the stamp after
the exchange, because then nothing lies between the look and the use any more. If it differs,
the old version is put back and opened, and Squirrel installs this update the next time. What
could be changed later from another place gets no stamp and is left to Squirrel as well: a
file with a second name, a disk that is mounted in the app. What stays open is a program that
has had a file of the update open for writing since before the check, or that changes one and
also stops `mac-switch.py` in the fifth of a second between the exchange and the look.

Squirrel still installs, as before, what cannot be prepared: an app that this person may not
change (Squirrel asks for an administrator), an app on another disk than the home folder,
too little free disk space (four times the zip), a quit during the preparation, a
preparation that the repeated install at the start (`install-retry.js`) has waited 3 minutes
for, and a version that an exchange did not get in once (`refused` in the same folder),
because macOS refused it or because the update had been changed. It is never both: the lane
hands Squirrel the zip only when the preparation does not take the install.

**On macOS every quit that puts in an update opens the app again.** After a restart it comes
back in front. After a plain quit the person does something else by then, so it comes back
behind that: `open -g` starts it in the background, and with `KIROCREW_OPENED_BEHIND` in its
environment the app shows its window behind every other one and never takes the keyboard
(`opened-behind.js`; `open -g` alone is not enough, because a window that Electron shows the
ordinary way activates the app). Saved fullscreen and "always on top" wait until the person
comes to the window, and Mochi's chat panel stays away on such a start. Somebody who clicks
the app gets it back in front, up to the moment in which the quit hands the update over, well
under a second before the app ends. An update that Squirrel installs always comes back in
front: its ShipIt opens the app and knows no other way. Windows does all of this
through its installer (above). On macOS a Crew home or a port that was chosen for this start
alone (`KIROCREW_HOME`, `KIROCREW_PORT`) holds for the next one too, but not after Squirrel;
nothing else of the app's environment is taken over.

- An update that could not go in brings the version that is there back in the same way,
  whether the exchange or Squirrel refused it, a gateway of this app could not be stopped,
  or another person has the app open in their own login of this Mac. No install window opens at such a start: the update waits for the next
  quit. If that one fails too, the app stays closed, or nobody could quit it.
- A quit that has no update to put in leaves the app closed: none is waiting, a newer one
  has replaced it, or the switch for automatic updates is off by now.
- A log-out, a restart or a shut-down of the Mac installs nothing, opens nothing and is not
  held up, also when it comes while a quit is putting an update in. macOS tells the app in the quit
  request itself (`powerMonitor`'s `shutdown` comes just before `before-quit`). The update
  waits for the next quit.
- An update that waits is on record (`waits` in `install-retry.js`). The first check after the
  next start stages it again, without another click when the person had chosen it, the card
  says that it installs at the quit, and no start opens the install window for it.
- An externally managed install does none of this. Its own lane decides
  ([desktop-app.md](desktop-app.md#externally-managed-installs-repackagers)), pinned by
  `website/electron/test/managed-as-before.test.js`.

`SUPPORTED_PLATFORMS` is necessary but not sufficient: a channel can lack a
desktop publish lane entirely, which is what `KNOWN_CHANNELS` and
`channelHasLane()` record. There is deliberately no Windows-specific channel set:
every channel in `KNOWN_CHANNELS` publishes Windows, so a separate set would be a
declaration claiming a restriction that does not exist. A channel with no lane
reports `disabled: "channel"` rather than arming an updater that can only 404.
`test_the_updater_offers_exactly_the_channels_that_publish_windows` in
`test_windows_signing_contract.py` pins `KNOWN_CHANNELS` to the callers that
actually invoke the lane, in both directions, so the two cannot drift -- and if a
channel ever loses its Windows lane, that test fails until the restriction is
reintroduced.

The client resolves `{feedBase}/{channel}/` as a **directory** (the trailing
slash matters: without it `new URL("latest-mac.yml", base)` replaces the last
segment and resolves the wrong channel) and the library appends the platform
filename. The feed base defaults to `https://updates.crew.kiro.dev/feed` and is
overridable through `KIROCREW_UPDATE_FEED`, which enforces HTTPS except on
loopback so the local harness works. The yml lives on the pointer host while
`files[].url` entries are absolute byte-host URLs; electron-updater's
`newUrlFromBase` ignores the base for absolute URLs, which is what preserves the
split. First check runs 30s after launch, then every 4 hours.

Feed shape (electron-updater channel metadata, exactly what electron-builder
generates). `sha512` is **base64 of the raw digest**, never hex, because
electron-updater string-compares it and a hex value fails every download:

```yaml
version: 0.1.0-nightly.20260721t061155
files:
  - url: https://download.crew.kiro.dev/desktop/nightly/0.1.0-nightly.20260721t061155/KiroCrew.zip
    sha512: '<base64>'
    size: 123456789
  - url: https://download.crew.kiro.dev/desktop/nightly/0.1.0-nightly.20260721t061155/KiroCrew.dmg
    sha512: '<base64>'
    size: 234567890
path: https://download.crew.kiro.dev/desktop/nightly/0.1.0-nightly.20260721t061155/KiroCrew.zip
sha512: '<base64>'
releaseDate: '2026-07-21T06:22:13Z'
releaseNotes: ""
```

The zip is the update payload (the updater's `findFile` skips dmg/pkg); the DMG
entry is listed for tooling parity and stays the human first-install download,
which is why it also gets its own `desktop/<channel>/latest/KiroCrew.dmg`
permalink. Downloads are verified fail-closed against the feed's `sha512` before
install, and on macOS the unpacked bundle's code signature is validated as well, by
the app for a prepared update and by Squirrel.Mac for any other, which is precisely
why the feed may only ever point at signed artifacts.

`feed/<channel>/latest-mac.json` is a transition bridge for installs fielded
before the electron-updater migration, which poll that flat JSON and know
nothing about the yml. It advertises the same version and the same bytes, so an
old install updates once and never reads it again. Deleting it would strand
those installs permanently with a manual DMG re-download as the only escape.
`test_publish_feed_contract.py` pins it so it cannot be dropped silently; it is
safe to remove once no pre-migration installs remain.

Four updater policy flags each differ from the library default on purpose:
`autoDownload=false` (the library must never fetch from inside
`checkForUpdates`; whether a discovered update downloads without a click is a
separate preference read per discovery, and keeping the flag false is what
routes the automatic and the consented download through one guarded function),
`autoInstallOnAppQuit=false` (the default would swap the bundle on quit without
stopping the embedded Python gateway), `allowDowngrade=true` (the gate is
difference-based, so a feed pointed at an older version is offered, which is
what makes a channel switch-back work), and `allowPrerelease=true` (every
nightly and insider stamp is a semver prerelease and would otherwise be
invisible to its own channel). The library still refuses an equal version before
the `allowDowngrade` branch, which is what prevents a self-reinstall loop.

**Desktop updates download automatically once Update overnight is on (it is off
by default), and install overnight or on the next quit.** The gateway's `overnight_update` (read from
`GET /api/update/auto` with `overnight_update_tz`; Settings → About → Update
overnight) decides whether the `update-available` handler calls
`startDownload()` itself; the old `autoDownloadUpdates` store key is no longer
read, so an old off does not carry over. `runtime/update/overnight.js` runs the
desktop overnight cycle: shortly after local midnight (a per-night jitter of up
to 20 minutes, at most once a night; a version that did not come in is tried
again the next night, Settings > About names it (`overnight.failedVersion`) and
the next gateway the app starts posts its bell entry
(`overnight.takeNoticeEnvironment`; an LTS sign-in screen, which posts nothing,
hands it back for the gateway started after the sign-in, and a spawn that
failed hands it back for the dialog's Retry; a start on another version drops
it)), it installs the staged build through the lane's Restart now path, which
stops the gateway with `userStop=false` (so YOLO and chat trust survive) and
lets the gateway's graceful stop record the chats it cuts, which the first boot
of the new build resumes. It does not wait for idle. With nothing staged, the
night's first look is the lane's full check; every 15 minutes after it until
06:00 it looks again with `check({ installedOnly: true })` (`overnight.RECHECK_MS`),
so a build an install manager installs later that night still comes in that
night. When the first tick past a night's 06:00 end finds that the night never
ran while the app was running (the computer asleep from before its window until
after it, say), it leaves one `[update]` line naming that night. After a sleep
through several nights only the last is named, and a wake inside a later night's
window runs that night and names none. A managed `checkCommand` that honours `KIROCREW_UPDATE_CHECK_SCOPE`
makes no remote lookup for these looks; one that ignores it runs its full check,
and the feed lane skips them. It runs on macOS, Windows
and a Linux AppImage (`overnight.installsUnattended`); a .deb or .rpm asks for a
password, so it installs on the person's quit. On Windows a prepared update shows
no window at night; any other shows the installer's progress window and asks
nothing, an accepted known limit.
Otherwise a downloaded update lands on the user's own next quit. `autoInstallOnAppQuit` stays false on every
platform — on macOS that flag stages eagerly, which arms ShipIt to swap the
bundle on ANY exit (including exits that skip the gateway teardown) and cannot
be un-armed, so it would also defeat release retraction.

**Updates install on the user's quit, never while the app runs.** The Install
click ARMS the staged build (`install()` on the lane, `updateAPI.install()` in
the renderer): it does not stop the gateway, does not call `quitAndInstall` and
quits nothing, and the renderer is told with `armed: true` on the `downloaded`
state. The renderer reads that as finished, not as an install still in flight:
`useInstallDispatch` releases its latch, the modal and the About card say the
update installs when the user quits, and a Restart now action calls
`updateAPI.relaunch()`. An armed stage installs even when the auto-download preference is off,
because the user chose it. On Windows that choice outlives one start: when the person
opens the app while the installer of their quit still unpacks, it leaves the app alone,
and the next check stages the same version again without a click
(`waitsForQuit` in `runtime/update/install-retry.js`). So it does when a quit left the update
out because a gateway did not stop. When Windows ends the session the choice is mostly lost and
has to be made again: Windows ends the app without a quit, and seldom leaves a quit that has
begun the time to note it. An update that the installer could not put in brings back the version
that is there, and About says so. The install itself runs only from the `before-quit` handler, after the gateway has fully stopped, and that handler calls
`quitAndInstall(false, false)`. With
`isSilent=false` electron-updater ignores the second argument and reads
`autoRunAppAfterInstall` (default true), so the handler sets that property
first: false on Linux, where a plain quit's install does not relaunch the app. On Windows it
stays true, because the app comes back after every update. On macOS it stays true: Squirrel.Mac
brings the app back after
its swap anyway, and electron-updater hands Squirrel the update only when it is
true. A prepared update on macOS or Windows does not go through `quitAndInstall`. After a
plain quit the app comes back behind the other windows (above). `updateAPI.relaunch()` (Restart now) is a plain quit and
relaunch: with a stage, armed or automatic, the quit's install runs and then
relaunches (`quitAndInstall(false, true)`); when the quit installs nothing it is
`app.relaunch()`. The maintainer's
rulings are
the 2026-11-10 decision "updates never restart a running gateway".
The managed lane follows the same rule with its own commands; see
[desktop-app.md → Externally-managed installs](desktop-app.md#externally-managed-installs-repackagers).

**A stage is re-verified against the feed before it installs, so an install
always applies the NEWEST build.** A download can sit staged for hours while
newer releases publish, and installing it then applies a superseded build the
user must immediately update again. The quit-time install therefore calls
`verifyStageIsLatest` (`website/electron/runtime/update/freshness-gate.js`, composed by `feed-lane.js`) first.
It reads the feed without a check: electron-updater's own fetch and its own
"is there an update" rule (the version, the build's minimum OS version and the
staged-rollout share), with no update event and nothing touched, judged by the
same function the `update-available` handler uses, so the direction gate decides
rather than a second copy of that rule. A check already in flight is waited for
instead, and its handlers' verdict is read back out of the stage. Four outcomes:

- `latest` — the feed still serves the staged version, so the install proceeds.
- `superseded` — a newer build published, or the release was retracted. The
  install is REFUSED and the quit explains why in a native notification (below);
  the next launch's check offers what the feed serves then.
- `channel-changed` — the stage came from a channel this install no longer
  follows, or the check that judged it was sent to one. Every stage and every
  offer records the channel whose feed served it, so the install is REFUSED
  whether the switch came before the click or during the wait, and whether or
  not the feed answered: fail-open never crosses channels. A promoted release
  the selected channel also serves is the same build, so that channel's check
  takes the stage over and it installs. On the manual path the card shows
  `checking` while the selected channel is asked; the quit path explains the
  refusal in a native notification (below).
- `unknown` — **fail open.** The feed was unreachable, or answered nothing
  within 8s. Bytes the user already downloaded must not become uninstallable
  because the network went away, so the stage installs, exactly as an install
  without the gate would. A read the gate stops waiting for has nothing to land,
  and a check it stops waiting for is marked abandoned, so its late answer or
  failure cannot touch the stage or the dispatch.

The gate's read reaches the renderer not at all, and a check it waits for is kept
off it: that check's failure, folded into `unknown`, and a restated `downloaded`
for a stage that is still the newest are not pushed, so on the quit path the
`installing` overlay emitted before the gate stays up through the gateway stop.

**A Download click re-checks the feed the same way before it spends the
transfer.** With auto-download off, a `found` card can wait hours for its click,
so `startDownload` in `feed-lane.js` re-checks, or waits for the check already in
flight, before it downloads. The click is answered at once with `downloading` for
the offered version, and the gate's own `checking` and `found` are not pushed. It
then downloads whatever the check leaves offered: the newer build if one
published, nothing if the release was retracted (the card ends on "up to date").
The wait has the same 8s bound and fails open to the offered build; a check it
stops waiting for is abandoned, so its late answer cannot redirect the download
in progress. A later gate that joins that still-running check (an install, or a
Retry of the download) lifts the abandonment, because no install is running then
and its verdict needs the answer. If the offer came from a channel this install
no longer follows, whether the switch came before the click or during the wait,
nothing downloads and the selected channel is checked instead (the card shows
`checking`), once the old check has fully settled; a second click that wakes
behind that new-lane check stands down and leaves the answer to it. The
automatic download is exempt: it starts from
inside a check, so its discovery is already current.

Two consequences worth knowing when reading a bug report. The quit path verifies
`quiet`, so a newer build discovered as the app exits is *not* auto-downloaded —
that would be a ~350MB fetch seconds before the process ends; it is offered on
the next launch instead. And a refusal on the quit path still quits, with a
native notification explaining why — separate copy for a withdrawn stage, a
stage from a channel the user left, and one deferred by a check still running at
the dispatch (possible only when the stage carries no version, so the gate had
nothing to wait for), because only the first is a retraction, the second waits
for the selected channel's answer, and the third re-offers the same build next
launch. The dashboard's arm endpoint (`api_update_arm` in
`src/kiro_crew/dashboard/handlers/updates_step_up.py`) re-checks the feed the
same way, and awaits an already-running check rather than arming its cached
verdict.

Turning the preference off keeps bytes already fetched but **disarms the
install-on-quit for a stage that was downloaded automatically**, so the update a
user just declined does not land on their next quit; a stage they explicitly
downloaded stays armed, because the preference is not what put it there. The
stage itself is never discarded, so an explicit Install still applies it with
nothing to re-download.

**The desktop updater raises no notification and no dialog.** A found update, a
download, a staged build ready to install, a canceled or skipped install and a
Windows session end are written to the update log and shown in Settings → About
only (decision 2026-12-08, updates never pop up). The progress window of an
unprepared Windows update and the box that says why one did not go in are the
installer's, not app prompts.

**The desktop app and the gateway read one switch.** The app has no update
preference of its own: it reads the gateway's `overnight_update`. Which gateways
defer to this updater is in
[desktop-app.md → Updates](desktop-app.md#updates-two-updaters-one-switch).

**Which channel a build follows is a default plus an opt-in, not a property of
the bytes.** `channelForVersion()` classifies the version stamp and `nightly`
stays pinned by it, but for the two production lanes `resolveChannel()` honours
the persisted Settings → About preference and defaults to **stable** when none is
set. It cannot read the lane out of the stamp, and a rebuilt stable does not
change that. For every install shipped while stable was PROMOTED, the stable and
insider downloads of a release were the same notarized file carrying the same
`-insider.N` stamp, so a stamp-derived channel would send all of those installs
to the insider feed. Those binaries are still in the field, and `resolveChannel()`
has to keep answering correctly for them. A stable build produced by a rebuild
does carry its own bare stamp, but reading the lane from it would only be safe
once no promoted install remains — which is not a condition this code can check.
The consequences to know:

- **Insider is an explicit opt-in.** Any install with no recorded preference
  follows stable — including one installed from the insider DMG, and including an
  insider install that predates this rule. The two downloads are identical files,
  so nothing in them can record which page one came from, and nothing already on
  disk distinguishes an insider install from a stable one that has been offered
  the promoted build. Insider is reached by the switcher, once, per install.
- **There is no way to seed that preference retroactively.** A migration would
  have to read the channel from the version stamp, and the first build carrying
  any such migration is itself promotion-stamped, so it would write `insider` for
  every stable install — the defect this rule exists to remove, made permanent.
  A future transition could use a persisted last-run version; this one cannot.
- **The "you are running prerelease bytes" note still keys on the stamp**
  (`stampedChannel`), not on the followed channel, because that statement is
  about the bytes and stays literally true on a promoted stable install.
- **An LTS build has no opt-in.** It follows `lts`, the edition's own channel (RFC crew-lts-edition, D11), whatever the preference or a policy `updates.channel` pin says. `lts` is not a channel an oss build offers, so neither edition reads the other's feed. `release-lts.yml` publishes `lts` (see "LTS edition releases"), and neither edition falls back to the other's channel. `runtime/update/policy-channel.js` reads the baked edition, `resolveChannel()` lets that channel replace the preference, About shows the channel read-only with the "Locked by policy" badge, and `update:set-channel` refuses with `locked_by_policy`. A build that cannot follow the required channel (a nightly install) gets no update lane (`disabled: "policy-channel"`); About names the required channel and links that channel's build. An oss build is unchanged.

The specific to Kiro Crew part is install ordering: the app supervises a bundled
Python gateway child, so before `quitAndInstall` the client stops it gracefully
(`POST /api/shutdown`, then SIGTERM, then SIGKILL) and disarms the liveness
watchdog that would otherwise resurrect it mid-swap. Choosing "Later" defers to
natural quit through a `before-quit` hook in the same stop-gateway-first order,
after the same `verifyStageIsLatest` re-check described above — so a "Later" that
has been sitting for hours installs the newest build, or refuses with a
notification saying why, rather than applying whatever was staged at the time.

## Windows

`build-windows.yml` builds and **Authenticode-signs** the NSIS `Setup.exe`
through AWS Signer during the build (signing profile `KiroCrewWindowsExe`),
whenever `AWS_WINDOWS_SIGNING_ROLE_ARN` is present and the caller passed
`use_prod_environment: true`. Signing happens inside the build because the NSIS
installer compresses its own already-signed executables.

`publish-windows.yml` then publishes that installer on **every desktop channel --
nightly, insider and stable**, following the same contract as `publish-linux.yml`:
an immutable versioned key, then the feed, then the mutable `latest/` alias.
Nightly and insider publish a fresh signed build. Stable publishes a fresh
bare-version build by default; only `STABLE_PROMOTE_BYTES` republishes the
verified candidate bundle's installer.

    desktop/<channel>/<version>/KiroCrew-Setup.exe            immutable
    desktop/<channel>/<version>/KiroCrew-Setup.exe.blockmap   immutable
    desktop/<channel>/latest/KiroCrew-Setup.exe               pointer, max-age=300
    feed/<channel>/latest.yml                                 pointer, max-age=300

Three things about this lane are deliberate rather than incidental:

- **It verifies before it publishes.** `scripts/verify_windows_installer.py`
  refuses an installer whose certificate table is empty, whose SIGNER
  certificate is not the pinned publisher, or which carries no RFC3161
  timestamp. It matches the signer alone because that is what the client checks,
  so a build whose leaf is wrong but whose issuer happens to carry our name
  cannot pass here and then be refused by every client. `build-windows.yml`
  skips signing cleanly when its secret is absent, so "a working but unsigned
  installer" is a state that actually occurs, and `NsisUpdater` verifies
  fail-closed. Publishing one would break every client's update simultaneously.
  The guard checks signature metadata, not the Authenticode digest: byte
  identity from the build artifact to the CDN is already established by the
  write-once versioned key and the feed step's read-back comparison.
- **There is deliberately no architecture check**, and the analogy to
  `publish-linux.yml`'s ELF-machine check does not transfer. An AppImage IS its
  payload, so its ELF header describes what the user runs. An NSIS installer is
  a stub that unpacks a payload, and NSIS ships only a 32-bit stub: the signed
  x64 nightly reports COFF machine `0x014c` with a PE32 optional header. So the
  header says nothing about the packaged architecture, and asserting `0x8664`
  rejects every genuine installer. Architecture is bound by artifact identity
  instead: the lane accepts `x64` alone and consumes the artifact the x64 build
  job uploaded, by name.
- **It does not trust `build-windows`'s job result.** That caller runs with
  `soft_fail`, so its result is `success` even when the build failed and uploaded
  nothing. The lane probes for the artifact and skips cleanly when it is absent,
  which keeps a Windows-only failure from blocking the mac and Linux lanes. The
  probe checks the listing's own exit status separately from the match, so an API
  error is never laundered into "nothing to publish". It retries the listing
  before giving up, because failing closed here also fails the run, and
  `release_promotion.py` then refuses to promote that commit at all -- a single
  API blip should not cost stable promotion of the mac, Linux and CLI artifacts
  the same run already published, while a sustained failure still must. Asking the Actions API what this run uploaded needs `actions: read`,
  which the reusable workflow and both caller jobs grant; without it the probe
  403s and, because it fails closed, the lane aborts rather than publishing.
- **Stable follows the selected release mode.** The default stable rebuild
  publishes its fresh bare-version installer. In `STABLE_PROMOTE_BYTES` mode the
  lane instead verifies and republishes the candidate bundle byte for byte, and
  re-verifies the insider-time attestation instead of minting a new one. Windows
  contributes `windows_installer` and `windows_blockmap` to that bundle as an
  **optional pair**: a candidate whose Windows build failed can still promote the
  other platforms, while a half-present pair is dropped rather than silently
  degrading every update to a full download.

  `record-promotion` therefore **waits on** `build-windows` without **requiring**
  it. Waiting is mandatory: assembling before the installer artifact exists would
  silently record a Windows-less candidate from a build that actually succeeded.
  Requiring success is forbidden: it recreates the coupling, and `soft_fail`
  forces that job's result to `success` even on failure, so the check would assert
  nothing.

The `KiroCrew-Setup.exe` basename is a public contract: it is what
`manualDownloadUrl()` hands a user whose in-app update failed, which is why it
carries neither the version nor electron-builder's spaces. The blockmap must
travel with the installer or electron-updater silently falls back to a full
download for every update.

Linux arm64 is no longer open: `build-desktop.yml` builds it on `ubuntu-22.04-arm`,
and `release.yml`/`nightly.yml` each call `publish-linux.yml` six times, once per
(format, arch) pair. The publish jobs stay separate and visible. Nightly passes
`soft_fail_arm64: true`, so an arm64 build failure leaves x64 publishing; release
keeps the aggregate build coupled because every Linux role is required in a
complete promotion record. A new platform lane
needs: a matrix entry with a stable `{os}-{arch}` id; two artifact roles (a
first-install installer and an update archive the platform updater consumes,
both from the standard desktop packaging path); artifacts carrying the stamped
version; staging only to `pre-signed/` and only through the publish role;
the platform's native signing verified fail-closed before any artifact becomes
client-visible; a `feed/<channel>/latest-<platform>.yml` in the
electron-updater shape with absolute byte-host URLs; a client updater that
honors the gateway stop, the "Later" deferral, and platform-native signature
validation of the download; the platform added to `SUPPORTED_PLATFORMS`; a
working roll-forward path (a lane whose updater cannot pick up a newer version
has no recovery story); and channel-appropriate retention so nightlies do not
accumulate unbounded.

## Identity and trust boundaries

CI holds no static cloud credentials. Every AWS interaction is short-lived OIDC.

The publish role's OIDC trust accepts exactly two subjects: `ref:refs/heads/main`
and `environment:prod`. Release runs are tag-triggered (`ref:refs/tags/v*`),
which is **not** trusted, so every publishing job declares `environment: prod`,
which switches the caller's subject. This is not optional plumbing: it is why
`publish-cli.yml`, `publish-linux.yml`, `publish-installer.yml`, and the three
credentialed jobs in `sign-and-notarize.yml` (`sign`, `notarize`, `publish`; the
credential-free `blockmap` has none) name the environment, and why `build-windows.yml`
takes `use_prod_environment` as an input rather than deriving it (inside a called
reusable workflow the `github` context reports the *caller's* trigger and never
`workflow_call`, so an `event_name` test would leave the environment unset on
exactly the paths that need it).

CI cannot write `signed/*`. Only the CDSigner service principal's role can,
which is what makes "signed artifacts originate from the signer" structural
rather than procedural.

`publish-docker.yml` takes no `secrets: inherit`. It authenticates with
`GITHUB_TOKEN` alone, and inheriting would expose every signing and CDN secret
to a lane documented as needing none. `packages: write` is scoped to that one
job.

Full account, role, endpoint, and credential-rotation detail is in
[signing-runbook.md](signing-runbook.md).

## Verifying a release

Each lane self-verifies through the public CDN before it reports success, which
is the check that matters: "uploaded" is not "live and correct".

- Immutable keys: sha256 compare on a 412, so a re-run can never diverge from
  what is published.
- Feeds: sha512 of the CDN-served artifact must equal the digest the feed is
  about to advertise, and the served `Cache-Control` must carry `max-age`.
- `cli.sh`: sha256 of the CDN-served script must equal the published bytes, with
  retries for edge revalidation, and the header must be `no-cache`. The script is
  also `sh -n` parsed and must reject an unknown channel before reaching the CDN.
- Docker: a version tag that already exists must carry provenance attested by
  this repository's `publish-docker` workflow, verified with
  `--signer-workflow`, before the run treats it as a valid prior publish.

Manual spot-check of a channel after a release:

```bash
CH=stable
BYTES=https://download.crew.kiro.dev
PTR=https://updates.crew.kiro.dev

curl -fsSI "$BYTES/desktop/$CH/latest/KiroCrew.dmg" | head -1
curl -fsSI "$BYTES/desktop/$CH/latest/KiroCrew-arm64.dmg" | head -1
curl -fsSI "$BYTES/desktop/$CH/latest/KiroCrew-x64.dmg" | head -1
curl -fsSI "$BYTES/desktop/$CH/latest/KiroCrew-x86_64.AppImage" | head -1
curl -fsSI "$BYTES/desktop/$CH/latest/KiroCrew-aarch64.AppImage" | head -1
curl -fsS  "$PTR/feed/$CH/latest-mac.yml"
curl -fsS  "$PTR/feed/$CH/arm64/latest-mac.yml"
curl -fsS  "$PTR/feed/$CH/x64/latest-mac.yml"
curl -fsS  "$PTR/feed/$CH/latest-linux.yml"
curl -fsS  "$PTR/feed/$CH/latest-linux-arm64.yml"
curl -fsS  "$PTR/feed/$CH/deb/latest-linux.yml"
curl -fsS  "$PTR/feed/$CH/deb/latest-linux-arm64.yml"
curl -fsS  "$PTR/feed/$CH/rpm/latest-linux.yml"
curl -fsS  "$PTR/feed/$CH/rpm/latest-linux-arm64.yml"
curl -fsS  "$PTR/feed/$CH/latest.yml"
curl -fsS  "$PTR/feed/$CH/latest-cli.json" > /tmp/feed.json
curl -fsS  "$PTR/feed/$CH/simple/kirocrew/" | head -5

# authenticate the CLI feed with the same checks cli.sh runs
python3 packaging/signing/cli-manifest.py verify \
  --manifest /tmp/feed.json \
  --public-key packaging/signing/cli-manifest-public.pem \
  --expected-channel "$CH" \
  --artifact-base "$BYTES"
```

For the desktop swap itself, `ota-test.yml` is the end-to-end proof; run it on
demand after a change to the updater. It validates the swap mechanism, not
Gatekeeper acceptance, since it signs with a throwaway identity.

### After a stable release: check the version the user actually sees

The recipe above proves the bytes are live. It does not prove they are labelled
correctly, and that is where every stable release so far has gone wrong — each
time one layer further out than the last:

| Release | Bytes | What was wrong anyway |
|---|---|---|
| v0.3.0 | correct | fed the RC's own `0.3.0-insider.13` stamp, so stable clients read as insider |
| v0.4.0 | correct | source files were re-stamped bare, but the shipped wheel was still `0.4.0rc14` |
| v0.5.0 | correct | wheel and feeds finally bare — the GitHub Release page had no Windows asset |

So the failure mode is not "the release did not happen". It is "the release
happened and advertises the wrong thing", which no lane fails on. Check the
label surfaces explicitly:

```bash
CH=stable; V=0.5.0            # the version you just tagged
PTR=https://updates.crew.kiro.dev
BYTES=https://download.crew.kiro.dev

# 1. Every feed advertises the BARE version -- no rc/insider suffix anywhere.
for f in latest-cli.json latest-mac.yml arm64/latest-mac.yml x64/latest-mac.yml \
         latest-linux.yml latest-linux-arm64.yml \
         deb/latest-linux.yml deb/latest-linux-arm64.yml \
         rpm/latest-linux.yml rpm/latest-linux-arm64.yml latest.yml; do
  printf '%-22s ' "$f"
  curl -fsS "$PTR/feed/$CH/$f" | grep -oE "\"?version\"?:? *\"?[0-9][^\",]*" | head -1
done

# 2. The wheel's EMBEDDED version, not just its filename. This is what
#    `pip show` and `kirocrew --version` print, and a promotion cannot change it.
curl -fsS "$PTR/feed/$CH/latest-cli.json" > /tmp/feed.json
python3 - <<'PY'
import hashlib, io, json, re, urllib.request, zipfile
d = json.load(open("/tmp/feed.json"))
raw = urllib.request.urlopen(d["wheel_url"], timeout=120).read()
assert hashlib.sha256(raw).hexdigest() == d["sha256"], "wheel does not match the feed digest"
z = zipfile.ZipFile(io.BytesIO(raw))
meta = next(n for n in z.namelist() if n.endswith(".dist-info/METADATA"))
print("filename:", d["wheel_url"].rsplit("/", 1)[-1])
print("METADATA Version:", re.search(r"^Version: (.+)$", z.read(meta).decode(), re.M).group(1))
PY

# 3. The GitHub Release page carries every platform, with no RC-stamped asset.
gh api "repos/kirodotdev/KiroCrew/releases/tags/v$V" --jq '.assets[].name' | sort
gh api "repos/kirodotdev/KiroCrew/releases/tags/v$V" --jq '.assets[].name' \
  | grep -Ei 'rc[0-9]|insider' && echo 'STALE RC ASSET' || echo 'no rc-stamped asset'
```

What each check is really for:

- **The feeds** are what a running client reads, so a suffix here is what makes a
  stable install describe itself as a prerelease. Every platform/format feed
  must agree.
- **The embedded wheel version** is the one surface a byte-reuse promotion can
  never fix, which is why stable rebuilds by default. Verify it from the wheel
  itself: a clean filename around RC-stamped metadata is exactly the v0.4.0
  shape.
- **The release page** is assembled by an extension allowlist, so a platform is
  omitted silently rather than loudly. Compare the asset list against the
  publish lanes that ran; `test_release_promotion_contract.py` pins the two
  together, but a lane added without a matching extension still deserves a look
  here. macOS and Windows are the two the allowlist does NOT cover: each has two
  possible producers in a promotion run — the promoted bundle and a fresh
  build — so each is taken from an explicit path, and exactly one asset per
  platform should appear. Two Windows installers, or one whose name carries a
  version other than the tag's, means the page is offering a rebuild the
  promotion was supposed to replace.

A discrepancy is NOT recoverable in place — published keys are immutable and the
feed is already advertising the wrong label. The remedy is the next version
forward, so it is worth spending the five minutes on these three checks while
the run is still fresh.

### What the release body must not contain

The body is **assembled, not written**, and that is why the same three defects
keep reaching the page. `github-release` passes the extracted CHANGELOG section
as `body_path` AND sets `generate_release_notes: true`, and
`softprops/action-gh-release` **pre-pends** the body to the generated notes
rather than replacing them — so the published body is always
`CHANGELOG section + whatever GitHub generates`. Nobody has to write a mistake
for one to appear.

- **Remove the generated commit list.** `generate_release_notes: true` appends a
  `## What's Changed` line per pull request since the previous tag. The step
  names that tag itself (`scripts/release_previous_tag.py`): the previous
  stable tag for a stable release, and the previous prerelease of the same
  `X.Y.Z` line for a prerelease, or the previous stable for the first one.
  Candidates are the repository's release pages, not its tags: a prerelease
  counts only once its page is published, so a prerelease tag whose run failed
  before the page was created is skipped, while a stable page counts even as a
  draft, because it stays one until `record-stable-promotion` publishes it.
  It reads names with `scripts/check_feed_advance.py::parse_version`, and if
  listing releases or choosing one fails, GitHub chooses as before.
  GitHub's own choice is the newest ancestor release tag, and since each
  release is tagged on its own release branch that is a tag from the project's
  first weeks. A stable list can still be long: on v0.5.0 it was
  **746 lines for 922 commits** — 65% of the body, and it pushed the whole thing
  to 125,219 characters, past GitHub's 125,000-character ceiling, so the body was
  published truncated mid-word. The page already links "N commits to main since
  this release", and the reader-facing summary is the CHANGELOG section. The
  workflow still requests generated notes to retain GitHub's native contributor
  block, so trim the generated commit block from the release page after publication.
- **No contributors list.** The page renders GitHub's own contributor block from
  the tag range. New CHANGELOG sections also omit `### Contributors`; the extractor
  still drops that subsection from older sections so a historical release body
  cannot duplicate GitHub's native list.
- **No hard-wrapped paragraphs.** GitHub renders issue / PR / release bodies with
  GFM line breaks ON, so a newline inside a paragraph becomes a real `<br>`.
  CHANGELOG prose is wrapped at ~76 columns, and copied in verbatim it renders as
  a fixed-width column with a wide empty gutter down the right of the page — the
  "big blank area" reported on v0.5.0. The identical text looks correct in
  `CHANGELOG.md` because a rendered *file* does not enable that option. The
  extractor's `unwrap()` step joins each paragraph and each list item onto one
  line so the browser reflows them; headings, list nesting, code fences and
  tables are unaffected.

Trimming the body after the fact is safe and is the normal remedy: release notes
are prose on the GitHub page, editable independently of the tag, the CHANGELOG,
and the published bytes. Editing them changes nothing a client downloads and does
not touch the immutable CDN keys. What is NOT editable is the CHANGELOG section
itself once shipped.

## Recovery: roll forward

**There is no rollback.** The recovery path for a bad release is to cut a new
version from the release branch and let the channel feed advance to it. Published
CDN keys are immutable and are never overwritten, so there is nothing to revert
in place, and every lane refuses a same-version republish with different bytes.

The client capability to *accept* an older version exists (`allowDowngrade=true`,
so a feed repointed backward would be offered), but repointing is not the
operational answer: it fights the immutable-key discipline and the concurrency
groups that exist to stop a channel rolling backward.

Practical consequences when something goes wrong mid-release:

- A failed publish step re-runs safely. Immutable writes are idempotent on
  identical bytes and abort on different bytes; the mac `publish` job is a
  cheap ubuntu retry that does not repeat Apple submissions.
- A re-run of an **older** release never moves a channel forward or backward: the
  Docker lane refuses to move the alias, and the S3 lanes refuse a divergent
  republish.
- A Docker run that died between its version-tag push and its attestation leaves
  an unattested digest that later runs will refuse. Delete that version tag in
  the GHCR package settings and re-run to rebuild and attest cleanly.
- A stable Docker run that died between its `stable` and `latest` writes is
  repaired automatically, but only when `stable` already resolves to this run's
  digest, so the repair can only converge `latest` toward `stable`.

## Changelog

Every release lands a `## [X.Y.Z] - YYYY-MM-DD` section in `CHANGELOG.md`
through a normal PR, alongside any version bump. The section format (ordering,
tone, the three-sentence budget per subsection) is specified once in
[changelog.md](changelog.md). The dashboard reads the
changelog from `KIROCREW_PROJECT_DIR/CHANGELOG.md` for source installs and from
the bundled copy inside the package for wheel installs.

**`main` holds the canonical copy.** A release branch necessarily carries its
own `CHANGELOG.md`, so two copies exist while a release is in flight, and that
divergence is what the 0.3.0 incident grew out of: the release branch's copy was
rewritten in isolation and lost three shipped sections that `main` still had.
The rules that keep the two from drifting:

- **Write the section on the release branch first** (it is what ships), then port
  it to `main` **verbatim**. A port removes no other section. When `main` already
  holds an earlier cut of that release's section, the port replaces that cut with
  the release branch's text.
- **The port passes the changelog gate by itself**, with no override. Open it as a
  PR that changes `CHANGELOG.md` and nothing else. `check_changelog_history.py` then
  waives its "different notes" verdict for each changed section that is
  byte-identical, heading and body, to the same version's section on `origin` at tag
  `vX.Y.Z`, or at `release/X.Y.0` while that tag does not exist yet (a patch release
  such as `0.11.2` is written on its line's branch, `release/0.11.0`). Once the tag
  exists it alone counts, because the branch keeps moving. The gate reads git
  objects, so a label, title or PR text cannot earn the waiver; a local run reads
  whatever its `origin` names, so only CI's result counts. Any other change is
  refused as before: another changed path, text that differs from the release's, a
  deleted section, a draft heading, a release text with CR or undecodable bytes, or
  no readable tag or branch on `origin`. The tag is the shipped record, so a
  `CHANGELOG.md`-only PR that restores an older section to its tag text passes the
  same way. The Opus review lane applies the same rule through `AUTOSDE.yaml`, so it
  does not block a port that matches.
- **`main` is the recovery source.** If a release branch's changelog is damaged,
  restore from `main` rather than reconstructing by hand; `main` is never rewound
  by a release cut, so its copy is the one that still has the full history.
- **Write it from the commit range, under the release's final heading.** There is no
  `## [Unreleased]` section to accumulate into and no in-progress prerelease heading
  to rename later — `scripts/check_changelog_history.py` refuses both, at head, with
  or without a base ref. So the section is composed once, from
  `git log --oneline <last-tag>..HEAD`, and every commit in that range is accounted
  for rather than sampled. 0.4.0 is the cautionary case: its per-PR accumulation
  reached 721 lines while describing about 11% of the 453 commits it covered, and it
  named none of the eighteen breaking changes it shipped.
- **Editing a section on `main` that the release ref does not carry still needs the
  documented human override.** The gate cannot tell a not-yet-shipped section from a
  shipped one by position in the file; that exemption once made the most recently
  shipped section the only editable one. It tells them apart by the release ref, so
  a fix that deserves a changelog line goes onto the release branch first and is
  then ported as above.

## Tip bank

The tips in `src/kiro_crew/data/tips_curated.json` and `tips_exploratory.json`
name UI labels, `Settings > A > B` paths, commands, config keys, button routes and
shortcut actions. `test/test_tips_freshness.py` fails any PR after which one of
those names no longer exists. It cannot see a name that still exists but now
means something else (a control that moved tabs, a route that became a
redirect, a label that was renamed and then reused), so the release lead reads
this report once per release, on the release branch, before tagging:

```bash
git fetch --tags
python3 scripts/tips_freshness.py release-report --out tips-report.md   # latest stable tag..HEAD
python3 scripts/tips_freshness.py release-report --since v0.16.1        # or name the tag
```

It prints one line per affected tip (id, what changed, suggested fix) and nothing
when no tip is affected. Fix each in the release PR: edit the tip in the bank,
the same text under the key `website/src/utils/curatedTips.ts` maps it to (the id with
underscores, for example `components.tipCard.curated.interface_cli_mode_body`) in
`website/src/i18n/locales/en.manual.json`, and its translations, then run
`npm run i18n:pseudo` in `website/`. The report is advice and has no exit code
on findings, so it never blocks a release.

### Tip drafts from the release notes

Pushing a stable tag `vX.Y.Z` starts `tips-release-draft.yml`. It reads that tag's
`CHANGELOG.md` section and what the dashboard changed since the previous stable tag, asks
Bedrock (the role `ship-report.yml` already uses) to classify each item as new, changed,
removed or skip and to draft tips, and opens a pull request that edits the banks:

- **Add**: a card tip (with a route button when the notes name a real page, and its
  translations in every language) or a thinking-row tip for each new feature, tagged
  with the release as `source`.
- **Update**: a renamed label or a moved Settings tab is rewritten by rule in English and
  every language. Any other rewrite is listed for a person.
- **Retire**: a tip whose route, control or label is gone, with its catalog rows.

Every draft has to pass the checks CI runs (`test/test_tips_freshness.py` and the tips
tests); a draft that fails is dropped and named in the pull request. The job never merges:
the pull request gets the normal review (CODEOWNERS). Without the Bedrock role only the
rule-based updates and retirements run. Re-run it for any release with
`gh workflow run tips-release-draft.yml -f version=X.Y.Z` (an existing draft branch is kept
unless you also pass `-f replace=true`), or locally with
`python3 scripts/tips_from_release.py run --version X.Y.Z --out /tmp/tips`, then
`npm --prefix website run i18n:pseudo` when it touched a catalog (the workflow does this itself).

## LTS edition releases

The LTS edition (RFC crew-lts-edition, D11) ships from its own tag, `lts-vX.Y.Z`, on its own `lts` channel. `.github/workflows/release-lts.yml` runs on `lts-v*` tags only; `release.yml` runs on `v*` tags only, so neither tag reaches the other workflow. Both share the `release-publish` concurrency group.

| Step | What runs |
|---|---|
| Version | `lts-vX.Y.Z` maps to `X.Y.Z`; any other tag shape fails |
| Gate | The backend suite on the tagged commit, and the dependency vulnerability gate |
| Build | `build-wheel.yml`, `build-desktop.yml`, `build-windows.yml` with `edition: lts` |
| Sign + publish | `sign-and-notarize.yml` (3 legs, each split in two: `stage: prepare` beside the suite, `stage: publish` behind `release-candidate-tests`), `publish-linux.yml` (6), `publish-windows.yml`, `publish-cli.yml`, all with `channel: lts` |

It writes only lts paths: `feed/lts/`, `cli/lts/`, `desktop/lts/` and the signing bucket's `lts/` keys. Every published file uses the LTS stem: `KiroCrew-LTS.dmg`, `KiroCrew-LTS-arm64.dmg`, `KiroCrew-LTS-x86_64.AppImage`, `KiroCrew-LTS-Setup.exe`, and the wheel `kirocrew_lts-X.Y.Z-py3-none-any.whl` of the distribution `kirocrew-lts`. The desktop app is a side-by-side `KiroCrew LTS` app, built like nightly (`packaging/build-desktop.sh`): its own product name, Linux package and executable names, npm name, `nsis.guid` and Windows app ID, with the shared macOS bundle id, so no new signing identifier. There is no Docker image and no GitHub release. `cli.sh --channel lts` installs the LTS wheel.

Every input these workflows gained (`edition`) defaults to `oss`, and every LTS name is chosen only when the channel or edition is `lts`, so a `v*` release is unchanged (`test/test_release_lts_workflow.py`). To try an LTS desktop build without publishing, run `build-desktop.yml` or `build-windows.yml` by hand with `edition: lts`.

Before the first real `lts-v*` tag, two repository settings are needed. Only the owner can change them, and the order matters:

1. The tag ruleset `release-tags-admin-only` covers `refs/tags/lts-v*` as well as `refs/tags/v*`, so only admins can cut an LTS release.
2. Only then, the `prod` environment's deployment policy allows tag `lts-v*`. Every sign and publish job runs in `prod`, which today admits branch `main` and tag `v*` only.

Done the other way round, there is a window in which `prod` admits `lts-v*` while any user with push access can still create such a tag, and so cut a signed LTS release.

## Deliberately not built

These names appear in older design material and in code comments that point
here. None of them exists, and the omissions are decisions, not gaps.

| Not built | Why |
|---|---|
| `beta-cut.yml`, `beta-hotfix.yml`, `promote-stable.yml` | Cutting a branch, numbering RCs, and promoting are human steps. The pipeline reacts only to a pushed tag. |
| `rollback.yml`, `blocked-versions.json` | There is no rollback. Recovery is a new version. |
| A feed Lambda writing the channel pointer on an S3 PUT event | A PUT event cannot express "and signature verification passed". CI writes the feed synchronously, after the Gatekeeper gate. No Lambda is deployed. |
| `latest-mac.json` as the *primary* feed, with CloudFront Function query routing (`?channel=X&platform=Y`) | Static electron-updater channel files fetched directly, with client-side version compare. The `latest-mac.json` that exists is a legacy bridge, not a routing scheme. |
| A `beta` channel or path segment | The channel is `insider` everywhere, including the storage prefix. `cli.sh` must never remap it: a remapped prefix was never published and surfaces as an opaque CDN 403. |
| A fixed promote cadence | Insider bakes until judged stable. There is no calendar commitment. |
