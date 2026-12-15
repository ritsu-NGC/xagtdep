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

make -C "$build_dir/src/tpar" -j"${JOBS:-2}"
mkdir -p "$build_dir/src/topt/bin" "$build_dir/bin"
make -C "$build_dir/src/topt" -j"${JOBS:-2}" bin/TOpt
cp "$build_dir/src/tpar/t-par" "$build_dir/bin/t-par"
cp "$build_dir/src/topt/bin/TOpt" "$build_dir/bin/TOpt"
echo "Built optimizers in $build_dir/bin"
