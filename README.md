# Bellhaven Senior Living - CRM Sync & Review App

A deterministic, idempotent pipeline and local FastAPI review application that syncs the public Bellhaven Senior Living community directory against the CRM sandbox API while enforcing the **CHOW (Change of Ownership) SOP** and duplicate conventions.

**Nothing writes to the live CRM until a human reviewer explicitly clicks Approve.**

## Quick Start

```bash
cd bellhaven-crm-sync
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Add your BELLHAVEN_API_TOKEN to .env
```

### 1. Run the read-only sync (populates local SQLite review queue)
```bash
.venv/bin/python sync.py
```

### 2. Launch the local review UI
```bash
.venv/bin/uvicorn app:app --reload --port 8000
```
Open http://127.0.0.1:8000 to inspect side-by-side evidence, approve or reject proposals, view confident matches, inspect the audit log, and re-run sync live to verify idempotency.

### 3. Run the test suite
```bash
.venv/bin/pytest -v
```

## Architecture

| File | Responsibility |
| --- | --- |
| scraper.py | Crawls /, /about, and all paginated /communities?page=N pages so both directory listings and homepage announcements (e.g., Bellhaven Meadows of Findlay) are scraped. |
| crm_client.py | Thin httpx REST client for /api/v1/accounts and /api/v1/contacts (Bearer auth from .env). |
| matcher.py | Address normalization, 2-tier matching, false-positive decoy documentation, duplicate survivor ranking, CHOW SOP branching, and divestiture detection. |
| db.py | SQLite persistence (sync_state.db) with unique proposal_key idempotency and full audit log. |
| sync.py | Read-only CLI entrypoint designed for daily scheduled execution. |
| app.py + templates/index.html | FastAPI review UI and API endpoints (/api/sync, /api/proposals/{id}/approve, /api/proposals/{id}/reject). |
| .github/workflows/daily-sync.yml & cron.example | Daily schedule configurations (6:00 AM ET / 11:00 UTC). |
| tests/test_matcher.py | Unit & integration tests covering normalization, CHOW SOP (both branches), duplicates, decoys, divestiture, idempotency, and FastAPI endpoints. |

## Key Design Decisions & Edge Cases

1. **Full-site discovery (35 vs 34 communities):** The /communities directory lists 34 communities across 3 pages, while the homepage announces a 35th community (Bellhaven Meadows of Findlay). Crawling / alongside /communities ensures zero missed locations.
2. **Address-anchored matching prevents false positives:**
   - Amberly Manor (Hudson, OH) is NOT matched to Amberly Manor (Colorado Springs, CO, Juniper Point).
   - Bellhaven at Union Square (118 Union Square Dr, New Albany, OH) is NOT matched to Union Square Senior Living (240 Market St, New Albany, OH, Juniper Point).
   - Bellhaven of Maplewood (210 Orchard Ln) is NOT matched to Maplewood Senior Care Center (431 Main St, Stonebridge).
3. **PO Box fallback & ZIP typo repair:**
   - Bellhaven of Ashtabula has PO Box 517 in CRM; matched via city/state + name + exact phone & administrator (Ned Green), then proposed to update billing_street to 3156 W Prospect Rd.
   - Bellhaven of Portsmouth has a transposed ZIP (45626 vs 45662); matched on exact street/city/state and proposed for ZIP correction.
4. **CHOW SOP enforcement (lifetime_revenue > 0 AND outstanding_ar > 0):**
   - Tiffin ($84k rev, $12.4k AR) and Marietta ($51.25k rev, $3.8k AR): old account is preserved under Cedar Trail, a new account is created under Bellhaven (POST /accounts), and chow_current_account on the old account is patched to the new ID.
   - Lima ($47k rev, $0 AR), Findlay ($22k rev, $0 AR), Zanesville ($0 rev, $0 AR), Kettering ($0 rev, $0 AR): eligible for direct re-parenting (PATCH /accounts/{id}).
   - Sandusky divestiture ($130k rev, $5.2k AR): no longer on Bellhaven's website while Millstone Care of Sandusky (0017JP8Z1UQ763BVK3) is active at the exact same address. Preserved under Bellhaven with chow_current_account linked to Millstone's account.
5. **Duplicates:** Losing copies are patched with duplicate_of_account = <survivor_id> and status = Inactive. Survivor selection prioritizes: already under Bellhaven > Active > AR/revenue > website admin/phone match > contact count > name similarity.
6. **Idempotency:** Every proposal has a deterministic proposal_key. Re-running sync.py or clicking Run Sync Now skips any proposal_key already marked approved or rejected.

## Live Walkthrough Tips

- To demonstrate a live rule change during the walkthrough (e.g., changing duplicate survivor priority, adding a new field sync such as phone, or adding a bulk-approve filter), all matching rules live cleanly in matcher.py and UI logic lives in templates/index.html.
