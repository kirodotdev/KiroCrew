#!/usr/bin/env bash
# Build the vendored linux_x86_64 libllama.so from the pinned llama-cpp-python
# 0.3.34 sdist, the way upstream builds its CPU wheel
# (.github/workflows/build-and-release.yaml in the sdist: cibuildwheel's
# manylinux2014 image, CMAKE_ARGS=-DGGML_NATIVE=off, auditwheel repair), plus
# the patches in scripts/llama-cpp/. Only libllama.so is taken: the ggml and
# libgomp files in src/kiro_crew/_vendor/llama_cpp_libs/linux_x86_64/ stay
# upstream's bytes, and libllama.so is pointed at their private names (the
# "Private ggml names on Linux" step in src/kiro_crew/_vendor/README.md).
#
# usage: scripts/build-vendored-libllama.sh <out-dir> [--no-patch]
#   --no-patch  build the unpatched sdist, to compare with upstream's wheel
# Needs docker and patchelf 0.17.2 (pip install patchelf==0.17.2.1).
set -euo pipefail

out=$(realpath -m "$1")
patched=1
[ "${2:-}" = "--no-patch" ] && patched=0

repo=$(cd "$(dirname "$0")/.." && pwd)
vendored="$repo/src/kiro_crew/_vendor/llama_cpp_libs/linux_x86_64"
sdist_url="https://files.pythonhosted.org/packages/source/l/llama_cpp_python/llama_cpp_python-0.3.34.tar.gz"
sdist_sha256="d849d286d808284f1d3ec1bd6875572430d29d1f9574a010232caa4e9cef0e35"
# quay.io/pypa/manylinux2014_x86_64:2026.03.20-1, cibuildwheel v3.4.1's pin
image="quay.io/pypa/manylinux2014_x86_64@sha256:85939338c0689ccf4e1dbb6b5d632d106323f3e1993ed1cf8c096805b9cecb50"

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
mkdir -p "$out" "$work/src"

curl -fsSL -o "$work/sdist.tar.gz" "$sdist_url"
echo "$sdist_sha256  $work/sdist.tar.gz" | sha256sum -c -
tar -xzf "$work/sdist.tar.gz" -C "$work/src" --strip-components 1
if [ "$patched" = 1 ]; then
  for p in "$repo"/scripts/llama-cpp/*.patch; do
    patch -p1 -d "$work/src/vendor/llama.cpp" < "$p"
  done
fi

# The source sits at /project, where cibuildwheel puts it: source paths are
# compiled into the library (assert messages), so the same path keeps them.
docker run --rm -e "OWNER=$(id -u):$(id -g)" -v "$work:/io" -v "$work/src:/project" -w /io "$image" bash -euxc '
  gcc --version | head -1
  export CMAKE_ARGS="-DGGML_NATIVE=off"
  /opt/python/cp310-cp310/bin/python -m pip wheel --no-deps -w dist /project
  LD_LIBRARY_PATH=/project/llama_cpp/lib auditwheel repair -w wheelhouse dist/*.whl
  chown -R "$OWNER" /io'

(cd "$work" && python3 -m zipfile -e wheelhouse/*.whl whl)
(cd "$work/whl/llama_cpp/lib" && sha256sum libllama.so libggml*.so.0) | tee "$out/wheel-libs.sha256"
cp "$work/whl/llama_cpp/lib/libllama.so" "$out/libllama.so"
chmod 755 "$out/libllama.so"
before=$(sha256sum "$out/libllama.so" | cut -d' ' -f1)

# Point libllama.so at the vendored ggml files' private names.
repl=()
for stem in libggml libggml-base libggml-cpu; do
  new=$(cd "$vendored" && ls "$stem"-????????.so.0)
  repl+=(--replace-needed "$stem.so.0" "$new")
done
patchelf "${repl[@]}" "$out/libllama.so"

echo "before rename: $before  libllama.so"
echo "after rename:  $(sha256sum "$out/libllama.so" | cut -d' ' -f1)  libllama.so"
echo "$before  libllama.so" > "$out/before.sha256"
