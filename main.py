#!/usr/bin/env python3
"""Entrypoint: copy PREDICTED.json from /bot to /output.

Falls back to a PREDICTED.json next to this file when /bot is absent
(local runs). Stdlib only.
"""
import os
import shutil
import sys


def main():
    src = "/bot/PREDICTED.json"
    if not os.path.exists(src):
        src = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "PREDICTED.json")
    os.makedirs("/output", exist_ok=True)
    dst = "/output/PREDICTED.json"
    shutil.copyfile(src, dst)
    print(f"copied {src} -> {dst} ({os.path.getsize(dst)} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
