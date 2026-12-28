#!/usr/bin/env python3
"""Build ec2/data/fargate.json: per-region AWS Fargate unit prices.

Sources (all public / read-only):
  * On-Demand   - Price List API (AmazonECS, Fargate vCPU / GB / Windows OS fee)
  * Savings Plan - Savings Plans API offering rates (Compute SP covers Fargate),
                   1yr/3yr x No/Partial/All Upfront, effective hourly rates
  * Spot        - the JSON behind the Fargate pricing page (x86 + ARM; Windows
                   has no Fargate Spot)

Output shape (prices are $/hour per vCPU and per GB; Windows adds an OS fee
per vCPU that Savings Plans do not discount):

  {"generated": "...", "regions": {"us-east-1": {
      "x86": {"od": [cpu, gb], "spot": [cpu, gb], "1y_NU": [cpu, gb], ...},
      "arm": {...},
      "win": {"od": [cpu, gb, os], "1y_NU": [cpu, gb, os], ...}}}}

Needs boto3 with pricing:GetProducts and savingsplans:DescribeSavingsPlansOfferingRates.
"""
import datetime
import json
import os
import re
import ssl
import sys
import urllib.request

import boto3

OUT = sys.argv[1] if len(sys.argv) > 1 else "ec2/data/fargate.json"
SPOT_URL = "https://dftu77xade0tc.cloudfront.net/fargate-spot-prices.json"
USAGE_RE = re.compile(r"(?:^|-)Fargate-(?:(ARM|Windows)-)?(vCPU|GB|OS)-Hours")
PLATFORM = {None: "x86", "ARM": "arm", "Windows": "win"}
DIM = {"vCPU": 0, "GB": 1, "OS": 2}
PAYMENT = {"No Upfront": "NU", "Partial Upfront": "PU", "All Upfront": "AU"}
TERM = {31536000: "1y", 94608000: "3y"}


def classify(usage_type):
    m = USAGE_RE.search(usage_type or "")
    if not m:
        return None
    return PLATFORM[m.group(1)], DIM[m.group(2)]


def put(regions, region, platform, key, dim, price):
    width = 3 if platform == "win" else 2
    slot = regions.setdefault(region, {}).setdefault(platform, {})
    arr = slot.setdefault(key, [None] * width)
    arr[dim] = price


def on_demand(regions):
    pricing = boto3.client("pricing", region_name="us-east-1")
    pages = pricing.get_paginator("get_products")
    for field, value in (("cputype", "perCPU"), ("memorytype", "perGB"),
                         ("cputype", "perCPU OS License Fee")):
        for page in pages.paginate(
            ServiceCode="AmazonECS",
            Filters=[{"Type": "TERM_MATCH", "Field": field, "Value": value}],
        ):
            for raw in page["PriceList"]:
                p = json.loads(raw)
                a = p["product"]["attributes"]
                hit = classify(a.get("usagetype"))
                region = a.get("regionCode")
                if not hit or not region:
                    continue
                for term in p["terms"].get("OnDemand", {}).values():
                    for pd in term["priceDimensions"].values():
                        usd = pd["pricePerUnit"].get("USD")
                        price = float(usd) if usd else 0
                        if price > 0:
                            put(regions, region, hit[0], "od", hit[1], price)


def savings_plans(regions):
    sp = boto3.client("savingsplans", region_name="us-east-1")
    token = None
    while True:
        kw = {"products": ["Fargate"], "serviceCodes": ["AmazonECS"],
              "savingsPlanTypes": ["Compute"], "maxResults": 1000}
        if token:
            kw["nextToken"] = token
        res = sp.describe_savings_plans_offering_rates(**kw)
        for r in res["searchResults"]:
            hit = classify(r.get("usageType"))
            off = r["savingsPlanOffering"]
            term = TERM.get(off.get("durationSeconds"))
            pay = PAYMENT.get(off.get("paymentOption"))
            props = {x["name"]: x["value"] for x in r.get("properties", [])}
            region = props.get("region")
            if not (hit and term and pay and region):
                continue
            if props.get("tenancy", "shared") != "shared":
                continue
            put(regions, region, hit[0], f"{term}_{pay}", hit[1], float(r["rate"]))
        token = res.get("nextToken")
        if not token:
            break


def spot(regions):
    req = urllib.request.Request(SPOT_URL, headers={"User-Agent": "aws-data-pricing"})
    ctx = None
    try:
        import certifi
        ctx = ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        pass
    with urllib.request.urlopen(req, timeout=60, context=ctx) as fh:
        data = json.load(fh)
    unit_map = {"vCPU-Hours": ("x86", 0), "GB-Hours": ("x86", 1),
                "ARM-vCPU-Hours": ("arm", 0), "ARM-GB-Hours": ("arm", 1)}
    for p in data.get("prices", []):
        hit = unit_map.get(p.get("unit"))
        region = (p.get("attributes") or {}).get("aws:region")
        if hit and region:
            put(regions, region, hit[0], "spot", hit[1], float(p["price"]["USD"]))


def main():
    regions = {}
    on_demand(regions)
    savings_plans(regions)
    try:
        spot(regions)
    except Exception as e:  # Spot is best-effort; OD + SP still useful
        print(f"warning: Fargate Spot fetch failed: {e}", file=sys.stderr)
    # A Windows OS fee isn't covered by Savings Plans, so SP rows may lack it.
    for plat in regions.values():
        win = plat.get("win")
        if win and "od" in win:
            for key, arr in win.items():
                if arr[2] is None:
                    arr[2] = win["od"][2]
    regions = {k: v for k, v in sorted(regions.items()) if any("od" in x for x in v.values())}
    if len(regions) < 10:
        sys.exit(f"error: only {len(regions)} regions priced; refusing to overwrite {OUT}")
    out = {
        "generated": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "regions": regions,
    }
    os.makedirs(os.path.dirname(OUT) or ".", exist_ok=True)
    with open(OUT, "w") as fh:
        json.dump(out, fh, separators=(",", ":"))
    print(f"wrote {OUT}: {len(regions)} regions")


if __name__ == "__main__":
    main()
