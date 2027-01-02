#!/usr/bin/env bash
# Build the vendored linux_x86_64 libggml-cpu from the pinned llama-cpp-python
# 0.3.34 sdist with a newer compiler, and keep the glibc floor.
#
# The ggml source bytes are the sdist's own (vendor/llama.cpp, no patch), and
# the CPU flags are upstream's (GGML_NATIVE=off: SSE4.2, F16C, FMA, BMI2, AVX,
# AVX2). Only the compiler changes: upstream's wheel uses manylinux2014's
# GCC 10.2.1; this uses conda-forge GCC 13.4 against a glibc 2.17 sysroot,
# pinned in scripts/llama-cpp/ggml-cpu-toolchain.lock. libstdc++ and libgcc are
# linked statically and kept out of the export table, so the file needs no
# libstdc++ at all and no glibc symbol newer than 2.17. The script checks both,
# and that every other symbol it leaves open is one the vendored libggml-base
# exports; it fails otherwise. Symbols and debug info are stripped at link, as
# upstream's repaired wheel ships them, so two runs give the same bytes.
#
# Out: <out-dir>/libggml-cpu-<hash>.so.0 (the private name, see "Private ggml
# names on Linux" in src/kiro_crew/_vendor/README.md), and
# libggml-<hash>.so.0 renamed again from upstream's sha256-pinned wheel with
# the new name in its NEEDED entry, plus sha256s. libllama.so is not built
# here: scripts/build-vendored-libllama.sh points it at the vendored names.
#
# usage: scripts/build-vendored-libggml-cpu.sh <out-dir>
# Needs curl, sha256sum, readelf and python3; the toolchain is downloaded.
set -euo pipefail

out=$(realpath -m "$1")
repo=$(cd "$(dirname "$0")/.." && pwd)
vendored="$repo/src/kiro_crew/_vendor/llama_cpp_libs/linux_x86_64"
lock="$repo/scripts/llama-cpp/ggml-cpu-toolchain.lock"
sdist_url="https://files.pythonhosted.org/packages/source/l/llama_cpp_python/llama_cpp_python-0.3.34.tar.gz"
sdist_sha256="d849d286d808284f1d3ec1bd6875572430d29d1f9574a010232caa4e9cef0e35"
mamba_url="https://github.com/mamba-org/micromamba-releases/releases/download/2.10.0-0/micromamba-linux-64"
mamba_sha256="443d1d661dae658b6759b11202ab3f914678e4a0fff571d27c0d574182d1b520"
wheel_url="https://github.com/abetlen/llama-cpp-python/releases/download/v0.3.34/llama_cpp_python-0.3.34-py3-none-manylinux2014_x86_64.manylinux_2_17_x86_64.whl"
wheel_sha256="f34c26f51ec4fd4e0355c5384b7056f877bf7a38c9d7897a46c78118ca900366"

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
mkdir -p "$out" "$work/src"

curl -fsSL -o "$work/sdist.tar.gz" "$sdist_url"
echo "$sdist_sha256  $work/sdist.tar.gz" | sha256sum -c -
tar -xzf "$work/sdist.tar.gz" -C "$work/src" --strip-components 1

curl -fsSL -o "$work/micromamba" "$mamba_url"
echo "$mamba_sha256  $work/micromamba" | sha256sum -c -
chmod +x "$work/micromamba"
MAMBA_ROOT_PREFIX="$work/mamba" "$work/micromamba" create -y -q -p "$work/tc" --file "$lock"

tc="$work/tc/bin"
# conda-forge's GCC specs add `-rpath <env>/lib` to every link, which leaves the
# random work path in the file's string table; drop it (patchelf sets the RPATH).
for specs in "$work"/tc/lib/gcc/x86_64-conda-linux-gnu/*/specs; do
  sed 's| %{!static:-rpath [^}]*}||' "$specs" > "$specs.new"
  mv "$specs.new" "$specs"
done
cc="$tc/x86_64-conda-linux-gnu"
# Source paths are compiled into the library (assert messages): map them to
# /project, where upstream's wheel job has them.
map="-ffile-prefix-map=$work/src=/project"
"$tc/cmake" -S "$work/src/vendor/llama.cpp" -B "$work/build" -G Ninja \
  -DCMAKE_MAKE_PROGRAM="$tc/ninja" \
  -DCMAKE_BUILD_TYPE=Release -DCMAKE_SKIP_RPATH=ON \
  -DCMAKE_C_COMPILER="$cc-gcc" -DCMAKE_CXX_COMPILER="$cc-g++" \
  -DCMAKE_C_FLAGS="$map" -DCMAKE_CXX_FLAGS="$map" \
  -DCMAKE_SHARED_LINKER_FLAGS="-static-libstdc++ -static-libgcc -Wl,--exclude-libs,ALL -Wl,-z,defs -Wl,--strip-all" \
  -DGGML_NATIVE=OFF -DGGML_OPENMP=ON -DBUILD_SHARED_LIBS=ON \
  -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF -DLLAMA_BUILD_TOOLS=OFF \
  -DLLAMA_BUILD_SERVER=OFF -DLLAMA_CURL=OFF
"$tc/ninja" -C "$work/build" ggml-cpu

built=$(realpath "$work/build/bin/libggml-cpu.so.0")
# The floor: glibc 2.17 at most, and no libstdc++ or libgcc_s dependency.
newest=$(readelf --dyn-syms -W "$built" | grep -o 'GLIBC_[0-9.]*' | sort -uV | tail -1)
[ "$(printf '%s\n' "$newest" GLIBC_2.17 | sort -V | tail -1)" = GLIBC_2.17 ] ||
  { echo "needs $newest, above the GLIBC_2.17 floor" >&2; exit 1; }
if readelf --dyn-syms -W "$built" | grep -q 'GLIBCXX_\|CXXABI_' ||
  readelf -d "$built" | grep -q 'libstdc++\|libgcc_s'; then
  echo "libstdc++ or libgcc_s is still a dependency" >&2
  exit 1
fi
base=$(cd "$vendored" && ls libggml-base-????????.so.0)
# An unversioned undefined symbol is resolved by name at load time. Each one must
# be a ggml symbol the shipped libggml-base exports, never a C++ runtime symbol
# that only a newer system libstdc++ would have.
readelf --dyn-syms -W "$vendored/$base" | awk '$7 != "UND" && $8 != "" {print $8}' | sort -u > "$work/base.syms"
readelf --dyn-syms -W "$built" | awk '$7 == "UND" && $5 != "WEAK" && $8 != "" && $8 !~ /@/ {print $8}' |
  sort -u > "$work/open.syms"
if [ -n "$(comm -23 "$work/open.syms" "$work/base.syms")" ]; then
  echo "symbols neither linked in nor exported by $base:" >&2
  comm -23 "$work/open.syms" "$work/base.syms" >&2
  exit 1
fi

# Each OpenMP symbol version it needs must be one the vendored (GCC 10) libgomp has.
gomp=$(cd "$vendored" && ls libgomp-*.so.1.0.0)
readelf -V -W "$vendored/$gomp" | grep -o 'Name: [A-Z_0-9.]*' | cut -d' ' -f2 | sort -u > "$work/gomp.vers"
readelf --dyn-syms -W "$built" | grep -o '@G\?OMP_[0-9.]*' | tr -d @ | sort -u > "$work/gomp.need"
if [ -n "$(comm -23 "$work/gomp.need" "$work/gomp.vers")" ]; then
  echo "OpenMP versions the vendored $gomp lacks:" >&2
  comm -23 "$work/gomp.need" "$work/gomp.vers" >&2
  exit 1
fi

before=$(sha256sum "$built" | cut -d' ' -f1)
new="libggml-cpu-${before:0:8}.so.0"
cp "$built" "$out/libggml-cpu.so.0"  # unpatched, for the before sha256
cp "$built" "$out/$new"
chmod 755 "$out/$new"
# RPATH as auditwheel leaves it on the other vendored ggml files.
"$tc/patchelf" --set-soname "$new" \
  --replace-needed libggml-base.so.0 "$base" \
  --replace-needed libgomp.so.1 "$gomp" \
  --force-rpath --set-rpath '$ORIGIN:$ORIGIN/../../llama_cpp_python.libs' \
  "$out/$new"

# libggml from upstream's wheel, renamed in one pass as the README's "Private
# ggml names on Linux" step does, with the new libggml-cpu name.
curl -fsSL -o "$work/wheel.whl" "$wheel_url"
echo "$wheel_sha256  $work/wheel.whl" | sha256sum -c -
(cd "$work" && python3 -m zipfile -e wheel.whl whl)
ggml_before=$(sha256sum "$work/whl/llama_cpp/lib/libggml.so.0" | cut -d' ' -f1)
ggml="libggml-${ggml_before:0:8}.so.0"
cp "$work/whl/llama_cpp/lib/libggml.so.0" "$out/$ggml"
"$tc/patchelf" --set-soname "$ggml" \
  --replace-needed libggml.so.0 "$ggml" \
  --replace-needed libggml-base.so.0 "$base" \
  --replace-needed libggml-cpu.so.0 "$new" \
  "$out/$ggml"

echo "before rename: $before  libggml-cpu.so.0"
echo "before rename: $ggml_before  libggml.so.0"
(cd "$out" && sha256sum "$new" "$ggml") | tee "$out/after.sha256"
echo "$before  libggml-cpu.so.0" > "$out/before.sha256"
