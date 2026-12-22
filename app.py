"""FastAPI review application for Bellhaven Senior Living CRM sync.

Nothing writes to the live CRM until a human reviewer explicitly clicks Approve.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from crm_client import CRMClient
from db import SyncDB
from sync import run_sync

BASE_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


class DecisionBody(BaseModel):
    note: str = ""


def _substitute_placeholder(obj: Any, created_id: str) -> Any:
    if isinstance(obj, str):
        return obj.replace("$CREATED_ACCOUNT_ID", created_id)
    if isinstance(obj, dict):
        return {k: _substitute_placeholder(v, created_id) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_substitute_placeholder(v, created_id) for v in obj]
    return obj


def execute_proposal_actions(actions: list[dict[str, Any]], client: CRMClient) -> list[dict[str, Any]]:
    """Execute one or more CRM API actions for an approved proposal.

    Supports chained CHOW Split actions where Step 1 creates a new account (POST)
    and Step 2 updates the old account with chow_current_account = $CREATED_ACCOUNT_ID (PATCH).
    """
    results: list[dict[str, Any]] = []
    created_account_id: str | None = None

    for action in actions:
        method = action["method"].upper()
        endpoint = action["endpoint"]
        payload = copy.deepcopy(action["payload"])

        if created_account_id:
            endpoint = endpoint.replace("$CREATED_ACCOUNT_ID", created_account_id)
            payload = _substitute_placeholder(payload, created_account_id)

        if method == "POST" and endpoint == "/accounts":
            resp = client.create_account(payload)
            if isinstance(resp, dict) and resp.get("account_id"):
                created_account_id = resp["account_id"]
            results.append({"method": method, "endpoint": endpoint, "payload": payload, "response": resp})
        elif method == "PATCH" and endpoint.startswith("/accounts/"):
            account_id = endpoint.split("/accounts/", 1)[1]
            resp = client.update_account(account_id, payload)
            results.append({"method": method, "endpoint": endpoint, "payload": payload, "response": resp})
        else:
            raise ValueError(f"Unsupported action: {method} {endpoint}")

    return results


def create_app(db: SyncDB | None = None, client: CRMClient | None = None) -> FastAPI:
    app = FastAPI(title="Bellhaven CRM Sync Review App", version="1.0.0")
    app.state.db = db or SyncDB()
    app.state.client = client

    def get_db() -> SyncDB:
        return app.state.db

    def get_client() -> CRMClient:
        if app.state.client is None:
            app.state.client = CRMClient()
        return app.state.client

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request) -> HTMLResponse:
        return templates.TemplateResponse(request, "index.html", {})

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/summary")
    def api_summary() -> dict[str, Any]:
        return get_db().get_summary()

    @app.get("/api/proposals")
    def api_proposals(status: str | None = None, category: str | None = None) -> list[dict[str, Any]]:
        return get_db().list_proposals(status=status, category=category)

    @app.get("/api/confident-matches")
    def api_confident_matches() -> list[dict[str, Any]]:
        return get_db().list_confident_matches()

    @app.post("/api/sync")
    def api_run_sync() -> dict[str, Any]:
        return run_sync(db=get_db(), client=get_client())

    @app.post("/api/proposals/{proposal_id}/approve")
    def api_approve(proposal_id: int, body: DecisionBody | None = None) -> dict[str, Any]:
        db_inst = get_db()
        proposal = db_inst.get_proposal(proposal_id)
        if not proposal:
            raise HTTPException(status_code=404, detail="Proposal not found")
        if proposal["status"] != "pending":
            raise HTTPException(status_code=409, detail=f"Proposal already {proposal['status']}")

        results = execute_proposal_actions(proposal["actions"], get_client())
        note = body.note if body else ""
        db_inst.mark_approved(proposal_id, results, decision_note=note)
        return {"status": "approved", "proposal_id": proposal_id, "results": results}

    @app.post("/api/proposals/{proposal_id}/reject")
    def api_reject(proposal_id: int, body: DecisionBody | None = None) -> dict[str, Any]:
        db_inst = get_db()
        proposal = db_inst.get_proposal(proposal_id)
        if not proposal:
            raise HTTPException(status_code=404, detail="Proposal not found")
        if proposal["status"] != "pending":
            raise HTTPException(status_code=409, detail=f"Proposal already {proposal['status']}")

        note = body.note if body else ""
        db_inst.mark_rejected(proposal_id, decision_note=note)
        return {"status": "rejected", "proposal_id": proposal_id}

    return app


app = create_app()
