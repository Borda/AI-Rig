#!/usr/bin/env python
"""Entry point of the ``jobs-runner`` helper; run it through ``bin/jobs-runner``."""

from __future__ import annotations

import sys
from pathlib import Path

# The launcher runs this isolated (``-I``), which leaves this directory off ``sys.path``.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from _jobs.cli import main

if __name__ == "__main__":
    sys.exit(main())
