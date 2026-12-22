"""CLI entrypoint for running the read-only scrape + match + SQLite queue update.

Safe to run daily via cron or GitHub Actions:
- Never writes to the live CRM (writes only happen on explicit human approval in app.py).
- Idempotent: never re-proposes items already approved or rejected.
"""

from __future__ import annotations

import json
import sys

from crm_client import CRMClient
from db import SyncDB
from matcher import run_matching
from scraper import scrape_bellhaven_locations


def run_sync(db: SyncDB | None = None, client: CRMClient | None = None) -> dict:
    db = db or SyncDB()
    client = client or CRMClient()

    locations = scrape_bellhaven_locations()
    accounts = client.list_accounts()
    contacts = client.list_contacts()

    report = run_matching(locations, accounts, contacts)
    stats = db.save_match_report(report)

    return {
        "bellhaven_parent_id": report.bellhaven_parent_id,
        "bellhaven_parent_name": report.bellhaven_parent_name,
        "website_locations": report.website_count,
        "crm_accounts": report.crm_account_count,
        "crm_contacts": len(contacts),
        "total_proposals_generated": len(report.proposals),
        **stats,
    }


if __name__ == "__main__":
    result = run_sync()
    print(json.dumps(result, indent=2))
    sys.exit(0)
