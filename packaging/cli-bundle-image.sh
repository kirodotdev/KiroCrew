# shellcheck shell=bash
# The CPU, wheel tag and container image the CLI bundle scripts share. Sourced.
#
# The images are the ones build-platform-wheels.yml builds the wheel's native
# parts in: glibc 2.28, the floor the wheel's tag promises
# (test/test_cli_bundle.py holds the two equal).
BUNDLE_ARCH="$(uname -m)"
case "$BUNDLE_ARCH" in
  x86_64)
    BUNDLE_IMAGE="quay.io/pypa/manylinux_2_28_x86_64@sha256:a68affc83eb85ea2d53c3ae9a72166148da53633b0a0e78b09b4ada08d958f5e" ;;
  aarch64)
    BUNDLE_IMAGE="quay.io/pypa/manylinux_2_28_aarch64@sha256:daedec8eee37001857cff8e048a301ccb6b70ac8e3c7200b6c431a8748028e96" ;;
  *)
    echo "::error::no CLI bundle for $BUNDLE_ARCH" >&2
    exit 1 ;;
esac
# Read by the scripts that source this file.
# shellcheck disable=SC2034
BUNDLE_TAG="manylinux_2_28_$BUNDLE_ARCH"
