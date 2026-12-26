# KiroCrew — public build targets (pip + npm/vite + pytest).
# Common flow: `make` runs build (frontend + backend) then tests.
#
# Standalone distribution targets:
#   make wheel     — self-contained pip wheel (dashboard bundled)
#   make backend-bin — standalone backend tree (bundled interpreter, no system Python)
#   make desktop   — double-clickable desktop app (universal DMG on macOS / AppImage on Linux)
# All three take EDITION=oss|lts (else $KIROCREW_BUILD_EDITION, else oss).
.PHONY: all build frontend backend test clean wheel backend-bin desktop check-edition

PY ?= python3
# Edition stamped into the built package (src/kiro_crew/edition.py). The
# packaging targets pass it to setup.py's build_py as KIROCREW_BUILD_EDITION;
# the source tree always stays oss. Keep EDITIONS equal to edition.EDITIONS.
# EDITION comes from `EDITION=`, else from KIROCREW_BUILD_EDITION, else oss, so
# `KIROCREW_BUILD_EDITION=lts make wheel` cannot quietly build oss.
# check-edition refuses the two when both are set and differ.
# `override` on each edition variable: under `make -e` (or `e` in MAKEFLAGS)
# an environment variable of the same name beats a plain assignment, which
# would let an ambient EDITION, EDITIONS or helper pick or widen the edition.
override EDITIONS := oss lts
override _EDITION_ENV := $(strip $(KIROCREW_BUILD_EDITION))
# Only a command-line EDITION= counts: an exported shell EDITION is a generic
# name something else may have set, so it is ignored.
ifneq ($(origin EDITION),command line)
override EDITION := $(if $(_EDITION_ENV),$(_EDITION_ENV),oss)
endif
# Exact string equality; findstring has no % wildcard and keeps spaces, unlike
# filter, which matches word by word.
override _str_eq = $(and $(findstring $(1),$(2)),$(findstring $(2),$(1)))
VENV := .venv
PIP := $(VENV)/bin/pip
# Build the venv under a umask that masks group/other WRITE so bin/kirocrew is
# born non-group-writable -- `kirocrew service install` refuses to attach its
# AppArmor profile to a group/world-writable launcher (see cli.sh). Caller umask
# OR 022: only ever ADDS write-mask bits, a stricter umask is preserved.
TIGHT_UMASK := umask "$$(printf '%03o' "$$(( $$(umask) | 022 ))")"
PYTEST := $(VENV)/bin/pytest
# Stage website/dist as the served src/kiro_crew/static/dist with the package's
# own stager, through the venv `backend` installed it into: it links
# static/dist to website/dist, keeps that link, or points it at a fresh copy --
# never rm + cp under a running gateway. Not part of `frontend`, so
# `backend-bin` (which copies website/dist itself) needs no Python for it.
STAGE_DIST := $(VENV)/bin/python -m kiro_crew.frontend stage .

all: test

# Build the frontend (npm/vite), install the backend into a local venv, stage
# the dashboard into the package, then install the built-in KAS engine this
# checkout pins. Every KAS spawn runs that engine (acp/kas_route.py), so
# the build never ends without it: `--if-in-use` installs the pin whatever
# agent.kas_bundle says, downloads nothing when it is already there, exits 0 on
# a host that cannot run it, and 1 on any other failure, which fails the build.
build: frontend backend
	$(STAGE_DIST)
	$(VENV)/bin/kirocrew kas install --if-in-use || { \
	  echo "ERROR: could not install the built-in KAS engine. Retry when online: $(VENV)/bin/kirocrew kas install" >&2; \
	  exit 1; }

frontend:
	bash ensure-node.sh || true
	# `cat ... || true`, not `cat ... &&`: on a first run where ensure-node.sh
	# could not record a bin dir (no network, unsupported platform, or node
	# already fine on PATH but the write failed), the marker file is absent and
	# `cat` exits 1. With `&&` chaining that non-zero exit aborts the whole
	# recipe line, so the target fails before npm is ever reached. An absent
	# marker must degrade to "use whatever node is on PATH", not stop the build.
	# website/electron is its own npm package (website/package.json declares no
	# `workspaces`), so the website/ install in this recipe never reaches it --
	# and `npm test` / `npm run check` in website/ then die with MODULE_NOT_FOUND
	# on its missing deps. Install it in the same shell, so it reuses the
	# node-bin-dir PATH handling, and AFTER `npm run build`, so the desktop-only
	# dependency tree cannot block building the dashboard itself (#7226).
	# Each marker read expands a leading ~ in KIROCREW_HOME first, as ensure-*.sh
	# do when they write it: a quoted value reaches the recipe unexpanded.
	case "$${KIROCREW_HOME:-}" in "~" | "~/"*) [ -z "$${HOME:-}" ] || KIROCREW_HOME="$$HOME$${KIROCREW_HOME#?}" ;; esac; \
	cd website && \
	  NBD="$$(cat "$${KIROCREW_HOME:-$$HOME/.kiro/crew}/node-bin-dir" 2>/dev/null || true)"; \
	  { [ -z "$$NBD" ] || export PATH="$$NBD:$$PATH"; }; \
	  if ! command -v npm >/dev/null 2>&1; then \
	    echo "ERROR: npm not found. Install Node 22.12 or newer (24 LTS recommended; see ensure-node.sh) and re-run." >&2; \
	    exit 1; \
	  fi; \
	  if [ -f package-lock.json ]; then npm ci --no-audit --no-fund; else npm install --no-audit --no-fund; fi && \
	  npm run build && \
	  ( cd electron && \
	    if [ -f package-lock.json ]; then npm ci --no-audit --no-fund; else npm install --no-audit --no-fund; fi )

backend:
	bash ensure-python.sh || true
	# Same `|| true` reasoning as the frontend target: an absent marker file must
	# fall back to $(PY), not abort the recipe. A non-empty `PY=` on the make
	# command line is the caller's explicit choice and skips the marker, which
	# would otherwise keep winning and make `make backend PY=python3.12` a silent
	# no-op -- the same precedence make.ps1 gives `-Py`.
	case "$${KIROCREW_HOME:-}" in "~" | "~/"*) [ -z "$${HOME:-}" ] || KIROCREW_HOME="$$HOME$${KIROCREW_HOME#?}" ;; esac; \
	PY="$(if $(and $(filter command line,$(origin PY)),$(strip $(PY))),,$$(cat "$${KIROCREW_HOME:-$$HOME/.kiro/crew}/python-bin" 2>/dev/null || true))"; [ -n "$$PY" ] || PY="$(PY)"; \
	  if [ -x $(VENV)/bin/python ] && ! $(VENV)/bin/python -c 'import sys; sys.exit(0 if sys.version_info >= (3,12) else 1)'; then \
	    echo "  → recreating $(VENV) (existing interpreter < 3.12)"; rm -rf $(VENV); fi; \
	  if ! "$$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3,12) else 1)' 2>/dev/null; then \
	    echo "ERROR: '$$PY' is not Python >= 3.12 (package requires-python is >=3.12)." >&2; \
	    echo "       Without this gate the venv is built from a too-old interpreter, the" >&2; \
	    echo "       version guard above deletes it on every run, and the install either" >&2; \
	    echo "       backtracks forever or crashes at import. Provision 3.12+ first:" >&2; \
	    echo "         bash ensure-python.sh   # or: make backend PY=python3.12" >&2; \
	    exit 1; \
	  fi; \
	  if [ -d $(VENV) ] && [ -n "$$(find $(VENV) $(VENV)/bin -prune \( -perm -g+w -o -perm -o+w \) -print 2>/dev/null)" ]; then \
	    echo "  → recreating $(VENV) (existing tree is group/world-writable)"; rm -rf $(VENV); fi; \
	  test -x $(VENV)/bin/python || { $(TIGHT_UMASK) && "$$PY" -m venv $(VENV); }
	$(TIGHT_UMASK) && $(PIP) install --upgrade pip setuptools wheel
	# Dependencies from prebuilt wheels only, as in install.sh. On hosts below the
	# modern manylinux baseline (e.g. Amazon Linux 2, glibc 2.26) the newest
	# release of a compiled dep may ship only a manylinux_2_28 wheel + an sdist,
	# and building that sdist fails (old GCC, missing -dev headers).
	# --prefer-binary is not enough: it keeps the newest release of a pure-Python
	# parent and then builds the compiled dep that release requires (pdfplumber
	# 0.11.11 needs Pillow>=13, which has no glibc 2.26 wheel). --only-binary
	# makes pip step the parent back too. The local tree is still built. No-op
	# where the newest deps already have a usable wheel (macOS, AL2023).
	# KIROCREW_ALLOW_SOURCE_BUILDS=1 lets pip compile on a host with the toolchain;
	# only the exact value 1 counts, as in install.sh.
	$(TIGHT_UMASK) && KIROCREW_SKIP_FRONTEND=1 $(PIP) install $(if $(call _str_eq,1,$(KIROCREW_ALLOW_SOURCE_BUILDS)),--prefer-binary,--only-binary :all:) -e ".[dev]"
	# CI parity: also install the PEP 735 dev dependency-group (pins
	# jsonschema so the config-validation guard tests actually run).
	# `dev-base` always; the rest of `dev` (usearch) only from prebuilt wheels.
	# Hosts below manylinux_2_28 (Amazon Linux 2, glibc 2.26) have none, and on
	# x86_64 the numkong sdist does not build with the GCC those hosts offer.
	# Without it the memory index tests skip; Crew itself does not need it.
	$(TIGHT_UMASK) && $(PIP) install --group dev-base
	$(TIGHT_UMASK) && { $(PIP) install --only-binary :all: --group dev || \
	  echo "  → could not install the rest of the dev group from prebuilt wheels (see pip's error above); memory index tests will skip"; }
	bash packaging/resign-macos-libs.sh $(VENV)/bin/python

test: build
	$(PYTEST) -q

# --- Standalone distribution -------------------------------------------------

# Self-contained pip wheel: builds + stages the dashboard, then produces a
# wheel that bundles the SPA (see setup.py BuildWithFrontend + MANIFEST.in).
#
# Runs through the venv the `backend` target provisions rather than a bare
# `$(PY) -m pip install --upgrade build`: on hosts whose system python3 is older
# than 3.12 (Amazon Linux 2023 ships 3.9) that bare form installs `build` into
# the *system* interpreter — mutating it without a venv, and tripping PEP 668
# "externally-managed-environment" where the marker exists. Depending on
# `backend` guarantees a >= 3.12 venv exists first.
wheel: check-edition frontend backend
	$(STAGE_DIST)
	$(PIP) install --upgrade build
	KIROCREW_BUILD_EDITION=$(EDITION) $(VENV)/bin/python -m build --wheel

# Refuse an unknown or conflicting EDITION before any slow build step runs.
# EDITION is the TEXT and EDITIONS the patterns, so `EDITION=%` matches nothing.
# setup.py checks the value again, so a direct `python -m build` or
# build-desktop.sh run is covered too.
check-edition:
	$(if $(and $(_EDITION_ENV),$(if $(call _str_eq,$(_EDITION_ENV),$(EDITION)),,x)),$(error EDITION '$(EDITION)' conflicts with KIROCREW_BUILD_EDITION '$(_EDITION_ENV)'; set one, or set both the same))
	$(if $(and $(filter 1,$(words $(EDITION))),$(filter $(EDITIONS),$(EDITION))),,$(error unknown EDITION '$(EDITION)' (want one of: $(EDITIONS))))
	@echo "edition: $(EDITION)"

# Standalone backend tree on a bundled python-build-standalone interpreter (no
# system Python needed). Builds the dashboard first; build-desktop.sh embeds
# website/dist in the bundle itself. Host-arch only (UNIVERSAL=0): the standalone backend is a
# local-machine artifact, not a distributable app.
backend-bin: check-edition frontend
	KIROCREW_BUILD_EDITION=$(EDITION) UNIVERSAL=0 SKIP_FRONTEND=1 SKIP_ELECTRON=1 bash packaging/build-desktop.sh

# Full double-clickable desktop app. macOS: ONE universal DMG (arm64 + x86_64,
# needs an Apple-Silicon host with Rosetta 2 — see docs/build/desktop-app.md;
# UNIVERSAL=0 for a faster host-arch-only build). Linux: AppImage (host arch).
#
# build-desktop.sh runs `npm ci` / `npm run build` itself, so it needs node on
# PATH. It provisions its own uv + PBS interpreter but NOT node, so bootstrap
# node here — otherwise a first `make desktop` on a node-less host dies at the
# script's npm step instead of installing it like every other target does.
desktop: check-edition
	bash ensure-node.sh || true
	case "$${KIROCREW_HOME:-}" in "~" | "~/"*) [ -z "$${HOME:-}" ] || KIROCREW_HOME="$$HOME$${KIROCREW_HOME#?}" ;; esac; \
	NBD="$$(cat "$${KIROCREW_HOME:-$$HOME/.kiro/crew}/node-bin-dir" 2>/dev/null || true)"; \
	  { [ -z "$$NBD" ] || export PATH="$$NBD:$$PATH"; }; \
	  KIROCREW_BUILD_EDITION=$(EDITION) bash packaging/build-desktop.sh

clean:
	rm -rf build dist *.egg-info src/*.egg-info \
	       src/kiro_crew/static/dist src/kiro_crew/static/.dist.* website/dist \
	       website/.dist*.next-* website/.dist*.ready-* website/.dist*.prev-* \
	       website/electron/backend-dist website/electron/dist \
	       .pytest_cache .mypy_cache
	find . -type d -name "__pycache__" -exec rm -rf {} + 2>/dev/null || true
