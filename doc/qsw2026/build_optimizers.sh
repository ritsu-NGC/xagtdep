#!/usr/bin/env bash
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
build_dir="${1:-$root/build/optimizers}"
mkdir -p "$build_dir"
build_dir="$(cd "$build_dir" && pwd)"

fetch_source() {
    local name="$1" url="$2" revision="$3" source="$build_dir/src/$1"
    if [[ ! -e "$source" ]]; then
        mkdir -p "$build_dir/src"
        git clone --quiet --no-checkout "$url" "$source"
        git -C "$source" checkout --quiet --detach "$revision"
    fi
    if [[ "$(git -C "$source" rev-parse HEAD)" != "$revision" ]] ||
       [[ -n "$(git -C "$source" status --porcelain --untracked-files=no)" ]]; then
        echo "Unexpected or modified source at $source; choose an empty build directory." >&2
        exit 1
    fi
}

fetch_source tpar https://github.com/meamy/t-par.git 2141d1b4669b4e40e38749e1e9d5901cfcfdf948
fetch_source topt https://github.com/Luke-Heyfron/TOpt.git 60a65dfcd6e3bfce182dca55802abfc94bb9544a

boost_archive="$build_dir/boost-1.83.0.tar.xz"
boost_root="$build_dir/src/boost-1.83.0"
boost_sha256="c5a0688e1f0c05f354bbd0b32244d36085d9ffc9f932e8a18983a9908096f614"
if [[ ! -f "$boost_archive" ]]; then
    curl --fail --location --retry 3 \
        https://github.com/boostorg/boost/releases/download/boost-1.83.0/boost-1.83.0.tar.xz \
        -o "$boost_archive.part"
    mv "$boost_archive.part" "$boost_archive"
fi
echo "$boost_sha256  $boost_archive" | sha256sum --check --status || {
    echo "Boost archive checksum mismatch: $boost_archive" >&2
    exit 1
}
if [[ ! -f "$boost_root/.headers-extracted" ]]; then
    tar -xJf "$boost_archive" -C "$build_dir/src" --wildcards \
        'boost-1.83.0/libs/*/include/*'
    touch "$boost_root/.headers-extracted"
fi
if [[ ! -f "$boost_root/libs/dynamic_bitset/include/boost/dynamic_bitset.hpp" ]]; then
    echo "Boost headers are missing or incomplete in $boost_root" >&2
    exit 1
fi
boost_includes=""
while IFS= read -r include_dir; do
    boost_includes="${boost_includes:+$boost_includes:}$include_dir"
done < <(find "$boost_root/libs" -type d -name include)
CPATH="$boost_includes${CPATH:+:$CPATH}" \
    make -C "$build_dir/src/tpar" -j"${JOBS:-2}" \
    'FLAGS=-Wall -pedantic -g -O3 -std=c++1y'
mkdir -p "$build_dir/src/topt/bin" "$build_dir/bin"
make -C "$build_dir/src/topt" -j"${JOBS:-2}" bin/TOpt
cp "$build_dir/src/tpar/t-par" "$build_dir/bin/t-par"
cp "$build_dir/src/topt/bin/TOpt" "$build_dir/bin/TOpt"
echo "Built optimizers in $build_dir/bin"
