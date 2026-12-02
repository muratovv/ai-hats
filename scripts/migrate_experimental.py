#!/usr/bin/env python3
"""Compatibility shim — the migrator now ships in ``ai_hats.migrate`` (`ai-hats migrate`)."""

from __future__ import annotations

import sys

from ai_hats.migrate import main

if __name__ == "__main__":
    sys.exit(main())
