#!/usr/bin/env python3
"""Generate the 5 declarative real-app PRISM-Desktop packs (JSON data only).

Zero per-app code lives in the PRISM engine. This script emits deterministic
declarative JSON packs for:
1. libreoffice_calc (Office / Spreadsheets)
2. libreoffice_writer (Office / Documents)
3. thunderbird (Communication / Email)
4. gimp (Creative / Image Editing)
5. openemr_chromium (Enterprise / EHR Web-Desktop)

Each pack defines 10 data profiles (with varied record counts and realistic
edge profiles so the offline integrity pipeline actively filters infeasible
and trivial combinations) and 10 parameterized scenarios with 3-4 instances.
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
        "scenarios": [
            {
                "scenario_id": f"calc_s{i:02d}_{slug}",
                "task_type": ttype,
                "instruction_template": tmpl,
                "constraints": constraints,
                "instances": instances,
                "expected_effect": effect,
                "tags": ["spreadsheet", "libreoffice"],
            }
            for i, (slug, ttype, tmpl, constraints, instances, effect) in enumerate(
                [
                    (
                        "filter_overdue_export",
                        "action",
                        "Filter invoices for {{user:name}} with status overdue and export rows above ${{param:min_amt}} to {{param:out_file}}.",
                        [{"kind": "data_volume", "collection": "invoices", "where": {"status": "overdue"}, "min_count": 2}, {"kind": "threshold", "field": "budget_cap", "param_ref": "min_amt"}],
                        [{"instance_id": "i1", "params": {"min_amt": 600, "out_file": "overdue_q1.csv"}}, {"instance_id": "i2", "params": {"min_amt": 1500, "out_file": "overdue_q2.csv"}}, {"instance_id": "i3", "params": {"min_amt": 2500, "out_file": "overdue_q3.csv"}}],
                        {"collection": "exports", "row_match": {"filename": "{{param:out_file}}"}},
                    ),
                    (
                        "update_middle_invoice_status",
                        "action",
                        "Locate invoice {{position:invoices:middle:id}} and mark its status as {{param:new_status}}, then save.",
                        [{"kind": "entity_exists", "collection": "invoices", "min_count": 3}],
                        [{"instance_id": "i1", "params": {"new_status": "approved"}}, {"instance_id": "i2", "params": {"new_status": "archived"}}, {"instance_id": "i3", "params": {"new_status": "paid"}}],
                        {"collection": "invoices", "row_match": {"id": "{{position:invoices:middle:id}}", "status": "{{param:new_status}}"}},
                    ),
                    (
                        "sum_column_formula",
                        "action",
                        "Add a SUM formula for the amount column in sheet {{param:sheet}} and verify the total matches the ledger.",
                        [{"kind": "entity_exists", "collection": "invoices", "min_count": 2}],
                        [{"instance_id": "i1", "params": {"sheet": "Q1"}}, {"instance_id": "i2", "params": {"sheet": "Q2"}}, {"instance_id": "i3", "params": {"sheet": "Annual"}}],
                        {"scalar_field": "exported_flag", "target_value": "yes"},
                    ),
                    (
                        "sort_desc_amount",
                        "action",
                        "Sort the invoices sheet by amount descending and highlight {{first:invoices:id}} in {{param:color}}.",
                        [{"kind": "entity_exists", "collection": "invoices", "min_count": 3}],
                        [{"instance_id": "i1", "params": {"color": "yellow"}}, {"instance_id": "i2", "params": {"color": "green"}}, {"instance_id": "i3", "params": {"color": "blue"}}],
                        {"collection": "highlights", "row_match": {"id": "{{first:invoices:id}}", "color": "{{param:color}}"}},
                    ),
                    (
                        "pivot_by_client",
                        "action",
                        "Create a pivot table summarizing total amount by client on a new tab named {{param:tab}}.",
                        [{"kind": "entity_exists", "collection": "invoices", "min_count": 5}],
                        [{"instance_id": "i1", "params": {"tab": "ClientSummary"}}, {"instance_id": "i2", "params": {"tab": "RevPivot"}}, {"instance_id": "i3", "params": {"tab": "Rollup"}}],
                        {"collection": "tabs", "row_match": {"name": "{{param:tab}}"}},
                    ),
                    (
                        "lookup_first_overdue",
                        "ir",
                        "Find the first overdue invoice ID ({{filter:invoices:status=overdue:id}}) and report its client name.",
                        [{"kind": "data_volume", "collection": "invoices", "where": {"status": "overdue"}, "min_count": 1}],
                        [{"instance_id": "i1", "params": {"fmt": "plain"}}, {"instance_id": "i2", "params": {"fmt": "json"}}, {"instance_id": "i3", "params": {"fmt": "csv"}}],
                        {"collection": "answers", "row_match": {"invoice": "{{filter:invoices:status=overdue:id}}"}},
                    ),
                    (
                        "apply_tax_formula",
                        "action",
                        "Add a tax column computing {{param:rate}}% of amount for every row and save as {{param:out_file}}.",
                        [{"kind": "entity_exists", "collection": "invoices", "min_count": 2}],
                        [{"instance_id": "i1", "params": {"rate": 5, "out_file": "tax_5.xlsx"}}, {"instance_id": "i2", "params": {"rate": 8, "out_file": "tax_8.xlsx"}}, {"instance_id": "i3", "params": {"rate": 13, "out_file": "tax_13.xlsx"}}],
                        {"collection": "exports", "row_match": {"filename": "{{param:out_file}}"}},
                    ),
                    (
                        "freeze_header_row",
                        "action",
                        "Freeze the top {{param:rows}} row(s) and set print orientation to {{param:orient}}.",
                        [{"kind": "entity_exists", "collection": "invoices", "min_count": 1}],
                        [{"instance_id": "i1", "params": {"rows": 1, "orient": "landscape"}}, {"instance_id": "i2", "params": {"rows": 2, "orient": "landscape"}}, {"instance_id": "i3", "params": {"rows": 1, "orient": "portrait"}}],
                        {"collection": "view_prefs", "row_match": {"frozen": "{{param:rows}}", "orient": "{{param:orient}}"}},
                    ),
                    (
                        "append_safe_budget_row",
                        "action",
                        "Append a new invoice row for {{user:name}} with amount ${{safe_amount:budget_cap:0.25}} and status {{param:status}}.",
                        [{"kind": "max_count", "collection": "invoices", "max_count": 55}],
                        [{"instance_id": "i1", "params": {"status": "draft"}}, {"instance_id": "i2", "params": {"status": "pending"}}, {"instance_id": "i3", "params": {"status": "submitted"}}],
                        {"collection": "invoices", "row_match": {"status": "{{param:status}}"}},
                    ),
                    (
                        "report_last_invoice_amt",
                        "ir",
                        "Report the dollar amount of the last invoice ({{position:invoices:end:id}}) in the ledger.",
                        [{"kind": "entity_exists", "collection": "invoices", "min_count": 2}],
                        [{"instance_id": "i1", "params": {"currency": "USD"}}, {"instance_id": "i2", "params": {"currency": "CAD"}}, {"instance_id": "i3", "params": {"currency": "EUR"}}],
                        {"collection": "answers", "row_match": {"id": "{{position:invoices:end:id}}"}},
                    ),
                ],
                start=1,
            )
        ],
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
        "scenarios": [
            {
                "scenario_id": f"writer_s{i:02d}_{slug}",
                "task_type": ttype,
                "instruction_template": tmpl,
                "constraints": constraints,
                "instances": instances,
                "expected_effect": effect,
                "tags": ["document", "libreoffice"],
            }
            for i, (slug, ttype, tmpl, constraints, instances, effect) in enumerate(
                [
                    (
                        "replace_term_and_save",
                        "action",
                        "Replace every occurrence of '{{param:old}}' with '{{param:new}}' in {{first:sections:heading}} and save.",
                        [{"kind": "entity_exists", "collection": "sections", "min_count": 2}],
                        [{"instance_id": "i1", "params": {"old": "Draft", "new": "Approved"}}, {"instance_id": "i2", "params": {"old": "Q1", "new": "Q2"}}, {"instance_id": "i3", "params": {"old": "Internal", "new": "External"}}],
                        {"collection": "edits", "row_match": {"replaced": "{{param:new}}"}},
                    ),
                    (
                        "export_pdf_signed",
                        "action",
                        "Add author {{user:name}} to document properties and export the file as {{param:pdf_name}}.",
                        [{"kind": "entity_exists", "collection": "sections", "min_count": 1}],
                        [{"instance_id": "i1", "params": {"pdf_name": "handbook_v1.pdf"}}, {"instance_id": "i2", "params": {"pdf_name": "policy_final.pdf"}}, {"instance_id": "i3", "params": {"pdf_name": "brief_2026.pdf"}}],
                        {"collection": "exports", "row_match": {"filename": "{{param:pdf_name}}"}},
                    ),
                    (
                        "update_middle_section_state",
                        "action",
                        "Change the status badge of {{position:sections:middle:id}} to {{param:target_state}} and save.",
                        [{"kind": "entity_exists", "collection": "sections", "min_count": 3}],
                        [{"instance_id": "i1", "params": {"target_state": "reviewed"}}, {"instance_id": "i2", "params": {"target_state": "published"}}, {"instance_id": "i3", "params": {"target_state": "final"}}],
                        {"collection": "sections", "row_match": {"id": "{{position:sections:middle:id}}", "state": "{{param:target_state}}"}},
                    ),
                    (
                        "insert_summary_table",
                        "action",
                        "Insert a {{param:rows}}x{{param:cols}} summary table under {{first:sections:heading}}.",
                        [{"kind": "entity_exists", "collection": "sections", "min_count": 2}],
                        [{"instance_id": "i1", "params": {"rows": 3, "cols": 3}}, {"instance_id": "i2", "params": {"rows": 4, "cols": 2}}, {"instance_id": "i3", "params": {"rows": 2, "cols": 4}}],
                        {"collection": "tables", "row_match": {"rows": "{{param:rows}}", "cols": "{{param:cols}}"}},
                    ),
                    (
                        "set_page_margins",
                        "action",
                        "Set page margins to {{param:margin}} inches and enable page numbers in the footer.",
                        [{"kind": "entity_exists", "collection": "sections", "min_count": 1}],
                        [{"instance_id": "i1", "params": {"margin": "1.0"}}, {"instance_id": "i2", "params": {"margin": "0.75"}}, {"instance_id": "i3", "params": {"margin": "0.5"}}],
                        {"collection": "layout", "row_match": {"margin": "{{param:margin}}"}},
                    ),
                    (
                        "add_toc_top",
                        "action",
                        "Insert an automatic Table of Contents titled '{{param:title}}' at the top of the document.",
                        [{"kind": "entity_exists", "collection": "sections", "min_count": 4}],
                        [{"instance_id": "i1", "params": {"title": "Contents"}}, {"instance_id": "i2", "params": {"title": "Overview"}}, {"instance_id": "i3", "params": {"title": "Index"}}],
                        {"collection": "toc", "row_match": {"title": "{{param:title}}"}},
                    ),
                    (
                        "comment_draft_section",
                        "action",
                        "Add a review comment '{{param:note}}' on draft section {{filter:sections:state=draft:id}}.",
                        [{"kind": "data_volume", "collection": "sections", "where": {"state": "draft"}, "min_count": 1}],
                        [{"instance_id": "i1", "params": {"note": "Verify numbers"}}, {"instance_id": "i2", "params": {"note": "Needs legal signoff"}}, {"instance_id": "i3", "params": {"note": "Check citations"}}],
                        {"collection": "comments", "row_match": {"target": "{{filter:sections:state=draft:id}}", "note": "{{param:note}}"}},
                    ),
                    (
                        "enable_track_changes",
                        "action",
                        "Enable Track Changes and append '{{param:clause}}' to {{position:sections:end:heading}}.",
                        [{"kind": "entity_exists", "collection": "sections", "min_count": 2}],
                        [{"instance_id": "i1", "params": {"clause": "Effective immediately."}}, {"instance_id": "i2", "params": {"clause": "Subject to annual audit."}}, {"instance_id": "i3", "params": {"clause": "Reviewed by operations."}}],
                        {"collection": "changes", "row_match": {"clause": "{{param:clause}}"}},
                    ),
                    (
                        "count_draft_sections",
                        "ir",
                        "Report how many sections are currently in draft state for {{user:name}}.",
                        [{"kind": "entity_exists", "collection": "sections", "min_count": 2}],
                        [{"instance_id": "i1", "params": {"label": "draft_count"}}, {"instance_id": "i2", "params": {"label": "pending_sections"}}, {"instance_id": "i3", "params": {"label": "open_drafts"}}],
                        {"collection": "answers", "row_match": {"label": "{{param:label}}"}},
                    ),
                    (
                        "set_header_email",
                        "action",
                        "Add '{{user:email}}' to the document running header aligned {{param:align}}.",
                        [{"kind": "entity_exists", "collection": "sections", "min_count": 1}],
                        [{"instance_id": "i1", "params": {"align": "right"}}, {"instance_id": "i2", "params": {"align": "center"}}, {"instance_id": "i3", "params": {"align": "left"}}],
                        {"collection": "headers", "row_match": {"text": "{{user:email}}", "align": "{{param:align}}"}},
                    ),
                ],
                start=1,
            )
        ],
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
        "scenarios": [
            {
                "scenario_id": f"mail_s{i:02d}_{slug}",
                "task_type": ttype,
                "instruction_template": tmpl,
                "constraints": constraints,
                "instances": instances,
                "expected_effect": effect,
                "tags": ["email", "thunderbird"],
            }
            for i, (slug, ttype, tmpl, constraints, instances, effect) in enumerate(
                [
                    (
                        "move_urgent_to_folder",
                        "action",
                        "Move urgent message {{filter:messages:tag=urgent:id}} into folder '{{param:folder}}'.",
                        [{"kind": "data_volume", "collection": "messages", "where": {"tag": "urgent"}, "min_count": 1}],
                        [{"instance_id": "i1", "params": {"folder": "Escalations"}}, {"instance_id": "i2", "params": {"folder": "ActionRequired"}}, {"instance_id": "i3", "params": {"folder": "Archive"}}],
                        {"collection": "messages", "row_match": {"id": "{{filter:messages:tag=urgent:id}}", "folder": "{{param:folder}}"}},
                    ),
                    (
                        "reply_middle_thread",
                        "action",
                        "Reply to {{position:messages:middle:sender}} on '{{position:messages:middle:subject}}' with '{{param:body}}'.",
                        [{"kind": "entity_exists", "collection": "messages", "min_count": 3}],
                        [{"instance_id": "i1", "params": {"body": "Confirmed, will handle today."}}, {"instance_id": "i2", "params": {"body": "Received, forwarding to billing."}}, {"instance_id": "i3", "params": {"body": "Thanks, updated in the tracker."}}],
                        {"collection": "sent", "row_match": {"to": "{{position:messages:middle:sender}}", "body": "{{param:body}}"}},
                    ),
                    (
                        "create_mail_filter",
                        "action",
                        "Create a message filter matching sender {{first:messages:sender}} that applies tag '{{param:tag}}'.",
                        [{"kind": "entity_exists", "collection": "messages", "min_count": 2}],
                        [{"instance_id": "i1", "params": {"tag": "VIP"}}, {"instance_id": "i2", "params": {"tag": "Billing"}}, {"instance_id": "i3", "params": {"tag": "FollowUp"}}],
                        {"collection": "filters", "row_match": {"sender": "{{first:messages:sender}}", "tag": "{{param:tag}}"}},
                    ),
                    (
                        "save_draft_followup",
                        "action",
                        "Compose a draft to {{position:messages:end:sender}} with subject '{{param:subj}}' and save without sending.",
                        [{"kind": "entity_exists", "collection": "messages", "min_count": 2}],
                        [{"instance_id": "i1", "params": {"subj": "Weekly Sync Notes"}}, {"instance_id": "i2", "params": {"subj": "Audit Checklist"}}, {"instance_id": "i3", "params": {"subj": "Renewal Schedule"}}],
                        {"collection": "drafts", "row_match": {"subject": "{{param:subj}}"}},
                    ),
                    (
                        "star_first_inbox",
                        "action",
                        "Star message {{filter:messages:folder=Inbox:id}} and mark it as {{param:read_state}}.",
                        [{"kind": "data_volume", "collection": "messages", "where": {"folder": "Inbox"}, "min_count": 1}],
                        [{"instance_id": "i1", "params": {"read_state": "unread"}}, {"instance_id": "i2", "params": {"read_state": "read"}}, {"instance_id": "i3", "params": {"read_state": "flagged"}}],
                        {"collection": "flags", "row_match": {"id": "{{filter:messages:folder=Inbox:id}}", "state": "{{param:read_state}}"}},
                    ),
                    (
                        "search_sender_count",
                        "ir",
                        "Search all folders for {{first:messages:sender}} and report the total matching message count.",
                        [{"kind": "entity_exists", "collection": "messages", "min_count": 3}],
                        [{"instance_id": "i1", "params": {"scope": "all"}}, {"instance_id": "i2", "params": {"scope": "inbox"}}, {"instance_id": "i3", "params": {"scope": "archive"}}],
                        {"collection": "answers", "row_match": {"sender": "{{first:messages:sender}}", "scope": "{{param:scope}}"}},
                    ),
                    (
                        "set_signature_block",
                        "action",
                        "Update the account signature for {{user:email}} to '{{user:name}} — {{param:role}}'.",
                        [{"kind": "entity_exists", "collection": "messages", "min_count": 1}],
                        [{"instance_id": "i1", "params": {"role": "Operations"}}, {"instance_id": "i2", "params": {"role": "Billing Lead"}}, {"instance_id": "i3", "params": {"role": "Care Coordinator"}}],
                        {"collection": "signatures", "row_match": {"role": "{{param:role}}"}},
                    ),
                    (
                        "archive_inbox_batch",
                        "action",
                        "Archive the first {{param:n}} Inbox message(s) for {{user:name}}.",
                        [{"kind": "data_volume", "collection": "messages", "where": {"folder": "Inbox"}, "min_count": 3}],
                        [{"instance_id": "i1", "params": {"n": 1}}, {"instance_id": "i2", "params": {"n": 2}}, {"instance_id": "i3", "params": {"n": 3}}],
                        {"collection": "archived_batches", "row_match": {"count": "{{param:n}}"}},
                    ),
                    (
                        "forward_urgent_copy",
                        "action",
                        "Forward {{filter:messages:tag=urgent:id}} to {{param:dest}} with prefix '{{param:prefix}}'.",
                        [{"kind": "data_volume", "collection": "messages", "where": {"tag": "urgent"}, "min_count": 1}],
                        [{"instance_id": "i1", "params": {"dest": "ops@company.org", "prefix": "FYI"}}, {"instance_id": "i2", "params": {"dest": "audit@company.org", "prefix": "REVIEW"}}, {"instance_id": "i3", "params": {"dest": "lead@company.org", "prefix": "URGENT"}}],
                        {"collection": "sent", "row_match": {"to": "{{param:dest}}", "prefix": "{{param:prefix}}"}},
                    ),
                    (
                        "create_subfolder",
                        "action",
                        "Create a new subfolder named '{{param:sub}}' under Inbox.",
                        [{"kind": "max_count", "collection": "messages", "max_count": 55}],
                        [{"instance_id": "i1", "params": {"sub": "Q4-Close"}}, {"instance_id": "i2", "params": {"sub": "Receipts"}}, {"instance_id": "i3", "params": {"sub": "Vendors"}}],
                        {"collection": "folders", "row_match": {"name": "{{param:sub}}"}},
                    ),
                ],
                start=1,
            )
        ],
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
        "scenarios": [
            {
                "scenario_id": f"gimp_s{i:02d}_{slug}",
                "task_type": ttype,
                "instruction_template": tmpl,
                "constraints": constraints,
                "instances": instances,
                "expected_effect": effect,
                "tags": ["image", "gimp"],
            }
            for i, (slug, ttype, tmpl, constraints, instances, effect) in enumerate(
                [
                    (
                        "resize_and_export",
                        "action",
                        "Open {{first:assets:id}}, scale width to {{param:w}}px preserving aspect ratio, and export as {{param:out}}.",
                        [{"kind": "entity_exists", "collection": "assets", "min_count": 1}],
                        [{"instance_id": "i1", "params": {"w": 800, "out": "resized_800.png"}}, {"instance_id": "i2", "params": {"w": 1024, "out": "resized_1024.jpg"}}, {"instance_id": "i3", "params": {"w": 512, "out": "thumb_512.webp"}}],
                        {"collection": "exports", "row_match": {"filename": "{{param:out}}", "width": "{{param:w}}"}},
                    ),
                    (
                        "convert_grayscale",
                        "action",
                        "Convert RGB asset {{filter:assets:mode=RGB:id}} to {{param:mode}} and save.",
                        [{"kind": "data_volume", "collection": "assets", "where": {"mode": "RGB"}, "min_count": 1}],
                        [{"instance_id": "i1", "params": {"mode": "Indexed"}}, {"instance_id": "i2", "params": {"mode": "Grayscale"}}, {"instance_id": "i3", "params": {"mode": "RGB"}}],
                        {"collection": "assets", "row_match": {"id": "{{filter:assets:mode=RGB:id}}", "mode": "{{param:mode}}"}},
                    ),
                    (
                        "rotate_asset",
                        "action",
                        "Rotate {{position:assets:middle:id}} by {{param:deg}} degrees clockwise and export.",
                        [{"kind": "entity_exists", "collection": "assets", "min_count": 3}],
                        [{"instance_id": "i1", "params": {"deg": 90}}, {"instance_id": "i2", "params": {"deg": 180}}, {"instance_id": "i3", "params": {"deg": 270}}],
                        {"collection": "transforms", "row_match": {"id": "{{position:assets:middle:id}}", "deg": "{{param:deg}}"}},
                    ),
                    (
                        "add_text_watermark",
                        "action",
                        "Add text layer '{{user:name}}' in {{param:corner}} corner of {{first:assets:id}} and flatten.",
                        [{"kind": "entity_exists", "collection": "assets", "min_count": 1}],
                        [{"instance_id": "i1", "params": {"corner": "bottom-right"}}, {"instance_id": "i2", "params": {"corner": "top-left"}}, {"instance_id": "i3", "params": {"corner": "bottom-left"}}],
                        {"collection": "watermarks", "row_match": {"corner": "{{param:corner}}"}},
                    ),
                    (
                        "crop_square_center",
                        "action",
                        "Crop {{position:assets:end:id}} to a centered {{param:size}}x{{param:size}} square and save.",
                        [{"kind": "entity_exists", "collection": "assets", "min_count": 2}],
                        [{"instance_id": "i1", "params": {"size": 256}}, {"instance_id": "i2", "params": {"size": 400}}, {"instance_id": "i3", "params": {"size": 512}}],
                        {"collection": "crops", "row_match": {"id": "{{position:assets:end:id}}", "size": "{{param:size}}"}},
                    ),
                    (
                        "adjust_brightness",
                        "action",
                        "Adjust brightness by {{param:delta}} on {{first:assets:id}} and export as {{param:out}}.",
                        [{"kind": "entity_exists", "collection": "assets", "min_count": 1}],
                        [{"instance_id": "i1", "params": {"delta": "+15", "out": "bright_15.png"}}, {"instance_id": "i2", "params": {"delta": "-10", "out": "dark_10.png"}}, {"instance_id": "i3", "params": {"delta": "+25", "out": "bright_25.png"}}],
                        {"collection": "exports", "row_match": {"filename": "{{param:out}}"}},
                    ),
                    (
                        "gaussian_blur_bg",
                        "action",
                        "Apply a {{param:radius}}px Gaussian blur to {{position:assets:middle:id}} and save copy.",
                        [{"kind": "entity_exists", "collection": "assets", "min_count": 3}],
                        [{"instance_id": "i1", "params": {"radius": 3}}, {"instance_id": "i2", "params": {"radius": 6}}, {"instance_id": "i3", "params": {"radius": 10}}],
                        {"collection": "filters", "row_match": {"radius": "{{param:radius}}"}},
                    ),
                    (
                        "inspect_layer_count",
                        "ir",
                        "Open {{position:assets:middle:id}} and report the number of layers in the Layers dock.",
                        [{"kind": "entity_exists", "collection": "assets", "min_count": 3}],
                        [{"instance_id": "i1", "params": {"fmt": "int"}}, {"instance_id": "i2", "params": {"fmt": "text"}}, {"instance_id": "i3", "params": {"fmt": "json"}}],
                        {"collection": "answers", "row_match": {"id": "{{position:assets:middle:id}}"}},
                    ),
                    (
                        "flip_horizontal",
                        "action",
                        "Flip {{first:assets:id}} along the {{param:axis}} axis and save as {{param:out}}.",
                        [{"kind": "entity_exists", "collection": "assets", "min_count": 1}],
                        [{"instance_id": "i1", "params": {"axis": "horizontal", "out": "flip_h.png"}}, {"instance_id": "i2", "params": {"axis": "vertical", "out": "flip_v.png"}}, {"instance_id": "i3", "params": {"axis": "both", "out": "flip_hv.png"}}],
                        {"collection": "exports", "row_match": {"filename": "{{param:out}}"}},
                    ),
                    (
                        "export_jpeg_quality",
                        "action",
                        "Export {{position:assets:end:id}} as JPEG at quality {{param:q}}%.",
                        [{"kind": "entity_exists", "collection": "assets", "min_count": 2}],
                        [{"instance_id": "i1", "params": {"q": 75}}, {"instance_id": "i2", "params": {"q": 85}}, {"instance_id": "i3", "params": {"q": 95}}],
                        {"collection": "exports", "row_match": {"quality": "{{param:q}}"}},
                    ),
                ],
                start=1,
            )
        ],
    }

    # 5. OpenEMR in Chromium (Enterprise EHR Web-Desktop)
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
        "scenarios": [
            {
                "scenario_id": f"ehr_s{i:02d}_{slug}",
                "task_type": ttype,
                "instruction_template": tmpl,
                "constraints": constraints,
                "instances": instances,
                "expected_effect": effect,
                "tags": ["ehr", "enterprise", "openemr"],
            }
            for i, (slug, ttype, tmpl, constraints, instances, effect) in enumerate(
                [
                    (
                        "update_patient_phone",
                        "action",
                        "Open chart for {{position:patients:middle:name}} ({{position:patients:middle:id}}), update phone to {{param:phone}}, save, and reopen to verify.",
                        [{"kind": "entity_exists", "collection": "patients", "min_count": 3}],
                        [{"instance_id": "i1", "params": {"phone": "555-801-2201"}}, {"instance_id": "i2", "params": {"phone": "555-801-3302"}}, {"instance_id": "i3", "params": {"phone": "555-801-4403"}}],
                        {"collection": "patients", "row_match": {"id": "{{position:patients:middle:id}}", "phone": "{{param:phone}}"}},
                    ),
                    (
                        "record_allergy",
                        "action",
                        "Add allergy '{{param:allergy}}' to active patient {{filter:patients:status=active:id}} and confirm it displays after reopening.",
                        [{"kind": "data_volume", "collection": "patients", "where": {"status": "active"}, "min_count": 1}],
                        [{"instance_id": "i1", "params": {"allergy": "Sulfa"}}, {"instance_id": "i2", "params": {"allergy": "Latex"}}, {"instance_id": "i3", "params": {"allergy": "Penicillin"}}],
                        {"collection": "patients", "row_match": {"id": "{{filter:patients:status=active:id}}", "allergy": "{{param:allergy}}"}},
                    ),
                    (
                        "schedule_followup",
                        "action",
                        "Schedule a {{param:visit_type}} appointment for {{first:patients:name}} with {{user:name}} at {{param:slot}}.",
                        [{"kind": "entity_exists", "collection": "patients", "min_count": 1}],
                        [{"instance_id": "i1", "params": {"visit_type": "Follow-up", "slot": "10:00"}}, {"instance_id": "i2", "params": {"visit_type": "Annual Exam", "slot": "14:30"}}, {"instance_id": "i3", "params": {"visit_type": "Lab Review", "slot": "16:00"}}],
                        {"collection": "appointments", "row_match": {"patient": "{{first:patients:id}}", "slot": "{{param:slot}}"}},
                    ),
                    (
                        "add_encounter_note",
                        "action",
                        "Create a new encounter for {{position:patients:end:name}} with chief complaint '{{param:cc}}' and save.",
                        [{"kind": "entity_exists", "collection": "patients", "min_count": 2}],
                        [{"instance_id": "i1", "params": {"cc": "Routine BP check"}}, {"instance_id": "i2", "params": {"cc": "Medication refill"}}, {"instance_id": "i3", "params": {"cc": "Post-op review"}}],
                        {"collection": "encounters", "row_match": {"patient": "{{position:patients:end:id}}", "cc": "{{param:cc}}"}},
                    ),
                    (
                        "toggle_patient_status",
                        "action",
                        "Set patient {{filter:patients:status=inactive:id}} status to '{{param:status}}' and verify on reload.",
                        [{"kind": "data_volume", "collection": "patients", "where": {"status": "inactive"}, "min_count": 1}],
                        [{"instance_id": "i1", "params": {"status": "active"}}, {"instance_id": "i2", "params": {"status": "archived"}}, {"instance_id": "i3", "params": {"status": "inactive"}}],
                        {"collection": "patients", "row_match": {"id": "{{filter:patients:status=inactive:id}}", "status": "{{param:status}}"}},
                    ),
                    (
                        "record_vitals",
                        "action",
                        "Log vitals BP {{param:bp}} and pulse {{param:pulse}} for {{first:patients:name}}.",
                        [{"kind": "entity_exists", "collection": "patients", "min_count": 1}],
                        [{"instance_id": "i1", "params": {"bp": "118/76", "pulse": 68}}, {"instance_id": "i2", "params": {"bp": "124/80", "pulse": 72}}, {"instance_id": "i3", "params": {"bp": "130/84", "pulse": 76}}],
                        {"collection": "vitals", "row_match": {"patient": "{{first:patients:id}}", "bp": "{{param:bp}}"}},
                    ),
                    (
                        "add_medication",
                        "action",
                        "Add medication '{{param:med}}' ({{param:dose}}) to {{position:patients:middle:name}} and verify it persists.",
                        [{"kind": "entity_exists", "collection": "patients", "min_count": 3}],
                        [{"instance_id": "i1", "params": {"med": "Lisinopril", "dose": "10mg"}}, {"instance_id": "i2", "params": {"med": "Metformin", "dose": "500mg"}}, {"instance_id": "i3", "params": {"med": "Atorvastatin", "dose": "20mg"}}],
                        {"collection": "medications", "row_match": {"patient": "{{position:patients:middle:id}}", "med": "{{param:med}}"}},
                    ),
                    (
                        "lookup_patient_phone",
                        "ir",
                        "Open the chart for {{position:patients:middle:name}} and report the phone number on file.",
                        [{"kind": "entity_exists", "collection": "patients", "min_count": 3}],
                        [{"instance_id": "i1", "params": {"fmt": "digits"}}, {"instance_id": "i2", "params": {"fmt": "dashed"}}, {"instance_id": "i3", "params": {"fmt": "raw"}}],
                        {"collection": "answers", "row_match": {"patient": "{{position:patients:middle:id}}"}},
                    ),
                    (
                        "register_new_patient",
                        "action",
                        "Register new patient '{{param:full_name}}' with DOB {{param:dob}} under provider {{user:name}}.",
                        [{"kind": "max_count", "collection": "patients", "max_count": 55}],
                        [{"instance_id": "i1", "params": {"full_name": "Jordan Alvarez", "dob": "1984-03-14"}}, {"instance_id": "i2", "params": {"full_name": "Priya Nair", "dob": "1991-09-22"}}, {"instance_id": "i3", "params": {"full_name": "Owen Gallagher", "dob": "1977-11-05"}}],
                        {"collection": "patients", "row_match": {"name": "{{param:full_name}}"}},
                    ),
                    (
                        "update_insurance_group",
                        "action",
                        "Update primary insurance group number to '{{param:grp}}' for {{first:patients:name}} and save.",
                        [{"kind": "entity_exists", "collection": "patients", "min_count": 1}],
                        [{"instance_id": "i1", "params": {"grp": "GRP-4401"}}, {"instance_id": "i2", "params": {"grp": "GRP-7720"}}, {"instance_id": "i3", "params": {"grp": "GRP-9182"}}],
                        {"collection": "insurance", "row_match": {"patient": "{{first:patients:id}}", "grp": "{{param:grp}}"}},
                    ),
                ],
                start=1,
            )
        ],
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
