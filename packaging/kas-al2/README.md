# KAS on Amazon Linux 2 (glibc 2.26)

The stock KAS bundle needs glibc 2.27+ in two places: Node 22 and `libonnxruntime.so.1` from `onnxruntime-node` 1.21.0. The scripts here rebuild those pieces on Amazon Linux 2 so the bundle runs there and on every newer Linux.

## When to rebuild

| Change | Node | onnxruntime | Then |
|---|---|---|---|
| KAS engine bump, same Node and `onnxruntime-node` | keep | keep | re-run the publish with both overlays |
| Node patch release (new `-node<N>` in the pin) | rebuild | keep | publish |
| KAS moves to another `onnxruntime-node` version | keep | rebuild (bump `ORT_VERSION` and its pins) | publish |
| Node major (22 leaves maintenance 2027-04-30) | rebuild | rebuild (new Node-API headers) | publish |
| Every row above | once per architecture (`--arch x64`, `--arch arm64`) | once per architecture | publish with every architecture's pieces |

The weekly KAS Node Watch (`.github/workflows/kas-node-watch.yml`) keeps one issue open while nodejs.org lists a newer Node of the pin's major than the `-node<N>` part of `KAS_PIN_VERSION`, and closes it once the pin moves.

## Architectures

Both scripts take `--arch x64` (the default) or `--arch arm64` on `build` and `verify`. The container runs as that architecture (`docker run --platform`), so run each build on a host of that architecture: an x64 host for x64, an arm64 (Graviton) host for arm64. Elsewhere it runs under emulation, if at all. The pinned `amazonlinux:2` and `amazonlinux:2023` digests are multi-architecture indexes, so the same pins serve both. Every output name carries the architecture (`node-v<N>-linux-<arch>.tar.xz`, `onnxruntime-node-1.21.0-al2-<arch>.tar.xz`). On arm64 the x64-only assembler probes (`vpcompressb`, `vpdpbusds`) are skipped, and CMake is fetched as Kitware's `linux-aarch64` build. The default `--work` and `--out` end in `-<arch>`; give each architecture its own `--work` when you pass one, because the cached toolchain is native binaries.

The stock linux-arm64 engine has the same two blockers as linux-x64: the nodejs.org Node needs glibc 2.28, and `libonnxruntime.so.1` needs 2.27 (for `expf`, `powf` and `logf`). Its `onnxruntime_binding.node` (glibc 2.17, `GLIBCXX_3.4.21`) and the static `rg` already load on AL2.

## Building in CI

The **KAS AL2 Build** workflow (`.github/workflows/kas-al2-build.yml`, manual dispatch only) runs both scripts for both architectures on GitHub-hosted runners (`ubuntu-24.04` and `ubuntu-24.04-arm`), then both `verify` checks. The onnxruntime check uses the run's own AL2 Node and the stock engine and Node of the release `KAS_PIN_VERSION` pins, each checked against its pinned sha256. Each leg uploads its `--out` directory as a run artifact, with `timing.txt` (build and verify wall time, and whether the toolchain cache was restored). It is build only: no credentials, no upload, no pin change.

## Node

`build-node.sh` builds the Node the pin names (the `-node<N>` part of `KAS_PIN_VERSION` in `src/kiro_crew/acp/kas_pin.py`) inside a pinned `amazonlinux:2` container. It uses AL2's `gcc10` package (GCC 10.5 with binutils 2.35, which assembles simdutf's AVX-512 `vpcompressb`; AL2's default binutils 2.29 does not) and `./configure --partly-static`, so `libstdc++` and `libgcc` are linked in statically. No version suffix is added: `node --version` prints exactly `v<N>`, which the installer requires.

```bash
packaging/kas-al2/build-node.sh build --work /path/to/scratch --out /path/to/out --jobs 32
packaging/kas-al2/build-node.sh verify --out /path/to/out
```

The source is trusted through nodejs.org's `SHASUMS256.txt`. Its detached signature must verify against a key from [nodejs/release-keys](https://github.com/nodejs/release-keys) at a pinned commit. That check runs in a pinned `amazonlinux:2023` container, because AL2's gpg 2.0 cannot read the EdDSA keys some releasers use. The build then checks the source tarball against the verified list.

`build` writes `node-v<N>-linux-x64.tar.xz` (laid out like nodejs.org's tarball, ready for `--node-linux-x64`) plus `.sha256`, `glibc-check.txt`, `provenance.txt` and `build.log`. It fails if `bin/node` needs glibc above 2.26, has a `GLIBCXX_`/`CXXABI_` symbol, links `libstdc++`/`libgcc_s`, or prints another version. `verify` runs `env -i node --version` on `amazonlinux:2` and `amazonlinux:2023`. For the onnxruntime checks with this Node, pass its `bin/node` to `build-onnxruntime.sh verify --al2-node`.

## onnxruntime

`build-onnxruntime.sh` builds onnxruntime 1.21.0 (CPU execution provider only) and its Node-API binding inside a pinned `amazonlinux:2` container. It links the C++ runtime statically (`-static-libstdc++ -static-libgcc`), so neither file needs `libstdc++` or `libgcc_s`, and the highest glibc symbol is at most 2.26.

```bash
packaging/kas-al2/build-onnxruntime.sh build --work /path/to/scratch --out /path/to/out --jobs 32
packaging/kas-al2/build-onnxruntime.sh verify --out /path/to/out --bundle-x64 /path/to/kas-linux-x64 \
  --stock-node /path/to/node-v22.23.4-linux-x64/bin/node --al2-node /path/to/al2-node
```

`build` needs only docker on the host (root is used inside the container only). Most of a first run is building GCC; the toolchain is cached in `--work` for reruns. Files the container creates are handed back to the host user when it exits; if a run is killed hard, remove `--work` with `docker run --rm -v <work>:/w amazonlinux:2 rm -rf /w/*`. It writes `onnxruntime-node-1.21.0-al2-x64.tar.xz` plus `.sha256`, `glibc-check.txt`, `provenance.txt` and `build.log` to `--out`, and fails if a file needs glibc above 2.26, has a `GLIBCXX_`/`CXXABI_` symbol, or links `libstdc++`/`libgcc_s`.

The tarball is a drop-in for `node_modules/onnxruntime-node/bin/napi-v3/linux/<arch>/`. It holds `libonnxruntime.so.1`, the `libonnxruntime.so.1.21.0` symlink and `onnxruntime_binding.node`, the same names the bundle ships. The binding finds the library through its `$ORIGIN` rpath, so keep them side by side. `libonnxruntime_providers_shared.so` is not rebuilt: the stock one needs only glibc 2.2.5.

`verify` overlays the tarball on a copy of the bundle's `onnxruntime-node`, then in `env -i` containers: loads the binding with the AL2 Node (`--al2-node`, the one `build-node.sh` makes) on `amazonlinux:2`, checks the bundle's stock Node still fails there, and runs one inference (`onnxruntime/test/testdata/mul_1.onnx`) with the AL2 Node on `amazonlinux:2` and `amazonlinux:2023`, and with the stock Node on `amazonlinux:2023`.

How inputs are trusted:

- onnxruntime is fetched at commit `e0b66cad282043d4377cea5269083f17771b6dfc` (tag `v1.21.0`). `github.com/microsoft/onnxruntime` is not reachable, so the source comes from a fork that carries the upstream tag (`ORT_GIT_URL`, default `ROCm/onnxruntime`); the script checks both `HEAD` and the tag equal that commit, and the stock bundle library reports the same commit in its build info.
- CMake fetches each dependency with the SHA1 in `cmake/deps.txt`. eigen's GitLab zip drifts from its pinned SHA1, so the script never edits the hash: it requires the zip to equal a git checkout of the pinned eigen commit file for file, then builds from that checkout.
- GCC 13.4.0, binutils 2.42 (needed for the AVX-VNNI `vpdpbusds` instruction in MLAS), CMake 3.31.12, Python 3.12.16 (build-time only, ORT's CMake needs 3.10+), the Node 22.23.4 headers and `node-addon-api` are all checked against sha256 pins. The script records where each pin came from.
- The binding is built from upstream's unmodified `js/node/CMakeLists.txt` with `napi_build_version=6`, the same value upstream's `js/node/script/build.ts` uses.

## Publishing an AL2 release

`scripts/kas_bundle_publish.py` takes each architecture's two pieces, each with the sha256 you expect:

```bash
python3 scripts/kas_bundle_publish.py --kas-dir <KAS build drop> --version 0.66.117-node22.23.4-al2.2 \
  --node-version 22.23.4 --out ./publish \
  --node-linux-x64 node-v22.23.4-linux-x64.tar.xz --node-linux-x64-sha256 <hex> \
  --onnx-overlay-linux-x64 onnxruntime-node-1.21.0-al2-x64.tar.xz --onnx-overlay-sha256 <hex> \
  --node-linux-arm64 node-v22.23.4-linux-arm64.tar.xz --node-linux-arm64-sha256 <hex> \
  --onnx-overlay-linux-arm64 onnxruntime-node-1.21.0-al2-arm64.tar.xz --onnx-overlay-linux-arm64-sha256 <hex>
```

- `--node-linux-<arch>` must be laid out like nodejs.org's tarball (`node-v<N>-linux-<arch>/bin/node`) and print exactly `v<N>`, which is checked by running it on the publishing host; its ELF header must name that architecture first, since emulation runs either one. That host must run both architectures' binaries when both are given: one architecture natively, the other through binfmt emulation (for example `qemu-user-static`). Every other Node key still comes from nodejs.org.
- `--onnx-overlay-linux-<arch>` re-packs only that architecture's engine tarball. Every other platform's tar bytes stay the KAS build's.
- `provenance.json` beside `manifest.json` records where each piece came from.
- Name it `KAS_PIN_AL2_VERSION` (`<KAS_PIN_VERSION>-al2`, or `-al2.<n>` for a later republish of the same engine and Node release); a published version is never overwritten.

## Automated publish

A new engine release on the same Node and the same `onnxruntime-node` (the first row of "When to rebuild") needs no rebuild of either AL2 piece, so a scheduled job publishes it and proposes the pin. The job runs once a day in the account that owns the CDN bucket, defined in the team's private infrastructure package, not in this repository: the engine build reads a private registry, and the upload role may only add objects under `kas/`. For the newest engine release it:

1. Stops when `kas/<release>-node<N>/manifest.json` is already served (`<N>` is the pin's Node).
2. Builds the four `kas-<platform>.tar.zst` engine tarballs.
3. Takes the AL2 pieces from the release the pin names:

   ```bash
   python3 scripts/kas_al2_reuse.py --cdn-base https://kas.crew.kiro.dev \
     --from-version <KAS_PIN_AL2_VERSION> --from-sha256 <KAS_PIN_AL2_MANIFEST_SHA256> \
     --node-version <N> --kas-dir <drop> --out ./al2-pieces
   ```

   Every byte is checked against that manifest, whose sha256 is the pin's. Exit status 3 means the new release changes the Node or the `onnxruntime-node` version: the job stops, and a person rebuilds with the **KAS AL2 Build** workflow and publishes by hand.
4. Publishes both releases with `scripts/kas_bundle_publish.py --s3 ... --cdn-base ...`: `<release>-node<N>`, then `<release>-node<N>-al2` with the arguments in `al2-pieces/publish-args.txt`. The conditional put never replaces an object.
5. Proposes the pin:

   ```bash
   python3 scripts/kas_pin_bump.py --cdn-base https://kas.crew.kiro.dev \
     --version <release>-node<N> --al2-version <release>-node<N>-al2 --open-pr
   ```

   It reads both releases back from the CDN, requires every file each manifest lists to serve its sha256, rewrites the four constants, pushes `chore/kas-pin-<al2-version>` and opens the PR as the job's bot. Every step is decided from the remote, so a rerun resumes: a PR for that branch in any state (a closed one is a person's answer) or a base that already pins the target ends it, a pushed branch without a PR gets one, and anything else builds the branch afresh from the base. CI proves the pin. The PR stays red until a person re-captures the bundle-route live fixtures under `test/fixtures/acp_frames/kas/` on its branch (`test/test_real_adapter_fixture_pins.py` holds them to the pin's engine release); that person then runs a chat on the new engine and merges.

## Which host runs which pin

| Host | Pin | glibc floor |
|---|---|---|
| Linux, glibc below 2.28, Node key the AL2 pin lists below 2.28 | `KAS_PIN_AL2_VERSION` (`<KAS_PIN_VERSION>-al2.2`) | 2.26 |
| Linux, any other key, or glibc 2.28+ or unreadable | `KAS_PIN_VERSION` | 2.28 |
| macOS, Windows | `KAS_PIN_VERSION` | none |

`KAS_PIN_GLIBC_FLOORS[KAS_PIN_AL2_VERSION]` is the list of architectures the AL2 pin carries AL2 builds for; today that is `linux-x64` and `linux-arm64`. An architecture joins by pinning an AL2 release that carries its builds and adding its key at `(2, 26)` in the same commit.

Both pins are the same engine release, so every engine version check reads one value (`KAS_PIN_ENGINE_RELEASE`). The choice is made again on every install check: a host that moves to glibc 2.28+ installs the normal pin next time. `--unpinned`, `--from` with another version and `KIROCREW_KAS_VERSION` are held to 2.28.

To move both pins, publish the normal release and its AL2 republish, then change `KAS_PIN_VERSION`, `KAS_PIN_MANIFEST_SHA256` and `KAS_PIN_AL2_MANIFEST_SHA256` in `src/kiro_crew/acp/kas_pin.py` in one commit. `KAS_PIN_AL2_VERSION` is `KAS_PIN_VERSION` plus a hand-set `-al2` or `-al2.<n>` suffix: set it to the `--version` the AL2 republish was published as (a new engine or Node release starts again at `-al2`).
