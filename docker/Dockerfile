# KiroCrew gateway image — headless dashboard + channel bots (Slack/Discord/
# Telegram/WeCom/Webex) in a container.
#
# Build contract: the image consumes the CI-BUILT WHEEL from dist/ (the same
# artifact pip users install — frontend staged in, version stamped), never a
# raw source tree. Building from source here would duplicate build-wheel.yml
# and let the Docker bytes drift from the pip bytes for the same version.
#   docker build -f docker/Dockerfile .        (requires dist/kirocrew-*.whl
#                                                and BuildKit — the default
#                                                builder since Docker 23; on
#                                                older engines prefix with
#                                                DOCKER_BUILDKIT=1)
#
# Base: Amazon Linux 2023 from its canonical registry, public.ecr.aws (anyone
# can pull it anonymously), pinned by the multi-arch INDEX digest so the
# builder's platform still selects the per-arch manifest. AL2023 ships glibc
# 2.34, above the 2.28 floor of the Node runtime the KAS engine bundle carries
# (see the KAS step below). Python 3.12 comes from the AL2023 repos. The wheel
# itself is py3-none-any, so multi-arch needs no compilation. To bump:
# `docker buildx imagetools inspect public.ecr.aws/amazonlinux/amazonlinux:2023`
# and update the digest.
#
# Security posture:
#   - Non-root user (kirocrew, uid 1000). All state lives under
#     /home/kirocrew so a single volume mount persists everything: gateway
#     home (~/.kiro/crew, Kiro Crew's own sign-in included), agents, skills.
#   - KIROCREW_BIND=0.0.0.0 binds the container's network namespace only;
#     nothing reaches the host unless the operator publishes the port
#     (-p 5476:5476). Token auth is always mounted server-side (see
#     dashboard/origin.py bind_address_for), CSRF + Host checks apply to
#     every request except the three token-free liveness probes
#     (origin.PROBE_PATHS), and config writes stay restricted to
#     direct-local sessions (docker exec).
#   - The agent engine is Kiro Crew's own KAS engine bundle, staged
#     root-owned at /usr/local/share/kirocrew/kas, outside the volume, so the
#     container cannot rewrite the baked copy. It is the release
#     kiro_crew/acp/kas_pin.py pins, checked at build time against that pin's
#     manifest sha256; that check covers only this baked copy. An engine for
#     the same pin installed in the home volume (kirocrew kas install) is
#     read first (acp/kas_bundle.installed_bundle), so a mounted home does
#     take precedence. The image carries no kiro-cli.

# tini, built from source in a throwaway stage: AL2023 has no tini package.
# Only the binary is carried into the final image; the compiler and the
# source stay here.
#
# Pinned like every other fetched input. The release is krallin/tini v0.19.0
# (https://github.com/krallin/tini/releases/tag/v0.19.0, the project's latest
# release, tag commit de40ad007797e0dcd8b7126f27bb87401d224240). The release
# page publishes checksums for its prebuilt binaries only, not for the source
# archive, so the sha256 below was computed from two separate downloads of the
# tag's source archive and its unpacked tree was diffed against a clone of the
# tag commit, with no difference. Bumping TINI_VERSION means recomputing the
# sha256 the same way in the same change. ARG defaults are overridable, so
# never pass these as --build-arg: an override silently defeats the pin.
FROM public.ecr.aws/amazonlinux/amazonlinux:2023@sha256:5c38fd85b00ce8c094315d9b71f671f880052314a22bd25f1a027821bf61d9d7 AS tini-builder

ARG TINI_VERSION=0.19.0
ARG TINI_SRC_SHA256=0fd35a7030052acd9f58948d1d900fe1e432ee37103c5561554408bdac6bbf0d

RUN set -eux; \
    dnf install -y --setopt=install_weak_deps=False cmake gcc gzip make tar; \
    curl --proto '=https' --tlsv1.2 -fsSL \
        "https://github.com/krallin/tini/archive/refs/tags/v${TINI_VERSION}.tar.gz" \
        -o /tmp/tini.tar.gz; \
    echo "${TINI_SRC_SHA256}  /tmp/tini.tar.gz" | sha256sum -c -; \
    tar -xzf /tmp/tini.tar.gz -C /tmp; \
    cmake -S "/tmp/tini-${TINI_VERSION}" -B /tmp/tini-build -DCMAKE_BUILD_TYPE=Release; \
    make -C /tmp/tini-build tini; \
    install -m 0755 /tmp/tini-build/tini /usr/local/bin/tini; \
    /usr/local/bin/tini --version

FROM public.ecr.aws/amazonlinux/amazonlinux:2023@sha256:5c38fd85b00ce8c094315d9b71f671f880052314a22bd25f1a027821bf61d9d7

# Version stamped into OCI labels by the publish lane (dev builds: "dev").
ARG KIROCREW_VERSION=dev
ARG VCS_REF=unknown

# Source repository for the OCI label. The publish lane passes the actual
# repository (forks label their own images correctly instead of
# masquerading as the canonical repo).
ARG SOURCE_REPO_URL="https://github.com/kirodotdev/KiroCrew"

LABEL org.opencontainers.image.source="${SOURCE_REPO_URL}" \
      org.opencontainers.image.description="KiroCrew gateway — personal AI agent crew (dashboard + Slack/Discord/Telegram/WeCom/Webex)" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.version="${KIROCREW_VERSION}" \
      org.opencontainers.image.revision="${VCS_REF}"

# Runtime toolset for agent sessions: git (repo work), curl (healthcheck +
# fetches), ripgrep (agent search), unzip (archives agent work opens). tini (PID 1:
# reap zombies from agent subprocess trees + forward SIGTERM so
# `docker stop` shuts the gateway down gracefully instead of SIGKILL after
# the timeout) comes from the tini-builder stage, copied in just below.
#
# AL2023 additions: python3.12 + pip (the base python3 is 3.9, so python3,
# python and pip are linked to 3.12 for the layers below and the entrypoint),
# shadow-utils (useradd), util-linux (runuser in the KAS step), and
# findutils/procps-ng/tar/gzip/openssl, which Debian slim carried and the AL2023 base
# does not. curl-minimal is already in the base and is named to keep this list
# the whole runtime toolset.
#
# diffutils (diff, cmp), hostname and which: Debian slim carried them too, and the
# read-only command list (security/readonly_bash.py) runs `diff`, `hostname` and
# `which` without asking, so an agent shell must find them. The which package
# also installs /etc/profile.d/which2.sh and which2.csh, which export `which` as a
# shell function into every login and interactive shell; a gateway started from
# such a shell refuses every name-based approval (name_grant's inherited-function
# check), so both files are removed.
RUN dnf install -y --setopt=install_weak_deps=False \
        python3.12 \
        python3.12-pip \
        ca-certificates \
        curl-minimal \
        diffutils \
        findutils \
        git \
        gzip \
        hostname \
        openssl \
        procps-ng \
        ripgrep \
        shadow-utils \
        tar \
        unzip \
        util-linux \
        which \
    && dnf clean all \
    && rm -f /etc/profile.d/which2.sh /etc/profile.d/which2.csh \
    && ln -sf /usr/bin/python3.12 /usr/local/bin/python3 \
    && ln -sf /usr/bin/python3.12 /usr/local/bin/python \
    && ln -sf /usr/bin/pip3.12 /usr/local/bin/pip

# tini from the builder stage above. The entrypoint execs it after the
# credential scrub (see the ENTRYPOINT note at the end of this file).
COPY --from=tini-builder /usr/local/bin/tini /usr/local/bin/tini

# The CI-built wheel (build-wheel.yml artifact). The glob keeps the Dockerfile
# version-agnostic; the lane stages exactly one wheel into dist/.
#
# The wheel is BIND-MOUNTED from the build context, never COPYed. Layers are
# append-only: a COPY commits the ~48MB wheel to its own layer, and an `rm`
# in a later instruction can only stack a whiteout on top, so every pull
# still fetched the wheel next to the installed copy of the same code
# (#5778, 5.7% of the published image). The mount exists only for the
# duration of this RUN and commits no wheel bytes to any layer, which makes
# the cleanup `rm` unnecessary rather than merely late -- do not "simplify"
# this back to COPY. The mount is read-only (BuildKit default); pip only
# reads the wheel. .dockerignore's allowlist means the mounted dist/ contains
# exactly the staged *.whl, so the one-wheel guard keeps its meaning.
# Bare `--version` is a pre-dispatch fast-path that answers before
# `kiro_crew.cli` is imported, so it cannot prove the import chain resolves.
# The `import kiro_crew.cli` probe is what catches a runtime import the wheel
# metadata does not declare.
#
# --prefix /usr: AL2023's Python puts root pip installs under /usr/local by
# default, and drops /usr/local from sys.path in isolated mode (`python -I`),
# which the KAS step below and its runuser read-back use. Installing into
# /usr's site-packages keeps the package importable either way.
RUN --mount=type=bind,source=dist,target=/tmp/wheels \
    set -eux; \
    WHEEL_COUNT=$(ls /tmp/wheels/*.whl | wc -l); \
    [ "${WHEEL_COUNT}" -eq 1 ] || { echo "expected exactly one wheel, found ${WHEEL_COUNT}" >&2; exit 1; }; \
    pip install --no-cache-dir --prefix /usr /tmp/wheels/*.whl; \
    kirocrew --version; \
    python -c 'import kiro_crew.cli'; \
    python -I -c 'import kiro_crew'

# Re-stamp the provenance the wheel already carries: this image installs the
# wheel artifact, which is stamped "wheel", so without this every container
# reports the wheel channel and the two are indistinguishable. Overwrite the
# baked module in the installed package rather than setting
# KIROCREW_DISTRIBUTION -- the baked value deliberately outranks the env var,
# so an ENV here would be ignored. Carry over the wheel's baked build lane.
RUN set -eux; \
    PKG_DIR="$(python -c 'import kiro_crew, pathlib; print(pathlib.Path(kiro_crew.__file__).parent)')"; \
    CHANNEL="$(python -c 'from kiro_crew.build_channel import baked_build_channel; print(baked_build_channel())')"; \
    printf '%s\n' \
      '"""Build-time provenance. GENERATED -- do not edit."""' \
      '' \
      'from __future__ import annotations' \
      '' \
      'DISTRIBUTION = "docker"' \
      "BUILD_CHANNEL = \"${CHANNEL}\"" \
      > "${PKG_DIR}/_build_info.py"; \
    python -c 'import sys; from kiro_crew import beacon; from kiro_crew.build_channel import baked_build_channel; assert beacon.distribution() == "docker", beacon.distribution(); assert baked_build_channel() == sys.argv[1], baked_build_channel()' "${CHANNEL}"

# Non-root runtime user. HOME holds ALL persistent state; users mount a
# named volume at /home/kirocrew (recommended over a bind mount: named
# volumes inherit the image's ownership on first use).
RUN useradd --create-home --uid 1000 --shell /bin/bash kirocrew
COPY --chmod=755 docker/entrypoint.sh /usr/local/bin/kirocrew-entrypoint

# Bundled KAS engine: every chat runs Kiro Crew's own engine, with no
# first-chat download.
#
# BUNDLE_KAS=1 stages the KAS engine bundle this release PINS
# (kiro_crew/acp/kas_pin.py: KAS_PIN_VERSION + KAS_PIN_MANIFEST_SHA256) at
# /usr/local/share/kirocrew/kas, outside the home volume and root-owned, so the
# container cannot rewrite the baked copy. An engine for the same pin already in
# the home volume is read first (installed_bundle), and this build-time check
# covers only the baked copy. The staging IS the backend's own
# installer (acp.kas_bundle.install_bundle) run from the wheel installed above,
# exactly as packaging/build-desktop.sh stages the desktop app's copy: manifest
# bytes checked against the pin before parsing, every artifact sha256+size-
# pinned by that manifest, tar filter="data", a `node --version` probe, one
# atomic publish. The tree is read back through the reader the gateway uses,
# first as root and then as the kirocrew user, so a tree the gateway would
# ignore fails the build rather than the first prompt. The root holds
# <version>/{bundle,node,install.json}, the layout `kirocrew kas install`
# writes under the data home.
#
# KIROCREW_BUNDLED_KAS_DIR names the root as an image ENV, so every process in
# the container sees it: the gateway, and `docker exec <ctr> kirocrew kas
# status` / `doctor`, which bypass the entrypoint. It is the variable the
# desktop shell exports in gateway-env.js, and installed_bundle() reads it
# after the data home: an engine in the home for the same pin is used first. The
# directory is created on every build, so on a BUNDLE_KAS=0 image it is an
# empty root-owned directory: the reader finds no version in it, and the
# read-only seal the sandbox puts on this root covers a path that exists.
#
# On by default: the image carries no kiro-cli, so this engine is what every
# chat runs. It adds about 370 MB to every pull. BUNDLE_KAS=0 builds a smaller
# image that installs the same pinned engine into the data home at the first
# chat, which needs egress to agent.kas_bundle_url from the container.
ARG BUNDLE_KAS=1
ENV KIROCREW_BUNDLED_KAS_DIR=/usr/local/share/kirocrew/kas
RUN set -eux; \
    case "${BUNDLE_KAS}" in \
        0|1) ;; \
        *) echo "BUNDLE_KAS must be 0 or 1, got '${BUNDLE_KAS}'" >&2; exit 1 ;; \
    esac; \
    rm -rf "${KIROCREW_BUNDLED_KAS_DIR}"; \
    mkdir -p "${KIROCREW_BUNDLED_KAS_DIR}"; \
    if [ "${BUNDLE_KAS}" = "0" ]; then \
        echo "BUNDLE_KAS=0: image ships without a bundled KAS engine; the first chat installs it"; exit 0; \
    fi; \
    python -I -c 'import sys; from pathlib import Path; \
from kiro_crew.acp import kas_bundle; \
from kiro_crew.acp.kas_pin import KAS_PIN_MANIFEST_SHA256, KAS_PIN_VERSION; \
from kiro_crew.config.sections import KAS_BUNDLE_DEFAULT_URL; \
dest = Path(sys.argv[1]); \
manifest, url = kas_bundle.fetch_manifest(KAS_BUNDLE_DEFAULT_URL, version=KAS_PIN_VERSION, sha256=KAS_PIN_MANIFEST_SHA256); \
installed = kas_bundle.install_bundle(manifest, source=url, root=dest); \
again = kas_bundle.installed_bundle(root=dest, version=KAS_PIN_VERSION); \
assert again is not None and again.acp_server == installed.acp_server and again.node_bin == installed.node_bin, "staged tree does not read back"; \
print(f"KAS {KAS_PIN_VERSION} staged, Node v{installed.node_version}")' \
        "${KIROCREW_BUNDLED_KAS_DIR}"; \
    chmod -R u=rwX,go=rX "${KIROCREW_BUNDLED_KAS_DIR}"; \
    runuser -u kirocrew -- python -I -c 'import sys; from pathlib import Path; \
from kiro_crew.acp import kas_bundle; \
from kiro_crew.acp.kas_pin import KAS_PIN_VERSION; \
found = kas_bundle.installed_bundle(root=Path(sys.argv[1]), version=KAS_PIN_VERSION); \
assert found is not None, "the kirocrew user cannot read the staged KAS engine"; \
print(f"kirocrew reads KAS {KAS_PIN_VERSION}: {found.acp_server}")' \
        "${KIROCREW_BUNDLED_KAS_DIR}"

USER kirocrew
WORKDIR /home/kirocrew

# Container networking: published ports map to the bridge interface, so the
# gateway must bind beyond loopback INSIDE the container namespace. This is
# an explicit, validated override (see bind_address_for) — operators can set
# KIROCREW_BIND=127.0.0.1 to force loopback-only (e.g. behind an in-pod
# sidecar proxy).
ENV KIROCREW_BIND=0.0.0.0

EXPOSE 5476

# Probes loopback inside the container namespace: the default 0.0.0.0 bind
# answers there. Operators who narrow KIROCREW_BIND to a specific interface
# address own the corresponding healthcheck override.
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD curl -fsS "http://127.0.0.1:${KIROCREW_PORT:-5476}/api/health" || exit 1

# tini as PID 1: reaps agent subprocess zombies and forwards signals.
# The script (not tini) is the ENTRYPOINT: it must scrub credentials from
# the environment BEFORE any long-lived process image is created, then it
# execs `tini -- kirocrew ...` itself. Wrapping the script IN tini would
# give PID 1 an execve-time environ snapshot containing every credential
# (verified by the docker-smoke environ scan).
ENTRYPOINT ["kirocrew-entrypoint"]
CMD ["gateway"]
