#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Prepare the AUR files for the version in packaging/arch/PKGBUILD:
#   - downloads GitHub's archive of tag v$pkgver (the repository must be public) and fills in
#     its sha256 checksum,
#   - writes .SRCINFO,
#   - builds and tests the package with makepkg (dependencies must already be installed).
# Results (PKGBUILD, .SRCINFO, *.pkg.tar.zst) go to OUTDIR (default packaging/arch/out/aur).
# Used by .github/workflows/release.yml; must run as a normal user (makepkg refuses root).
#
#   packaging/arch/aur-release.sh [OUTDIR]
#
# SOURCE_TARBALL=/path/to/smc-mixer-X.Y.Z.tar.gz uses a local archive instead of downloading
# (for testing only: the checksum then belongs to that file, not to GitHub's archive).
set -eu
HERE="$(cd "$(dirname "$0")" && pwd)"
OUT="${1:-$HERE/out/aur}"
pkgname=$(sed -n "s/^pkgname=//p" "$HERE/PKGBUILD")
pkgver=$(sed -n "s/^pkgver=//p" "$HERE/PKGBUILD")

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
cp "$HERE/PKGBUILD" "$WORK/"
if [ -n "${SOURCE_TARBALL:-}" ]; then
    cp "$SOURCE_TARBALL" "$WORK/$pkgname-$pkgver.tar.gz"
fi

cd "$WORK"
# Drop the "replace before publishing" note together with the SKIP placeholder.
sed -i "s|^sha256sums=.*|sha256sums=('SKIP')|" PKGBUILD
updpkgsums
makepkg --printsrcinfo > .SRCINFO
# shellcheck disable=SC2086  # MAKEPKG_FLAGS: extra flags, e.g. --nodeps for local tests
makepkg -f --noconfirm ${MAKEPKG_FLAGS:-}

mkdir -p "$OUT"
cp PKGBUILD .SRCINFO ./*.pkg.tar.zst "$OUT/"
echo "AUR files and package written to $OUT"
grep sha256sums "$OUT/PKGBUILD"
