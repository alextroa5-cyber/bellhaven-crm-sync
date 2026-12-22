"""HTTP client for the Bellhaven CRM Sandbox API."""

from __future__ import annotations

import os
from typing import Any

import httpx
from dotenv import load_dotenv

load_dotenv()


class CRMClient:
    """Thin, explicit REST client for the CRM API.

    Reads use GET; writes (create_account, update_account) are only invoked
    when a human reviewer explicitly approves a proposal.
    """

    def __init__(
        self,
        api_base: str | None = None,
        token: str | None = None,
        timeout: float = 20.0,
    ) -> None:
        self.api_base = (
            api_base
            or os.getenv(
                "CRM_API_BASE",
                "https://analyst-assessment-production.up.railway.app/api/v1",
            )
        ).rstrip("/")
        self.token = token or os.getenv("BELLHAVEN_API_TOKEN", "")
        if not self.token:
            raise ValueError(
                "BELLHAVEN_API_TOKEN is not set. Add it to .env before calling the CRM API."
            )
        self.timeout = timeout

    @property
    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def get_me(self) -> dict[str, Any]:
        with httpx.Client(timeout=self.timeout, headers=self._headers) as client:
            resp = client.get(f"{self.api_base}/me")
            resp.raise_for_status()
            return resp.json()

    def list_accounts(self, page_size: int = 50) -> list[dict[str, Any]]:
        """Fetch all CRM accounts across all pages."""
        accounts: list[dict[str, Any]] = []
        page = 1
        with httpx.Client(timeout=self.timeout, headers=self._headers) as client:
            while True:
                resp = client.get(
                    f"{self.api_base}/accounts",
                    params={"page": page, "page_size": page_size},
                )
                resp.raise_for_status()
                body = resp.json()
                batch = body.get("data", [])
                accounts.extend(batch)
                total = body.get("total", len(accounts))
                if not batch or len(accounts) >= total:
                    break
                page += 1
        return accounts

    def get_account(self, account_id: str) -> dict[str, Any]:
        with httpx.Client(timeout=self.timeout, headers=self._headers) as client:
            resp = client.get(f"{self.api_base}/accounts/{account_id}")
            resp.raise_for_status()
            return resp.json()

    def list_contacts(self, page_size: int = 50) -> list[dict[str, Any]]:
        """Fetch all CRM contacts across all pages."""
        contacts: list[dict[str, Any]] = []
        page = 1
        with httpx.Client(timeout=self.timeout, headers=self._headers) as client:
            while True:
                resp = client.get(
                    f"{self.api_base}/contacts",
                    params={"page": page, "page_size": page_size},
                )
                resp.raise_for_status()
                body = resp.json()
                batch = body.get("data", [])
                contacts.extend(batch)
                total = body.get("total", len(contacts))
                if not batch or len(contacts) >= total:
                    break
                page += 1
        return contacts

    def create_account(self, payload: dict[str, Any]) -> dict[str, Any]:
        """POST /api/v1/accounts — creates a new CRM account."""
        with httpx.Client(timeout=self.timeout, headers=self._headers) as client:
            resp = client.post(f"{self.api_base}/accounts", json=payload)
            resp.raise_for_status()
            return resp.json()

    def update_account(self, account_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """PATCH /api/v1/accounts/{account_id} — updates an existing CRM account."""
        with httpx.Client(timeout=self.timeout, headers=self._headers) as client:
            resp = client.patch(f"{self.api_base}/accounts/{account_id}", json=payload)
            resp.raise_for_status()
            return resp.json()
