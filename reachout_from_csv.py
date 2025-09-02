import os, csv, time, re, json, sys
from pathlib import Path
from urllib.parse import urlencode
import requests
from tqdm import tqdm
from dotenv import load_dotenv

load_dotenv()

HUNTER_KEY = "pate your key"
SG_KEY = "pate your key"
SENDER = "your email address"

ROLE_KEYWORDS = [
    "technical recruiter", "senior technical recruiter",
    "ai engineer", "machine learning engineer",
    "software engineer"
]
MAX_CONTACTS_PER_COMPANY = 3
RATE_SLEEP = 0.8  # polite rate-limit between provider calls

# ---------- Utilities ----------
def norm_company(name:str)->str:
    return re.sub(r"\s+(inc|llc|corp|co\.?|ltd)\.?$", "", name.strip(), flags=re.I)

def read_apps_csv(path:Path):
    rows=[]
    with path.open("r", encoding="utf-8") as f:
        r=csv.DictReader(f)
        for row in r:
            if row.get("company") or row.get("title"):
                rows.append({"date":row.get("date",""), "company":row.get("company","").strip(), "title":row.get("title","").strip()})
    return rows

# ---------- Hunter.io ----------
def hunter_domain(company:str):
    if not HUNTER_KEY: return ""
    url = "https://api.hunter.io/v2/domain-search"
    params = {"company":company, "api_key":HUNTER_KEY}
    res = requests.get(url, params=params, timeout=20)
    if res.status_code!=200: return ""
    data = res.json().get("data",{}) or {}
    return (data.get("domain") or "").strip()

def hunter_people(domain:str, role_keywords:list, max_results:int=5):
    if not HUNTER_KEY or not domain: return []
    url = "https://api.hunter.io/v2/domain-search"
    # Hunter supports filters via 'department'/'seniority' poorly for eng—use text in position
    params = {"domain":domain, "api_key":HUNTER_KEY, "limit":max_results*3}
    res = requests.get(url, params=params, timeout=20)
    if res.status_code!=200: return []
    emails = (res.json().get("data",{}) or {}).get("emails",[]) or []
    out=[]
    for e in emails:
        pos = (e.get("position") or "").lower()
        if any(k in pos for k in role_keywords):
            out.append({
                "full_name": e.get("first_name","")+" "+e.get("last_name",""),
                "first_name": e.get("first_name",""),
                "last_name": e.get("last_name",""),
                "title": e.get("position",""),
                "email": e.get("value",""),
                "confidence": e.get("confidence",0),
                "source_domain": domain
            })
        if len(out)>=max_results:
            break
    return out

def hunter_email_finder(domain:str, first:str, last:str):
    if not HUNTER_KEY or not (first and last and domain): return ""
    url = "https://api.hunter.io/v2/email-finder"
    params = {"domain":domain, "first_name":first, "last_name":last, "api_key":HUNTER_KEY}
    res = requests.get(url, params=params, timeout=20)
    if res.status_code!=200: return ""
    return (res.json().get("data",{}) or {}).get("email","") or ""

# ---------- NeverBounce ----------
def verify_email(email: str) -> dict:
    url = "https://api.hunter.io/v2/email-verifier"
    params = {"email": email, "api_key": HUNTER_KEY}
    r = requests.get(url, params=params, timeout=15)
    r.raise_for_status()
    data = r.json().get("data", {})
    # Hunter returns 'result' in {"deliverable","undeliverable","risky","unknown"}
    return {"verdict": data.get("result"), "score": data.get("score"), "regexp": data.get("regexp"), "mx_records": data.get("mx_records")}


# ---------- SendGrid ----------
def send_email(to_email:str, subject:str, body:str):
    if not SG_KEY or not SENDER: raise RuntimeError("Missing SENDGRID_API_KEY or SENDER_EMAIL")
    url = "https://api.sendgrid.com/v3/mail/send"
    payload = {
        "personalizations": [{"to": [{"email": to_email}]}],
        "from": {"email": SENDER},
        "subject": subject,
        "content": [{"type":"text/plain","value": body}]
    }
    headers = {"Authorization": f"Bearer {SG_KEY}", "Content-Type":"application/json"}
    res = requests.post(url, headers=headers, json=payload, timeout=20)
    return res.status_code in (200, 202)

# ---------- Draft (deterministic, short) ----------
EMAIL_SUBJ = "Interest in {role} at {company}"
EMAIL_BODY = (
    "Hi {name},\n\n"
    "I recently applied for the {role} role at {company}. I build AI/ML systems that ship—"
    "e.g., production NLP pipelines and analytics that moved KPIs. I’d value your guidance on the team’s needs "
    "and where my background could help.\n\n"
    "If you’re open, could we schedule a brief chat this week?\n\n"
    "Best,\nRutvik Savaliya\n"
    "872.258.9964\n"
    "Opt-out: reply “stop”"
)

# ---------- Pipeline ----------
def main(csv_path: str):
    apps = read_apps_csv(Path(csv_path))
    if not apps:
        print("No rows in CSV.")
        return

    # Aggregate unique companies
    companies = sorted(set(norm_company(a["company"]) for a in apps if a["company"]))
    print(f"Companies to process: {len(companies)}")

    results = []
    for comp in tqdm(companies, desc="Finding contacts", unit="company"):
        try:
            domain = hunter_domain(comp)
            time.sleep(RATE_SLEEP)
            contacts = hunter_people(domain, ROLE_KEYWORDS, max_results=MAX_CONTACTS_PER_COMPANY)
            # If none, try a simple recruiter guess
            if not contacts:
                # attempt a single recruiter guess if Hunter returns people without emails
                guess = hunter_email_finder(domain, "talent", "acquisition")  # often fails; placeholder
                if guess:
                    contacts = [{"full_name":"Talent Acquisition", "first_name":"Talent", "last_name":"Acquisition",
                                 "title":"Recruiting", "email":guess, "confidence":50, "source_domain":domain}]
            # verify + send
            sent_count = 0
            for c in contacts:
                if not c.get("email"): continue
                verdict = verify_email(c["email"])
                time.sleep(RATE_SLEEP)
                if verdict not in ("valid","catchall"):  # skip invalids
                    continue
                # pick a role from your CSV for context (first match by company)
                role_for_company = next((a["title"] for a in apps if norm_company(a["company"])==comp and a["title"]), "an open role")
                name = c["full_name"].strip() or c["first_name"] or "there"
                subj = EMAIL_SUBJ.format(role=role_for_company, company=comp)
                body = EMAIL_BODY.format(name=name, role=role_for_company, company=comp)
                ok = send_email(c["email"], subj, body)
                time.sleep(RATE_SLEEP)
                results.append({
                    "company": comp, "contact_name": name, "title": c.get("title",""),
                    "email": c["email"], "verdict": verdict, "sent": "yes" if ok else "no"
                })
                sent_count += 1
                if sent_count >= MAX_CONTACTS_PER_COMPANY:
                    break
            # even if none sent, record
            if not contacts:
                results.append({"company": comp, "contact_name":"", "title":"", "email":"", "verdict":"", "sent":"no"})
        except Exception as e:
            results.append({"company": comp, "contact_name":"", "title":"", "email":"", "verdict":"", "sent":"no"})
            tqdm.write(f"[{comp}] error: {e}")

    # Save log
    out = Path(f"outreach_log_{Path(csv_path).stem}.csv")
    with out.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["company","contact_name","title","email","verdict","sent"])
        w.writeheader()
        for r in results:
            w.writerow(r)

    print(f"Saved outreach log → {out.resolve()}")
    print("Note: for higher hit-rates, add Apollo/Dropcontact enrichment and better name→email guesses per company pattern.")

if __name__ == "__main__":
    if len(sys.argv)<2:
        print("Usage: python reachout_from_csv.py applications_YYYYMMDD_HHMMSS.csv")
        sys.exit(1)
    main(sys.argv[1])
