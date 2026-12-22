"""SQLite persistence and idempotency layer for the review queue and audit log."""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from typing import Any

from dotenv import load_dotenv

from matcher import MatchReport

load_dotenv()

DEFAULT_DB_PATH = os.getenv("DB_PATH", "sync_state.db")


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class SyncDB:
    def __init__(self, db_path: str = DEFAULT_DB_PATH) -> None:
        self.db_path = db_path
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS sync_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ran_at TEXT NOT NULL,
                    website_count INTEGER NOT NULL,
                    crm_account_count INTEGER NOT NULL,
                    confident_matches_count INTEGER NOT NULL,
                    new_proposals INTEGER NOT NULL,
                    refreshed_pending INTEGER NOT NULL,
                    skipped_decided INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS proposals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    proposal_key TEXT NOT NULL UNIQUE,
                    category TEXT NOT NULL,
                    title TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    sop_warning TEXT NOT NULL DEFAULT '',
                    website_data_json TEXT,
                    crm_data_json TEXT,
                    evidence_json TEXT NOT NULL,
                    actions_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    decision_note TEXT NOT NULL DEFAULT '',
                    decided_at TEXT,
                    execution_result_json TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS confident_matches (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    website_name TEXT NOT NULL,
                    website_url TEXT NOT NULL,
                    website_address TEXT NOT NULL,
                    crm_account_id TEXT NOT NULL,
                    crm_name TEXT NOT NULL,
                    crm_address TEXT NOT NULL,
                    note TEXT NOT NULL DEFAULT ''
                );
                """
            )

    def save_match_report(self, report: MatchReport) -> dict[str, int]:
        """Idempotently upsert proposals from a MatchReport.

        Guarantees:
        - Proposals already 'approved' or 'rejected' are NEVER re-proposed or reset.
        - Existing 'pending' proposals are refreshed in place.
        - Brand-new proposals are inserted as 'pending'.
        """
        now = _utc_now()
        new_count = 0
        refreshed_count = 0
        skipped_decided = 0

        with self._connect() as conn:
            for p in report.proposals:
                existing = conn.execute(
                    "SELECT id, status FROM proposals WHERE proposal_key = ?",
                    (p.proposal_key,),
                ).fetchone()

                if existing is not None:
                    if existing["status"] in ("approved", "rejected"):
                        skipped_decided += 1
                        continue
                    conn.execute(
                        """
                        UPDATE proposals
                        SET category = ?, title = ?, summary = ?, sop_warning = ?,
                            website_data_json = ?, crm_data_json = ?,
                            evidence_json = ?, actions_json = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            p.category,
                            p.title,
                            p.summary,
                            p.sop_warning,
                            json.dumps(p.website_data) if p.website_data is not None else None,
                            json.dumps(p.crm_data) if p.crm_data is not None else None,
                            json.dumps(p.evidence),
                            json.dumps([a.to_dict() for a in p.actions]),
                            now,
                            existing["id"],
                        ),
                    )
                    refreshed_count += 1
                else:
                    conn.execute(
                        """
                        INSERT INTO proposals (
                            proposal_key, category, title, summary, sop_warning,
                            website_data_json, crm_data_json, evidence_json, actions_json,
                            status, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                        """,
                        (
                            p.proposal_key,
                            p.category,
                            p.title,
                            p.summary,
                            p.sop_warning,
                            json.dumps(p.website_data) if p.website_data is not None else None,
                            json.dumps(p.crm_data) if p.crm_data is not None else None,
                            json.dumps(p.evidence),
                            json.dumps([a.to_dict() for a in p.actions]),
                            now,
                            now,
                        ),
                    )
                    new_count += 1

            conn.execute("DELETE FROM confident_matches")
            for cm in report.confident_matches:
                conn.execute(
                    """
                    INSERT INTO confident_matches (
                        website_name, website_url, website_address,
                        crm_account_id, crm_name, crm_address, note
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        cm.website_name,
                        cm.website_url,
                        cm.website_address,
                        cm.crm_account_id,
                        cm.crm_name,
                        cm.crm_address,
                        cm.note,
                    ),
                )

            conn.execute(
                """
                INSERT INTO sync_runs (
                    ran_at, website_count, crm_account_count, confident_matches_count,
                    new_proposals, refreshed_pending, skipped_decided
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    now,
                    report.website_count,
                    report.crm_account_count,
                    len(report.confident_matches),
                    new_count,
                    refreshed_count,
                    skipped_decided,
                ),
            )

        return {
            "new_proposals": new_count,
            "refreshed_pending": refreshed_count,
            "skipped_decided": skipped_decided,
            "confident_matches": len(report.confident_matches),
        }

    def _hydrate_proposal(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "proposal_key": row["proposal_key"],
            "category": row["category"],
            "title": row["title"],
            "summary": row["summary"],
            "sop_warning": row["sop_warning"],
            "website_data": json.loads(row["website_data_json"]) if row["website_data_json"] else None,
            "crm_data": json.loads(row["crm_data_json"]) if row["crm_data_json"] else None,
            "evidence": json.loads(row["evidence_json"]),
            "actions": json.loads(row["actions_json"]),
            "status": row["status"],
            "decision_note": row["decision_note"],
            "decided_at": row["decided_at"],
            "execution_result": json.loads(row["execution_result_json"]) if row["execution_result_json"] else None,
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def list_proposals(self, status: str | None = None, category: str | None = None) -> list[dict[str, Any]]:
        query = "SELECT * FROM proposals WHERE 1=1"
        params: list[Any] = []
        if status:
            query += " AND status = ?"
            params.append(status)
        if category:
            query += " AND category = ?"
            params.append(category)
        query += " ORDER BY CASE category WHEN 'chow_split' THEN 1 WHEN 'divestiture_chow' THEN 2 WHEN 'reparent' THEN 3 WHEN 'duplicate' THEN 4 WHEN 'update_account' THEN 5 WHEN 'create_account' THEN 6 ELSE 7 END, id ASC"
        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
        return [self._hydrate_proposal(r) for r in rows]

    def get_proposal(self, proposal_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM proposals WHERE id = ?", (proposal_id,)).fetchone()
        return self._hydrate_proposal(row) if row else None

    def mark_approved(self, proposal_id: int, execution_result: list[dict[str, Any]], decision_note: str = "") -> None:
        now = _utc_now()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE proposals
                SET status = 'approved', decision_note = ?, decided_at = ?,
                    execution_result_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (decision_note, now, json.dumps(execution_result), now, proposal_id),
            )

    def mark_rejected(self, proposal_id: int, decision_note: str = "") -> None:
        now = _utc_now()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE proposals
                SET status = 'rejected', decision_note = ?, decided_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (decision_note, now, now, proposal_id),
            )

    def list_confident_matches(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM confident_matches ORDER BY website_name ASC").fetchall()
        return [dict(r) for r in rows]

    def get_summary(self) -> dict[str, Any]:
        with self._connect() as conn:
            counts = dict(
                conn.execute("SELECT status, COUNT(*) FROM proposals GROUP BY status").fetchall()
            )
            by_cat = dict(
                conn.execute(
                    "SELECT category, COUNT(*) FROM proposals WHERE status = 'pending' GROUP BY category"
                ).fetchall()
            )
            last_run = conn.execute("SELECT * FROM sync_runs ORDER BY id DESC LIMIT 1").fetchone()
            confident_count = conn.execute("SELECT COUNT(*) FROM confident_matches").fetchone()[0]

        return {
            "pending": counts.get("pending", 0),
            "approved": counts.get("approved", 0),
            "rejected": counts.get("rejected", 0),
            "confident_matches": confident_count,
            "pending_by_category": by_cat,
            "last_run": dict(last_run) if last_run else None,
        }
