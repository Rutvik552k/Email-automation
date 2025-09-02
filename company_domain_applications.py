import os, csv, re, sys, json, time
from pathlib import Path
from datetime import datetime
from typing import Dict, List, Tuple, Optional

import requests
from tqdm import tqdm
from dotenv import load_dotenv

load_dotenv()

HUNTER_KEY = "paste your key"
RATE_SLEEP = 0.7           # polite delay between API calls
RETRIES    = 3
TIMEOUT_S  = 20

CACHE_PATH = Path("cache_company_domains.json")

def fail(msg: str):
    print(msg, file=sys.stderr)
    sys.exit(1)

def norm_company(name: str) -> str:
    """Normalize company names for dedupe."""
    if not name:
        return ""
    n = name.strip()
    # Drop common suffixes
    n = re.sub(r",(?:\s*inc\.?| llc| ltd\.?| corp\.?| co\.?)$", "", n, flags=re.I)
    n = re.sub(r"\s+(inc|llc|ltd|corp|co|company)\.?$", "", n, flags=re.I)
    # Collapse whitespace
    n = re.sub(r"\s{2,}", " ", n)
    return n

def read_applications_csv(path: Path) -> List[Dict]:
    if not path.exists():
        fail(f"Input CSV not found: {path}")
    rows = []
    with path.open("r", encoding="utf-8") as f:
        r = csv.DictReader(f)
        for row in r:
            comp = (row.get("company") or "").strip()
            title = (row.get("title") or "").strip()
            if not comp and not title:
                continue
            rows.append({"date": (row.get("date") or "").strip(), "company": comp, "title": title})
    return rows

def hunter_domain_search(company: str) -> Dict:
    """
    Use Hunter Domain Search by company name.
    Returns a dict with keys: domain, web, country, confidence, status.
    """
    if not HUNTER_KEY:
        return {"domain":"","web":"","country":"","confidence":"","status":"missing_api_key"}

    url = "https://api.hunter.io/v2/domain-search"
    params = {"company": company, "api_key": HUNTER_KEY}
    for attempt in range(1, RETRIES+1):
        try:
            res = requests.get(url, params=params, timeout=TIMEOUT_S)
            if res.status_code == 200:
                data = res.json().get("data", {}) or {}
                return {
                    "domain": (data.get("domain") or "").strip(),
                    "web": (data.get("webmail") and "") or (data.get("website") or data.get("uri") or ""),
                    "country": (data.get("country") or ""),
                    "confidence": (data.get("score") or data.get("confidence") or ""),
                    "status": "ok"
                }
            elif res.status_code in (401, 402, 403):
                return {"domain":"","web":"","country":"","confidence":"","status":f"http_{res.status_code}"}
            else:
                # non-200; retry
                time.sleep(0.6 * attempt)
        except requests.RequestException:
            time.sleep(0.6 * attempt)
    return {"domain":"","web":"","country":"","confidence":"","status":"timeout_or_error"}

def load_cache() -> Dict[str, Dict]:
    if CACHE_PATH.exists():
        try:
            return json.loads(CACHE_PATH.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}

def save_cache(cache: Dict[str, Dict]):
    try:
        CACHE_PATH.write_text(json.dumps(cache, indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass

def resolve_domain_for_company(company: str, cache: Dict[str, Dict]) -> Dict:
    key = company.lower()
    if key in cache:
        return cache[key]
    info = hunter_domain_search(company)
    cache[key] = info
    save_cache(cache)
    time.sleep(RATE_SLEEP)
    return info

def write_output(rows: List[Dict], out_path: Path):
    fields = ["company","domain","website","country","hunter_confidence","status"]
    with out_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for r in rows:
            w.writerow({
                "company": r["company"],
                "domain": r["domain"],
                "website": r["web"],
                "country": r["country"],
                "hunter_confidence": r["confidence"],
                "status": r["status"]
            })

def main(input_csv: str):
    apps = read_applications_csv(Path(input_csv))
    # Build unique company set
    companies = []
    seen = set()
    for a in apps:
        c = norm_company(a["company"])
        if not c: 
            continue
        if c.lower() in seen: 
            continue
        seen.add(c.lower())
        companies.append(c)

    if not companies:
        fail("No company names found in input CSV.")

    cache = load_cache()
    results = []
    print(f"Resolving domains for {len(companies)} companies via Hunter…")
    for comp in tqdm(companies, desc="Lookup", unit="company"):
        info = resolve_domain_for_company(comp, cache)
        results.append({"company": comp, **info})

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out = Path(f"company_domains_{ts}.csv")
    write_output(results, out)
    print(f"Saved {len(results)} rows → {out.resolve()}")

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python company_domains_from_applications.py applications_YYYYMMDD_HHMMSS.csv")
        sys.exit(1)
    main(sys.argv[1])
