#!/usr/bin/env python3
"""Merge current Spot prices into the per-OS EC2 data files for one region.

For each OS the Spot price shown is the *lowest current price across the
region's Availability Zones* (from `ec2 describe-spot-price-history`).

OS -> Spot product-description mapping, and license handling:
  * Linux   -> "Linux/UNIX"                  (compute only)
  * Windows -> "Windows"                     (AWS returns an all-in Spot price,
                                              Windows license already included)
  * RHEL    -> "Red Hat Enterprise Linux"    (all-in; the API's Spot delta vs
                                              Linux equals the On-Demand license
                                              fee, i.e. license is included)
  * Ubuntu  -> no distinct Spot market. Derived as Linux/UNIX Spot plus the
               Ubuntu Pro subscription fee (= Ubuntu OD - Linux OD per type),
               and flagged with "spot_est": 1 so the UI can mark it (~).

Inputs (under --tmp): spot_linux_unix_<region>.json,
spot_windows_<region>.json, spot_red_hat_enterprise_linux_<region>.json
(any missing file just means that OS gets no Spot column).

Edits in place: <out>/<os>/<region>.json for os in linux/windows/rhel/ubuntu.
"""
import argparse
import json
import os

SPOT_DESC_FILE = {
    "linux": "linux_unix",
    "windows": "windows",
    "rhel": "red_hat_enterprise_linux",
    "ubuntu": "linux_unix",  # + subscription fee (see below)
}


def min_across_az(path):
    """Return {instanceType: lowest current spot price} from a spot-history file."""
    if not path or not os.path.exists(path):
        return {}
    try:
        hist = json.load(open(path)).get("SpotPriceHistory", [])
    except (json.JSONDecodeError, OSError):
        return {}
    latest = {}  # (type, az) -> (price, timestamp)
    for e in hist:
        try:
            price = float(e["SpotPrice"])
        except (KeyError, ValueError, TypeError):
            continue
        key = (e.get("InstanceType"), e.get("AvailabilityZone"))
        ts = e.get("Timestamp", "")
        if key not in latest or ts > latest[key][1]:
            latest[key] = (price, ts)
    out = {}
    for (t, _az), (p, _ts) in latest.items():
        if t is None:
            continue
        if t not in out or p < out[t]:
            out[t] = p
    return out


def load_os_file(out_dir, slug, region):
    path = os.path.join(out_dir, slug, f"{region}.json")
    if not os.path.exists(path):
        return path, None
    try:
        return path, json.load(open(path))
    except (json.JSONDecodeError, OSError):
        return path, None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--region", required=True)
    ap.add_argument("--tmp", default="tmp/ec2")
    ap.add_argument("--out", default="ec2/data")
    args = ap.parse_args()
    region = args.region

    # Precompute the per-type min for each distinct spot description we have.
    desc_min = {}
    for desc in set(SPOT_DESC_FILE.values()):
        desc_min[desc] = min_across_az(
            os.path.join(args.tmp, f"spot_{desc}_{region}.json")
        )

    # Linux OD / Spot are needed to derive the Ubuntu Pro subscription fee.
    _, linux_j = load_os_file(args.out, "linux", region)
    linux_od = {}
    if linux_j:
        linux_od = {i["type"]: i.get("od") for i in linux_j.get("instances", [])}
    linux_spot = desc_min.get("linux_unix", {})

    for slug, desc in SPOT_DESC_FILE.items():
        path, j = load_os_file(args.out, slug, region)
        if not j:
            continue
        n = 0
        for inst in j.get("instances", []):
            t = inst.get("type")
            if slug == "ubuntu":
                ls = linux_spot.get(t)
                lo = linux_od.get(t)
                uo = inst.get("od")
                if ls is not None and lo is not None and uo is not None:
                    fee = max(0.0, uo - lo)  # Ubuntu Pro subscription fee (flat)
                    inst["spot"] = round(ls + fee, 4)
                    inst["spot_est"] = 1
                    n += 1
            else:
                s = desc_min.get(desc, {}).get(t)
                if s is not None:
                    inst["spot"] = round(s, 4)
                    n += 1
        j["spot_src"] = "lowest current price across AZs"
        if slug == "ubuntu":
            j["spot_note"] = (
                "Ubuntu Pro Spot = Linux/UNIX Spot + Ubuntu Pro subscription "
                "fee (no separate Ubuntu Spot market)"
            )
        json.dump(j, open(path, "w"), separators=(",", ":"))
        print(f"  {region} {slug}: spot merged for {n} types")


if __name__ == "__main__":
    main()
