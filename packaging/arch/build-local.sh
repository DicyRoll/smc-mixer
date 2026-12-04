#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Build the Arch package from this working tree (including uncommitted changes) instead of a
# GitHub release, using the same PKGBUILD as the AUR. Nothing is downloaded or published.
#
#   packaging/arch/build-local.sh            # build only → packaging/arch/out/*.pkg.tar.zst
#   packaging/arch/build-local.sh -si        # also install missing build deps and the package
#
# Extra arguments are passed to makepkg.
set -eu
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
pkgname=$(sed -n "s/^pkgname=//p" "$HERE/PKGBUILD")
pkgver=$(sed -n "s/^pkgver=//p" "$HERE/PKGBUILD")
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

# Source tarball: every tracked or new (not git-ignored) file, as GitHub's tag archive would have it.
cd "$ROOT"
git ls-files -z --cached --others --exclude-standard |
    tar --null -T - -czf "$WORK/$pkgname-$pkgver.tar.gz" --transform "s,^,$pkgname-$pkgver/,"

sed "s|^source=.*|source=(\"$pkgname-$pkgver.tar.gz\")|; s|^sha256sums=.*|sha256sums=('SKIP')|" \
    "$HERE/PKGBUILD" > "$WORK/PKGBUILD"

mkdir -p "$HERE/out"
cd "$WORK"
PKGDEST="$HERE/out" makepkg -f "$@"
echo "Package written to $HERE/out/"
