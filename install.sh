#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Adds "SMC Mixer Control" to the application menu, running from this checkout.
# (Installed packages ship their own menu entry: packaging/smc-mixer.desktop.)
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
mkdir -p "$HOME/.local/share/applications"
cat > "$HOME/.local/share/applications/smc-mixer.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=SMC Mixer Control
Comment=Per-app volume control with the M-Vave SMC-Mixer
Exec=$DIR/smc-mixer
Icon=$DIR/smcmixer/data/smc-mixer.svg
Categories=AudioVideo;Audio;Mixer;
Keywords=midi;volume;mixer;pipewire;
DESKTOP
echo "Installed launcher: ~/.local/share/applications/smc-mixer.desktop"
echo "Start it from the app menu, or run: $DIR/smc-mixer"
