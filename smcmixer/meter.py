# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 SMC Mixer Control contributors
"""Audio level metering: the platform's LevelMeter.

API on every platform: LevelMeter(on_levels).start() / stop() / set_enabled(bool) /
set_targets([Target, ...]); on_levels({key: peak 0..1}) is called from a worker thread
about 10 times per second ({} when metering stops).
Linux: a pulsectl worker process (meter_pulse.py, meter_worker.py).
Windows: Core Audio peak meters on a thread (meter_win.py).
"""

from __future__ import annotations

import sys
from typing import Hashable

# target: (key, source name, stream index or None); key must be JSON-serialisable as a list.
# Source name: a PulseAudio source (sink monitor or input) / a Windows endpoint ID.
Target = tuple[Hashable, str, "int | None"]

if sys.platform == "win32":
    from .meter_win import LevelMeter  # noqa: E402
else:
    from .meter_pulse import LevelMeter  # noqa: E402

__all__ = ["LevelMeter", "Target"]
