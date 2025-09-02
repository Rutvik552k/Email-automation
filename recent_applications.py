import os, re, sys, csv, base64, json
from datetime import datetime
from pathlib import Path

from tqdm import tqdm

# --- Google / Gmail ---
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow

from dotenv import load_dotenv

load_dotenv()
# --- OpenAI ---
from openai import OpenAI

SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]
CREDENTIALS_FILE = "credentials.json"
TOKEN_FILE = "token.json"

# ----------------- Gmail auth -----------------
def gmail_service():
    creds = None
    if os.path.exists(TOKEN_FILE):
        creds = Credentials.from_authorized_user_file(TOKEN_FILE, SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            from google.auth.transport.requests import Request
            creds.refresh(Request())
        else:
            if not os.path.exists(CREDENTIALS_FILE):
                sys.exit("Missing credentials.json (Desktop OAuth). Create in Google Cloud and place it here.")
            flow = InstalledAppFlow.from_client_secrets_file(CREDENTIALS_FILE, SCOPES)
            creds = flow.run_local_server(port=0)
        with open(TOKEN_FILE, "w") as f:
            f.write(creds.to_json())
    return build("gmail", "v1", credentials=creds, cache_discovery=False)

def run_req(req):
    try:
        return req.execute()
    except HttpError as e:
        content = e.content.decode() if isinstance(e.content, (bytes, bytearray)) else str(e.content)
        tqdm.write(f"\nHTTP ERROR on {getattr(e, 'uri', '')}:\n{content}\n")
        raise

# ----------------- MIME helpers -----------------
def b64(data: str) -> str:
    return base64.urlsafe_b64decode(data.encode("utf-8")).decode("utf-8", errors="ignore")

def flatten(payload):
    """Return (subject, body) as plain text."""
    subject = ""
    for h in payload.get("headers", []):
        if (h.get("name") or "").lower() == "subject":
            subject = h.get("value", "")
            break

    def collect(p):
        out = []
        mime = p.get("mimeType", "")
        if "parts" in p:
            for part in p["parts"]:
                out.append(collect(part))
        else:
            body = p.get("body", {}).get("data")
            if body and (mime.startswith("text/plain") or mime.startswith("text/html")):
                txt = b64(body)
                if mime.startswith("text/html"):
                    txt = re.sub(r"<[^>]+>", " ", txt)
                out.append(txt)
        return "\n".join([t for t in out if t])

    body = collect(payload) or ""
    body = re.sub(r"\r\n?", "\n", body)
    body = re.sub(r"[ \t]+", " ", body)
    body = re.sub(r"\s+", " ", body).strip()
    return subject, body

# ----------------- OpenAI extractor -----------------
client = OpenAI()

JSON_SCHEMA_DEF = {
    "type": "json_schema",
    "json_schema": {
        "name": "ApplicationFields",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "company": {"type": "string", "description": "Company/employer the application targets."},
                "title":   {"type": "string", "description": "Job title applied for."}
            },
            "required": ["company", "title"],
            "additionalProperties": False
        }
    }
}

SYSTEM_INSTRUCTIONS = (
    "Extract the company and job title from the email subject and body. "
    "If multiple, pick the pair clearly tied to the job application. "
    "Return only the JSON fields as specified by the schema."
)

def llm_extract_company_title(subject: str, body: str) -> tuple[str, str]:
    if not (subject or body):
        return "", ""
    try:
        resp = client.chat.completions.create(
            model="gpt-4o-mini-2024-07-18",
            messages=[
                {"role": "system", "content": SYSTEM_INSTRUCTIONS},
                {"role": "user", "content": f"Subject: {subject or '(none)'}\nBody: {body or '(none)'}"}
            ],
            response_format=JSON_SCHEMA_DEF,
            temperature=0
        )
        raw = resp.choices[0].message.content
        data = json.loads(raw) if isinstance(raw, str) else raw
        return (data.get("company","").strip(), data.get("title","").strip())
    except Exception as e:
        # Log lightly; keep pipeline moving
        tqdm.write(f"[LLM error] {e}")
        return "", ""

# ----------------- Gmail search -----------------
APP_QUERY_FRAGMENTS = [
    '(subject:("application" OR "applied" OR "application received" OR "thanks for applying" OR "application submitted"))',
    '("we received your application" OR "application confirmation")',
    'subject:("Indeed Application" OR "Application submitted")'
]

def list_ids(svc, q, max_results):
    resp = run_req(svc.users().messages().list(userId="me", q=q, maxResults=max_results))
    return [m["id"] for m in resp.get("messages", [])]

def collect_candidate_ids(svc, days=60, max_results=400):
    ids = []
    for frag in APP_QUERY_FRAGMENTS:
        q = f'newer_than:{days}d {frag}'
        hits = list_ids(svc, q, max_results)
        tqdm.write(f"[Query] {q} -> {len(hits)} messages")
        ids += hits
    # Deduplicate
    seen = set()
    deduped = []
    for i in ids:
        if i not in seen:
            seen.add(i)
            deduped.append(i)
    if not deduped:
        tqdm.write("[Fallback] No hits; fetching broad recent messages …")
        deduped = list_ids(svc, f'newer_than:{days}d', max_results)
        tqdm.write(f"[Fallback] Broad fetch -> {len(deduped)} messages")
    return deduped

def fetch_and_extract(svc, ids):
    rows = []
    with tqdm(total=len(ids), desc="Processing emails", unit="msg") as bar:
        for mid in ids:
            try:
                full = run_req(svc.users().messages().get(userId="me", id=mid, format="full"))
                subject, body = flatten(full.get("payload", {}))
                date_iso = datetime.fromtimestamp(int(full.get("internalDate", "0"))/1000).isoformat()
                company, title = llm_extract_company_title(subject, body)
                if company or title:
                    rows.append({"date": date_iso[:10], "company": company, "title": title})
            except Exception as e:
                tqdm.write(f"[Skip {mid}] {e}")
            finally:
                bar.update(1)
    return rows

# ----------------- CSV -----------------
def save_csv(rows, path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["date", "company", "title"])
        w.writeheader()
        seen = set()
        for r in sorted(rows, key=lambda x: x["date"], reverse=True):
            if not (r["company"] or r["title"]):
                continue
            key = (r["date"], r["company"].lower(), r["title"].lower())
            if key in seen:
                continue
            seen.add(key)
            w.writerow(r)

# ----------------- Main -----------------
if __name__ == "__main__":
    days = 5
    if len(sys.argv) >= 2:
        try:
            days = int(sys.argv[1])
        except ValueError:
            pass

    svc = gmail_service()
    tqdm.write(f"Collecting message IDs for last {days} days…")
    ids = collect_candidate_ids(svc, days=days, max_results=400)

    tqdm.write("Extracting company/title with OpenAI…")
    rows = fetch_and_extract(svc, ids)

    out_path = Path(f"applications_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv")
    save_csv(rows, out_path)
    tqdm.write(f"Saved {len(rows)} rows → {out_path.resolve()}")
