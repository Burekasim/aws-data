#!/usr/bin/env python3
"""Transform cached AWS pricing responses into compact per-region JSON
files for the savio web page.

Inputs (in --tmp dir, written by build-data.sh):
  ec2_<region>.json  output of `aws pricing get-products` for EC2
  sp_<region>.json   bulk Compute Savings Plan price list (optional)

Outputs (in --out dir):
  <region>.json      compact instance/price rows
  regions.json       index of available regions
"""

import argparse
import json
import os
import re
import sys
import time

HOURS_1Y = 365 * 24
HOURS_3Y = HOURS_1Y * 3
PURCHASE_KEY = {
    "No Upfront": "NU",
    "Partial Upfront": "PU",
    "All Upfront": "AU",
}

# Which guest OS to extract. Default Linux keeps existing behavior; set via
# --os (or the OS_FILTER env var) to Windows / RHEL / "Ubuntu Pro". The
# licenseModel filter in process_ec2 already isolates the License-Included
# variant, so the same code path works for every OS.
OS_WANT = os.environ.get("OS_FILTER", "Linux")


def parse_memory(s):
    if not s:
        return None
    head = str(s).split()[0].replace(",", "")
    try:
        return float(head)
    except ValueError:
        return None


# Families whose name doesn't advertise their CPU vendor. g5 is GPU-named but
# AMD EPYC-hosted; a1 is the first-gen Graviton with no 'g' variant letter.
_AMD_FAMILIES = {"g5"}
_ARM_FAMILIES = {"a1"}


def derive_arch(itype):
    """Fallback CPU arch/vendor from the instance type name when the pricing
    API omits physicalProcessor. AWS variant letters put 'g' for Graviton and
    'a' for AMD; everything else is Intel."""
    m = re.match(r"^([a-z]+)(\d+)([a-z]*)", (itype or "").lower())
    if not m:
        return "x86", "Intel"
    base, gen, variant = m.group(1), m.group(2), m.group(3)
    fam = f"{base}{gen}"
    if fam in _ARM_FAMILIES or "g" in variant:
        return "arm64", "AWS"
    if fam in _AMD_FAMILIES or "a" in variant:
        return "x86", "AMD"
    if base == "mac" and gen == "2":
        return "arm64", "Apple"
    return "x86", "Intel"


def arch_info(itype, physical_processor):
    """(arch, mfr) from the authoritative physicalProcessor attribute, falling
    back to the instance-type name when it's missing."""
    proc = physical_processor or ""
    if "Graviton" in proc:
        return "arm64", "AWS"
    if "AMD" in proc:
        return "x86", "AMD"
    if "Apple" in proc:
        return "arm64", "Apple"
    if "Intel" in proc:
        return "x86", "Intel"
    return derive_arch(itype)


def parse_price(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def iter_ec2_products(raw):
    """Yield parsed product records from a `get-products` response."""
    for entry in raw.get("PriceList", []):
        if isinstance(entry, str):
            try:
                yield json.loads(entry)
            except json.JSONDecodeError:
                continue
        elif isinstance(entry, dict):
            yield entry


def process_ec2(raw):
    sku_to_attr = {}
    od_prices = {}
    ri_standard = {}
    ri_convertible = {}

    for rec in iter_ec2_products(raw):
        product = rec.get("product", {})
        family = product.get("productFamily")
        # Metal instances live under "Compute Instance (bare metal)".
        if family not in ("Compute Instance", "Compute Instance (bare metal)"):
            continue
        attrs = product.get("attributes", {}) or {}
        # The server-side filters in build-data.sh already constrain
        # OS/tenancy/preInstalledSw/capacitystatus, but defend against
        # stragglers and licenseModel here.
        if attrs.get("operatingSystem") != OS_WANT:
            continue
        if attrs.get("tenancy") != "Shared":
            continue
        if attrs.get("preInstalledSw") not in (None, "NA"):
            continue
        if attrs.get("capacitystatus") not in (None, "Used"):
            continue
        if attrs.get("licenseModel") not in (None, "", "No License required"):
            continue
        # Capacity Block for ML reservations (p4d/p5/p6/trn…) publish a
        # separate SKU whose operation code ends in ":CB" (e.g.
        # "RunInstances:0010:CB"). It otherwise looks like a normal On-Demand
        # record but is priced at only the per-OS software fee, so ingesting it
        # creates a bogus duplicate row that sorts as the "cheapest". Skip it.
        if (attrs.get("operation") or "").endswith(":CB"):
            continue
        sku = product.get("sku")
        if not sku:
            continue
        sku_to_attr[sku] = attrs

        terms = rec.get("terms", {}) or {}

        for _tc, term in _flatten_terms(terms.get("OnDemand"), sku):
            for pd in (term.get("priceDimensions") or {}).values():
                if pd.get("unit") in ("Hrs", "Hours"):
                    price = parse_price((pd.get("pricePerUnit") or {}).get("USD"))
                    if price is not None:
                        od_prices[sku] = price

        for _tc, term in _flatten_terms(terms.get("Reserved"), sku):
            ta = term.get("termAttributes", {}) or {}
            offering_class = (ta.get("OfferingClass") or "").lower()
            if offering_class not in ("standard", "convertible"):
                continue
            length = ta.get("LeaseContractLength")
            purchase = ta.get("PurchaseOption")
            p_key = PURCHASE_KEY.get(purchase)
            if not length or not p_key:
                continue
            upfront = 0.0
            hourly = 0.0
            for pd in (term.get("priceDimensions") or {}).values():
                price = parse_price((pd.get("pricePerUnit") or {}).get("USD"))
                if price is None:
                    continue
                unit = pd.get("unit")
                if unit == "Quantity":
                    upfront += price
                elif unit in ("Hrs", "Hours"):
                    hourly += price
            hours = HOURS_1Y if length == "1yr" else HOURS_3Y
            effective = hourly + upfront / hours
            bucket = ri_standard if offering_class == "standard" else ri_convertible
            bucket.setdefault(sku, {})[f"{length}-{p_key}"] = effective

    return sku_to_attr, od_prices, ri_standard, ri_convertible


def _flatten_terms(node, sku):
    """Normalize the two shapes of `terms.OnDemand` / `terms.Reserved`:
    bulk price-list is `{sku: {termCode: term}}`; per-product records
    from get-products are `{termCode: term}` scoped to the single SKU.
    Yields (termCode, term) pairs in either case.
    """
    if not isinstance(node, dict) or not node:
        return
    inner = node.get(sku) if isinstance(node.get(sku), dict) else node
    for tc, term in inner.items():
        if isinstance(term, dict) and "priceDimensions" in term:
            yield tc, term


SP_FAMILY_KIND = {
    "ComputeSavingsPlans": "compute",
    "EC2InstanceSavingsPlans": "instance",
}


def process_sp(raw, ec2_skus):
    plan_lookup = {}
    for p in raw.get("products", []) or []:
        a = p.get("attributes", {}) or {}
        kind = SP_FAMILY_KIND.get(p.get("productFamily") or a.get("productFamily"))
        if not kind:
            continue
        purchase = a.get("purchaseOption") or a.get("PurchaseOption")
        term = a.get("purchaseTerm") or a.get("PurchaseTerm")
        p_key = PURCHASE_KEY.get(purchase)
        if not term or not p_key:
            continue
        plan_lookup[p.get("sku")] = (kind, term, p_key)

    compute = {}
    instance = {}
    sp_terms = (raw.get("terms") or {}).get("savingsPlan", []) or []
    for term in sp_terms:
        plan = plan_lookup.get(term.get("sku"))
        if not plan:
            continue
        kind, t_len, p_key = plan
        key = f"{t_len}-{p_key}"
        bucket = compute if kind == "compute" else instance
        for rate in term.get("rates", []) or []:
            sku = rate.get("discountedSku")
            if sku not in ec2_skus:
                continue
            price = parse_price((rate.get("discountedRate") or {}).get("price"))
            if price is None:
                continue
            bucket.setdefault(sku, {})[key] = price
    return compute, instance


def _option_keys(prefix):
    return [
        (f"{prefix}_1y_NU", "1yr-NU"),
        (f"{prefix}_1y_PU", "1yr-PU"),
        (f"{prefix}_1y_AU", "1yr-AU"),
        (f"{prefix}_3y_NU", "3yr-NU"),
        (f"{prefix}_3y_PU", "3yr-PU"),
        (f"{prefix}_3y_AU", "3yr-AU"),
    ]


# (output_field, source_bucket, source_key)
COLUMN_KEYS = (
    [(f, "ris", k) for f, k in _option_keys("ri")]   # Standard RI
    + [(f, "ric", k) for f, k in _option_keys("ric")] # Convertible RI
    + [(f, "spc", k) for f, k in _option_keys("sp")]  # Compute SP
    + [(f, "spi", k) for f, k in _option_keys("spi")] # EC2 Instance SP
)


# Manual launch-year overrides for SKUs the timeline data set doesn't cover
# (or where the source year is misleading due to AWS sizing renames).
MANUAL_YEARS = {
    "u-12tb1.metal": 2018,
    "u-3tb1.56xlarge": 2022,
    "p4de.24xlarge": 2022,
}

# Family-level launch-year overrides for newly-released families the
# instancetyp.es timeline snapshot doesn't cover yet. Applied per-family
# as a fallback below (after per-type and timeline lookups).
MANUAL_FAMILY_YEARS = {
    "m9g": 2025,   # Graviton5, announced re:Invent 2025
    "m9gd": 2025,
    "c9g": 2026,   # Graviton-based compute, launched 2026
    "c9gd": 2026,  # c9g with local NVMe, launched 2026
    "t8i": 2026,   # Intel burstable, launched September 2026
}

# instance_type -> CoreMark score; populated by main() via load_coremark().
# Module-level default so build_rows() never NameErrors if called directly.
COREMARK = {}


def load_coremark(tmp_dir):
    """Map API Name (instance_type) -> CoreMark score.

    The upstream source is vantage-sh/ec2instances.info's
    scraper/aws/ec2/extras/manually_fetched_data.json -- the file that actually
    backs the CoreMark column on instances.vantage.sh. It is hand-collected
    (there is no benchmark automation in that repo) and committed, keyed by
    instance type:

        {"c8gb.48xlarge": {"coremark": {"iterations_second": 5503403.79, ...}}}

    The score IS CoreMark's Iterations/Sec, measured all-core (one worker
    thread per vCPU), so it scales with instance size rather than describing
    per-core speed.

    CSV is still accepted, for two reasons: the previous source was a CSV
    export of this same data (938 shared types matched it exactly, ratio
    1.000), and bench/ produces CSV when you benchmark types nobody has
    published yet. Format is detected from the content, not the filename.
    """
    import csv
    path = os.path.join(tmp_dir, "coremark.csv")
    if not os.path.exists(path):
        return {}
    with open(path) as f:
        head = f.read(1)
        f.seek(0)
        if head == "{":
            try:
                data = json.load(f)
            except ValueError:
                return {}
            out = {}
            for itype, rec in data.items():
                if not isinstance(rec, dict):
                    continue
                score = (rec.get("coremark") or {}).get("iterations_second")
                if isinstance(score, (int, float)) and score > 0:
                    out[itype.strip()] = round(float(score), 3)
            return out
        out = {}
        for row in csv.DictReader(f):
            t = (row.get("API Name") or "").strip()
            raw = (row.get("CoreMark Score") or "").replace(",", "").strip()
            if not t or not raw:
                continue
            try:
                out[t] = round(float(raw), 3)
            except ValueError:
                continue
        return out


def load_offerings(region, tmp_dir):
    """Map instance_type -> sorted list of AZ IDs where it is offered in this
    region, from `aws ec2 describe-instance-type-offerings
    --location-type availability-zone-id` (saved as tmp/offer_<region>.json,
    a list of {"AZID": ..., "Type": ...}). Region-specific. Missing file ->
    empty map (the az column will be blank for that region).
    """
    path = os.path.join(tmp_dir, f"offer_{region}.json")
    if not os.path.exists(path) or os.path.getsize(path) == 0:
        return {}
    try:
        with open(path) as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError):
        print(f"  {region}: offer cache unreadable — az column blank")
        return {}
    by_type = {}
    for rec in data or []:
        t = rec.get("Type")
        az = rec.get("AZID")
        if not t or not az:
            continue
        by_type.setdefault(t, set()).add(az)
    return {t: sorted(azs) for t, azs in by_type.items()}


def load_timeline(tmp_dir):
    """Map instance_type -> release_year using instancetyp.es timeline.
    Returns (by_type, by_family) so we can fall back to family for sizes
    that aren't listed (e.g. newer SKUs added after the timeline snapshot).
    """
    path = os.path.join(tmp_dir, "timeline.json")
    if not os.path.exists(path):
        return {}, {}
    with open(path) as f:
        data = json.load(f)
    by_type = {}
    by_family = {}
    for entry in data.get("instances", []) or []:
        t = entry.get("instance_type")
        y = entry.get("release_year")
        if not t or y is None:
            continue
        by_type[t] = y
        family = t.split(".", 1)[0]
        if family not in by_family or y < by_family[family]:
            by_family[family] = y
    return by_type, by_family


def build_rows(
    sku_to_attr, od_prices, ri_standard, ri_convertible,
    sp_compute, sp_instance, year_by_type, year_by_family,
    az_by_type=None,
):
    az_by_type = az_by_type or {}
    buckets = {
        "ris": ri_standard,
        "ric": ri_convertible,
        "spc": sp_compute,
        "spi": sp_instance,
    }
    rows = []
    for sku, attrs in sku_to_attr.items():
        od = od_prices.get(sku)
        if not od:
            continue
        itype = attrs.get("instanceType")
        family = itype.split(".", 1)[0] if itype else ""
        year = (
            MANUAL_YEARS.get(itype)
            or year_by_type.get(itype)
            or year_by_family.get(family)
            or MANUAL_FAMILY_YEARS.get(family)
        )
        arch, mfr = arch_info(itype, attrs.get("physicalProcessor"))
        row = {
            "type": itype,
            "year": year,
            "arch": arch,
            "mfr": mfr,
            "vcpu": int(attrs.get("vcpu") or 0),
            "memory": parse_memory(attrs.get("memory")),
            "coremark": COREMARK.get(itype),
            "od": round(od, 6),
            "az": az_by_type.get(itype, []),
        }
        for out_key, bucket_name, src_key in COLUMN_KEYS:
            src = buckets[bucket_name].get(sku, {})
            v = src.get(src_key)
            row[out_key] = round(v, 6) if v is not None else None
        rows.append(row)
    # A region/OS should never list the same instance type twice. A duplicate
    # means a stray SKU variant (e.g. a Capacity Block row) slipped through the
    # filters, so fail loudly rather than ship both — one of them is wrong.
    seen = {}
    dups = []
    for r in rows:
        t = r["type"]
        if t in seen:
            dups.append((t, seen[t], r["od"]))
        else:
            seen[t] = r["od"]
    if dups:
        detail = ", ".join(f"{t} (${a} vs ${b})" for t, a, b in dups)
        raise ValueError(f"duplicate instance type(s) for {OS_WANT}: {detail}")
    rows.sort(key=lambda r: (r["type"] or ""))
    return rows


def process_region(region, tmp_dir, out_dir):
    ec2_file = os.path.join(tmp_dir, f"ec2_{region}.json")
    sp_file = os.path.join(tmp_dir, f"sp_{region}.json")

    if not os.path.exists(ec2_file):
        print(f"  {region}: skipped (no EC2 cache)")
        return None

    print(f"  {region}: parsing EC2 ({os.path.getsize(ec2_file) / 1024 / 1024:.1f} MB)…")
    with open(ec2_file) as f:
        ec2_raw = json.load(f)
    sku_to_attr, od_prices, ri_standard, ri_convertible = process_ec2(ec2_raw)

    sp_compute = {}
    sp_instance = {}
    has_sp = os.path.exists(sp_file)
    if has_sp:
        print(f"  {region}: parsing SP  ({os.path.getsize(sp_file) / 1024 / 1024:.1f} MB)…")
        with open(sp_file) as f:
            sp_raw = json.load(f)
        sp_compute, sp_instance = process_sp(sp_raw, set(sku_to_attr.keys()))
    else:
        print(f"  {region}: no SP data")

    az_by_type = load_offerings(region, tmp_dir)
    if az_by_type:
        print(f"  {region}: AZ offerings for {len(az_by_type)} types")
    else:
        print(f"  {region}: no AZ offerings data")

    rows = build_rows(
        sku_to_attr, od_prices, ri_standard, ri_convertible,
        sp_compute, sp_instance, YEAR_BY_TYPE, YEAR_BY_FAMILY,
        az_by_type,
    )
    payload = {
        "region": region,
        "generated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "has_sp": has_sp,
        "has_az": bool(az_by_type),
        "instances": rows,
    }
    out_path = os.path.join(out_dir, f"{region}.json")
    with open(out_path, "w") as f:
        json.dump(payload, f, separators=(",", ":"))
    print(f"  {region}: wrote {len(rows):>5} rows -> {out_path} ({os.path.getsize(out_path) / 1024:.1f} KB)")
    return {"code": region, "count": len(rows), "has_sp": has_sp}


def main():
    global OS_WANT
    ap = argparse.ArgumentParser()
    ap.add_argument("--regions", nargs="+", required=True)
    ap.add_argument("--tmp", default="tmp")
    ap.add_argument("--out", default="data")
    ap.add_argument("--os", default=OS_WANT,
                    help="Guest OS to extract (Linux, Windows, RHEL, 'Ubuntu Pro').")
    args = ap.parse_args()
    OS_WANT = args.os

    os.makedirs(args.out, exist_ok=True)

    global YEAR_BY_TYPE, YEAR_BY_FAMILY, COREMARK
    YEAR_BY_TYPE, YEAR_BY_FAMILY = load_timeline(args.tmp)
    if YEAR_BY_TYPE:
        print(f"Loaded launch years for {len(YEAR_BY_TYPE)} instance types "
              f"across {len(YEAR_BY_FAMILY)} families.")
    else:
        print("No timeline.json found — years will be blank.")

    COREMARK = load_coremark(args.tmp)
    if COREMARK:
        print(f"Loaded CoreMark scores for {len(COREMARK)} instance types.")
    else:
        print("No coremark.csv found — CoreMark scores will be blank.")

    region_meta = []
    for region in args.regions:
        meta = process_region(region, args.tmp, args.out)
        if meta:
            region_meta.append(meta)

    index_path = os.path.join(args.out, "regions.json")
    with open(index_path, "w") as f:
        json.dump(
            {
                "regions": region_meta,
                "generated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            },
            f,
            indent=2,
        )
    print(f"\nWrote {index_path} ({len(region_meta)} regions).")


if __name__ == "__main__":
    main()
