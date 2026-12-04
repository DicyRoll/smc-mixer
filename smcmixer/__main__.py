# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 SMC Mixer Control contributors
"""Allow ``python -m smcmixer``."""

import sys

from .app import main

sys.exit(main())
