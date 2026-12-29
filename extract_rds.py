#!/usr/bin/env python3
"""Transform cached AWS RDS pricing responses into compact per-region JSON
files for the RDS / ElastiCache pricing page.

Inputs (in --tmp dir, written by build-data.sh):
  rds_<region>.json    output of `aws pricing get-products` for AmazonRDS
  types_<region>.json  output of `aws ec2 describe-instance-types` (optional)
  sp_<region>.json     bulk Database Savings Plan price list (optional)
  timeline.json        instancetyp.es launch-year timeline (optional)
  coremark.csv         BenLangmead/aws-indexes benchmark CSV (optional)

Outputs (in --out dir):
  <region>.json        compact instance/price rows
  regions.json         index of available regions
"""

import argparse
import csv
import json
import os
import re
import time

HOURS_1Y = 365 * 24
HOURS_3Y = HOURS_1Y * 3

# Reserved / Savings Plan purchase options -> the single letter used in the
# compact output field names (ri1N, ri3A, sp1N, …).
PURCHASE_KEY = {
    "No Upfront": "N",
    "Partial Upfront": "P",
    "All Upfront": "A",
    # Legacy ElastiCache-only RI type. RDS has no equivalent; omitting it here
    # would silently drop every Heavy Utilization term from the output.
    "Heavy Utilization": "H",
}
TERM_KEY = {"1yr": "1", "3yr": "3"}

# Every price column emitted per row, in display order.
RI_FIELDS = [f"ri{t}{p}" for t in ("1", "3") for p in ("N", "P", "A", "H")]
SP_FIELDS = [f"sp{t}{p}" for t in ("1", "3") for p in ("N", "P", "A")]
PRICE_FIELDS = ["od"] + RI_FIELDS + SP_FIELDS


# ── Product catalog ────────────────────────────────────────────────────────
# The RDS `operation` code is the canonical product identifier. It is the ONLY
# attribute that separates RDS Custom (04xx) from standard RDS (00xx) — the
# (databaseEngine, databaseEdition, licenseModel) triple collides between them
# (e.g. SQL Server SE appears as both 0012 "License included" and 0402
# "NA / AWS-provided media", at different prices). 02xx is RDS on Outposts.
#
# key, label, engine-family, product line, sort order
PRODUCTS = {
    # ── Standard RDS, open source ──
    "0002": ("mysql",           "MySQL",                     "mysql",     "rds",    10),
    "0014": ("postgres",        "PostgreSQL",                "postgres",  "rds",    11),
    "0018": ("mariadb",         "MariaDB",                   "mariadb",   "rds",    12),
    # ── Aurora ──
    "0016": ("aurora-mysql",    "Aurora MySQL",              "mysql",     "aurora", 20),
    "0021": ("aurora-postgres", "Aurora PostgreSQL",         "postgres",  "aurora", 21),
    # ── Oracle ──
    "0004": ("oracle-se-byol",  "Oracle SE (BYOL)",           "oracle",   "rds",    29),
    "0020": ("oracle-se2-li",   "Oracle SE2 (License incl.)", "oracle",   "rds",    30),
    "0019": ("oracle-se2-byol", "Oracle SE2 (BYOL)",          "oracle",   "rds",    31),
    "0005": ("oracle-ee-byol",  "Oracle EE (BYOL)",           "oracle",   "rds",    32),
    # ── SQL Server ──
    "0010": ("mssql-ex-li",     "SQL Server Express (LI)",    "mssql",    "rds",    40),
    "0011": ("mssql-web-li",    "SQL Server Web (LI)",        "mssql",    "rds",    41),
    "0012": ("mssql-se-li",     "SQL Server SE (LI)",         "mssql",    "rds",    42),
    "0015": ("mssql-ee-li",     "SQL Server EE (LI)",         "mssql",    "rds",    43),
    "0052": ("mssql-se-byom",   "SQL Server SE (BYOM)",       "mssql",    "rds",    44),
    "0053": ("mssql-ee-byom",   "SQL Server EE (BYOM)",       "mssql",    "rds",    45),
    "0050": ("mssql-sedev",     "SQL Server Standard Dev.",   "mssql",    "rds",    46),
    "0051": ("mssql-eedev",     "SQL Server Enterprise Dev.", "mssql",    "rds",    47),
    # ── Db2 ──
    "0027": ("db2-ce-byol",     "Db2 Community (BYOL)",       "db2",      "rds",    50),
    "0028": ("db2-se-byol",     "Db2 SE (BYOL)",              "db2",      "rds",    51),
    "0029": ("db2-adv-byol",    "Db2 Advanced (BYOL)",        "db2",      "rds",    52),
    "0034": ("db2-se-mkt",      "Db2 SE (Marketplace)",       "db2",      "rds",    53),
    "0035": ("db2-adv-mkt",     "Db2 Advanced (Marketplace)", "db2",      "rds",    54),
    # ── RDS Custom (full OS/DB access; priced separately from standard RDS) ──
    "0401": ("custom-mssql-web-aws",  "RDS Custom SQL Server Web (AWS media)",  "mssql",  "custom", 60),
    "0402": ("custom-mssql-se-aws",   "RDS Custom SQL Server SE (AWS media)",   "mssql",  "custom", 61),
    "0403": ("custom-mssql-ee-aws",   "RDS Custom SQL Server EE (AWS media)",   "mssql",  "custom", 62),
    "0405": ("custom-mssql-se-byom",  "RDS Custom SQL Server SE (own media)",   "mssql",  "custom", 63),
    "0406": ("custom-mssql-ee-byom",  "RDS Custom SQL Server EE (own media)",   "mssql",  "custom", 64),
    "0407": ("custom-mssql-dev",      "RDS Custom SQL Server Developer",        "mssql",  "custom", 65),
    "0410": ("custom-oracle-ee-byol", "RDS Custom Oracle EE (BYOL)",            "oracle", "custom", 66),
    "0411": ("custom-oracle-se2-byol","RDS Custom Oracle SE2 (BYOL)",           "oracle", "custom", 67),
    # ── Outposts (excluded by default; see SKIP_LINES) ──
    "0210": ("outpost-mysql",      "MySQL on Outposts",       "mysql",    "outpost", 80),
    "0220": ("outpost-postgres",   "PostgreSQL on Outposts",  "postgres", "outpost", 81),
    "0230": ("outpost-mssql-ee",   "SQL Server EE on Outposts",   "mssql", "outpost", 82),
    "0231": ("outpost-mssql-se",   "SQL Server SE on Outposts",   "mssql", "outpost", 83),
    "0232": ("outpost-mssql-web",  "SQL Server Web on Outposts",  "mssql", "outpost", 84),
    "0240": ("outpost-oracle-ee",  "Oracle EE on Outposts",       "oracle","outpost", 85),
    "0241": ("outpost-oracle-se2", "Oracle SE2 on Outposts",      "oracle","outpost", 86),
}

# key, label, engine-family, product line, sort order
CACHE_PRODUCTS = {
    "0002":   ("redis",     "Redis",     "redis",     "cache", 200),
    "Valkey": ("valkey",    "Valkey",    "valkey",    "cache", 201),
    "0001":   ("memcached", "Memcached", "memcached", "cache", 202),
}

# Product lines dropped from the output. Outposts pricing is only meaningful
# if you own an Outpost rack, and it triples the SQL Server / Oracle row count.
SKIP_LINES = {"outpost"}

def license_of(label):
    """Classify a product's license model from its curated label. Lets the UI
    distinguish a licensing gap (Oracle EE BYOL vs SE2 License-included) from
    an engine-architecture gap (Aurora vs community MySQL)."""
    l = label.lower()
    if "byol" in l:
        return "byol"
    if "byom" in l or "own media" in l:
        return "byom"
    if "license incl" in l or "(li)" in l or "aws media" in l:
        return "included"
    if "marketplace" in l:
        return "marketplace"
    return "none"


PRODUCT_LINE_LABELS = {
    "rds": "RDS",
    "aurora": "Aurora",
    "custom": "RDS Custom",
    "outpost": "Outposts",
    "cache": "ElastiCache",
}

# Which service a product line belongs to. The front-end shows one service at
# a time, because ElastiCache has no deployment dimension and RDS does.
LINE_SERVICE = {"rds": "rds", "aurora": "rds", "custom": "rds", "cache": "cache"}

# deploymentOption -> (key, label, sort order). "Multi-AZ (readable standbys)"
# is the Multi-AZ DB *cluster* (1 writer + 2 readable standbys) — it bills
# three instances, unlike plain Multi-AZ which bills two.
DEPLOYMENTS = {
    "Single-AZ":                    ("single",  "Single-AZ", 0),
    "Multi-AZ":                     ("multiaz", "Multi-AZ (1 standby)", 1),
    "Multi-AZ (readable standbys)": ("cluster", "Multi-AZ cluster (2 readable standbys)", 2),
    "Multi-AZ (SQL Server Mirror)": ("mirror",  "Multi-AZ (SQL Server mirror)", 3),
    "Single-AZ (Oracle RAC)":       ("rac",     "Single-AZ (Oracle RAC)", 4),
}


def parse_float(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def parse_memory(s):
    """'16 GiB' -> 16.0. RDS also emits '1,952 GiB' for the big x1e sizes."""
    if not s:
        return None
    head = str(s).split()[0].replace(",", "")
    return parse_float(head)


def op_code(operation):
    """'CreateDBInstance:0012' -> '0012'."""
    if not operation or ":" not in operation:
        return None
    return operation.split(":", 1)[1]


def iter_products(raw):
    """Yield parsed product records from a `get-products` response."""
    for entry in raw.get("PriceList", []):
        if isinstance(entry, str):
            try:
                yield json.loads(entry)
            except json.JSONDecodeError:
                continue
        elif isinstance(entry, dict):
            yield entry


def _flatten_terms(node, sku):
    """Normalize the two shapes of `terms.OnDemand` / `terms.Reserved`: the
    bulk price list nests them under the SKU, per-product get-products records
    do not. Yields (termCode, term) pairs either way.
    """
    if not isinstance(node, dict) or not node:
        return
    inner = node.get(sku) if isinstance(node.get(sku), dict) else node
    for tc, term in inner.items():
        if isinstance(term, dict) and "priceDimensions" in term:
            yield tc, term


# ── Network performance ────────────────────────────────────────────────────
# Legacy tiers on pre-Nitro families have no published number. These are the
# commonly-cited approximations; rows using them are flagged `ne: 1`
# ("network estimated") so the UI can mark them.
LEGACY_NET_GBPS = {
    "very low": 0.05,
    "low": 0.1,
    "low to moderate": 0.3,
    "moderate": 0.6,
    "high": 1.0,
}


def parse_net_string(s):
    """Parse the pricing API's free-text networkPerformance into
    (peak_gbps, is_burstable, is_estimated). Handles every format AWS emits:
    'Up to 12.5 Gigabit', '25 Gbps', 'Up to 15000 Megabit', '12 gigabit',
    'Up to 10,000 Mbps', 'Moderate'.
    """
    if not s:
        return None, False, False
    t = str(s).strip().lower().replace(",", "")
    if t in LEGACY_NET_GBPS:
        return LEGACY_NET_GBPS[t], True, True
    burst = t.startswith("up to")
    m = re.search(r"(\d+(?:\.\d+)?)\s*(gigabit|gbps|gb|megabit|mbps|mb)", t)
    if m:
        val = float(m.group(1))
        if m.group(2).startswith("m"):
            val /= 1000.0          # Megabit/Mbps -> Gbps
        return val, burst, False
    # Some SKUs carry a bare number with no unit at all ("15", "22.5",
    # "Up to 15"). AWS means Gbps in every observed case.
    m = re.search(r"(\d+(?:\.\d+)?)", t)
    if m:
        return float(m.group(1)), burst, False
    return None, burst, False


def base_ec2_type(rds_type):
    """Map an RDS instance type to the EC2 type it runs on.

    db.r7g.large              -> r7g.large
    db.r6i.4xlarge.tpc2.mem3x -> r6i.4xlarge   (RDS Custom memory-optimized
                                                variants have no EC2 twin, but
                                                share the base hardware)
    """
    if not rds_type:
        return None
    for prefix in ("db.", "cache."):
        if rds_type.startswith(prefix):
            t = rds_type[len(prefix):]
            break
    else:
        t = rds_type
    m = re.match(r"^([a-z0-9\-]+\.[a-z0-9\-]+)", t)
    return m.group(1) if m else t


def load_instance_types(region, tmp_dir):
    """Hardware facts per EC2 instance type from `describe-instance-types`.

    This is the authoritative source for the comparison metrics the pricing
    API can't give us: numeric baseline/peak network Gbps (not 'Up to 12.5
    Gigabit'), EBS baseline/max throughput and max IOPS (the real storage
    ceiling for a database), and CPU architecture.

    A type's hardware is identical wherever it is sold, so a global snapshot
    (types_global.json, pulled from the API region) is loaded first and the
    region's own file overlaid on top. That keeps network/EBS/arch populated
    for regions this account can't call into — opt-in regions that aren't
    enabled, GovCloud, Local Zones — where the per-region call fails.
    """
    out = {}
    for path in (os.path.join(tmp_dir, "types_global.json"),
                 os.path.join(tmp_dir, f"types_{region}.json")):
        out.update(_read_instance_types(path, region))
    return out


def _read_instance_types(path, region):
    if not os.path.exists(path) or os.path.getsize(path) == 0:
        return {}
    try:
        with open(path) as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError):
        print(f"  {region}: {os.path.basename(path)} unreadable")
        return {}
    out = {}
    for it in data.get("InstanceTypes", []) or []:
        ni = it.get("NetworkInfo") or {}
        cards = ni.get("NetworkCards") or []
        # Multi-card instances aggregate their bandwidth across cards.
        base = sum(c.get("BaselineBandwidthInGbps") or 0 for c in cards) or None
        peak = sum(c.get("PeakBandwidthInGbps") or 0 for c in cards) or None
        pi = it.get("ProcessorInfo") or {}
        archs = pi.get("SupportedArchitectures") or []
        ebs = ((it.get("EbsInfo") or {}).get("EbsOptimizedInfo") or {})
        out[it.get("InstanceType")] = {
            "netBase": base,
            "netPeak": peak,
            "arch": "arm64" if "arm64" in archs else ("x86" if archs else None),
            "mfr": pi.get("Manufacturer"),
            "ghz": pi.get("SustainedClockSpeedInGhz"),
            "ebsBase": ebs.get("BaselineBandwidthInMbps"),
            "ebsMax": ebs.get("MaximumBandwidthInMbps"),
            "ebsIops": ebs.get("MaximumIops"),
        }
    return out


def load_coremark(tmp_dir):
    """EC2 API name -> CoreMark score (all-core, so it scales with vCPU).
    Region-independent, joined into every region's types by base EC2 name.
    """
    path = os.path.join(tmp_dir, "coremark.csv")
    if not os.path.exists(path):
        return {}
    out = {}
    # Accept both the maintained vantage JSON source
    # ({"<type>": {"coremark": {"iterations_second": N}}}) and the older CSV
    # export; detect by content, not filename.
    with open(path, newline="") as f:
        head = f.read(1)
        f.seek(0)
        if head == "{":
            try:
                data = json.load(f)
            except ValueError:
                return {}
            for itype, rec in data.items():
                if not isinstance(rec, dict):
                    continue
                score = (rec.get("coremark") or {}).get("iterations_second")
                if isinstance(score, (int, float)) and score > 0:
                    out[itype.strip()] = round(float(score), 3)
            return out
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


def load_timeline(tmp_dir):
    """EC2 instance type -> launch year, plus a family-level fallback."""
    path = os.path.join(tmp_dir, "timeline.json")
    if not os.path.exists(path):
        return {}, {}
    try:
        with open(path) as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError):
        return {}, {}
    by_type, by_family = {}, {}
    for entry in data.get("instances", []) or []:
        t, y = entry.get("instance_type"), entry.get("release_year")
        if not t or y is None:
            continue
        by_type[t] = y
        fam = t.split(".", 1)[0]
        if fam not in by_family or y < by_family[fam]:
            by_family[fam] = y
    return by_type, by_family


# Family-level launch years for families newer than the timeline snapshot.
MANUAL_FAMILY_YEARS = {
    "m8gd": 2025, "m9g": 2025, "r8a": 2025, "m8a": 2025,
    "r8gd": 2025, "c9g": 2026, "m8i": 2025, "r8i": 2025,
    "x2g": 2021,   # RDS's name for EC2's x2gd (so the timeline never matches); RDS GA Sep 2021, EC2 Mar 2021
    "x2m": 2026,   # RDS for SQL Server only, no EC2 twin; announced 2026-06-16
}


# ── Instance-type parsing ──────────────────────────────────────────────────
def split_type(rds_type):
    """db.r6g.4xlarge -> ('r', 6, 'g', '4xlarge', 'r6g'). Returns None if the
    name doesn't follow the family+generation+variant.size convention.
    """
    for prefix in ("db.", "cache."):
        if rds_type.startswith(prefix):
            t = rds_type[len(prefix):]
            break
    else:
        t = rds_type
    m = re.match(r"^([a-z]+?)(\d+)([a-z]*)\.(.+)$", t)
    if not m:
        return None
    base, gen, variant, size = m.group(1), int(m.group(2)), m.group(3), m.group(4)
    return base, gen, variant, size, f"{base}{gen}{variant}"


def arch_from_name(family):
    """Fallback CPU-architecture guess when describe-instance-types is absent.
    Graviton families carry a 'g' in the variant, AMD an 'a', Intel an 'i'.
    """
    s = split_type(family + ".large")
    if not s:
        return None, None
    variant = s[2]
    if "g" in variant:
        return "arm64", "AWS"
    if "a" in variant:
        return "x86", "AMD"
    return "x86", "Intel"


# ── Price extraction ───────────────────────────────────────────────────────
def process_instances(recs, region):
    """Walk 'Database Instance' products and collect, per
    (instanceType, product, deployment, storage-mode), the On-Demand rate and
    every Reserved Instance effective hourly rate.

    Returns (rows_by_key, sku_index, type_attrs) where sku_index maps a pricing
    SKU to its row key so the Savings Plan rates can be joined afterwards.
    """
    rows = {}
    sku_index = {}
    type_attrs = {}

    for rec in recs:
        product = rec.get("product") or {}
        if product.get("productFamily") != "Database Instance":
            continue
        a = product.get("attributes") or {}
        sku = product.get("sku")
        itype = a.get("instanceType")
        if not sku or not itype:
            continue

        code = op_code(a.get("operation"))
        prod = PRODUCTS.get(code)
        if not prod:
            # Unknown operation code — AWS added a product we don't know yet.
            # Synthesize a key so it still shows up rather than vanishing.
            eng = (a.get("databaseEngine") or "unknown").lower()
            ed = (a.get("databaseEdition") or "").lower()
            slug = re.sub(r"[^a-z0-9]+", "-", f"{eng} {ed}").strip("-")
            label = " ".join(x for x in (a.get("databaseEngine"),
                                         a.get("databaseEdition"),
                                         a.get("licenseModel")) if x)
            prod = (slug or f"op-{code}", label or f"Operation {code}",
                    "other", "rds", 900)
        pkey, plabel, engfam, line, psort = prod
        if line in SKIP_LINES:
            continue

        dep = DEPLOYMENTS.get(a.get("deploymentOption"))
        if not dep:
            continue
        dkey = dep[0]

        # Aurora publishes the same instance twice: standard storage and
        # I/O-Optimized, distinguished only by the usagetype prefix.
        usage = a.get("usagetype") or ""
        smode = "io" if "IOOptimized" in usage else ("std" if line == "aurora" else None)

        key = (itype, pkey, dkey, smode)
        row = rows.setdefault(key, {
            "t": itype, "e": pkey, "d": dkey, "s": smode,
            **{f: None for f in PRICE_FIELDS},
        })
        sku_index[sku] = key

        # Most hardware attributes are per instance type, so hoist them into a
        # shared dict rather than repeating them on thousands of rows.
        #
        # vCPU is the exception: it is per (type, ENGINE). RDS runs SQL Server
        # with simultaneous multithreading disabled, because SQL Server is
        # licensed per core — so AWS reports exactly half the vCPUs for every
        # SQL Server product (db.m7i.2xlarge is 8 vCPU on PostgreSQL and 4 on
        # SQL Server). Taking "first value wins" would stamp whichever engine
        # happened to be parsed first onto every other engine. So track the
        # true hardware maximum at type level and keep the per-row value;
        # rows matching the type-level value are pruned below.
        ta = type_attrs.setdefault(itype, {})
        vcpu = a.get("vcpu")
        if vcpu:
            vcpu = int(parse_float(vcpu) or 0) or None
            if vcpu:
                ta["v"] = max(ta.get("v") or 0, vcpu)
                row["v"] = vcpu
        mem = parse_memory(a.get("memory"))
        if mem is not None:
            ta["m"] = max(ta.get("m") or 0.0, mem)
            row["m"] = mem
        if "netStr" not in ta and a.get("networkPerformance"):
            ta["netStr"] = a.get("networkPerformance")
        if "proc" not in ta and a.get("physicalProcessor"):
            ta["proc"] = a.get("physicalProcessor")
        if "cur" not in ta and a.get("currentGeneration"):
            ta["cur"] = 1 if a.get("currentGeneration") == "Yes" else 0

        terms = rec.get("terms") or {}
        for _tc, term in _flatten_terms(terms.get("OnDemand"), sku):
            for pd in (term.get("priceDimensions") or {}).values():
                if pd.get("unit") in ("Hrs", "Hours"):
                    p = parse_float((pd.get("pricePerUnit") or {}).get("USD"))
                    if p is not None:
                        row["od"] = round(p, 6)

        for _tc, term in _flatten_terms(terms.get("Reserved"), sku):
            ta_term = term.get("termAttributes") or {}
            tkey = TERM_KEY.get(ta_term.get("LeaseContractLength"))
            pk = PURCHASE_KEY.get(ta_term.get("PurchaseOption"))
            if not tkey or not pk:
                continue
            upfront = 0.0
            hourly = 0.0
            for pd in (term.get("priceDimensions") or {}).values():
                p = parse_float((pd.get("pricePerUnit") or {}).get("USD"))
                if p is None:
                    continue
                unit = pd.get("unit")
                if unit == "Quantity":
                    upfront += p
                elif unit in ("Hrs", "Hours"):
                    hourly += p
            hours = HOURS_1Y if tkey == "1" else HOURS_3Y
            row[f"ri{tkey}{pk}"] = round(hourly + upfront / hours, 6)

    return rows, sku_index, type_attrs


def process_savings_plans(raw, sku_index, rows, service="AmazonRDS"):
    """Join Database Savings Plan discounted rates onto the instance rows.

    The SP price list quotes a flat hourly rate per discounted RDS SKU, so the
    join is exact — no proration or normalization-factor math needed.
    Returns the set of purchase options actually present.
    """
    plans = {}
    for p in raw.get("products", []) or []:
        a = p.get("attributes") or {}
        tkey = TERM_KEY.get(a.get("purchaseTerm"))
        pk = PURCHASE_KEY.get(a.get("purchaseOption"))
        if tkey and pk:
            plans[p.get("sku")] = f"sp{tkey}{pk}"

    present = set()
    for term in (raw.get("terms") or {}).get("savingsPlan", []) or []:
        field = plans.get(term.get("sku"))
        if not field:
            continue
        for rate in term.get("rates", []) or []:
            if rate.get("discountedServiceCode") != service:
                continue
            key = sku_index.get(rate.get("discountedSku"))
            if key is None:
                continue
            p = parse_float((rate.get("discountedRate") or {}).get("price"))
            if p is None:
                continue
            rows[key][field] = round(p, 6)
            present.add(field)
    return present


def process_serverless_sp(raw):
    """Database Savings Plan rates for Aurora Serverless v2 ACU-hours.

    Since Dec 2025 a Database Savings Plan also discounts Serverless v2, so a
    committed Serverless cluster is cheaper than the On-Demand ACU rate. The
    plan quotes the discounted ACU-hour directly; key it like the On-Demand
    rate plus the plan suffix (acu_std_sp1N, acu_io_sp1N). Aurora MySQL and
    PostgreSQL publish identical rates, so first-wins.
    """
    plans = {}
    for p in raw.get("products", []) or []:
        a = p.get("attributes") or {}
        tkey = TERM_KEY.get(a.get("purchaseTerm"))
        pk = PURCHASE_KEY.get(a.get("purchaseOption"))
        if tkey and pk:
            plans[p.get("sku")] = f"sp{tkey}{pk}"
    out = {}
    for term in (raw.get("terms") or {}).get("savingsPlan", []) or []:
        suffix = plans.get(term.get("sku"))
        if not suffix:
            continue
        for rate in term.get("rates", []) or []:
            usage = strip_usagetype_prefix(rate.get("discountedUsageType") or "")
            base = {"Aurora:ServerlessV2Usage": "acu_std",
                    "Aurora:ServerlessV2IOOptimizedUsage": "acu_io"}.get(usage)
            price = parse_float((rate.get("discountedRate") or {}).get("price"))
            if base and price is not None:
                out.setdefault(f"{base}_{suffix}", round(price, 6))
    return out


# Only us-east-1 publishes bare usagetypes. Every other region prefixes them
# with a location code — "EU-Aurora:StorageUsage", "APN1-Aurora:StorageUsage",
# "CAN2-InstanceUsage:db.r6id.large". Matching the bare form alone silently
# finds nothing outside us-east-1.
USAGETYPE_PREFIX_RE = re.compile(r"^[A-Z0-9]{2,8}-(?=Aurora:)")
# ElastiCache prefixes everything the same way ("USE1-NodeUsage:cache.r7g.large",
# "APN1-ElastiCacheProcessingUnits:Redis"), but its tokens don't start with a
# fixed word, so that variant strips any leading location code.
USAGETYPE_ANY_PREFIX_RE = re.compile(r"^[A-Z0-9]{2,8}-")


def strip_usagetype_prefix(usage, any_prefix=False):
    """'EU-Aurora:StorageUsage' -> 'Aurora:StorageUsage' (bare form unchanged).
    With any_prefix, strips a leading location code before any token."""
    if any_prefix:
        return USAGETYPE_ANY_PREFIX_RE.sub("", usage or "")
    return USAGETYPE_PREFIX_RE.sub("", usage or "")


def process_aurora_rates(recs):
    """Aurora storage and I/O rates — the other half of the
    Aurora Standard vs I/O-Optimized decision. Without these, comparing the
    two on instance price alone is misleading: I/O-Optimized costs ~30% more
    per instance-hour but charges $0 for I/O and ~2.25x for storage.

    These rates are region-specific (us-east-1 is $0.10/GB-mo and $0.20 per
    million I/O; ap-northeast-1 is $0.12 and $0.24), so the break-even point
    differs by region and must be read per region rather than assumed.
    """
    out = {}
    for rec in recs:
        product = rec.get("product") or {}
        fam = product.get("productFamily")
        a = product.get("attributes") or {}
        # Exact match on the STRIPPED token: "Aurora:StorageIOUsage" must not
        # swallow "Aurora:StorageIOUsage-LimitlessPreview", which is $0.
        usage = strip_usagetype_prefix(a.get("usagetype") or "")
        price = None
        for t in (rec.get("terms") or {}).get("OnDemand", {}).values() or []:
            for pd in (t.get("priceDimensions") or {}).values():
                price = parse_float((pd.get("pricePerUnit") or {}).get("USD"))
        if price is None:
            continue
        key = None
        if fam == "Database Storage":
            key = {"Aurora:StorageUsage": "stor_std",
                   "Aurora:IO-OptimizedStorageUsage": "stor_io"}.get(usage)
        elif fam == "System Operation" and usage == "Aurora:StorageIOUsage":
            # Quoted per I/O; multiply up to the per-million figure AWS bills.
            key, price = "io_million", round(price * 1_000_000, 6)
        elif fam == "ServerlessV2":
            key = {"Aurora:ServerlessV2Usage": "acu_std",
                   "Aurora:ServerlessV2IOOptimizedUsage": "acu_io"}.get(usage)
        if key is None:
            continue
        # Aurora MySQL and Aurora PostgreSQL publish these rates separately but
        # identically in every region checked, so first-wins is safe. Shout if
        # AWS ever diverges them, because a single figure would then be wrong
        # for one of the two engines.
        if key in out and out[key] != price:
            print(f"  WARNING: {key} differs between Aurora engines "
                  f"({out[key]} vs {price}) — the payload keeps {out[key]}")
            continue
        out[key] = price
    return out


def process_cache_instances(recs):
    """Walk ElastiCache 'Cache Instance' products.

    Only the plain `NodeUsage:` usagetype is a purchasable node with hardware
    attributes and Reserved terms. The other variants that share the family are
    deliberately skipped:
      ExtendedSupportYr*-NodeUsage  a surcharge on old engine versions
      SyncDurability-NodeUsage      a data-durability surcharge
      Outpost-NodeUsage             Outposts, excluded like RDS's 02xx
    None of those carry vcpu/memory or RI terms, so folding them in would add
    hardware-less rows that look like real nodes.
    """
    rows = {}
    sku_index = {}
    type_attrs = {}

    for rec in recs:
        product = rec.get("product") or {}
        if product.get("productFamily") != "Cache Instance":
            continue
        a = product.get("attributes") or {}
        usage = strip_usagetype_prefix(a.get("usagetype") or "", any_prefix=True)
        if not usage.startswith("NodeUsage:"):
            continue
        sku = product.get("sku")
        itype = a.get("instanceType")
        if not sku or not itype:
            continue

        code = op_code(a.get("operation"))
        prod = CACHE_PRODUCTS.get(code)
        if not prod:
            eng = (a.get("cacheEngine") or "unknown")
            slug = re.sub(r"[^a-z0-9]+", "-", eng.lower()).strip("-")
            prod = (slug or f"cache-{code}", eng, slug, "cache", 290)
        pkey, plabel, engfam, line, psort = prod

        # ElastiCache has no deployment dimension; every node bills the same
        # rate and a cluster is simply N of them.
        key = (itype, pkey, "single", None)
        row = rows.setdefault(key, {
            "t": itype, "e": pkey, "d": "single", "s": None,
            **{f: None for f in PRICE_FIELDS},
        })
        sku_index[sku] = key

        ta = type_attrs.setdefault(itype, {})
        vcpu = a.get("vcpu")
        if vcpu:
            vcpu = int(parse_float(vcpu) or 0) or None
            if vcpu:
                ta["v"] = max(ta.get("v") or 0, vcpu)
                row["v"] = vcpu
        # NOTE: ElastiCache reports USABLE CACHE memory (cache.r7g.large is
        # 13.07 GiB), not the 16 GiB the underlying EC2 instance has. That is
        # the number a cache is sized by, so keep it rather than the EC2 figure.
        mem = parse_memory(a.get("memory"))
        if mem is not None:
            ta["m"] = max(ta.get("m") or 0.0, mem)
            row["m"] = mem
        if "netStr" not in ta and a.get("networkPerformance"):
            ta["netStr"] = a.get("networkPerformance")
        if "cur" not in ta and a.get("currentGeneration"):
            ta["cur"] = 1 if a.get("currentGeneration") == "Yes" else 0

        terms = rec.get("terms") or {}
        for _tc, term in _flatten_terms(terms.get("OnDemand"), sku):
            for pd in (term.get("priceDimensions") or {}).values():
                if pd.get("unit") in ("Hrs", "Hours"):
                    price = parse_float((pd.get("pricePerUnit") or {}).get("USD"))
                    if price is not None:
                        row["od"] = round(price, 6)

        for _tc, term in _flatten_terms(terms.get("Reserved"), sku):
            ta_term = term.get("termAttributes") or {}
            tkey = TERM_KEY.get(ta_term.get("LeaseContractLength"))
            pk = PURCHASE_KEY.get(ta_term.get("PurchaseOption"))
            if not tkey or not pk:
                continue
            upfront = hourly = 0.0
            for pd in (term.get("priceDimensions") or {}).values():
                price = parse_float((pd.get("pricePerUnit") or {}).get("USD"))
                if price is None:
                    continue
                if pd.get("unit") == "Quantity":
                    upfront += price
                elif pd.get("unit") in ("Hrs", "Hours"):
                    hourly += price
            hours = HOURS_1Y if tkey == "1" else HOURS_3Y
            row[f"ri{tkey}{pk}"] = round(hourly + upfront / hours, 6)

    return rows, sku_index, type_attrs


def process_cache_rates(recs):
    """ElastiCache Serverless rates, per engine — the alternative to nodes.

    Serverless bills ECPUs plus cached-data GB-hours instead of node hours,
    so it is the same shape of decision as Aurora Serverless v2 vs provisioned.
    Valkey is materially cheaper than Redis on both axes.
    """
    out = {}
    for rec in recs:
        product = rec.get("product") or {}
        if product.get("productFamily") != "ElastiCache Serverless":
            continue
        a = product.get("attributes") or {}
        usage = strip_usagetype_prefix(a.get("usagetype") or "", any_prefix=True)
        engine = (a.get("cacheEngine") or "").lower()
        if not engine:
            continue
        price = None
        for t in (rec.get("terms") or {}).get("OnDemand", {}).values() or []:
            for pd in (t.get("priceDimensions") or {}).values():
                price = parse_float((pd.get("pricePerUnit") or {}).get("USD"))
        if price is None:
            continue
        e = out.setdefault(engine, {})
        if usage.startswith("ElastiCacheProcessingUnits"):
            # Quoted per ECPU; scale to the per-million figure AWS advertises.
            e["ecpu_million"] = round(price * 1_000_000, 8)
        elif usage.startswith("CachedData"):
            e["data_gb_hr"] = price
        elif usage.startswith("BackupUsage"):
            e["backup_gb_mo"] = price
    return out


def derive_aurora_io_ri(rows):
    """Aurora Reserved Instances are published only against the standard-
    storage SKU, but AWS applies them to I/O-Optimized clusters too, charging
    the same fixed uplift the On-Demand rate carries (a flat 30%).

    Fill the I/O-Optimized rows' RI/SP columns by scaling the standard row's
    rates by that row pair's own On-Demand ratio, and flag them `est: 1` so
    the UI can mark them as derived rather than published.
    """
    std_by_key = {(k[0], k[1], k[2]): v for k, v in rows.items() if k[3] == "std"}
    for key, row in rows.items():
        if key[3] != "io":
            continue
        std = std_by_key.get((key[0], key[1], key[2]))
        if not std or not std.get("od") or not row.get("od"):
            continue
        ratio = row["od"] / std["od"]
        filled = False
        for f in RI_FIELDS + SP_FIELDS:
            if row.get(f) is None and std.get(f) is not None:
                row[f] = round(std[f] * ratio, 6)
                filled = True
        if filled:
            row["est"] = 1


def build_types(type_attrs, ec2_types, coremark, year_by_type, year_by_family):
    """Merge the per-instance-type hardware facts from all three sources into
    one compact dict keyed by RDS instance type.
    """
    out = {}
    for itype, a in type_attrs.items():
        base = base_ec2_type(itype)
        hw = ec2_types.get(base) or {}
        parsed = split_type(itype)
        family = parsed[4] if parsed else (base.split(".")[0] if base else "")

        net_peak = hw.get("netPeak")
        net_base = hw.get("netBase")
        net_est = False
        burst = None
        if net_peak is None:
            net_peak, burst, net_est = parse_net_string(a.get("netStr"))
        else:
            burst = net_base is not None and net_peak is not None and net_base < net_peak

        arch = hw.get("arch")
        mfr = hw.get("mfr")
        if not arch:
            proc = a.get("proc") or ""
            if "Graviton" in proc:
                arch, mfr = "arm64", "AWS"
            elif "AMD" in proc:
                arch, mfr = "x86", "AMD"
            elif "Intel" in proc:
                arch, mfr = "x86", "Intel"
            else:
                arch, mfr = arch_from_name(family)

        year = (year_by_type.get(base)
                or year_by_family.get(base.split(".")[0] if base else "")
                or MANUAL_FAMILY_YEARS.get(family))

        rec = {
            "v": a.get("v"),
            "m": a.get("m"),
            "cm": coremark.get(base),
            "np": round(net_peak, 3) if net_peak is not None else None,
            "nb": round(net_base, 3) if net_base is not None else None,
            "burst": 1 if burst else 0,
            "arch": arch,
            "mfr": mfr,
            "ghz": hw.get("ghz"),
            "eb": hw.get("ebsBase"),
            "em": hw.get("ebsMax"),
            "ei": hw.get("ebsIops"),
            "fam": family,
            "gen": parsed[1] if parsed else None,
            "base": parsed[0] if parsed else None,
            "size": parsed[3] if parsed else None,
            "y": year,
            "cur": a.get("cur"),
            "proc": a.get("proc"),
        }
        if net_est:
            rec["ne"] = 1
        out[itype] = {k: v for k, v in rec.items() if v is not None}

    # CoreMark derivation: many RDS-only storage/network variants (r5b, r6id,
    # r6in, r6idn, m8id, cache.m6gd, …) and brand-new generations share a CPU
    # with a benchmarked sibling but have no published CoreMark of their own.
    # All-core CoreMark scales ~linearly with vCPU, so estimate a missing score
    # from its base family's median score-per-vCPU, and flag it (cme=1).
    from statistics import median
    percpu_samples = {}
    for rec in out.values():
        if rec.get("cm") and rec.get("v"):
            percpu_samples.setdefault(rec.get("fam"), []).append(rec["cm"] / rec["v"])
    percpu = {fam: median(xs) for fam, xs in percpu_samples.items() if fam}

    def base_family(fam):
        # strip trailing storage/network letters (d/n/b) until a benchmarked
        # family remains: r6idn->r6i, r5b->r5, m8id->m8i, m6gd->m6g.
        f = fam or ""
        while f and f[-1] in "dnb" and f not in percpu:
            f = f[:-1]
        return f

    for rec in out.values():
        if rec.get("cm") is None and rec.get("v"):
            bf = base_family(rec.get("fam"))
            if bf in percpu:
                rec["cm"] = round(percpu[bf] * rec["v"], 3)
                rec["cme"] = 1   # estimated (derived from base family × vCPU)

    return out


def process_region(region, tmp_dir, out_dir):
    rds_file = os.path.join(tmp_dir, f"rds_{region}.json")
    if not os.path.exists(rds_file):
        print(f"  {region}: skipped (no RDS cache)")
        return None

    size_mb = os.path.getsize(rds_file) / 1024 / 1024
    print(f"  {region}: parsing RDS ({size_mb:.1f} MB)…")
    with open(rds_file) as f:
        recs = list(iter_products(json.load(f)))

    rows, sku_index, type_attrs = process_instances(recs, region)
    if not rows:
        print(f"  {region}: no instance rows — skipping region")
        return None

    aurora = process_aurora_rates(recs)

    sp_file = os.path.join(tmp_dir, f"sp_{region}.json")
    sp_present = set()
    if os.path.exists(sp_file):
        print(f"  {region}: parsing Database SP ({os.path.getsize(sp_file) / 1024 / 1024:.1f} MB)…")
        with open(sp_file) as f:
            sp_raw = json.load(f)
        sp_present = process_savings_plans(sp_raw, sku_index, rows)
        aurora.update(process_serverless_sp(sp_raw))
        del sp_raw
    else:
        print(f"  {region}: no Database Savings Plan data")

    derive_aurora_io_ri(rows)

    # ── ElastiCache, merged into the same payload ──────────────────────────
    # It shares the region, hardware map and Savings Plan file with RDS, but is
    # a separate service tab in the UI: it has no deployment dimension and its
    # operation codes overlap RDS's (CreateCacheCluster:0002 is Redis while
    # CreateDBInstance:0002 is MySQL), so the two are parsed against separate
    # catalogs and never share a code space.
    cache_rates = {}
    cache_file = os.path.join(tmp_dir, f"ec_{region}.json")
    if os.path.exists(cache_file):
        print(f"  {region}: parsing ElastiCache "
              f"({os.path.getsize(cache_file) / 1024 / 1024:.1f} MB)…")
        with open(cache_file) as f:
            cache_recs = list(iter_products(json.load(f)))
        c_rows, c_sku_index, c_type_attrs = process_cache_instances(cache_recs)
        cache_rates = process_cache_rates(cache_recs)
        if os.path.exists(sp_file):
            with open(sp_file) as f:
                sp_present |= process_savings_plans(
                    json.load(f), c_sku_index, c_rows, service="AmazonElastiCache")
        rows.update(c_rows)
        type_attrs.update(c_type_attrs)
    else:
        print(f"  {region}: no ElastiCache data")

    ec2_types = load_instance_types(region, tmp_dir)
    print(f"  {region}: hardware facts for {len(ec2_types)} EC2 types")
    types = build_types(type_attrs, ec2_types, COREMARK, YEAR_BY_TYPE, YEAR_BY_FAMILY)

    # Products actually present in this region, with their labels, so the
    # front-end's engine picker only offers what the region really sells.
    used = {}
    for (_t, pkey, _d, _s) in rows:
        used.setdefault(pkey, None)
    products = []
    for catalog in (PRODUCTS, CACHE_PRODUCTS):
        for code, (pkey, label, engfam, line, psort) in catalog.items():
            if pkey in used and not any(p["k"] == pkey for p in products):
                products.append({"k": pkey, "label": label, "eng": engfam,
                                 "line": line, "sort": psort,
                                 "svc": LINE_SERVICE.get(line, "rds"),
                                 "lic": license_of(label)})
    for pkey in used:
        if not any(p["k"] == pkey for p in products):
            # An operation code we don't have a curated entry for. Keep it
            # visible with a readable label rather than the raw slug.
            label = pkey.replace("-", " ").title()
            products.append({"k": pkey, "label": label, "eng": "other",
                             "line": "rds", "sort": 900, "svc": "rds", "lic": "none"})
    products.sort(key=lambda p: (p["sort"], p["k"]))

    deployments = sorted(
        {r["d"] for r in rows.values()},
        key=lambda d: next((v[2] for v in DEPLOYMENTS.values() if v[0] == d), 9),
    )

    # Drop all-null price rows (a product/deployment combo AWS lists but
    # doesn't price) and strip null fields to keep the payload small.
    # Per-row vCPU/memory is kept ONLY where it differs from the type-level
    # value — i.e. the SQL Server half-vCPU rows — so the payload doesn't
    # carry a redundant copy on every row.
    out_rows = []
    for row in rows.values():
        if row.get("od") is None:
            continue
        ta = type_attrs.get(row["t"], {})
        for k in ("v", "m"):
            if k in row and row[k] == ta.get(k):
                del row[k]
        out_rows.append({k: v for k, v in row.items() if v is not None})
    svc_of = {p["k"]: p.get("svc", "rds") for p in products}
    for r in out_rows:
        if svc_of.get(r["e"]) == "cache":
            r["svc"] = "cache"          # RDS is the default and stays implicit
    out_rows.sort(key=lambda r: (r.get("svc", "rds"), r["e"], r["d"],
                                 r.get("s") or "", r["t"]))

    payload = {
        "region": region,
        "generated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "sp_options": sorted(sp_present),
        "has_sp": bool(sp_present),
        "products": products,
        "deployments": [
            {"k": d, "label": next((v[1] for v in DEPLOYMENTS.values() if v[0] == d), d)}
            for d in deployments
        ],
        "deployment_labels": {v[0]: v[1] for v in DEPLOYMENTS.values()},
        "aurora": aurora,
        "cache": cache_rates,
        "types": types,
        "rows": out_rows,
    }
    out_path = os.path.join(out_dir, f"{region}.json")
    with open(out_path, "w") as f:
        json.dump(payload, f, separators=(",", ":"))
    kb = os.path.getsize(out_path) / 1024
    print(f"  {region}: {len(out_rows):>5} rows · {len(types):>3} types · "
          f"{len(products):>2} products -> {out_path} ({kb:.1f} KB)")
    return {
        "code": region,
        "rows": len(out_rows),
        "types": len(types),
        "products": len(products),
        "has_sp": bool(sp_present),
        "has_aurora": any(r["e"].startswith("aurora") for r in out_rows),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--regions", nargs="+", required=True)
    ap.add_argument("--tmp", default="tmp")
    ap.add_argument("--out", default="data")
    args = ap.parse_args()

    os.makedirs(args.out, exist_ok=True)

    global YEAR_BY_TYPE, YEAR_BY_FAMILY, COREMARK
    YEAR_BY_TYPE, YEAR_BY_FAMILY = load_timeline(args.tmp)
    print(f"Launch years: {len(YEAR_BY_TYPE)} types / {len(YEAR_BY_FAMILY)} families."
          if YEAR_BY_TYPE else "No timeline.json — years will be blank.")

    COREMARK = load_coremark(args.tmp)
    print(f"CoreMark scores: {len(COREMARK)} types."
          if COREMARK else "No coremark.csv — scores will be blank.")

    region_meta = []
    for region in args.regions:
        meta = process_region(region, args.tmp, args.out)
        if meta:
            region_meta.append(meta)

    # Merge into any existing index rather than overwriting it. Building one
    # region locally must not drop every other region from the picker; CI does
    # its own merge from per-region slices, so this only helps local runs.
    index_path = os.path.join(args.out, "regions.json")
    merged = {m["code"]: m for m in region_meta}
    if os.path.exists(index_path):
        try:
            with open(index_path) as f:
                for old in (json.load(f).get("regions") or []):
                    code = old.get("code")
                    # Keep a prior entry only if its data file is still on disk
                    # and this run didn't just regenerate it.
                    if (code and code not in merged
                            and os.path.exists(os.path.join(args.out, f"{code}.json"))):
                        merged[code] = old
        except (json.JSONDecodeError, OSError):
            print(f"  existing {index_path} unreadable — writing a fresh index")

    with open(index_path, "w") as f:
        json.dump({
            "regions": sorted(merged.values(), key=lambda m: m["code"]),
            "generated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }, f, indent=2)
    print(f"\nWrote {index_path} ({len(merged)} regions, "
          f"{len(region_meta)} rebuilt this run).")


# Module-level defaults so the loaders never NameError if main() didn't run.
YEAR_BY_TYPE, YEAR_BY_FAMILY, COREMARK = {}, {}, {}

if __name__ == "__main__":
    main()
