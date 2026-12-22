"""Deterministic matching, CHOW SOP, duplicate detection, and proposal engine."""

from __future__ import annotations

import difflib
import re
from dataclasses import asdict, dataclass, field
from typing import Any

from scraper import WebsiteLocation

# Street normalization lookup tables
_DIR_MAP = {
    "northwest": "nw",
    "northeast": "ne",
    "southwest": "sw",
    "southeast": "se",
    "north": "n",
    "south": "s",
    "east": "e",
    "west": "w",
}

_SUFFIX_MAP = {
    "street": "st",
    "avenue": "ave",
    "road": "rd",
    "drive": "dr",
    "lane": "ln",
    "boulevard": "blvd",
    "pike": "pk",
    "court": "ct",
    "place": "pl",
    "parkway": "pkwy",
    "circle": "cir",
    "terrace": "ter",
    "trail": "trl",
    "highway": "hwy",
    "saint": "st",
}


def normalize_street(street: str) -> str:
    """Normalize a US street address for deterministic comparison."""
    s = (street or "").lower().strip()
    s = re.sub(r"[.,#]", " ", s)
    # Remove suite / unit / apt suffixes
    s = re.sub(r"\b(?:suite|ste|unit|apt|bldg|building)\s*[a-z0-9-]+\b", " ", s)
    tokens = s.split()
    normalized: list[str] = []
    for tok in tokens:
        if tok in _DIR_MAP:
            normalized.append(_DIR_MAP[tok])
        elif tok in _SUFFIX_MAP:
            normalized.append(_SUFFIX_MAP[tok])
        else:
            normalized.append(tok)
    return " ".join(normalized)


def is_po_box(street: str) -> bool:
    return bool(re.search(r"\bp\.?\s*o\.?\s*box\b", street or "", flags=re.IGNORECASE))


def normalize_city(city: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\s]", "", (city or "").lower())).strip()


def normalize_phone(phone: str) -> str:
    digits = re.sub(r"\D", "", phone or "")
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    return digits


def normalize_name(name: str) -> str:
    s = (name or "").lower().strip()
    s = s.replace("&", " and ")
    s = re.sub(r"\brehab\b", "rehabilitation", s)
    s = re.sub(r"\bcentre\b", "center", s)
    s = re.sub(r"\bhealth\s+care\b", "healthcare", s)
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    s = re.sub(r"^the\s+", "", s)
    return re.sub(r"\s+", " ", s).strip()


def name_similarity(a: str, b: str) -> float:
    na, nb = normalize_name(a), normalize_name(b)
    if not na or not nb:
        return 0.0
    return difflib.SequenceMatcher(None, na, nb).ratio()


def is_major_rename(crm_name: str, web_name: str) -> bool:
    """Return True if the CRM name is genuinely outdated rather than a minor stylistic variation."""
    na, nb = normalize_name(crm_name), normalize_name(web_name)
    if na == nb:
        return False
    # If website name has "bellhaven" and CRM name doesn't, it's definitely a rebrand/rename
    if "bellhaven" in nb and "bellhaven" not in na:
        return True
    # Check token Jaccard excluding trivial prepositions
    stop = {"of", "at", "the", "and", "in"}
    ta = set(na.split()) - stop
    tb = set(nb.split()) - stop
    jaccard = len(ta & tb) / max(len(ta | tb), 1)
    ratio = difflib.SequenceMatcher(None, na, nb).ratio()
    return jaccard < 0.75 and ratio < 0.85


@dataclass
class ProposedAction:
    method: str  # "POST" or "PATCH"
    endpoint: str  # e.g. "/accounts" or "/accounts/{id}"
    payload: dict[str, Any]
    description: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Proposal:
    proposal_key: str
    category: str  # chow_split | divestiture_chow | reparent | duplicate | create_account | update_account | missing_from_website
    title: str
    summary: str
    website_data: dict[str, Any] | None
    crm_data: dict[str, Any] | None
    evidence: list[str]
    actions: list[ProposedAction]
    sop_warning: str = ""

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["actions"] = [a.to_dict() for a in self.actions]
        return d


@dataclass
class ConfidentMatch:
    website_name: str
    website_url: str
    website_address: str
    crm_account_id: str
    crm_name: str
    crm_address: str
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class MatchReport:
    bellhaven_parent_id: str
    bellhaven_parent_name: str
    website_count: int
    crm_account_count: int
    confident_matches: list[ConfidentMatch] = field(default_factory=list)
    proposals: list[Proposal] = field(default_factory=list)


def find_bellhaven_parent(accounts: list[dict[str, Any]]) -> dict[str, Any]:
    """Locate the Bellhaven Senior Living parent account."""
    for acc in accounts:
        if (
            not acc.get("parent_id")
            and "bellhaven" in (acc.get("name") or "").lower()
            and "parent" in (acc.get("name") or "").lower()
        ):
            return acc
    raise ValueError("Could not find Bellhaven Senior Living (Parent Account) in CRM.")


def _contacts_by_account(contacts: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for c in contacts:
        aid = c.get("account_id")
        if aid:
            grouped.setdefault(aid, []).append(c)
    return grouped


def _pick_survivor(
    candidates: list[dict[str, Any]],
    loc: WebsiteLocation,
    bellhaven_parent_id: str,
    contacts_map: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    """Rank duplicate CRM accounts at the same address and pick the best surviving record."""
    loc_phone = normalize_phone(loc.phone)
    loc_admin = (loc.administrator or "").strip().lower()

    def score(acc: dict[str, Any]) -> tuple:
        aid = acc["account_id"]
        acc_contacts = contacts_map.get(aid, [])
        is_bellhaven = 1 if acc.get("parent_id") == bellhaven_parent_id else 0
        is_active = 1 if acc.get("status") == "Active" else 0
        has_ar = 1 if (acc.get("outstanding_ar") or 0) > 0 else 0
        rev = float(acc.get("lifetime_revenue") or 0)
        admin_match = 1 if (
            loc_admin and any((c.get("name") or "").strip().lower() == loc_admin for c in acc_contacts)
        ) else 0
        phone_match = 1 if (loc_phone and normalize_phone(acc.get("phone") or "") == loc_phone) else 0
        contact_count = len(acc_contacts)
        sim = round(name_similarity(acc.get("name") or "", loc.name), 4)
        no_competing_parent = 1 if not acc.get("parent_id") else 0
        return (
            is_bellhaven,
            is_active,
            has_ar,
            rev,
            admin_match,
            phone_match,
            contact_count,
            sim,
            no_competing_parent,
            aid,
        )

    return max(candidates, key=score)


def _find_decoy_accounts(
    loc: WebsiteLocation,
    accounts: list[dict[str, Any]],
    exclude_ids: set[str],
) -> list[dict[str, Any]]:
    """Find near-miss/decoy CRM accounts (same name in another state, or same city + shared name token)
    so we can document why we deliberately did NOT match them."""
    decoys: list[dict[str, Any]] = []
    loc_norm_name = normalize_name(loc.name)
    loc_city = normalize_city(loc.city)
    stop = {"bellhaven", "senior", "living", "care", "center", "of", "at", "the", "and"}
    loc_tokens = set(loc_norm_name.split()) - stop

    for acc in accounts:
        if acc["account_id"] in exclude_ids or not acc.get("billing_street"):
            continue
        acc_norm_name = normalize_name(acc.get("name") or "")
        acc_city = normalize_city(acc.get("billing_city") or "")
        acc_tokens = set(acc_norm_name.split()) - stop
        same_exact_name = acc_norm_name == loc_norm_name
        same_city_overlap = (
            acc_city == loc_city
            and (acc.get("billing_state") or "").upper() == loc.state.upper()
            and len(loc_tokens & acc_tokens) >= 1
        )
        if same_exact_name or same_city_overlap:
            decoys.append(acc)
    return decoys


def run_matching(
    locations: list[WebsiteLocation],
    accounts: list[dict[str, Any]],
    contacts: list[dict[str, Any]],
) -> MatchReport:
    """Compare scraped Bellhaven locations against all CRM accounts and generate proposals."""
    parent = find_bellhaven_parent(accounts)
    parent_id = parent["account_id"]
    parent_name = parent["name"]
    contacts_map = _contacts_by_account(contacts)

    facility_accounts = [a for a in accounts if a.get("account_id") != parent_id and a.get("billing_street")]

    report = MatchReport(
        bellhaven_parent_id=parent_id,
        bellhaven_parent_name=parent_name,
        website_count=len(locations),
        crm_account_count=len(accounts),
    )

    matched_account_ids: set[str] = set()

    for loc in locations:
        loc_ns = normalize_street(loc.street)
        loc_nc = normalize_city(loc.city)
        loc_st = loc.state.upper()
        loc_phone = normalize_phone(loc.phone)
        loc_admin = (loc.administrator or "").strip().lower()

        # Tier 1: Exact normalized street + city + state
        tier1 = [
            a for a in facility_accounts
            if normalize_street(a.get("billing_street") or "") == loc_ns
            and normalize_city(a.get("billing_city") or "") == loc_nc
            and (a.get("billing_state") or "").upper() == loc_st
        ]

        # Tier 2: PO Box / missing street fallback
        tier2: list[dict[str, Any]] = []
        if not tier1:
            for a in facility_accounts:
                if (
                    normalize_city(a.get("billing_city") or "") == loc_nc
                    and (a.get("billing_state") or "").upper() == loc_st
                    and is_po_box(a.get("billing_street") or "")
                ):
                    sim = name_similarity(a.get("name") or "", loc.name)
                    ph_ok = bool(loc_phone and normalize_phone(a.get("phone") or "") == loc_phone)
                    acc_contacts = contacts_map.get(a["account_id"], [])
                    adm_ok = bool(
                        loc_admin and any((c.get("name") or "").strip().lower() == loc_admin for c in acc_contacts)
                    )
                    if sim >= 0.80 and (ph_ok or adm_ok):
                        tier2.append(a)

        candidates = tier1 if tier1 else tier2

        # Case A: No CRM account found -> CREATE_ACCOUNT
        if not candidates:
            decoys = _find_decoy_accounts(loc, facility_accounts, exclude_ids=set())
            evidence = [
                f"Listed on Bellhaven website at {loc.street}, {loc.city}, {loc.state} {loc.zip} ({', '.join(loc.care_offerings)}).",
                "No CRM account matches this physical street address, city, and state.",
            ]
            for d in decoys:
                evidence.append(
                    f"Rejected decoy CRM account {d['account_id']} (\"{d['name']}\", parent: {d.get('parent_name') or 'None'}) "
                    f"at {d.get('billing_street')}, {d.get('billing_city')}, {d.get('billing_state')} {d.get('billing_zip')} "
                    "-- different address/location."
                )

            payload = {
                "name": loc.name,
                "parent_id": parent_id,
                "billing_street": loc.street,
                "billing_city": loc.city,
                "billing_state": loc.state,
                "billing_zip": loc.zip,
                "care_type": loc.crm_care_type,
                "phone": loc.phone,
                "status": "Active",
                "note": f"Created from Bellhaven website sync ({loc.url}).",
            }
            report.proposals.append(
                Proposal(
                    proposal_key=f"create_account:{loc.slug}",
                    category="create_account",
                    title=f"Create new account: {loc.name}",
                    summary=f"Website location in {loc.city}, {loc.state} has no matching CRM account.",
                    website_data=loc.to_dict(),
                    crm_data=None,
                    evidence=evidence,
                    actions=[
                        ProposedAction(
                            method="POST",
                            endpoint="/accounts",
                            payload=payload,
                            description=f"Create '{loc.name}' under Bellhaven Senior Living.",
                        )
                    ],
                )
            )
            continue

        for c in candidates:
            matched_account_ids.add(c["account_id"])

        # Case B: Multiple CRM accounts at same address -> pick survivor & propose DUPLICATE for losers
        survivor = _pick_survivor(candidates, loc, parent_id, contacts_map)
        losers = [c for c in candidates if c["account_id"] != survivor["account_id"]]

        for loser in losers:
            if loser.get("duplicate_of_account") == survivor["account_id"] and loser.get("status") == "Inactive":
                continue
            if loser.get("chow_current_account"):
                continue

            loser_contacts = contacts_map.get(loser["account_id"], [])
            surv_contacts = contacts_map.get(survivor["account_id"], [])
            evidence = [
                f"Exact normalized address match with website location {loc.name}: {loc.street}, {loc.city}, {loc.state} {loc.zip}.",
                f"Surviving account: {survivor['account_id']} (\"{survivor['name']}\", parent: {survivor.get('parent_name') or 'None'}, "
                f"rev=${survivor.get('lifetime_revenue', 0):,.0f}, AR=${survivor.get('outstanding_ar', 0):,.0f}, "
                f"contacts: {len(surv_contacts)}).",
                f"Losing duplicate: {loser['account_id']} (\"{loser['name']}\", parent: {loser.get('parent_name') or 'None'}, "
                f"rev=${loser.get('lifetime_revenue', 0):,.0f}, AR=${loser.get('outstanding_ar', 0):,.0f}, "
                f"contacts: {len(loser_contacts)}).",
            ]
            if loser_contacts:
                names = ", ".join(f"{c['name']} ({c.get('title', '')})" for c in loser_contacts)
                evidence.append(f"Note: Losing duplicate has contact(s): {names} -- consider reassigning to survivor if needed.")

            note_text = (
                f"Marked Inactive as duplicate of {survivor['account_id']} ({survivor['name']}) "
                f"at {loc.street}, {loc.city}, {loc.state}."
            )
            if loser_contacts:
                names = ", ".join(c["name"] for c in loser_contacts)
                note_text += f" Existing contact(s) on this record: {names}."

            report.proposals.append(
                Proposal(
                    proposal_key=f"duplicate:{loser['account_id']}->{survivor['account_id']}",
                    category="duplicate",
                    title=f"Mark duplicate Inactive: {loser['name']} -> {survivor['name']}",
                    summary=f"Duplicate CRM account at {loc.street}, {loc.city}, {loc.state}.",
                    website_data=loc.to_dict(),
                    crm_data={**loser, "contacts": loser_contacts},
                    evidence=evidence,
                    actions=[
                        ProposedAction(
                            method="PATCH",
                            endpoint=f"/accounts/{loser['account_id']}",
                            payload={
                                "duplicate_of_account": survivor["account_id"],
                                "status": "Inactive",
                                "note": note_text,
                            },
                            description=f"Link {loser['account_id']} as duplicate of {survivor['account_id']} and set Inactive.",
                        )
                    ],
                )
            )

        # Evaluate surviving account against website location
        surv_contacts = contacts_map.get(survivor["account_id"], [])
        rev = float(survivor.get("lifetime_revenue") or 0)
        ar = float(survivor.get("outstanding_ar") or 0)
        wrong_parent = survivor.get("parent_id") != parent_id

        # Case C: Wrong parent -> check CHOW SOP
        if wrong_parent:
            if rev > 0 and ar > 0:
                new_payload = {
                    "name": loc.name,
                    "parent_id": parent_id,
                    "billing_street": loc.street,
                    "billing_city": loc.city,
                    "billing_state": loc.state,
                    "billing_zip": loc.zip,
                    "care_type": loc.crm_care_type,
                    "phone": loc.phone,
                    "status": "Active",
                    "note": (
                        f"Created under Bellhaven Senior Living per CHOW SOP. "
                        f"Prior account {survivor['account_id']} preserved under {survivor.get('parent_name') or 'previous parent'} "
                        f"due to lifetime_revenue=${rev:,.0f} and outstanding_ar=${ar:,.0f}."
                    ),
                }
                old_patch_payload = {
                    "chow_current_account": "$CREATED_ACCOUNT_ID",
                    "note": (
                        f"CHOW SOP: Facility now operated by Bellhaven Senior Living. "
                        f"Preserved under original parent ({survivor.get('parent_name') or 'None'}) because "
                        f"lifetime_revenue=${rev:,.0f} and outstanding_ar=${ar:,.0f} (> $0). "
                        f"Current active account: $CREATED_ACCOUNT_ID."
                    ),
                }
                report.proposals.append(
                    Proposal(
                        proposal_key=f"chow_split:{survivor['account_id']}",
                        category="chow_split",
                        title=f"CHOW Split: {loc.name} (preserve {survivor['account_id']})",
                        summary=(
                            f"Currently under {survivor.get('parent_name') or 'No Parent'} with "
                            f"revenue=${rev:,.0f} & AR=${ar:,.0f}. Must preserve old account and create new one under Bellhaven."
                        ),
                        website_data=loc.to_dict(),
                        crm_data={**survivor, "contacts": surv_contacts},
                        evidence=[
                            f"Address match: {loc.street}, {loc.city}, {loc.state} {loc.zip}.",
                            f"Current parent is '{survivor.get('parent_name') or 'None'}' ({survivor.get('parent_id') or 'empty'}), not Bellhaven.",
                            f"Billing check: lifetime_revenue=${rev:,.0f} (> $0) AND outstanding_ar=${ar:,.0f} (> $0).",
                            "CHOW SOP triggered: Do NOT modify parent_id on the old account. Create a new account under Bellhaven and set chow_current_account on the old account to the new account's ID.",
                        ],
                        actions=[
                            ProposedAction(
                                method="POST",
                                endpoint="/accounts",
                                payload=new_payload,
                                description=f"Step 1: Create new '{loc.name}' account under Bellhaven Senior Living.",
                            ),
                            ProposedAction(
                                method="PATCH",
                                endpoint=f"/accounts/{survivor['account_id']}",
                                payload=old_patch_payload,
                                description=f"Step 2: Set chow_current_account on old account {survivor['account_id']} to the newly created account ID (leaving parent_id unchanged).",
                            ),
                        ],
                        sop_warning=f"CHOW SOP REQUIRED: lifetime_revenue=${rev:,.0f} and outstanding_ar=${ar:,.0f} (> $0). Old parent_id will NOT be changed.",
                    )
                )
            else:
                patch_payload: dict[str, Any] = {"parent_id": parent_id}
                changes = [f"parent_id: '{survivor.get('parent_id') or '(none)'}' -> '{parent_id}' (Bellhaven Senior Living)"]
                if is_major_rename(survivor.get("name") or "", loc.name):
                    patch_payload["name"] = loc.name
                    changes.append(f"name: '{survivor['name']}' -> '{loc.name}'")
                if survivor.get("billing_street") != loc.street and is_po_box(survivor.get("billing_street") or ""):
                    patch_payload["billing_street"] = loc.street
                    changes.append(f"billing_street: '{survivor['billing_street']}' -> '{loc.street}'")
                patch_payload["note"] = (
                    f"Re-parented to Bellhaven Senior Living from {survivor.get('parent_name') or 'No Parent'} "
                    f"(direct re-parent eligible: lifetime_revenue=${rev:,.0f}, outstanding_ar=${ar:,.0f})."
                )
                evidence = [
                    f"Address match: {loc.street}, {loc.city}, {loc.state} {loc.zip}.",
                    f"Current parent is '{survivor.get('parent_name') or 'None'}' ({survivor.get('parent_id') or 'empty'}).",
                    f"Billing check: lifetime_revenue=${rev:,.0f}, outstanding_ar=${ar:,.0f} -> outstanding AR is $0, so direct re-parenting is permitted by CHOW SOP.",
                ]
                if len(candidates) > 1:
                    evidence.append(
                        f"Selected as surviving record among {len(candidates)} duplicate CRM accounts at this address."
                    )
                report.proposals.append(
                    Proposal(
                        proposal_key=f"reparent:{survivor['account_id']}",
                        category="reparent",
                        title=f"Re-parent to Bellhaven: {loc.name}",
                        summary=f"Move {survivor['account_id']} from {survivor.get('parent_name') or 'No Parent'} to Bellhaven ({'; '.join(changes)}).",
                        website_data=loc.to_dict(),
                        crm_data={**survivor, "contacts": surv_contacts},
                        evidence=evidence,
                        actions=[
                            ProposedAction(
                                method="PATCH",
                                endpoint=f"/accounts/{survivor['account_id']}",
                                payload=patch_payload,
                                description=f"Update {survivor['account_id']}: {', '.join(changes)}.",
                            )
                        ],
                    )
                )
            continue

        # Case D: Already under Bellhaven -> check for major rename, PO Box street, or wrong ZIP
        patch_fields: dict[str, Any] = {}
        reasons: list[str] = []

        if is_major_rename(survivor.get("name") or "", loc.name):
            patch_fields["name"] = loc.name
            reasons.append(f"Outdated facility name in CRM: \"{survivor['name']}\" -> \"{loc.name}\".")

        if is_po_box(survivor.get("billing_street") or ""):
            patch_fields["billing_street"] = loc.street
            reasons.append(f"CRM has PO Box (\"{survivor['billing_street']}\") instead of physical street address \"{loc.street}\".")

        crm_zip = (survivor.get("billing_zip") or "").strip()
        if loc.zip and crm_zip and crm_zip != loc.zip:
            patch_fields["billing_zip"] = loc.zip
            reasons.append(f"ZIP code mismatch/typo in CRM: \"{crm_zip}\" -> \"{loc.zip}\".")

        if patch_fields:
            patch_fields["note"] = "Updated from Bellhaven website sync: " + " ".join(reasons)
            evidence = [
                f"Matched under Bellhaven Senior Living ({survivor['account_id']}).",
                *reasons,
            ]
            if tier2:
                evidence.append(
                    f"Matched via city/state + name + phone/administrator verification (Admin: {loc.administrator}, Phone: {loc.phone})."
                )
            report.proposals.append(
                Proposal(
                    proposal_key=f"update_account:{survivor['account_id']}:{','.join(sorted(patch_fields.keys()))}",
                    category="update_account",
                    title=f"Update fields: {loc.name}",
                    summary=" ".join(reasons),
                    website_data=loc.to_dict(),
                    crm_data={**survivor, "contacts": surv_contacts},
                    evidence=evidence,
                    actions=[
                        ProposedAction(
                            method="PATCH",
                            endpoint=f"/accounts/{survivor['account_id']}",
                            payload=patch_fields,
                            description=f"Patch {', '.join(k for k in patch_fields if k != 'note')} on {survivor['account_id']}.",
                        )
                    ],
                )
            )
        else:
            minor_note = ""
            if (survivor.get("name") or "").strip() != loc.name:
                minor_note = f"Minor stylistic name difference: CRM '{survivor['name']}' vs Web '{loc.name}'."
            elif normalize_street(survivor.get("billing_street") or "") == loc_ns and survivor.get("billing_street") != loc.street:
                minor_note = f"Address abbreviation match: CRM '{survivor['billing_street']}' vs Web '{loc.street}'."
            report.confident_matches.append(
                ConfidentMatch(
                    website_name=loc.name,
                    website_url=loc.url,
                    website_address=f"{loc.street}, {loc.city}, {loc.state} {loc.zip}",
                    crm_account_id=survivor["account_id"],
                    crm_name=survivor["name"],
                    crm_address=f"{survivor.get('billing_street')}, {survivor.get('billing_city')}, {survivor.get('billing_state')} {survivor.get('billing_zip')}",
                    note=minor_note,
                )
            )

    # Case E: CRM accounts under Bellhaven that no longer appear on the website
    bellhaven_children = [a for a in facility_accounts if a.get("parent_id") == parent_id]
    for acc in bellhaven_children:
        if acc["account_id"] in matched_account_ids:
            continue
        if acc.get("status") == "Inactive":
            continue

        acc_ns = normalize_street(acc.get("billing_street") or "")
        acc_nc = normalize_city(acc.get("billing_city") or "")
        acc_st = (acc.get("billing_state") or "").upper()
        rev = float(acc.get("lifetime_revenue") or 0)
        ar = float(acc.get("outstanding_ar") or 0)
        acc_contacts = contacts_map.get(acc["account_id"], [])

        new_owner_matches = [
            other for other in facility_accounts
            if other["account_id"] != acc["account_id"]
            and other.get("parent_id") != parent_id
            and other.get("status") == "Active"
            and normalize_street(other.get("billing_street") or "") == acc_ns
            and normalize_city(other.get("billing_city") or "") == acc_nc
            and (other.get("billing_state") or "").upper() == acc_st
        ]

        if new_owner_matches:
            new_owner = new_owner_matches[0]
            if rev > 0 and ar > 0:
                if acc.get("chow_current_account") == new_owner["account_id"]:
                    continue
                report.proposals.append(
                    Proposal(
                        proposal_key=f"divestiture_chow:{acc['account_id']}->{new_owner['account_id']}",
                        category="divestiture_chow",
                        title=f"Divestiture CHOW: {acc['name']} -> {new_owner['name']}",
                        summary=(
                            f"No longer on Bellhaven website; active account '{new_owner['name']}' under "
                            f"{new_owner.get('parent_name') or 'another parent'} exists at the same address. "
                            f"Rev=${rev:,.0f}, AR=${ar:,.0f} -> preserve old account and link chow_current_account."
                        ),
                        website_data=None,
                        crm_data={**acc, "contacts": acc_contacts, "new_owner_account": new_owner},
                        evidence=[
                            f"Account {acc['account_id']} (\"{acc['name']}\") is under Bellhaven but no longer appears on the Bellhaven website.",
                            f"Active CRM account {new_owner['account_id']} (\"{new_owner['name']}\", parent: {new_owner.get('parent_name')}) exists at the exact same address: {acc['billing_street']}, {acc['billing_city']}, {acc['billing_state']} {acc['billing_zip']}.",
                            f"Billing check: lifetime_revenue=${rev:,.0f} (> $0) AND outstanding_ar=${ar:,.0f} (> $0).",
                            f"CHOW SOP: Preserve {acc['account_id']} under Bellhaven for billing/AR collection and set chow_current_account = '{new_owner['account_id']}'.",
                        ],
                        actions=[
                            ProposedAction(
                                method="PATCH",
                                endpoint=f"/accounts/{acc['account_id']}",
                                payload={
                                    "chow_current_account": new_owner["account_id"],
                                    "note": (
                                        f"Divested from Bellhaven Senior Living; facility now operates as "
                                        f"{new_owner['name']} ({new_owner['account_id']}) under {new_owner.get('parent_name')}. "
                                        f"Preserved under Bellhaven per CHOW SOP due to lifetime_revenue=${rev:,.0f} and outstanding_ar=${ar:,.0f}."
                                    ),
                                },
                                description=f"Set chow_current_account='{new_owner['account_id']}' on {acc['account_id']} (preserving parent_id for AR collection).",
                            )
                        ],
                        sop_warning=f"DIVESTITURE CHOW: lifetime_revenue=${rev:,.0f} and outstanding_ar=${ar:,.0f} (> $0). Preserving parent_id and linking chow_current_account to {new_owner['account_id']}.",
                    )
                )
            else:
                report.proposals.append(
                    Proposal(
                        proposal_key=f"missing_from_website:{acc['account_id']}",
                        category="missing_from_website",
                        title=f"Flag divested/missing account: {acc['name']}",
                        summary=f"No longer on Bellhaven website; {new_owner['name']} exists at same address.",
                        website_data=None,
                        crm_data={**acc, "contacts": acc_contacts, "new_owner_account": new_owner},
                        evidence=[
                            f"No longer on Bellhaven website; competing active account {new_owner['account_id']} exists at same address.",
                        ],
                        actions=[
                            ProposedAction(
                                method="PATCH",
                                endpoint=f"/accounts/{acc['account_id']}",
                                payload={
                                    "status": "Needs Review",
                                    "note": f"No longer listed on Bellhaven website; {new_owner['name']} ({new_owner['account_id']}) exists at same address.",
                                },
                                description=f"Mark {acc['account_id']} as Needs Review.",
                            )
                        ],
                    )
                )
        else:
            if acc.get("status") == "Needs Review":
                continue
            report.proposals.append(
                Proposal(
                    proposal_key=f"missing_from_website:{acc['account_id']}",
                    category="missing_from_website",
                    title=f"Missing from website: {acc['name']}",
                    summary=f"Under Bellhaven in CRM ({acc['billing_city']}, {acc['billing_state']}), but not listed on Bellhaven website.",
                    website_data=None,
                    crm_data={**acc, "contacts": acc_contacts},
                    evidence=[
                        f"Account {acc['account_id']} (\"{acc['name']}\") is Active under Bellhaven Senior Living at {acc['billing_street']}, {acc['billing_city']}, {acc['billing_state']} {acc['billing_zip']}.",
                        "Not found on the Bellhaven website directory or homepage.",
                        f"Billing check: lifetime_revenue=${rev:,.0f}, outstanding_ar=${ar:,.0f}. No competing CRM account found at this address.",
                        "Recommended action: Mark 'Needs Review' rather than 'Inactive' so Sales/Ops can verify whether the facility was sold, closed, or temporarily omitted from the website.",
                    ],
                    actions=[
                        ProposedAction(
                            method="PATCH",
                            endpoint=f"/accounts/{acc['account_id']}",
                            payload={
                                "status": "Needs Review",
                                "note": "No longer listed on Bellhaven Senior Living website as of sync. Marked Needs Review pending confirmation of closure or divestiture.",
                            },
                            description=f"Set status='Needs Review' on {acc['account_id']}.",
                        )
                    ],
                )
            )

    return report
