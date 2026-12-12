# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 SMC Mixer Control contributors
"""PyInstaller entry point (a script outside the package, so the package's relative imports work)."""

import sys

from smcmixer.app import main

sys.exit(main())
