#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Adds "SMC Mixer Control" to the application menu (runs from this folder).
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
mkdir -p "$HOME/.local/share/applications"
cat > "$HOME/.local/share/applications/smc-mixer.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=SMC Mixer Control
Comment=Per-app volume control with the M-Vave SMC-Mixer
Exec=$DIR/smc-mixer
Icon=audio-volume-high
Categories=AudioVideo;Audio;Mixer;
Keywords=midi;volume;mixer;pipewire;
DESKTOP
echo "Installed launcher: ~/.local/share/applications/smc-mixer.desktop"
echo "Start it from the app menu, or run: $DIR/smc-mixer"
