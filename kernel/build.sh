#!/usr/bin/env bash
# Builds the DesOS kernel packages on DesOS itself, as an ordinary user, into a work
# directory. Never installs a kernel, runs sudo, or touches /boot or the bootloader.
set -euo pipefail
if [[ ${1:-} != --build || $# -lt 2 || $# -gt 3 ]]; then
    echo 'Usage: build.sh --build /absolute/work/directory [/absolute/baseline.config]' >&2
    exit 2
fi
here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
jobs=$(python3 "$here/kernel_tools.py" build-jobs)
export DESOS_BUILD_JOBS="$jobs"
if [[ $(id -u) == 0 ]]; then
    echo 'Refusing to build the kernel as root; run it as an ordinary user' >&2
    exit 2
fi
# shellcheck source=/etc/os-release
source /etc/os-release
if [[ ${ID:-} != desos ]]; then
    echo 'The DesOS kernel is built on DesOS' >&2
    exit 2
fi
work=$2
# DesOS's own kernel configuration, kept in this directory.
baseline=${3:-$here/desos-baseline.config}
if [[ $work != /* || $baseline != /* || ! -f $baseline || $work == / ]]; then
    echo 'An absolute work directory and an existing baseline config are required' >&2
    exit 2
fi
for tool in python3 gpg make gcc ld flex bison dpkg-deb dpkg-buildpackage fakeroot rsync bc pahole gawk; do
    command -v "$tool" >/dev/null || { echo "Missing build dependency: $tool (see kernel/README.md)" >&2; exit 2; }
done
mkdir -p "$work"
work=$(realpath "$work")
baseline=$(realpath "$baseline")
source_dir=$work/linux-6.18.62
build_dir=$work/build
packages=$work/packages
if [[ $work == *' '* ]]; then
    echo 'Kernel build work path must not contain spaces' >&2
    exit 2
fi
printf 'DesOS kernel build jobs: %s\n' "$jobs"
python3 "$here/kernel_tools.py" fetch --work "$work"
python3 "$here/kernel_tools.py" extract --work "$work"
# Freeze the original baseline independently of /boot and avoid copying accounts.
if [[ ! -e $work/baseline.config ]]; then
    cp -- "$baseline" "$work/baseline.config"
fi
if ! cmp -s -- "$baseline" "$work/baseline.config"; then
    echo 'Baseline changed since first build; use a new work directory' >&2
    exit 2
fi
export ARCH=x86_64 KBUILD_BUILD_USER=desos KBUILD_BUILD_HOST=desos-builder
export SOURCE_DATE_EPOCH=1793989063 KBUILD_BUILD_VERSION=1
export KBUILD_BUILD_TIMESTAMP='Fri Nov  6 18:17:43 UTC 2026'
export KDEB_PKGVERSION=6.18.62-1desos2 KDEB_CHANGELOG_DIST=desos
export DEB_BUILD_OPTIONS="parallel=$jobs"
export LC_ALL=C TZ=UTC
python3 "$here/kernel_tools.py" configure --work "$work" --baseline "$work/baseline.config"
# The pinned release, e.g. 6.18.62.2-desos (see kernel_release in kernel_tools.py).
expected_release=$(python3 "$here/kernel_tools.py" release)
release=$(make --silent -C "$source_dir" O="$build_dir" kernelrelease)
if [[ $release != "$expected_release" ]]; then
    echo "Unexpected kernel release: $release" >&2
    exit 2
fi
# No sudo, make install, dpkg -i, source edits, or host boot changes.
# Upstream bindeb-pkg emits .deb next to O=; strip debug data from modules.
make -C "$source_dir" O="$build_dir" -j"$jobs" LOCALVERSION= INSTALL_MOD_STRIP=1 bindeb-pkg
python3 "$here/kernel_tools.py" check-config --work "$work"
python3 "$here/kernel_tools.py" verify-tree --work "$work"
mkdir -p "$packages"
shopt -s nullglob
artifacts=("$work"/*.deb)
if (( ${#artifacts[@]} == 0 )); then
    echo 'Kernel build produced no Debian packages' >&2
    exit 1
fi
for artifact in "${artifacts[@]}"; do
    version=$(dpkg-deb -f "$artifact" Version)
    if [[ $version != "$KDEB_PKGVERSION" ]]; then
        echo "Refusing stale package $artifact with version $version" >&2
        exit 1
    fi
    cp -- "$artifact" "$packages/"
done
image=("$packages"/linux-image-"$release"_*.deb)
headers=("$packages"/linux-headers-"$release"_*.deb)
if (( ${#image[@]} != 1 || ${#headers[@]} != 1 )); then
    echo 'Expected exactly one DesOS linux-image and linux-headers package' >&2
    exit 1
fi
python3 "$here/kernel_tools.py" provenance --work "$work" --baseline "$work/baseline.config" --packages "$packages" --build-jobs "$jobs"
(cd "$packages" && sha256sum -- *.deb config-* baseline.config source-pin.json signature-status.txt signature-log.txt kernel-provenance.json > SHA256SUMS)
printf 'Kernel packages and public provenance: %s\n' "$packages"
