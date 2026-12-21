# Signing Infrastructure

This directory contains the macOS code signing and notarization scaffolding
for the Kiro Crew desktop app, using an enterprise code-signing service.

## Why identifiers are committed here

Kiro Crew is distributed as a signed desktop application under a shared Apple
Developer identity. The bundle identifier and team ID are required by Apple's
code signing infrastructure and are not secrets — they're embedded in every
signed `.app` bundle users download.

These files are used by `.github/workflows/sign-and-notarize.yml`, which declares
four optional secrets that only the upstream repository has:
`AWS_SIGNING_ROLE_ARN`, `AWS_SIGNING_BUCKET`, `AWS_SIGNER_ACCESS_ROLE_ARN` and
`CDSIGNER_API_ENDPOINT`. Signing is gated on two of them: `HAS_SIGNING_SECRETS`
reads `AWS_SIGNING_ROLE_ARN` and `HAS_CDSIGNER` reads `CDSIGNER_API_ENDPOINT`
(`AWS_SIGNER_ROLE_ARN` is only a step environment variable, mapped from
`AWS_SIGNER_ACCESS_ROLE_ARN`). Forks without these secrets skip signing entirely
(the workflow produces unsigned builds that work but trigger macOS Gatekeeper
warnings).

## Files

- `Entitlements.entitlements` — macOS entitlements for the Electron app.
  JIT + disable-library-validation are required for V8/Node.js + native addons.
- `AskApp.entitlements`: the nested Ask app's (`Contents/Applications/`), an
  empty dict: it holds no entitlement. `sign.sh` copies it beside the app's own,
  and `generate-manifest.py` names it for each `.app` there. The local lane's
  copy is `website/electron/build/entitlements.ask-app.plist`; keep them equal.
- `manifest-template.json` — signing manifest with embedded requirements
  for all Electron helper processes and frameworks.
- `generate-manifest.py` — builds the app signing manifest from the template and
  the actual `.app` at sign time, listing every nested Mach-O binary (notarization
  rejects any that is not Developer-ID signed); `sign.sh` runs it.
- `sign.sh` — CI script that packages, uploads, submits to the signing
  service, polls, downloads, and verifies the signed artifact. A manifest of
  100,000 bytes or more is signed in parts (see `split-manifest.py`); a smaller
  one is one request, as always.
- `split-manifest.py` — the service refuses a request body over 102,400 bytes.
  `plan` cuts the backend files under `Contents/Resources` of an oversized
  manifest into part requests under 90,000 bytes each, plus one final request.
  Every request, parts and final, also lists the shell entries (helper apps,
  frameworks, their Helpers, ShipIt, the nested Ask app): each task ends with the service's app
  pass, which signs the frameworks and fails on one whose nested executables
  are unsigned. A task takes as long as the tree it is given, so `stage` builds
  each part its own input: the app without the backend files that part does not
  list. `merge` copies a part's signed backend files out of the zip the
  service returned into the local `.app`; the final request signs the shell
  over the whole merged app.
  `test/test_signing_split.py` drills it and `sign.sh` against a fake service.
- `sign-dmg.sh` — the second signing task: Developer-ID signs the rebuilt DMG
  through the signing service with a `type: dmg` manifest, so Gatekeeper accepts
  it and it can be stapled. Mirrors `sign.sh`'s flow.
- `verify-nested-apps.sh`: the nested apps' own checks, which `sign.sh` sources
  for the signed artifact. `codesign --verify --deep --strict` on the app does not
  reach `Contents/Applications`, so each `.app` there must pass
  `codesign --verify --strict` and hold no entitlement (none, or an empty dict),
  or `sign.sh` exits 6 as for the app itself; `spctl --assess` on it only warns,
  as on the app. The local lane's twin is `website/electron/scripts/mac-sign.js`.
  `test/test_signing_nested_app_verify.py` drills it with fakes and, on a Mac,
  with the real `codesign`.
- `cdsigner-submit.sh` — the sign-task submission `sign.sh` and `sign-dmg.sh`
  source. A throttled answer (HTTP 429, `Too Many Requests`) is resubmitted with
  jittered doubling backoff, five attempts and at most 300s of waiting; any other
  failure is reported at once. `test/test_cdsigner_submit.py` drills it against a
  scripted fake `awscurl`.
- `notarize-image.sh` — the fallback when `notarytool` refuses the signed zip
  itself (exit 64, "must be a zip archive", before any upload): logs what the zip
  is, then unpacks it and builds an unsigned disk image of the app for
  `notarize.sh` to submit instead. `test/test_notarize_image.py` drills it against
  a fake `hdiutil`.
- `notarize.sh` — submits a file to the Apple notary service and polls
  `notarytool info` for the verdict, retrying transient request failures
  (NSURLErrorDomain timeouts, 5xx) with exponential backoff inside a 30m hard
  budget; every backoff sleep and every `notarytool` invocation is bounded by
  the budget left, so a request that hangs instead of erroring cannot run past
  it. Replaces `notarytool submit --wait`, whose in-process poll made a
  single timed-out status request fail the job even after Apple had Accepted
  the submission. Fail-closed: `Invalid`/`Rejected` pulls the itemized Apple
  log and exits non-zero; the Gatekeeper `spctl` gates in the workflow are
  unchanged. Used for both the app zip and the DMG. A `submit` that exits 64
  (`notarytool` refused the file before any upload) is not retried: the script
  exits 64 at once so the workflow can submit something else.
- `build-dmg.sh` — replaces the unsigned app inside electron-builder's branded
  DMG layout template with the signed/stapled app, then shrinks and recompresses
  the image before the DMG signing and notarization stages.

  The mounted-volume phase races Spotlight and XProtect, which start reading
  the freshly-copied app and can hold the volume against ejection ("Resource
  busy"). electron-builder's own dmgbuild step hits the same race, so
  `run_electron_builder_with_retry` in `packaging/desktop-electron-builder.sh` treats an
  hdiutil "Resource busy" as transient: it detaches the device dmgbuild left
  attached through `hdiutil-detach.sh`, then retries within its three-attempt
  budget. The script
  layers its defenses: `-nobrowse` keeps the volume out of Finder, and the
  eject gets bounded retries with a synced force fallback (see
  `hdiutil-detach.sh`). hdiutil calls run without `-quiet`, because
  that flag suppresses stderr too and would reduce failures of this script to
  bare exit codes.
- `hdiutil-detach.sh` — the detach retry loop `build-dmg.sh` sources. It
  addresses the device node (`/dev/diskN`, read from `hdiutil attach -plist`)
  rather than the mount path, and after every failed attempt asks `hdiutil info`
  whether the device is still attached instead of trusting the exit status.
  `hdiutil detach` unmounts and then ejects, and reports "Resource busy" when
  only the eject is held — at which point the mount path is already gone, so a
  path-addressed retry can only ever answer "No such file or directory". A
  device that is no longer attached counts as detached however that came about;
  a device that survives `-force` is still a hard failure. `test/test_hdiutil_detach.py`
  drills the loop against a scripted fake `hdiutil`.

  The branded background is a **volume-bound alias recorded inside `.DS_Store`**,
  which is why the image is reused rather than rebuilt from a folder: recreating
  it drops the layout. The script fingerprints the template's `.DS_Store` before
  the swap and requires the final image to carry the same bytes, which is
  stronger than checking the files exist — a broken alias leaves every file in
  place. It still cannot prove Finder *resolves* the alias, since that also
  depends on the volume identity the alias binds to, and nothing on a CI runner
  re-renders the window.

  **So two things are worth doing rather than assuming green CI covers them.**
  First, watch the next real signing run: the unsigned-DMG S3 round trip, the
  sector-resize arithmetic and the app swap all execute for the first time
  there, not in PR CI. Second, know the fallback — if the alias ever stops
  surviving, run `dmgbuild` against the **stapled** app inside the notarize job.
  That writes a fresh, correct `.DS_Store` and removes the template round trip,
  the resize arithmetic and the survival question in one move; the only reason
  it is not the default is that it re-derives the layout on every release
  instead of preserving the one the build already produced.

## Prerequisites

Access to the signing service must be onboarded (a security review plus
sign-off). Onboarding is an external process, not documented in this repository;
in-repo signing operations are in
[`docs/build/signing-runbook.md`](../../docs/build/signing-runbook.md).

## CLI artifact manifests (separate trust domain)

`cli-manifest.py` builds and verifies the signed envelope, and
`cli-manifest-public.pem` is the committed public key (see *Trust-root
configuration* below).

The wheel installer does **not** reuse Apple/CDSigner. `publish-cli.yml` signs a
canonical JSON artifact manifest with an asymmetric AWS KMS key and publishes the
same signed JSON at both:

- `cli/<channel>/<version>/cli-manifest.json` (immutable, used by `--version`)
- `feed/<channel>/latest-cli.json` (mutable channel pointer)

The legacy `channel`, `version`, `wheel_url`, `sha256`, `python_requires`, and
`pub_date` fields remain top-level for older installers. Schema v1 adds
`schema`, `algorithm`, `key_id`, and `signature`. The signature is RSA
PKCS#1 v1.5 with SHA-256 over canonical JSON containing every field except
`signature`. `cli.sh` reconstructs those exact bytes, verifies them with the
offline public key embedded in the installer, validates the authenticated URL,
channel, version, and digest, and only then downloads the wheel. The SHA-256
check remains a second fail-closed check over the downloaded bytes. There is no
`SHA256SUMS` or unsigned-feed fallback in the strict installer.

Threat model: this protects against unauthorized mutation of distribution
objects or channel feeds while the installer trust root and signing-enabled
publisher role remain trusted. The publisher role holds `kms:Sign`, so its
compromise can produce a valid manifest and is explicitly out of scope; the
signature does not create a separate trust boundary from that role.

The same key, algorithm and canonical form sign the feature-videos release
manifest (`scripts/feature-videos/`, schema
`kirocrew-feature-videos-manifest-v1`). That tool loads `cli-manifest.py` by path
and uses its canonical JSON, key-id derivation, runners and `kms_sign_digest`
rather than carrying copies, so there is one signer to audit. The two schemas
keep the two verifiers apart; the key grant is one grant, and a principal that
may sign videos may sign a CLI manifest.

The Linux desktop update manifest is the third document on that key
(`desktop-linux-manifest.py`, schema `kirocrew-desktop-linux-update-v1`).
`publish-linux.yml` signs one per (version, arch, format) with the same role
and `CLI_MANIFEST_SIGNING_KEY_ARN`, over the exact payload bytes, and embeds
payload and signature in the electron-updater feed as `kirocrewSignedManifest`.
The app pins this PEM in `website/electron/runtime/update/linux-manifest.js`
and installs a Linux update only when the downloaded file's sha512 and size
match that manifest and its version, arch, format and edition (file name) are
the ones the install expects. The channel is not signed, because the stable feed
is copied to insider byte for byte. A feed without it is refused: the signer and the check
ship in one release, so a build that checks never reads an unsigned feed, and
builds from before the check ignore the field. Rotating the key means
updating that pin as well.

### Trust-root configuration

The upstream repository carries a configured public key in
`cli-manifest-public.pem` and matching `CLI_MANIFEST_*` constants in `cli.sh`.
The installer still handles an `UNCONFIGURED` trust root fail-closed by exiting
before network I/O. The publication workflow likewise fails before upload when
only one of the role/key settings is configured; forks with neither setting skip
publication.

No private key should be generated, exported, committed, pasted into CI, or
handled by an agent. Initial enablement for a new distribution is a
human/infrastructure step:

1. Create a non-exportable asymmetric KMS key in `us-west-2` with key usage
   `SIGN_VERIFY` and key spec `RSA_3072` or `RSA_4096`.
2. Grant the existing CLI publication role only `kms:GetPublicKey` and
   `kms:Sign` on that one key. Keep the existing OIDC subject/environment
   restriction; do not grant decrypt or broad `kms:*` access.
3. Retrieve the **public** key with `kms:GetPublicKey`, convert its
   SubjectPublicKeyInfo DER bytes to PEM, and replace
   `packaging/signing/cli-manifest-public.pem`.
4. Run
   `python3 packaging/signing/cli-manifest.py key-info --public-key packaging/signing/cli-manifest-public.pem`.
   Copy the returned public `key_id` and `public_key_pem_base64` values into the
   matching constants in `cli.sh`. Commit the public-key pin normally.
5. Set the protected `prod` environment variable
   `CLI_MANIFEST_SIGNING_KEY_ARN` to the key ARN. The workflow compares KMS
   `GetPublicKey` output byte-for-byte with the committed key before every sign,
   and verifies the returned signature locally before publishing.
6. Run `test/test_cli_manifest_signature.py`, then dispatch a publish and verify
   the immutable manifest is present. Publish the strict `cli.sh` only after a
   signed channel feed exists. Because the added fields are backward-compatible,
   the signed feed may safely go live before the strict installer. This ordering
   is enforced mechanically: `publish-installer.yml` refuses to publish while
   `cli.sh` still pins `CLI_MANIFEST_KEY_ID="UNCONFIGURED"`, and — once a key
   is pinned — refuses unless every LIVE channel feed verifies against that
   key (`cli-manifest.py verify`), so neither the pin commit nor any later
   merge can replace the live installer with one that refuses the feeds it is
   pointed at. That gate is a SEPARATE implementation of the installer's
   contract, so the direction between them is what is guaranteed rather than
   equality: whatever the gate accepts, `cli.sh` must also accept. The gate is
   deliberately stricter in three places (a 16 KiB payload cap against the
   installer's 64 KiB, a 2048-character cap per field, and refusing a
   `min_version` above the shipped version), each of which costs a publisher
   one loud failure instead of shipping a feed nobody can install. It may never
   be laxer, and `test_cli_manifest_signature.py` drives one shared fixture set
   (valid, wrong-channel, wrong-host, tampered, legacy) through the gate AND
   through a real `cli.sh` run so the two cannot drift apart silently.

Pinned versions released before enablement have no immutable signed manifest and
therefore fail closed under the new installer. The project's disposition is a
documented cutoff rather than a backfill: `0.1.0` and `0.1.1` are the only
published releases without a manifest, the minimum pinnable release is `0.1.2`,
and the user-facing statement of that is `docs/guides/install.md` ("Pinning an
exact version"). A backfill would sign an already-published digest with the
operational key, minting an attestation for bytes that no signing pipeline
produced. Reversing that decision is a release operation, not a code change: the
only code-side facts are the floor stated in that section and the pinned
examples that cite it. Do not replace the KMS key in place: schema v1 pins
one key. For rotation, first ship an installer revision that trusts both old and
new public keys, then switch the publisher, and retire the old key only after the
overlap window. The same key also verifies the gateway's feature-video manifest
(`src/kiro_crew/platform/feed_trust.py`), so the overlap window has a third
party in it: the feature-video publisher re-signs every hosted manifest a
shipped release still reads back before the old key is retired.
