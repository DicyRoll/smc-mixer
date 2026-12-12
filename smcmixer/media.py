# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 SMC Mixer Control contributors
"""Media player control and playback-state following (play LED): the platform's implementation.

media_action(action) with action in config.MEDIA_ARGS; PlaybackFollower(on_change(playing))
with start() / stop() / playing.
Linux: playerctl / MPRIS (media_playerctl.py). Windows: media sessions via winrt (media_win.py).
"""

from __future__ import annotations

import sys

if sys.platform == "win32":
    from .media_win import PlaybackFollower, media_action
else:
    from .media_playerctl import PlaybackFollower, media_action

__all__ = ["PlaybackFollower", "media_action"]
