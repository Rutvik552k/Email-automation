# main.py
# Orchestrates the 3-stage workflow:
# 1) recent_applications_llm.run()           -> applications_<ts>.csv
# 2) company_domains_from_applications.run() -> company_domains_<ts>.csv
# 3) reachout_from_csv.run()                 -> send_log_*.csv

import argparse
import sys
from pathlib import Path
from datetime import datetime

# Local modules (make sure these files are in the same folder)
import recent_applications as step1
import company_domain_applications as step2
import reachout_from_csv as step3

def resolve_latest(prefix: str) -> Path | None:
    """Find the most recent CSV file by prefix (e.g., 'applications_')."""
    here = Path(".")
    files = sorted(here.glob(f"{prefix}*.csv"), key=lambda p: p.stat().st_mtime, reverse=True)
    return files[0] if files else None

def main():
    ap = argparse.ArgumentParser(
        description="Run the end-to-end outreach workflow: Gmail -> Domains -> Contacts + Send."
    )
    # Global controls
    ap.add_argument("--days", type=int, default=60, help="Look back window for Gmail search (default: 60).")
    ap.add_argument("--max-results", type=int, default=400, help="Max Gmail messages to process (default: 400).")

    ap.add_argument("--skip-step1", action="store_true", help="Skip Step 1 (use existing applications CSV).")
    ap.add_argument("--skip-step2", action="store_true", help="Skip Step 2 (use existing company domains CSV).")
    ap.add_argument("--skip-send",  action="store_true", help="Skip sending emails (draft only in Step 3).")

    ap.add_argument("--apps-csv", type=str, default="", help="Path to existing applications CSV to use for Step 2.")
    ap.add_argument("--domains-csv", type=str, default="", help="Path to existing company domains CSV for Step 3.")
    ap.add_argument("--max-per-company", type=int, default=3, help="Contacts to target per company (default: 3).")

    ap.add_argument("--verify", action="store_true", help="Enable mailboxlayer verification if configured.")
    ap.add_argument("--dry-run", action="store_true", help="Do not call SendGrid; write targets + drafts only.")
    ap.add_argument("--model", type=str, default="gpt-4o-mini-2024-07-18", help="OpenAI model for extraction/drafting.")

    args = ap.parse_args()

    # ---- Step 1: Applications (Gmail -> applications_*.csv) ----
    if args.skip_step1 and not args.apps_csv:
        latest_apps = resolve_latest("applications_")
        if not latest_apps:
            print("No applications CSV found and --skip-step1 was set. Provide --apps-csv.", file=sys.stderr)
            sys.exit(1)
        apps_csv = latest_apps
        print(f"[Step 1] Skipped. Using latest applications CSV: {apps_csv.name}")
    elif args.skip_step1 and args.apps_csv:
        apps_csv = Path(args.apps_csv)
        if not apps_csv.exists():
            print(f"Provided --apps-csv not found: {apps_csv}", file=sys.stderr)
            sys.exit(1)
        print(f"[Step 1] Skipped. Using provided applications CSV: {apps_csv.name}")
    else:
        print(f"[Step 1] Fetching recent applications from Gmail (days={args.days}, max={args.max_results})…")
        # Allow overriding the model used by step1 (optional): monkey-patch if present
        if hasattr(step1, "_client") and args.model:
            # step1 uses the default client; model is set in call, so nothing else to do.
            pass
        apps_csv = step1.run(days=args.days, max_results=args.max_results)
        print(f"[Step 1] Wrote {apps_csv.resolve()}")

    # ---- Step 2: Company Domains (applications -> company_domains_*.csv) ----
    if args.skip_step2 and not args.domains_csv:
        latest_domains = resolve_latest("company_domains_")
        if not latest_domains:
            print("No company_domains CSV found and --skip-step2 was set. Provide --domains-csv.", file=sys.stderr)
            sys.exit(1)
        domains_csv = latest_domains
        print(f"[Step 2] Skipped. Using latest domains CSV: {domains_csv.name}")
    elif args.skip_step2 and args.domains_csv:
        domains_csv = Path(args.domains_csv)
        if not domains_csv.exists():
            print(f"Provided --domains-csv not found: {domains_csv}", file=sys.stderr)
            sys.exit(1)
        print(f"[Step 2] Skipped. Using provided domains CSV: {domains_csv.name}")
    else:
        print("[Step 2] Looking up company domains with Hunter…")
        domains_csv = step2.run(Path(apps_csv))
        print(f"[Step 2] Wrote {domains_csv.resolve()}")

    # ---- Step 3: Contacts + Draft + Send (domains -> send_log_*.csv) ----
    # Configure Step 3 behavior from CLI flags
    # - max per company
    # - verification toggle
    # - dry run toggle
    # - model override
    if hasattr(step3, "MAX_PER_COMPANY"):
        step3.MAX_PER_COMPANY = args.max_per_company
    if hasattr(step3, "VERIFY_WITH_MAILBOXLAYER"):
        step3.VERIFY_WITH_MAILBOXLAYER = bool(args.verify)
    if hasattr(step3, "MODEL") and args.model:
        step3.MODEL = args.model

    # If dry-run, wrap send_email to skip network calls
    if args.dry_run and hasattr(step3, "send_email"):
        orig_send = step3.send_email
        def _no_send(to_email, subject, body, company, role):
            print(f"[DRY RUN] Would send to {to_email}: {subject}")
            return True
        step3.send_email = _no_send  # type: ignore

    # Choose domains CSV to use
    if args.domains_csv:
        domains_csv = Path(args.domains_csv)

    print("[Step 3] Finding contacts, drafting with OpenAI, and sending via SendGrid…")
    log_path = step3.run(Path(domains_csv), Path(apps_csv))
    print(f"[Step 3] Done. Log: {log_path.resolve()}")

    print("\n✅ Workflow complete.")
    print(f"Applications CSV : {apps_csv.name}")
    print(f"Domains CSV      : {domains_csv.name}")
    print(f"Send log         : {log_path.name}")

if __name__ == "__main__":
    main()
