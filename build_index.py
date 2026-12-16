#!/usr/bin/env python3
"""Rebuild a regions.json index by scanning the per-region data files in a dir.

Used after carry-forward so the picker lists every region that has data —
whether refreshed this run or served from the previous run — each with its own
row count and Savings-Plan flag. One arg: the directory holding <region>.json.
"""
import glob
import json
import os
import sys
import time


def main():
    d = sys.argv[1]
    regs = []
    for f in sorted(glob.glob(os.path.join(d, "*.json"))):
        if os.path.basename(f) == "regions.json":
            continue
        try:
            j = json.load(open(f))
        except (json.JSONDecodeError, OSError):
            continue
        regs.append({
            "code": j.get("region") or os.path.basename(f)[:-5],
            "count": len(j.get("instances", [])),
            "has_sp": bool(j.get("has_sp")),
        })
    regs.sort(key=lambda r: r["code"])
    out = {"regions": regs,
           "generated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    json.dump(out, open(os.path.join(d, "regions.json"), "w"), separators=(",", ":"))
    print(f"  {d}: {len(regs)} regions")


if __name__ == "__main__":
    main()
