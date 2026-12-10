#!/usr/bin/env python3
"""Generate 10 declarative real-app PRISM-Desktop packs (1,000,000+ candidate configs).

Zero per-app code lives in the PRISM engine. This script emits deterministic
declarative JSON packs for 10 real open-source desktop & enterprise applications:
 1. libreoffice_calc      (Office / Spreadsheets)
 2. libreoffice_writer    (Office / Documents)
 3. thunderbird           (Communication / Email)
 4. gimp                  (Creative / Raster Image)
 5. inkscape              (Creative / Vector SVG)
 6. vscode                (Developer / IDE)
 7. nautilus_files        (OS / File Manager & Terminal)
 8. openemr_chromium      (Enterprise / EHR Web-Desktop)
 9. invoiceninja_chromium (Enterprise / Billing Web-Desktop)
10. nextcloud_chromium    (Enterprise / Files & Collaboration Web-Desktop)

Each pack defines 10 data profiles x 10 scenarios x 10 instances x 10 display/DPI
themes x 10 initial desktop states = 100,000 candidate configs per app
(1,000,000 total across 10 apps).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def _profiles(
    prefix: str,
    collection_name: str,
    scalar_key: str,
    row_builder: Any,
    *,
    base_scalar: int = 1000,
) -> list[dict[str, Any]]:
    users = [
        ("u01", "Maya Lin", "maya.lin@clinic-ops.org"),
        ("u02", "Devon Patel", "devon.patel@northstar.io"),
        ("u03", "Hannah Brooks", "hannah.brooks@civicworks.org"),
        ("u04", "Carlos Rivera", "carlos.rivera@meridian.co"),
        ("u05", "Nadia Okafor", "nadia.okafor@harborhealth.org"),
        ("u06", "Liam Chen", "liam.chen@atlaslabs.dev"),
        ("u07", "Sofia Rossi", "sofia.rossi@verbena.co"),
        ("u08", "Tariq Hassan", "tariq.hassan@cedarcorp.com"),
        ("u09", "Elena Novak", "elena.novak@oakridge.org"),
        ("u10", "Samira Ali", "samira.ali@summitops.io"),
    ]
    row_counts = [1, 3, 5, 8, 12, 18, 25, 35, 50, 60]
    profiles = []
    for idx, ((uid, name, email), n_rows) in enumerate(zip(users, row_counts), start=1):
        rows = [row_builder(idx, r) for r in range(1, n_rows + 1)]
        profiles.append(
            {
                "profile_id": f"{prefix}_p{idx:02d}",
                "user": {"id": uid, "name": name, "email": email},
                "scalars": {
                    scalar_key: base_scalar * idx,
                    "record_count": n_rows,
                    "exported_flag": "yes" if idx == 10 else "no",
                },
                "collections": {collection_name: rows},
                "seed_artifact": f"seeds/{prefix}/p{idx:02d}",
            }
        )
    return profiles


_TYPED_POOLS: dict[str, list[Any]] = {
    "dob": ["1984-03-14", "1991-09-22", "1977-11-05", "1968-01-19", "1995-06-30", "1982-12-08", "1974-04-27", "1989-07-11", "1993-02-03", "1965-10-16"],
    "phone": ["555-801-2201", "555-801-3302", "555-801-4403", "555-802-1104", "555-802-2205", "555-802-3306", "555-803-1407", "555-803-2508", "555-804-3609", "555-804-4710"],
    "bp": ["118/76", "124/80", "130/84", "114/72", "122/78", "128/82", "134/86", "116/74", "126/80", "132/84"],
    "color": ["yellow", "green", "blue", "orange", "purple", "cyan", "teal", "amber", "coral", "indigo"],
    "orient": ["landscape", "portrait"],
    "align": ["left", "center", "right"],
    "mode": ["RGB", "Grayscale", "Indexed"],
    "axis": ["horizontal", "vertical", "both"],
    "fmt": ["plain", "json", "csv", "text", "int", "md", "raw", "usd", "digits", "dashed"],
    "currency": ["USD", "CAD", "EUR", "GBP", "AUD", "CHF", "JPY", "NZD", "SEK", "NOK"],
    "grantee": ["audit@org.io", "finance@org.io", "legal@org.io", "ops@org.io", "security@org.io", "board@org.io", "hr@org.io", "billing@org.io", "compliance@org.io", "admin@org.io"],
    "dest": ["ops@company.org", "audit@company.org", "lead@company.org", "billing@company.org", "legal@company.org", "support@company.org", "care@company.org", "risk@company.org", "it@company.org", "exec@company.org"],
    "slot": ["09:00", "10:00", "11:00", "13:00", "14:30", "15:00", "16:00", "16:30", "17:00", "08:30"],
    "full_name": ["Jordan Alvarez", "Priya Nair", "Owen Gallagher", "Amina Diallo", "Kenji Sato", "Clara Kowalski", "Mateo Silva", "Freya Lindqvist", "Rohan Verma", "Tessa Gallagher"],
    "grp": ["GRP-4401", "GRP-7720", "GRP-9182", "GRP-2045", "GRP-5130", "GRP-6289", "GRP-8314", "GRP-3490", "GRP-1577", "GRP-9904"],
    "po": ["PO-901", "PO-902", "PO-903", "PO-904", "PO-905", "PO-906", "PO-907", "PO-908", "PO-909", "PO-910"],
    "allergy": ["Sulfa", "Latex", "Penicillin", "Aspirin", "Ibuprofen", "Codeine", "Peanuts", "Shellfish", "Iodine", "Amoxicillin"],
    "med": ["Lisinopril", "Metformin", "Atorvastatin", "Amlodipine", "Omeprazole", "Losartan", "Albuterol", "Gabapentin", "Hydrochlorothiazide", "Sertraline"],
    "dose": ["5mg", "10mg", "20mg", "25mg", "40mg", "50mg", "100mg", "250mg", "500mg", "1000mg"],
    "freq": ["weekly", "biweekly", "monthly", "quarterly", "semiannually", "annually"],
    "margin": ["0.5", "0.75", "1.0", "1.25", "1.5"],
}


def _expand_instances(base_instances: list[dict[str, Any]], target: int = 10) -> list[dict[str, Any]]:
    """Expand base instance specs to `target` domain-valid typed instances (zero suffix corruption)."""
    out = list(base_instances)
    idx = len(out) + 1
    while len(out) < target:
        src = base_instances[(idx - 1) % len(base_instances)]
        new_params: dict[str, Any] = {}
        for k, v in src["params"].items():
            if k in _TYPED_POOLS:
                pool = _TYPED_POOLS[k]
                new_params[k] = pool[(idx - 1) % len(pool)]
            elif isinstance(v, (int, float)) and not isinstance(v, bool):
                new_params[k] = v + (idx - len(base_instances)) * 5
            elif isinstance(v, str) and "." in v and len(v.split(".")[-1]) <= 4:
                stem, ext = v.rsplit(".", 1)
                new_params[k] = f"{stem}_r{idx}.{ext}"
            elif isinstance(v, str):
                # Keep enum-like short states valid by cycling base instances cleanly
                new_params[k] = base_instances[(idx - 1) % len(base_instances)]["params"][k]
            else:
                new_params[k] = v
        out.append({"instance_id": f"i{idx}", "params": new_params})
        idx += 1
    return out[:target]


def _make_scenarios(
    prefix: str,
    tags: list[str],
    specs: list[tuple[str, str, str, list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]],
) -> list[dict[str, Any]]:
    return [
        {
            "scenario_id": f"{prefix}_s{i:02d}_{slug}",
            "task_type": ttype,
            "instruction_template": tmpl,
            "constraints": constraints,
            "instances": _expand_instances(instances, target=10),
            "expected_effect": effect,
            "tags": tags,
        }
        for i, (slug, ttype, tmpl, constraints, instances, effect) in enumerate(specs, start=1)
    ]


def build_packs() -> dict[str, dict[str, Any]]:
    packs: dict[str, dict[str, Any]] = {}

    # 1. LibreOffice Calc
    packs["libreoffice_calc"] = {
        "app_id": "libreoffice_calc",
        "domain": "office_spreadsheet",
        "launch_cmd": ["libreoffice", "--calc", "--norestore"],
        "os_targets": ["linux_xvfb", "windows_lab", "macos_lab"],
        "data_profiles": _profiles(
            "calc",
            "invoices",
            "budget_cap",
            lambda p, r: {
                "id": f"INV-{p:02d}{r:03d}",
                "client": f"Client-{p}-{r % 5 + 1}",
                "status": "overdue" if r % 3 == 0 else "paid",
                "amount": 120 * r + 15 * p,
            },
            base_scalar=500,
        ),
        "scenarios": _make_scenarios(
            "calc",
            ["spreadsheet", "libreoffice"],
            [
                ("filter_overdue_export", "action", "Filter invoices for {{user:name}} with status overdue and export rows above ${{param:min_amt}} to {{param:out_file}}.", [{"kind": "data_volume", "collection": "invoices", "where": {"status": "overdue"}, "min_count": 2}, {"kind": "threshold", "field": "budget_cap", "param_ref": "min_amt"}], [{"instance_id": "i1", "params": {"min_amt": 600, "out_file": "overdue_q1.csv"}}, {"instance_id": "i2", "params": {"min_amt": 1500, "out_file": "overdue_q2.csv"}}, {"instance_id": "i3", "params": {"min_amt": 2500, "out_file": "overdue_q3.csv"}}], {"collection": "exports", "row_match": {"filename": "{{param:out_file}}"}}),
                ("update_middle_invoice_status", "action", "Locate invoice {{position:invoices:middle:id}} and mark its status as {{param:new_status}}, then save.", [{"kind": "entity_exists", "collection": "invoices", "min_count": 3}], [{"instance_id": "i1", "params": {"new_status": "approved"}}, {"instance_id": "i2", "params": {"new_status": "archived"}}, {"instance_id": "i3", "params": {"new_status": "paid"}}], {"collection": "invoices", "row_match": {"id": "{{position:invoices:middle:id}}", "status": "{{param:new_status}}"}}),
                ("sum_column_formula", "action", "Add a SUM formula for the amount column in sheet {{param:sheet}} and verify the total matches the ledger.", [{"kind": "entity_exists", "collection": "invoices", "min_count": 2}], [{"instance_id": "i1", "params": {"sheet": "Q1"}}, {"instance_id": "i2", "params": {"sheet": "Q2"}}, {"instance_id": "i3", "params": {"sheet": "Annual"}}], {"scalar_field": "exported_flag", "target_value": "yes"}),
                ("sort_desc_amount", "action", "Sort the invoices sheet by amount descending and highlight {{first:invoices:id}} in {{param:color}}.", [{"kind": "entity_exists", "collection": "invoices", "min_count": 3}], [{"instance_id": "i1", "params": {"color": "yellow"}}, {"instance_id": "i2", "params": {"color": "green"}}, {"instance_id": "i3", "params": {"color": "blue"}}], {"collection": "highlights", "row_match": {"id": "{{first:invoices:id}}", "color": "{{param:color}}"}}),
                ("pivot_by_client", "action", "Create a pivot table summarizing total amount by client on a new tab named {{param:tab}}.", [{"kind": "entity_exists", "collection": "invoices", "min_count": 5}], [{"instance_id": "i1", "params": {"tab": "ClientSummary"}}, {"instance_id": "i2", "params": {"tab": "RevPivot"}}, {"instance_id": "i3", "params": {"tab": "Rollup"}}], {"collection": "tabs", "row_match": {"name": "{{param:tab}}"}}),
                ("lookup_first_overdue", "ir", "Find the first overdue invoice ID ({{filter:invoices:status=overdue:id}}) and report its client name.", [{"kind": "data_volume", "collection": "invoices", "where": {"status": "overdue"}, "min_count": 1}], [{"instance_id": "i1", "params": {"fmt": "plain"}}, {"instance_id": "i2", "params": {"fmt": "json"}}, {"instance_id": "i3", "params": {"fmt": "csv"}}], {"collection": "answers", "row_match": {"invoice": "{{filter:invoices:status=overdue:id}}"}}),
                ("apply_tax_formula", "action", "Add a tax column computing {{param:rate}}% of amount for every row and save as {{param:out_file}}.", [{"kind": "entity_exists", "collection": "invoices", "min_count": 2}], [{"instance_id": "i1", "params": {"rate": 5, "out_file": "tax_5.xlsx"}}, {"instance_id": "i2", "params": {"rate": 8, "out_file": "tax_8.xlsx"}}, {"instance_id": "i3", "params": {"rate": 13, "out_file": "tax_13.xlsx"}}], {"collection": "exports", "row_match": {"filename": "{{param:out_file}}"}}),
                ("freeze_header_row", "action", "Freeze the top {{param:rows}} row(s) and set print orientation to {{param:orient}}.", [{"kind": "entity_exists", "collection": "invoices", "min_count": 1}], [{"instance_id": "i1", "params": {"rows": 1, "orient": "landscape"}}, {"instance_id": "i2", "params": {"rows": 2, "orient": "landscape"}}, {"instance_id": "i3", "params": {"rows": 1, "orient": "portrait"}}], {"collection": "view_prefs", "row_match": {"frozen": "{{param:rows}}", "orient": "{{param:orient}}"}}),
                ("append_safe_budget_row", "action", "Append a new invoice row for {{user:name}} with amount ${{safe_amount:budget_cap:0.25}} and status {{param:status}}.", [{"kind": "max_count", "collection": "invoices", "max_count": 55}], [{"instance_id": "i1", "params": {"status": "draft"}}, {"instance_id": "i2", "params": {"status": "pending"}}, {"instance_id": "i3", "params": {"status": "submitted"}}], {"collection": "invoices", "row_match": {"status": "{{param:status}}"}}),
                ("report_last_invoice_amt", "ir", "Report the dollar amount of the last invoice ({{position:invoices:end:id}}) in the ledger.", [{"kind": "entity_exists", "collection": "invoices", "min_count": 2}], [{"instance_id": "i1", "params": {"currency": "USD"}}, {"instance_id": "i2", "params": {"currency": "CAD"}}, {"instance_id": "i3", "params": {"currency": "EUR"}}], {"collection": "answers", "row_match": {"id": "{{position:invoices:end:id}}"}}),
            ],
        ),
    }

    # 2. LibreOffice Writer
    packs["libreoffice_writer"] = {
        "app_id": "libreoffice_writer",
        "domain": "office_document",
        "launch_cmd": ["libreoffice", "--writer", "--norestore"],
        "os_targets": ["linux_xvfb", "windows_lab", "macos_lab"],
        "data_profiles": _profiles(
            "writer",
            "sections",
            "word_budget",
            lambda p, r: {
                "id": f"SEC-{p:02d}-{r:02d}",
                "heading": f"Policy Section {r}",
                "owner": f"Owner-{p}-{r % 4 + 1}",
                "state": "draft" if r % 2 == 1 else "final",
            },
            base_scalar=400,
        ),
        "scenarios": _make_scenarios(
            "writer",
            ["document", "libreoffice"],
            [
                ("replace_term_and_save", "action", "Replace every occurrence of '{{param:old}}' with '{{param:new}}' in {{first:sections:heading}} and save.", [{"kind": "entity_exists", "collection": "sections", "min_count": 2}], [{"instance_id": "i1", "params": {"old": "Draft", "new": "Approved"}}, {"instance_id": "i2", "params": {"old": "Q1", "new": "Q2"}}, {"instance_id": "i3", "params": {"old": "Internal", "new": "External"}}], {"collection": "edits", "row_match": {"replaced": "{{param:new}}"}}),
                ("export_pdf_signed", "action", "Add author {{user:name}} to document properties and export the file as {{param:pdf_name}}.", [{"kind": "entity_exists", "collection": "sections", "min_count": 1}], [{"instance_id": "i1", "params": {"pdf_name": "handbook_v1.pdf"}}, {"instance_id": "i2", "params": {"pdf_name": "policy_final.pdf"}}, {"instance_id": "i3", "params": {"pdf_name": "brief_2026.pdf"}}], {"collection": "exports", "row_match": {"filename": "{{param:pdf_name}}"}}),
                ("update_middle_section_state", "action", "Change the status badge of {{position:sections:middle:id}} to {{param:target_state}} and save.", [{"kind": "entity_exists", "collection": "sections", "min_count": 3}], [{"instance_id": "i1", "params": {"target_state": "reviewed"}}, {"instance_id": "i2", "params": {"target_state": "published"}}, {"instance_id": "i3", "params": {"target_state": "final"}}], {"collection": "sections", "row_match": {"id": "{{position:sections:middle:id}}", "state": "{{param:target_state}}"}}),
                ("insert_summary_table", "action", "Insert a {{param:rows}}x{{param:cols}} summary table under {{first:sections:heading}}.", [{"kind": "entity_exists", "collection": "sections", "min_count": 2}], [{"instance_id": "i1", "params": {"rows": 3, "cols": 3}}, {"instance_id": "i2", "params": {"rows": 4, "cols": 2}}, {"instance_id": "i3", "params": {"rows": 2, "cols": 4}}], {"collection": "tables", "row_match": {"rows": "{{param:rows}}", "cols": "{{param:cols}}"}}),
                ("set_page_margins", "action", "Set page margins to {{param:margin}} inches and enable page numbers in the footer.", [{"kind": "entity_exists", "collection": "sections", "min_count": 1}], [{"instance_id": "i1", "params": {"margin": "1.0"}}, {"instance_id": "i2", "params": {"margin": "0.75"}}, {"instance_id": "i3", "params": {"margin": "0.5"}}], {"collection": "layout", "row_match": {"margin": "{{param:margin}}"}}),
                ("add_toc_top", "action", "Insert an automatic Table of Contents titled '{{param:title}}' at the top of the document.", [{"kind": "entity_exists", "collection": "sections", "min_count": 4}], [{"instance_id": "i1", "params": {"title": "Contents"}}, {"instance_id": "i2", "params": {"title": "Overview"}}, {"instance_id": "i3", "params": {"title": "Index"}}], {"collection": "toc", "row_match": {"title": "{{param:title}}"}}),
                ("comment_draft_section", "action", "Add a review comment '{{param:note}}' on draft section {{filter:sections:state=draft:id}}.", [{"kind": "data_volume", "collection": "sections", "where": {"state": "draft"}, "min_count": 1}], [{"instance_id": "i1", "params": {"note": "Verify numbers"}}, {"instance_id": "i2", "params": {"note": "Needs legal signoff"}}, {"instance_id": "i3", "params": {"note": "Check citations"}}], {"collection": "comments", "row_match": {"target": "{{filter:sections:state=draft:id}}", "note": "{{param:note}}"}}),
                ("enable_track_changes", "action", "Enable Track Changes and append '{{param:clause}}' to {{position:sections:end:heading}}.", [{"kind": "entity_exists", "collection": "sections", "min_count": 2}], [{"instance_id": "i1", "params": {"clause": "Effective immediately."}}, {"instance_id": "i2", "params": {"clause": "Subject to annual audit."}}, {"instance_id": "i3", "params": {"clause": "Reviewed by operations."}}], {"collection": "changes", "row_match": {"clause": "{{param:clause}}"}}),
                ("count_draft_sections", "ir", "Report how many sections are currently in draft state for {{user:name}}.", [{"kind": "entity_exists", "collection": "sections", "min_count": 2}], [{"instance_id": "i1", "params": {"label": "draft_count"}}, {"instance_id": "i2", "params": {"label": "pending_sections"}}, {"instance_id": "i3", "params": {"label": "open_drafts"}}], {"collection": "answers", "row_match": {"label": "{{param:label}}"}}),
                ("set_header_email", "action", "Add '{{user:email}}' to the document running header aligned {{param:align}}.", [{"kind": "entity_exists", "collection": "sections", "min_count": 1}], [{"instance_id": "i1", "params": {"align": "right"}}, {"instance_id": "i2", "params": {"align": "center"}}, {"instance_id": "i3", "params": {"align": "left"}}], {"collection": "headers", "row_match": {"text": "{{user:email}}", "align": "{{param:align}}"}}),
            ],
        ),
    }

    # 3. Thunderbird
    packs["thunderbird"] = {
        "app_id": "thunderbird",
        "domain": "communication_email",
        "launch_cmd": ["thunderbird"],
        "os_targets": ["linux_xvfb", "windows_lab", "macos_lab"],
        "data_profiles": _profiles(
            "mail",
            "messages",
            "quota_mb",
            lambda p, r: {
                "id": f"MSG-{p:02d}{r:03d}",
                "sender": f"contact{r % 6 + 1}@partner-{p}.org",
                "folder": "Inbox" if r % 3 != 0 else "Archive",
                "tag": "urgent" if r % 4 == 0 else "normal",
                "subject": f"Re: Case Update #{p}{r:02d}",
            },
            base_scalar=200,
        ),
        "scenarios": _make_scenarios(
            "mail",
            ["email", "thunderbird"],
            [
                ("move_urgent_to_folder", "action", "Move urgent message {{filter:messages:tag=urgent:id}} into folder '{{param:folder}}'.", [{"kind": "data_volume", "collection": "messages", "where": {"tag": "urgent"}, "min_count": 1}], [{"instance_id": "i1", "params": {"folder": "Escalations"}}, {"instance_id": "i2", "params": {"folder": "ActionRequired"}}, {"instance_id": "i3", "params": {"folder": "Archive"}}], {"collection": "messages", "row_match": {"id": "{{filter:messages:tag=urgent:id}}", "folder": "{{param:folder}}"}}),
                ("reply_middle_thread", "action", "Reply to {{position:messages:middle:sender}} on '{{position:messages:middle:subject}}' with '{{param:body}}'.", [{"kind": "entity_exists", "collection": "messages", "min_count": 3}], [{"instance_id": "i1", "params": {"body": "Confirmed, will handle today."}}, {"instance_id": "i2", "params": {"body": "Received, forwarding to billing."}}, {"instance_id": "i3", "params": {"body": "Thanks, updated in the tracker."}}], {"collection": "sent", "row_match": {"to": "{{position:messages:middle:sender}}", "body": "{{param:body}}"}}),
                ("create_mail_filter", "action", "Create a message filter matching sender {{first:messages:sender}} that applies tag '{{param:tag}}'.", [{"kind": "entity_exists", "collection": "messages", "min_count": 2}], [{"instance_id": "i1", "params": {"tag": "VIP"}}, {"instance_id": "i2", "params": {"tag": "Billing"}}, {"instance_id": "i3", "params": {"tag": "FollowUp"}}], {"collection": "filters", "row_match": {"sender": "{{first:messages:sender}}", "tag": "{{param:tag}}"}}),
                ("save_draft_followup", "action", "Compose a draft to {{position:messages:end:sender}} with subject '{{param:subj}}' and save without sending.", [{"kind": "entity_exists", "collection": "messages", "min_count": 2}], [{"instance_id": "i1", "params": {"subj": "Weekly Sync Notes"}}, {"instance_id": "i2", "params": {"subj": "Audit Checklist"}}, {"instance_id": "i3", "params": {"subj": "Renewal Schedule"}}], {"collection": "drafts", "row_match": {"subject": "{{param:subj}}"}}),
                ("star_first_inbox", "action", "Star message {{filter:messages:folder=Inbox:id}} and mark it as {{param:read_state}}.", [{"kind": "data_volume", "collection": "messages", "where": {"folder": "Inbox"}, "min_count": 1}], [{"instance_id": "i1", "params": {"read_state": "unread"}}, {"instance_id": "i2", "params": {"read_state": "read"}}, {"instance_id": "i3", "params": {"read_state": "flagged"}}], {"collection": "flags", "row_match": {"id": "{{filter:messages:folder=Inbox:id}}", "state": "{{param:read_state}}"}}),
                ("search_sender_count", "ir", "Search all folders for {{first:messages:sender}} and report the total matching message count.", [{"kind": "entity_exists", "collection": "messages", "min_count": 3}], [{"instance_id": "i1", "params": {"scope": "all"}}, {"instance_id": "i2", "params": {"scope": "inbox"}}, {"instance_id": "i3", "params": {"scope": "archive"}}], {"collection": "answers", "row_match": {"sender": "{{first:messages:sender}}", "scope": "{{param:scope}}"}}),
                ("set_signature_block", "action", "Update the account signature for {{user:email}} to '{{user:name}} - {{param:role}}'.", [{"kind": "entity_exists", "collection": "messages", "min_count": 1}], [{"instance_id": "i1", "params": {"role": "Operations"}}, {"instance_id": "i2", "params": {"role": "Billing Lead"}}, {"instance_id": "i3", "params": {"role": "Care Coordinator"}}], {"collection": "signatures", "row_match": {"role": "{{param:role}}"}}),
                ("archive_inbox_batch", "action", "Archive the first {{param:n}} Inbox message(s) for {{user:name}}.", [{"kind": "data_volume", "collection": "messages", "where": {"folder": "Inbox"}, "min_count": 3}], [{"instance_id": "i1", "params": {"n": 1}}, {"instance_id": "i2", "params": {"n": 2}}, {"instance_id": "i3", "params": {"n": 3}}], {"collection": "archived_batches", "row_match": {"count": "{{param:n}}"}}),
                ("forward_urgent_copy", "action", "Forward {{filter:messages:tag=urgent:id}} to {{param:dest}} with prefix '{{param:prefix}}'.", [{"kind": "data_volume", "collection": "messages", "where": {"tag": "urgent"}, "min_count": 1}], [{"instance_id": "i1", "params": {"dest": "ops@company.org", "prefix": "FYI"}}, {"instance_id": "i2", "params": {"dest": "audit@company.org", "prefix": "REVIEW"}}, {"instance_id": "i3", "params": {"dest": "lead@company.org", "prefix": "URGENT"}}], {"collection": "sent", "row_match": {"to": "{{param:dest}}", "prefix": "{{param:prefix}}"}}),
                ("create_subfolder", "action", "Create a new subfolder named '{{param:sub}}' under Inbox.", [{"kind": "max_count", "collection": "messages", "max_count": 55}], [{"instance_id": "i1", "params": {"sub": "Q4-Close"}}, {"instance_id": "i2", "params": {"sub": "Receipts"}}, {"instance_id": "i3", "params": {"sub": "Vendors"}}], {"collection": "folders", "row_match": {"name": "{{param:sub}}"}}),
            ],
        ),
    }

    # 4. GIMP
    packs["gimp"] = {
        "app_id": "gimp",
        "domain": "creative_image",
        "launch_cmd": ["gimp", "--no-splash"],
        "os_targets": ["linux_xvfb", "windows_lab", "macos_lab"],
        "data_profiles": _profiles(
            "gimp",
            "assets",
            "canvas_px",
            lambda p, r: {
                "id": f"IMG-{p:02d}{r:02d}.png",
                "mode": "RGB" if r % 2 == 0 else "Grayscale",
                "layers": (r % 4) + 1,
                "width": 640 + 80 * (r % 5),
            },
            base_scalar=512,
        ),
        "scenarios": _make_scenarios(
            "gimp",
            ["image", "gimp"],
            [
                ("resize_and_export", "action", "Open {{first:assets:id}}, scale width to {{param:w}}px preserving aspect ratio, and export as {{param:out}}.", [{"kind": "entity_exists", "collection": "assets", "min_count": 1}], [{"instance_id": "i1", "params": {"w": 800, "out": "resized_800.png"}}, {"instance_id": "i2", "params": {"w": 1024, "out": "resized_1024.jpg"}}, {"instance_id": "i3", "params": {"w": 512, "out": "thumb_512.webp"}}], {"collection": "exports", "row_match": {"filename": "{{param:out}}", "width": "{{param:w}}"}}),
                ("convert_grayscale", "action", "Convert RGB asset {{filter:assets:mode=RGB:id}} to {{param:mode}} and save.", [{"kind": "data_volume", "collection": "assets", "where": {"mode": "RGB"}, "min_count": 1}], [{"instance_id": "i1", "params": {"mode": "Indexed"}}, {"instance_id": "i2", "params": {"mode": "Grayscale"}}, {"instance_id": "i3", "params": {"mode": "RGB"}}], {"collection": "assets", "row_match": {"id": "{{filter:assets:mode=RGB:id}}", "mode": "{{param:mode}}"}}),
                ("rotate_asset", "action", "Rotate {{position:assets:middle:id}} by {{param:deg}} degrees clockwise and export.", [{"kind": "entity_exists", "collection": "assets", "min_count": 3}], [{"instance_id": "i1", "params": {"deg": 90}}, {"instance_id": "i2", "params": {"deg": 180}}, {"instance_id": "i3", "params": {"deg": 270}}], {"collection": "transforms", "row_match": {"id": "{{position:assets:middle:id}}", "deg": "{{param:deg}}"}}),
                ("add_text_watermark", "action", "Add text layer '{{user:name}}' in {{param:corner}} corner of {{first:assets:id}} and flatten.", [{"kind": "entity_exists", "collection": "assets", "min_count": 1}], [{"instance_id": "i1", "params": {"corner": "bottom-right"}}, {"instance_id": "i2", "params": {"corner": "top-left"}}, {"instance_id": "i3", "params": {"corner": "bottom-left"}}], {"collection": "watermarks", "row_match": {"corner": "{{param:corner}}"}}),
                ("crop_square_center", "action", "Crop {{position:assets:end:id}} to a centered {{param:size}}x{{param:size}} square and save.", [{"kind": "entity_exists", "collection": "assets", "min_count": 2}], [{"instance_id": "i1", "params": {"size": 256}}, {"instance_id": "i2", "params": {"size": 400}}, {"instance_id": "i3", "params": {"size": 512}}], {"collection": "crops", "row_match": {"id": "{{position:assets:end:id}}", "size": "{{param:size}}"}}),
                ("adjust_brightness", "action", "Adjust brightness by {{param:delta}} on {{first:assets:id}} and export as {{param:out}}.", [{"kind": "entity_exists", "collection": "assets", "min_count": 1}], [{"instance_id": "i1", "params": {"delta": "+15", "out": "bright_15.png"}}, {"instance_id": "i2", "params": {"delta": "-10", "out": "dark_10.png"}}, {"instance_id": "i3", "params": {"delta": "+25", "out": "bright_25.png"}}], {"collection": "exports", "row_match": {"filename": "{{param:out}}"}}),
                ("gaussian_blur_bg", "action", "Apply a {{param:radius}}px Gaussian blur to {{position:assets:middle:id}} and save copy.", [{"kind": "entity_exists", "collection": "assets", "min_count": 3}], [{"instance_id": "i1", "params": {"radius": 3}}, {"instance_id": "i2", "params": {"radius": 6}}, {"instance_id": "i3", "params": {"radius": 10}}], {"collection": "filters", "row_match": {"radius": "{{param:radius}}"}}),
                ("inspect_layer_count", "ir", "Open {{position:assets:middle:id}} and report the number of layers in the Layers dock.", [{"kind": "entity_exists", "collection": "assets", "min_count": 3}], [{"instance_id": "i1", "params": {"fmt": "int"}}, {"instance_id": "i2", "params": {"fmt": "text"}}, {"instance_id": "i3", "params": {"fmt": "json"}}], {"collection": "answers", "row_match": {"id": "{{position:assets:middle:id}}"}}),
                ("flip_horizontal", "action", "Flip {{first:assets:id}} along the {{param:axis}} axis and save as {{param:out}}.", [{"kind": "entity_exists", "collection": "assets", "min_count": 1}], [{"instance_id": "i1", "params": {"axis": "horizontal", "out": "flip_h.png"}}, {"instance_id": "i2", "params": {"axis": "vertical", "out": "flip_v.png"}}, {"instance_id": "i3", "params": {"axis": "both", "out": "flip_hv.png"}}], {"collection": "exports", "row_match": {"filename": "{{param:out}}"}}),
                ("export_jpeg_quality", "action", "Export {{position:assets:end:id}} as JPEG at quality {{param:q}}%.", [{"kind": "entity_exists", "collection": "assets", "min_count": 2}], [{"instance_id": "i1", "params": {"q": 75}}, {"instance_id": "i2", "params": {"q": 85}}, {"instance_id": "i3", "params": {"q": 95}}], {"collection": "exports", "row_match": {"quality": "{{param:q}}"}}),
            ],
        ),
    }

    # 5. Inkscape (Vector Graphics)
    packs["inkscape"] = {
        "app_id": "inkscape",
        "domain": "creative_vector",
        "launch_cmd": ["inkscape"],
        "os_targets": ["linux_xvfb", "windows_lab", "macos_lab"],
        "data_profiles": _profiles(
            "ink",
            "diagrams",
            "artboard_px",
            lambda p, r: {
                "id": f"VEC-{p:02d}{r:02d}.svg",
                "title": f"Diagram {p}-{r}",
                "width": 600 + 64 * (r % 4),
                "height": 400 + 48 * (r % 3),
                "layer_state": "visible" if r % 2 == 0 else "hidden",
            },
            base_scalar=800,
        ),
        "scenarios": _make_scenarios(
            "ink",
            ["vector", "inkscape"],
            [
                ("export_png_dpi", "action", "Open {{first:diagrams:id}} and export PNG at {{param:dpi}} DPI to {{param:out}}.", [{"kind": "entity_exists", "collection": "diagrams", "min_count": 1}], [{"instance_id": "i1", "params": {"dpi": 150, "out": "diagram_150.png"}}, {"instance_id": "i2", "params": {"dpi": 300, "out": "diagram_300.png"}}, {"instance_id": "i3", "params": {"dpi": 96, "out": "diagram_96.png"}}], {"collection": "exports", "row_match": {"filename": "{{param:out}}"}}),
                ("resize_page_to_drawing", "action", "Resize page bounds to drawing in {{position:diagrams:middle:id}} with {{param:pad}}px margin.", [{"kind": "entity_exists", "collection": "diagrams", "min_count": 3}], [{"instance_id": "i1", "params": {"pad": 10}}, {"instance_id": "i2", "params": {"pad": 20}}, {"instance_id": "i3", "params": {"pad": 32}}], {"collection": "pages", "row_match": {"id": "{{position:diagrams:middle:id}}", "pad": "{{param:pad}}"}}),
                ("toggle_hidden_layer", "action", "Toggle layer visibility on {{filter:diagrams:layer_state=hidden:id}} to {{param:state}} and save.", [{"kind": "data_volume", "collection": "diagrams", "where": {"layer_state": "hidden"}, "min_count": 1}], [{"instance_id": "i1", "params": {"state": "visible"}}, {"instance_id": "i2", "params": {"state": "locked"}}, {"instance_id": "i3", "params": {"state": "hidden"}}], {"collection": "diagrams", "row_match": {"id": "{{filter:diagrams:layer_state=hidden:id}}", "layer_state": "{{param:state}}"}}),
                ("update_title_text", "action", "Replace the title text in {{first:diagrams:id}} with '{{user:name}} - {{param:label}}'.", [{"kind": "entity_exists", "collection": "diagrams", "min_count": 1}], [{"instance_id": "i1", "params": {"label": "Architecture"}}, {"instance_id": "i2", "params": {"label": "Flowchart"}}, {"instance_id": "i3", "params": {"label": "Roadmap"}}], {"collection": "labels", "row_match": {"label": "{{param:label}}"}}),
                ("export_plain_svg", "action", "Save {{position:diagrams:end:id}} as Plain SVG named {{param:out}}.", [{"kind": "entity_exists", "collection": "diagrams", "min_count": 2}], [{"instance_id": "i1", "params": {"out": "clean_a.svg"}}, {"instance_id": "i2", "params": {"out": "clean_b.svg"}}, {"instance_id": "i3", "params": {"out": "clean_c.svg"}}], {"collection": "exports", "row_match": {"filename": "{{param:out}}"}}),
                ("align_objects_center", "action", "Center-align all objects in {{position:diagrams:middle:id}} along {{param:axis}}.", [{"kind": "entity_exists", "collection": "diagrams", "min_count": 3}], [{"instance_id": "i1", "params": {"axis": "horizontal"}}, {"instance_id": "i2", "params": {"axis": "vertical"}}, {"instance_id": "i3", "params": {"axis": "both"}}], {"collection": "aligns", "row_match": {"axis": "{{param:axis}}"}}),
                ("export_pdf_vector", "action", "Export {{first:diagrams:id}} to PDF {{param:out}} with text converted to paths.", [{"kind": "entity_exists", "collection": "diagrams", "min_count": 1}], [{"instance_id": "i1", "params": {"out": "print_v1.pdf"}}, {"instance_id": "i2", "params": {"out": "print_v2.pdf"}}, {"instance_id": "i3", "params": {"out": "print_v3.pdf"}}], {"collection": "exports", "row_match": {"filename": "{{param:out}}"}}),
                ("set_stroke_width", "action", "Set stroke width on primary rect in {{first:diagrams:id}} to {{param:px}}px.", [{"kind": "entity_exists", "collection": "diagrams", "min_count": 1}], [{"instance_id": "i1", "params": {"px": 2}}, {"instance_id": "i2", "params": {"px": 4}}, {"instance_id": "i3", "params": {"px": 6}}], {"collection": "strokes", "row_match": {"px": "{{param:px}}"}}),
                ("report_canvas_width", "ir", "Report the document width in pixels for {{position:diagrams:middle:id}}.", [{"kind": "entity_exists", "collection": "diagrams", "min_count": 3}], [{"instance_id": "i1", "params": {"unit": "px"}}, {"instance_id": "i2", "params": {"unit": "mm"}}, {"instance_id": "i3", "params": {"unit": "in"}}], {"collection": "answers", "row_match": {"id": "{{position:diagrams:middle:id}}"}}),
                ("group_and_duplicate", "action", "Group all shapes in {{position:diagrams:end:id}} and duplicate with offset {{param:dx}}px.", [{"kind": "entity_exists", "collection": "diagrams", "min_count": 2}], [{"instance_id": "i1", "params": {"dx": 20}}, {"instance_id": "i2", "params": {"dx": 40}}, {"instance_id": "i3", "params": {"dx": 60}}], {"collection": "groups", "row_match": {"dx": "{{param:dx}}"}}),
            ],
        ),
    }

    # 6. VS Code
    packs["vscode"] = {
        "app_id": "vscode",
        "domain": "developer_ide",
        "launch_cmd": ["code", "--no-sandbox", "--disable-gpu"],
        "os_targets": ["linux_xvfb", "windows_lab", "macos_lab"],
        "data_profiles": _profiles(
            "code",
            "modules",
            "test_budget",
            lambda p, r: {
                "id": f"mod_{p:02d}_{r:02d}",
                "filename": f"service_{r:02d}.py",
                "status": "failing" if r % 3 == 0 else "passing",
                "owner": f"dev-{p}-{r % 3 + 1}",
            },
            base_scalar=100,
        ),
        "scenarios": _make_scenarios(
            "code",
            ["ide", "vscode"],
            [
                ("fix_failing_module", "action", "Open {{filter:modules:status=failing:filename}}, fix the status flag to '{{param:state}}', and save.", [{"kind": "data_volume", "collection": "modules", "where": {"status": "failing"}, "min_count": 1}], [{"instance_id": "i1", "params": {"state": "passing"}}, {"instance_id": "i2", "params": {"state": "verified"}}, {"instance_id": "i3", "params": {"state": "failing"}}], {"collection": "modules", "row_match": {"filename": "{{filter:modules:status=failing:filename}}", "status": "{{param:state}}"}}),
                ("search_replace_workspace", "action", "Use workspace Find & Replace to rename '{{param:old}}' to '{{param:new}}' across all files.", [{"kind": "entity_exists", "collection": "modules", "min_count": 2}], [{"instance_id": "i1", "params": {"old": "v1_api", "new": "v2_api"}}, {"instance_id": "i2", "params": {"old": "legacy_fn", "new": "core_fn"}}, {"instance_id": "i3", "params": {"old": "tmp_dir", "new": "work_dir"}}], {"collection": "refactors", "row_match": {"new": "{{param:new}}"}}),
                ("create_launch_config", "action", "Add a VS Code launch configuration named '{{param:cfg}}' targeting {{first:modules:filename}}.", [{"kind": "entity_exists", "collection": "modules", "min_count": 1}], [{"instance_id": "i1", "params": {"cfg": "Debug Service"}}, {"instance_id": "i2", "params": {"cfg": "Run Worker"}}, {"instance_id": "i3", "params": {"cfg": "Profile Suite"}}], {"collection": "configs", "row_match": {"name": "{{param:cfg}}"}}),
                ("set_editor_tab_size", "action", "Set workspace editor.tabSize to {{param:spaces}} in .vscode/settings.json.", [{"kind": "entity_exists", "collection": "modules", "min_count": 1}], [{"instance_id": "i1", "params": {"spaces": 2}}, {"instance_id": "i2", "params": {"spaces": 4}}, {"instance_id": "i3", "params": {"spaces": 8}}], {"collection": "settings", "row_match": {"tabSize": "{{param:spaces}}"}}),
                ("toggle_word_wrap", "action", "Enable word wrap '{{param:mode}}' and save workspace settings.", [{"kind": "entity_exists", "collection": "modules", "min_count": 1}], [{"instance_id": "i1", "params": {"mode": "on"}}, {"instance_id": "i2", "params": {"mode": "wordWrapColumn"}}, {"instance_id": "i3", "params": {"mode": "bounded"}}], {"collection": "settings", "row_match": {"wordWrap": "{{param:mode}}"}}),
                ("run_terminal_pytest", "action", "Open the integrated terminal and run checks for {{position:modules:middle:filename}}, logging to {{param:log}}.", [{"kind": "entity_exists", "collection": "modules", "min_count": 3}], [{"instance_id": "i1", "params": {"log": "check_1.log"}}, {"instance_id": "i2", "params": {"log": "check_2.log"}}, {"instance_id": "i3", "params": {"log": "check_3.log"}}], {"collection": "logs", "row_match": {"file": "{{param:log}}"}}),
                ("add_readme_owner", "action", "Add maintainer '{{user:name}} <{{user:email}}>' to README.md under section '{{param:sec}}'.", [{"kind": "entity_exists", "collection": "modules", "min_count": 1}], [{"instance_id": "i1", "params": {"sec": "Maintainers"}}, {"instance_id": "i2", "params": {"sec": "Owners"}}, {"instance_id": "i3", "params": {"sec": "Contacts"}}], {"collection": "docs", "row_match": {"sec": "{{param:sec}}"}}),
                ("count_failing_modules", "ir", "Report how many modules in the workspace currently have status failing.", [{"kind": "entity_exists", "collection": "modules", "min_count": 3}], [{"instance_id": "i1", "params": {"fmt": "int"}}, {"instance_id": "i2", "params": {"fmt": "json"}}, {"instance_id": "i3", "params": {"fmt": "md"}}], {"collection": "answers", "row_match": {"fmt": "{{param:fmt}}"}}),
                ("create_new_test_file", "action", "Create test file '{{param:fname}}' referencing {{position:modules:end:filename}}.", [{"kind": "max_count", "collection": "modules", "max_count": 55}], [{"instance_id": "i1", "params": {"fname": "test_smoke.py"}}, {"instance_id": "i2", "params": {"fname": "test_edge.py"}}, {"instance_id": "i3", "params": {"fname": "test_regress.py"}}], {"collection": "tests", "row_match": {"fname": "{{param:fname}}"}}),
                ("split_editor_compare", "action", "Open {{first:modules:filename}} and {{position:modules:end:filename}} in split editor mode and copy '{{param:key}}'.", [{"kind": "entity_exists", "collection": "modules", "min_count": 2}], [{"instance_id": "i1", "params": {"key": "VERSION"}}, {"instance_id": "i2", "params": {"key": "TIMEOUT"}}, {"instance_id": "i3", "params": {"key": "RETRIES"}}], {"collection": "syncs", "row_match": {"key": "{{param:key}}"}}),
            ],
        ),
    }

    # 7. Nautilus Files & Terminal
    packs["nautilus_files"] = {
        "app_id": "nautilus_files",
        "domain": "os_file_manager",
        "launch_cmd": ["nautilus", "--no-desktop"],
        "os_targets": ["linux_xvfb", "windows_lab", "macos_lab"],
        "data_profiles": _profiles(
            "files",
            "documents",
            "disk_quota_mb",
            lambda p, r: {
                "id": f"DOC-{p:02d}{r:03d}",
                "filename": f"report_{p:02d}_{r:03d}.txt",
                "category": "tax" if r % 3 == 0 else "ops",
                "archived": "yes" if r % 5 == 0 else "no",
            },
            base_scalar=300,
        ),
        "scenarios": _make_scenarios(
            "files",
            ["os", "files"],
            [
                ("move_tax_to_folder", "action", "Create folder '{{param:dir}}' and move {{filter:documents:category=tax:filename}} into it.", [{"kind": "data_volume", "collection": "documents", "where": {"category": "tax"}, "min_count": 1}], [{"instance_id": "i1", "params": {"dir": "Tax2026"}}, {"instance_id": "i2", "params": {"dir": "Filing"}}, {"instance_id": "i3", "params": {"dir": "AuditTax"}}], {"collection": "folders", "row_match": {"dir": "{{param:dir}}"}}),
                ("rename_middle_file", "action", "Rename {{position:documents:middle:filename}} to '{{param:new_name}}'.", [{"kind": "entity_exists", "collection": "documents", "min_count": 3}], [{"instance_id": "i1", "params": {"new_name": "final_summary.txt"}}, {"instance_id": "i2", "params": {"new_name": "signed_copy.txt"}}, {"instance_id": "i3", "params": {"new_name": "verified_log.txt"}}], {"collection": "documents", "row_match": {"filename": "{{param:new_name}}"}}),
                ("compress_archive_zip", "action", "Compress {{first:documents:filename}} and {{position:documents:end:filename}} into '{{param:zip_name}}'.", [{"kind": "entity_exists", "collection": "documents", "min_count": 2}], [{"instance_id": "i1", "params": {"zip_name": "bundle_q1.zip"}}, {"instance_id": "i2", "params": {"zip_name": "bundle_q2.zip"}}, {"instance_id": "i3", "params": {"zip_name": "bundle_q3.zip"}}], {"collection": "archives", "row_match": {"name": "{{param:zip_name}}"}}),
                ("copy_to_backup", "action", "Copy {{first:documents:filename}} into backup directory '{{param:bdir}}' preserving timestamp.", [{"kind": "entity_exists", "collection": "documents", "min_count": 1}], [{"instance_id": "i1", "params": {"bdir": "BackupDaily"}}, {"instance_id": "i2", "params": {"bdir": "BackupWeekly"}}, {"instance_id": "i3", "params": {"bdir": "BackupOffsite"}}], {"collection": "backups", "row_match": {"dir": "{{param:bdir}}"}}),
                ("set_readonly_perm", "action", "Set permissions of {{position:documents:middle:filename}} to read-only ({{param:mode}}).", [{"kind": "entity_exists", "collection": "documents", "min_count": 3}], [{"instance_id": "i1", "params": {"mode": "0444"}}, {"instance_id": "i2", "params": {"mode": "0400"}}, {"instance_id": "i3", "params": {"mode": "0644"}}], {"collection": "perms", "row_match": {"mode": "{{param:mode}}"}}),
                ("search_category_count", "ir", "Search the workspace and report how many documents belong to category '{{param:cat}}'.", [{"kind": "entity_exists", "collection": "documents", "min_count": 3}], [{"instance_id": "i1", "params": {"cat": "tax"}}, {"instance_id": "i2", "params": {"cat": "ops"}}, {"instance_id": "i3", "params": {"cat": "all"}}], {"collection": "answers", "row_match": {"cat": "{{param:cat}}"}}),
                ("bookmark_directory", "action", "Bookmark the directory containing {{first:documents:filename}} as '{{param:bm}}'.", [{"kind": "entity_exists", "collection": "documents", "min_count": 1}], [{"instance_id": "i1", "params": {"bm": "ActiveDocs"}}, {"instance_id": "i2", "params": {"bm": "WorkQueue"}}, {"instance_id": "i3", "params": {"bm": "ClientFiles"}}], {"collection": "bookmarks", "row_match": {"name": "{{param:bm}}"}}),
                ("sort_by_size", "action", "Switch file manager to list view sorted by {{param:col}} and report the top file.", [{"kind": "entity_exists", "collection": "documents", "min_count": 2}], [{"instance_id": "i1", "params": {"col": "size"}}, {"instance_id": "i2", "params": {"col": "modified"}}, {"instance_id": "i3", "params": {"col": "name"}}], {"collection": "views", "row_match": {"col": "{{param:col}}"}}),
                ("create_manifest_note", "action", "Create '{{param:note}}' listing {{user:name}} and total file count.", [{"kind": "max_count", "collection": "documents", "max_count": 55}], [{"instance_id": "i1", "params": {"note": "INDEX.txt"}}, {"instance_id": "i2", "params": {"note": "MANIFEST.txt"}}, {"instance_id": "i3", "params": {"note": "SUMMARY.txt"}}], {"collection": "notes", "row_match": {"note": "{{param:note}}"}}),
                ("unarchive_flagged", "action", "Move archived file {{filter:documents:archived=yes:filename}} to '{{param:dest}}' and verify.", [{"kind": "data_volume", "collection": "documents", "where": {"archived": "yes"}, "min_count": 1}], [{"instance_id": "i1", "params": {"dest": "Restored"}}, {"instance_id": "i2", "params": {"dest": "Active"}}, {"instance_id": "i3", "params": {"dest": "Review"}}], {"collection": "restores", "row_match": {"dest": "{{param:dest}}"}}),
            ],
        ),
    }

    # 8. OpenEMR in Chromium (Enterprise EHR)
    packs["openemr_chromium"] = {
        "app_id": "openemr_chromium",
        "domain": "enterprise_ehr",
        "launch_cmd": ["chromium-browser", "--no-sandbox", "http://127.0.0.1:8300"],
        "os_targets": ["linux_xvfb", "windows_lab", "macos_lab"],
        "data_profiles": _profiles(
            "ehr",
            "patients",
            "clinic_capacity",
            lambda p, r: {
                "id": f"PAT-{p:02d}{r:03d}",
                "name": f"Patient {p}-{r}",
                "status": "active" if r % 3 != 0 else "inactive",
                "phone": f"555-{p:02d}{r:02d}-{1000 + r}",
                "allergy": "Penicillin" if r % 4 == 0 else "None",
            },
            base_scalar=20,
        ),
        "scenarios": _make_scenarios(
            "ehr",
            ["ehr", "enterprise", "openemr"],
            [
                ("update_patient_phone", "action", "Open chart for {{position:patients:middle:name}} ({{position:patients:middle:id}}), update phone to {{param:phone}}, save, and reopen to verify.", [{"kind": "entity_exists", "collection": "patients", "min_count": 3}], [{"instance_id": "i1", "params": {"phone": "555-801-2201"}}, {"instance_id": "i2", "params": {"phone": "555-801-3302"}}, {"instance_id": "i3", "params": {"phone": "555-801-4403"}}], {"collection": "patients", "row_match": {"id": "{{position:patients:middle:id}}", "phone": "{{param:phone}}"}}),
                ("record_allergy", "action", "Add allergy '{{param:allergy}}' to active patient {{filter:patients:status=active:id}} and confirm it displays after reopening.", [{"kind": "data_volume", "collection": "patients", "where": {"status": "active"}, "min_count": 1}], [{"instance_id": "i1", "params": {"allergy": "Sulfa"}}, {"instance_id": "i2", "params": {"allergy": "Latex"}}, {"instance_id": "i3", "params": {"allergy": "Penicillin"}}], {"collection": "patients", "row_match": {"id": "{{filter:patients:status=active:id}}", "allergy": "{{param:allergy}}"}}),
                ("schedule_followup", "action", "Schedule a {{param:visit_type}} appointment for {{first:patients:name}} with {{user:name}} at {{param:slot}}.", [{"kind": "entity_exists", "collection": "patients", "min_count": 1}], [{"instance_id": "i1", "params": {"visit_type": "Follow-up", "slot": "10:00"}}, {"instance_id": "i2", "params": {"visit_type": "Annual Exam", "slot": "14:30"}}, {"instance_id": "i3", "params": {"visit_type": "Lab Review", "slot": "16:00"}}], {"collection": "appointments", "row_match": {"patient": "{{first:patients:id}}", "slot": "{{param:slot}}"}}),
                ("add_encounter_note", "action", "Create a new encounter for {{position:patients:end:name}} with chief complaint '{{param:cc}}' and save.", [{"kind": "entity_exists", "collection": "patients", "min_count": 2}], [{"instance_id": "i1", "params": {"cc": "Routine BP check"}}, {"instance_id": "i2", "params": {"cc": "Medication refill"}}, {"instance_id": "i3", "params": {"cc": "Post-op review"}}], {"collection": "encounters", "row_match": {"patient": "{{position:patients:end:id}}", "cc": "{{param:cc}}"}}),
                ("toggle_patient_status", "action", "Set patient {{filter:patients:status=inactive:id}} status to '{{param:status}}' and verify on reload.", [{"kind": "data_volume", "collection": "patients", "where": {"status": "inactive"}, "min_count": 1}], [{"instance_id": "i1", "params": {"status": "active"}}, {"instance_id": "i2", "params": {"status": "archived"}}, {"instance_id": "i3", "params": {"status": "inactive"}}], {"collection": "patients", "row_match": {"id": "{{filter:patients:status=inactive:id}}", "status": "{{param:status}}"}}),
                ("record_vitals", "action", "Log vitals BP {{param:bp}} and pulse {{param:pulse}} for {{first:patients:name}}.", [{"kind": "entity_exists", "collection": "patients", "min_count": 1}], [{"instance_id": "i1", "params": {"bp": "118/76", "pulse": 68}}, {"instance_id": "i2", "params": {"bp": "124/80", "pulse": 72}}, {"instance_id": "i3", "params": {"bp": "130/84", "pulse": 76}}], {"collection": "vitals", "row_match": {"patient": "{{first:patients:id}}", "bp": "{{param:bp}}"}}),
                ("add_medication", "action", "Add medication '{{param:med}}' ({{param:dose}}) to {{position:patients:middle:name}} and verify it persists.", [{"kind": "entity_exists", "collection": "patients", "min_count": 3}], [{"instance_id": "i1", "params": {"med": "Lisinopril", "dose": "10mg"}}, {"instance_id": "i2", "params": {"med": "Metformin", "dose": "500mg"}}, {"instance_id": "i3", "params": {"med": "Atorvastatin", "dose": "20mg"}}], {"collection": "medications", "row_match": {"patient": "{{position:patients:middle:id}}", "med": "{{param:med}}"}}),
                ("lookup_patient_phone", "ir", "Open the chart for {{position:patients:middle:name}} and report the phone number on file.", [{"kind": "entity_exists", "collection": "patients", "min_count": 3}], [{"instance_id": "i1", "params": {"fmt": "digits"}}, {"instance_id": "i2", "params": {"fmt": "dashed"}}, {"instance_id": "i3", "params": {"fmt": "raw"}}], {"collection": "answers", "row_match": {"patient": "{{position:patients:middle:id}}"}}),
                ("register_new_patient", "action", "Register new patient '{{param:full_name}}' with DOB {{param:dob}} under provider {{user:name}}.", [{"kind": "max_count", "collection": "patients", "max_count": 55}], [{"instance_id": "i1", "params": {"full_name": "Jordan Alvarez", "dob": "1984-03-14"}}, {"instance_id": "i2", "params": {"full_name": "Priya Nair", "dob": "1991-09-22"}}, {"instance_id": "i3", "params": {"full_name": "Owen Gallagher", "dob": "1977-11-05"}}], {"collection": "patients", "row_match": {"name": "{{param:full_name}}"}}),
                ("update_insurance_group", "action", "Update primary insurance group number to '{{param:grp}}' for {{first:patients:name}} and save.", [{"kind": "entity_exists", "collection": "patients", "min_count": 1}], [{"instance_id": "i1", "params": {"grp": "GRP-4401"}}, {"instance_id": "i2", "params": {"grp": "GRP-7720"}}, {"instance_id": "i3", "params": {"grp": "GRP-9182"}}], {"collection": "insurance", "row_match": {"patient": "{{first:patients:id}}", "grp": "{{param:grp}}"}}),
            ],
        ),
    }

    # 9. InvoiceNinja in Chromium (Enterprise Billing/ERP)
    packs["invoiceninja_chromium"] = {
        "app_id": "invoiceninja_chromium",
        "domain": "enterprise_billing",
        "launch_cmd": ["chromium-browser", "--no-sandbox", "http://127.0.0.1:8301"],
        "os_targets": ["linux_xvfb", "windows_lab", "macos_lab"],
        "data_profiles": _profiles(
            "bill",
            "bills",
            "credit_limit",
            lambda p, r: {
                "id": f"BILL-{p:02d}{r:03d}",
                "vendor": f"Vendor-{p}-{r % 5 + 1}",
                "state": "unpaid" if r % 3 == 0 else "settled",
                "total": 250 * r + 25 * p,
            },
            base_scalar=750,
        ),
        "scenarios": _make_scenarios(
            "bill",
            ["billing", "erp", "invoiceninja"],
            [
                ("mark_bill_settled", "action", "Open unpaid bill {{filter:bills:state=unpaid:id}}, record payment, set state '{{param:st}}', and verify on reopen.", [{"kind": "data_volume", "collection": "bills", "where": {"state": "unpaid"}, "min_count": 1}], [{"instance_id": "i1", "params": {"st": "settled"}}, {"instance_id": "i2", "params": {"st": "processing"}}, {"instance_id": "i3", "params": {"st": "unpaid"}}], {"collection": "bills", "row_match": {"id": "{{filter:bills:state=unpaid:id}}", "state": "{{param:st}}"}}),
                ("create_vendor_invoice", "action", "Create an invoice for {{first:bills:vendor}} for ${{safe_amount:credit_limit:0.2}} with PO '{{param:po}}'.", [{"kind": "max_count", "collection": "bills", "max_count": 55}], [{"instance_id": "i1", "params": {"po": "PO-901"}}, {"instance_id": "i2", "params": {"po": "PO-902"}}, {"instance_id": "i3", "params": {"po": "PO-903"}}], {"collection": "bills", "row_match": {"po": "{{param:po}}"}}),
                ("apply_discount_code", "action", "Apply {{param:pct}}% discount to {{position:bills:middle:id}} and save.", [{"kind": "entity_exists", "collection": "bills", "min_count": 3}], [{"instance_id": "i1", "params": {"pct": 5}}, {"instance_id": "i2", "params": {"pct": 10}}, {"instance_id": "i3", "params": {"pct": 15}}], {"collection": "discounts", "row_match": {"id": "{{position:bills:middle:id}}", "pct": "{{param:pct}}"}}),
                ("export_billing_csv", "action", "Export all bills above ${{param:min_amt}} to '{{param:out}}'.", [{"kind": "threshold", "field": "credit_limit", "param_ref": "min_amt"}], [{"instance_id": "i1", "params": {"min_amt": 800, "out": "bills_800.csv"}}, {"instance_id": "i2", "params": {"min_amt": 2000, "out": "bills_2000.csv"}}, {"instance_id": "i3", "params": {"min_amt": 3500, "out": "bills_3500.csv"}}], {"collection": "exports", "row_match": {"filename": "{{param:out}}"}}),
                ("update_vendor_contact", "action", "Update billing email for {{first:bills:vendor}} to '{{user:email}}' and save.", [{"kind": "entity_exists", "collection": "bills", "min_count": 1}], [{"instance_id": "i1", "params": {"channel": "email"}}, {"instance_id": "i2", "params": {"channel": "portal"}}, {"instance_id": "i3", "params": {"channel": "both"}}], {"collection": "contacts", "row_match": {"channel": "{{param:channel}}"}}),
                ("add_late_fee_line", "action", "Add a ${{param:fee}} late fee item to {{filter:bills:state=unpaid:id}}.", [{"kind": "data_volume", "collection": "bills", "where": {"state": "unpaid"}, "min_count": 1}], [{"instance_id": "i1", "params": {"fee": 25}}, {"instance_id": "i2", "params": {"fee": 50}}, {"instance_id": "i3", "params": {"fee": 75}}], {"collection": "fees", "row_match": {"fee": "{{param:fee}}"}}),
                ("download_invoice_pdf", "action", "Download PDF receipt for {{position:bills:end:id}} as '{{param:pdf}}'.", [{"kind": "entity_exists", "collection": "bills", "min_count": 2}], [{"instance_id": "i1", "params": {"pdf": "receipt_a.pdf"}}, {"instance_id": "i2", "params": {"pdf": "receipt_b.pdf"}}, {"instance_id": "i3", "params": {"pdf": "receipt_c.pdf"}}], {"collection": "exports", "row_match": {"filename": "{{param:pdf}}"}}),
                ("lookup_unpaid_total", "ir", "Report the total amount of unpaid bill {{filter:bills:state=unpaid:id}}.", [{"kind": "data_volume", "collection": "bills", "where": {"state": "unpaid"}, "min_count": 1}], [{"instance_id": "i1", "params": {"fmt": "usd"}}, {"instance_id": "i2", "params": {"fmt": "raw"}}, {"instance_id": "i3", "params": {"fmt": "json"}}], {"collection": "answers", "row_match": {"id": "{{filter:bills:state=unpaid:id}}"}}),
                ("archive_settled_bill", "action", "Archive settled bill {{filter:bills:state=settled:id}} under tag '{{param:tag}}'.", [{"kind": "data_volume", "collection": "bills", "where": {"state": "settled"}, "min_count": 1}], [{"instance_id": "i1", "params": {"tag": "FY26-Q1"}}, {"instance_id": "i2", "params": {"tag": "FY26-Q2"}}, {"instance_id": "i3", "params": {"tag": "FY26-Q3"}}], {"collection": "archives", "row_match": {"tag": "{{param:tag}}"}}),
                ("set_recurring_schedule", "action", "Set {{first:bills:id}} to recur '{{param:freq}}' under approver {{user:name}}.", [{"kind": "entity_exists", "collection": "bills", "min_count": 1}], [{"instance_id": "i1", "params": {"freq": "monthly"}}, {"instance_id": "i2", "params": {"freq": "quarterly"}}, {"instance_id": "i3", "params": {"freq": "annually"}}], {"collection": "schedules", "row_match": {"freq": "{{param:freq}}"}}),
            ],
        ),
    }

    # 10. Nextcloud in Chromium (Enterprise Files & Collaboration)
    packs["nextcloud_chromium"] = {
        "app_id": "nextcloud_chromium",
        "domain": "enterprise_files",
        "launch_cmd": ["chromium-browser", "--no-sandbox", "http://127.0.0.1:8302"],
        "os_targets": ["linux_xvfb", "windows_lab", "macos_lab"],
        "data_profiles": _profiles(
            "nc",
            "shared_files",
            "storage_gb",
            lambda p, r: {
                "id": f"NC-{p:02d}{r:03d}",
                "name": f"deck_{p:02d}_{r:03d}.pdf",
                "access": "private" if r % 2 == 1 else "team",
                "tag": "confidential" if r % 4 == 0 else "general",
            },
            base_scalar=50,
        ),
        "scenarios": _make_scenarios(
            "nc",
            ["collaboration", "enterprise", "nextcloud"],
            [
                ("share_file_readonly", "action", "Share {{filter:shared_files:access=private:name}} with '{{param:grantee}}' as read-only and verify on reload.", [{"kind": "data_volume", "collection": "shared_files", "where": {"access": "private"}, "min_count": 1}], [{"instance_id": "i1", "params": {"grantee": "audit@org.io"}}, {"instance_id": "i2", "params": {"grantee": "finance@org.io"}}, {"instance_id": "i3", "params": {"grantee": "legal@org.io"}}], {"collection": "shares", "row_match": {"grantee": "{{param:grantee}}"}}),
                ("add_file_tag", "action", "Add tag '{{param:tag}}' to {{position:shared_files:middle:name}} and confirm it persists.", [{"kind": "entity_exists", "collection": "shared_files", "min_count": 3}], [{"instance_id": "i1", "params": {"tag": "Approved"}}, {"instance_id": "i2", "params": {"tag": "Board"}}, {"instance_id": "i3", "params": {"tag": "confidential"}}], {"collection": "shared_files", "row_match": {"name": "{{position:shared_files:middle:name}}", "tag": "{{param:tag}}"}}),
                ("create_team_folder", "action", "Create team folder '{{param:folder}}' owned by {{user:name}}.", [{"kind": "max_count", "collection": "shared_files", "max_count": 55}], [{"instance_id": "i1", "params": {"folder": "Q4-Launch"}}, {"instance_id": "i2", "params": {"folder": "Security"}}, {"instance_id": "i3", "params": {"folder": "Onboarding"}}], {"collection": "folders", "row_match": {"name": "{{param:folder}}"}}),
                ("move_confidential_file", "action", "Move {{filter:shared_files:tag=confidential:name}} into vault folder '{{param:vault}}'.", [{"kind": "data_volume", "collection": "shared_files", "where": {"tag": "confidential"}, "min_count": 1}], [{"instance_id": "i1", "params": {"vault": "Restricted"}}, {"instance_id": "i2", "params": {"vault": "Compliance"}}, {"instance_id": "i3", "params": {"vault": "Executive"}}], {"collection": "moves", "row_match": {"vault": "{{param:vault}}"}}),
                ("add_comment_on_file", "action", "Post comment '{{param:msg}}' on {{first:shared_files:name}}.", [{"kind": "entity_exists", "collection": "shared_files", "min_count": 1}], [{"instance_id": "i1", "params": {"msg": "Ready for review"}}, {"instance_id": "i2", "params": {"msg": "Updated figures"}}, {"instance_id": "i3", "params": {"msg": "Signed off"}}], {"collection": "comments", "row_match": {"msg": "{{param:msg}}"}}),
                ("favorite_middle_file", "action", "Star {{position:shared_files:middle:name}} as a favorite for {{user:name}}.", [{"kind": "entity_exists", "collection": "shared_files", "min_count": 3}], [{"instance_id": "i1", "params": {"bucket": "fav"}}, {"instance_id": "i2", "params": {"bucket": "pin"}}, {"instance_id": "i3", "params": {"bucket": "top"}}], {"collection": "favorites", "row_match": {"bucket": "{{param:bucket}}"}}),
                ("set_link_expiration", "action", "Create a public link for {{position:shared_files:end:name}} expiring in {{param:days}} days.", [{"kind": "entity_exists", "collection": "shared_files", "min_count": 2}], [{"instance_id": "i1", "params": {"days": 7}}, {"instance_id": "i2", "params": {"days": 14}}, {"instance_id": "i3", "params": {"days": 30}}], {"collection": "links", "row_match": {"days": "{{param:days}}"}}),
                ("count_confidential_files", "ir", "Filter by tag 'confidential' and report the exact file count.", [{"kind": "entity_exists", "collection": "shared_files", "min_count": 4}], [{"instance_id": "i1", "params": {"fmt": "int"}}, {"instance_id": "i2", "params": {"fmt": "text"}}, {"instance_id": "i3", "params": {"fmt": "json"}}], {"collection": "answers", "row_match": {"fmt": "{{param:fmt}}"}}),
                ("rename_shared_file", "action", "Rename {{first:shared_files:name}} to '{{param:new_name}}' and verify after reload.", [{"kind": "entity_exists", "collection": "shared_files", "min_count": 1}], [{"instance_id": "i1", "params": {"new_name": "final_deck_v1.pdf"}}, {"instance_id": "i2", "params": {"new_name": "final_deck_v2.pdf"}}, {"instance_id": "i3", "params": {"new_name": "final_deck_v3.pdf"}}], {"collection": "shared_files", "row_match": {"name": "{{param:new_name}}"}}),
                ("revoke_team_access", "action", "Change access on {{filter:shared_files:access=team:name}} to '{{param:acc}}' and confirm.", [{"kind": "data_volume", "collection": "shared_files", "where": {"access": "team"}, "min_count": 1}], [{"instance_id": "i1", "params": {"acc": "private"}}, {"instance_id": "i2", "params": {"acc": "archived"}}, {"instance_id": "i3", "params": {"acc": "team"}}], {"collection": "shared_files", "row_match": {"name": "{{filter:shared_files:access=team:name}}", "access": "{{param:acc}}"}}),
            ],
        ),
    }

    return packs


def main() -> None:
    out_dir = Path("openadapt_evals/prism/packs")
    out_dir.mkdir(parents=True, exist_ok=True)
    for app_id, pack in build_packs().items():
        path = out_dir / f"{app_id}.json"
        path.write_text(json.dumps(pack, indent=2) + "\n", encoding="utf-8")
        print(f"Wrote {path} ({len(pack['scenarios'])} scenarios, {len(pack['data_profiles'])} profiles)")


if __name__ == "__main__":
    main()
