#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Shortcut for `vitactl.py restore`. A dry run unless --apply is given."""

import sys

import vitactl

if __name__ == "__main__":
    sys.exit(vitactl.main(["restore", *sys.argv[1:]]))
