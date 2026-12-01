"""
main.py
-------
Google Alerts → Outlook → Monday.com Lead Automation Script

Updated for Delegated Access (Device Code Flow).
No admin consent required.
"""

import argparse
import json
import logging
import sys
from pathlib import Path

from outlook_client import OutlookClient
from lead_parser import LeadParser
from monday_client import MondayClient


# ------------------------------------------------------------------
# Logging Setup
# ------------------------------------------------------------------

def setup_logging(debug: bool = False) -> None:
    level = logging.DEBUG if debug else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=[
            logging.StreamHandler(sys.stdout),
        ],
    )


# ------------------------------------------------------------------
# Config Loading
# ------------------------------------------------------------------

def load_config(config_path: str) -> dict:
    path = Path(config_path)
    if not path.exists():
        raise FileNotFoundError(
            f"Configuration file not found: {config_path}\n"
            "Copy config.json.example to config.json and fill in your credentials."
        )
    with open(path, "r") as f:
        config = json.load(f)

    # Validate required keys
    required_keys = [
        ("microsoft", "client_id"),
        ("openai", "api_key"),
        ("monday", "api_token"),
        ("monday", "board_id"),
    ]
    missing = []
    for section, key in required_keys:
        val = config.get(section, {}).get(key, "")
        if not val or val.startswith("YOUR_"):
            missing.append(f"{section}.{key}")
    if missing:
        raise ValueError(
            f"The following required config values are not set:\n"
            + "\n".join(f"  - {m}" for m in missing)
            + "\n\nPlease edit config.json and fill in all required credentials."
        )
    return config


# ------------------------------------------------------------------
# Main Orchestration
# ------------------------------------------------------------------

def run(config: dict, dry_run: bool = False) -> dict:
    """Main pipeline execution."""
    logger = logging.getLogger("main")
    summary = {
        "emails_fetched": 0,
        "leads_extracted": 0,
        "items_created": 0,
        "notifications_sent": 0,
        "duplicates_skipped": 0,
        "errors": [],
    }

    # --- Step 1: Authenticate with Microsoft Graph ---
    logger.info("=== Step 1: Connecting to Outlook (Delegated Access) ===")
    outlook = OutlookClient(config["microsoft"])
    try:
        outlook.authenticate()
    except Exception as e:
        logger.error(f"Microsoft Graph authentication failed: {e}")
        summary["errors"].append(f"Auth failed: {e}")
        return summary

    # --- Step 2: Fetch unread Google Alerts emails ---
    logger.info("=== Step 2: Fetching unread Google Alerts emails ===")
    try:
        emails = outlook.fetch_unread_alerts()
        summary["emails_fetched"] = len(emails)
    except Exception as e:
        logger.error(f"Failed to fetch emails: {e}")
        summary["errors"].append(f"Email fetch failed: {e}")
        return summary

    if not emails:
        logger.info("No new emails found. Nothing to process.")
        return summary

    # --- Step 3: Initialize LLM parser and Monday.com client ---
    logger.info("=== Step 3: Initializing parsers and API clients ===")
    parser = LeadParser(config["openai"], config["region_mapping"])
    monday = MondayClient(
        config["monday"],
        config["monday"].get("salesperson_by_region", {}),
    )

    if not dry_run:
        try:
            monday.fetch_board_groups()
        except Exception as e:
            logger.error(f"Failed to connect to Monday.com: {e}")
            summary["errors"].append(f"Monday.com connection failed: {e}")
            return summary

    # --- Step 4: Process each email ---
    logger.info(f"=== Step 4: Processing {len(emails)} email(s) ===")
    for email in emails:
        logger.info(f"Processing: '{email['subject']}'")

        try:
            leads = parser.parse_email(email)
        except Exception as e:
            logger.error(f"Failed to parse email: {e}")
            summary["errors"].append(f"Parse error: {e}")
            continue

        if not leads:
            if not dry_run:
                outlook.mark_as_processed(email["id"])
            continue

        summary["leads_extracted"] += len(leads)

        for lead in leads:
            if dry_run:
                logger.info(f"  [DRY RUN] Would create lead: '{lead.project_name}'")
                continue

            try:
                if monday.item_exists(lead.project_name):
                    summary["duplicates_skipped"] += 1
                    continue
            except Exception: pass

            item_id = monday.create_lead_item(lead)
            if item_id:
                summary["items_created"] += 1
                lead.article_summary = parser.summarize_article(lead.source_url) or lead.summary
                if lead.article_summary:
                    monday.post_item_update(
                        item_id,
                        f"<b>Article Summary</b><br>{lead.article_summary}",
                    )
                monday.notify_salesperson(lead, item_id)
                summary["notifications_sent"] += 1

        if not dry_run:
            try:
                outlook.mark_as_processed(email["id"])
            except Exception as e:
                logger.warning(f"  Could not mark email as processed: {e}")

    logger.info("=== Run Complete ===")
    return summary


def main():
    parser = argparse.ArgumentParser(description="Google Alerts → Outlook → Monday.com")
    parser.add_argument("--config", default="config.json")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--debug", action="store_true")
    args = parser.parse_args()

    setup_logging(debug=args.debug)
    logger = logging.getLogger("main")

    try:
        config = load_config(args.config)
    except Exception as e:
        logger.error(str(e))
        sys.exit(1)

    run(config, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
