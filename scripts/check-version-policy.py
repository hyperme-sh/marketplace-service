#!/usr/bin/env python3
"""Check the package declaration without a second version inventory."""

import argparse
import re
import tomllib
from pathlib import Path


def check(root):
    manifest = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    version = manifest["project"]["version"]
    match = re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}", version)
    if not match:
        raise ValueError(f"Expected MAJOR.MINOR.PATCH, got {version}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    check(parser.parse_args().root)
