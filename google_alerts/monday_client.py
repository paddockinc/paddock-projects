"""
monday_client.py
----------------
Handles all interactions with the Monday.com GraphQL API:
  - Fetching board groups (regions)
  - Creating new lead items in the correct group
  - Sending in-app notifications to the assigned salesperson
"""

import json
import logging
import requests
from typing import Optional

from lead_parser import ParsedLead

logger = logging.getLogger(__name__)

MONDAY_API_URL = "https://api.monday.com/v2"


class MondayClient:
    """Client for the Monday.com GraphQL API."""

    def __init__(self, config: dict, salesperson_map: dict):
        """
        Args:
            config: The 'monday' section of config.json
            salesperson_map: Dict mapping region name -> Monday.com user ID
        """
        self.api_token = config["api_token"]
        self.board_id = config["board_id"]
        self.columns = config.get("columns", {})
        self.salesperson_map = salesperson_map
        self._group_cache: Optional[dict[str, str]] = None  # group title -> group id

    @property
    def headers(self) -> dict:
        return {
            "Authorization": self.api_token,
            "Content-Type": "application/json",
            "API-Version": "2024-01",
        }

    # ------------------------------------------------------------------
    # GraphQL Helper
    # ------------------------------------------------------------------

    def _run_query(self, query: str, variables: Optional[dict] = None) -> dict:
        """Execute a GraphQL query or mutation against the Monday.com API."""
        payload = {"query": query}
        if variables:
            payload["variables"] = variables
        response = requests.post(
            MONDAY_API_URL,
            headers=self.headers,
            json=payload,
            timeout=30,
        )
        response.raise_for_status()
        data = response.json()
        if "errors" in data:
            raise RuntimeError(f"Monday.com API error: {data['errors']}")
        return data.get("data", {})

    # ------------------------------------------------------------------
    # Board / Group Operations
    # ------------------------------------------------------------------

    def fetch_board_groups(self) -> dict[str, str]:
        """
        Fetch all groups on the board and return a dict of {group_title: group_id}.
        Results are cached for the lifetime of the client instance.
        """
        if self._group_cache is not None:
            return self._group_cache

        query = """
        query($board_id: [ID!]) {
          boards(ids: $board_id) {
            groups {
              id
              title
            }
          }
        }
        """
        data = self._run_query(query, {"board_id": [self.board_id]})
        groups = data.get("boards", [{}])[0].get("groups", [])
        self._group_cache = {g["title"]: g["id"] for g in groups}
        logger.info(f"Board groups loaded: {list(self._group_cache.keys())}")
        return self._group_cache

    def find_group_for_region(self, region: str) -> Optional[str]:
        """
        Find the Monday.com group ID that best matches the given region name.
        Performs a case-insensitive partial match so 'Northeast' matches
        a group titled 'Northeast Region' or 'NE - Northeast'.

        Returns the group ID or None if no match is found.
        """
        groups = self.fetch_board_groups()
        region_lower = region.lower()
        # Exact match first so 'West' can't land in 'Midwest'/'Southwest'
        for title, group_id in groups.items():
            if title.lower() == region_lower:
                return group_id
        # Partial match for titles like 'Northeast Region' or 'NE - Northeast'
        for title, group_id in groups.items():
            if region_lower in title.lower() or title.lower() in region_lower:
                return group_id
        # Fallback: return the first group (top of board)
        if groups:
            fallback_id = list(groups.values())[0]
            logger.warning(
                f"No group matched region '{region}'. Falling back to first group: "
                f"'{list(groups.keys())[0]}' (ID: {fallback_id})"
            )
            return fallback_id
        return None

    # ------------------------------------------------------------------
    # Item Creation
    # ------------------------------------------------------------------

    def create_lead_item(self, lead: ParsedLead) -> Optional[str]:
        """
        Create a new item on the Monday.com board for the given lead.

        Returns the new item's ID, or None on failure.
        """
        group_id = self.find_group_for_region(lead.region)

        # Build column values JSON
        column_values = {}

        # Location text column (Format: "City, ST")
        if self.columns.get("location"):
            location_str = lead.location
            if (
                lead.state_abbr
                and lead.state_abbr != "Unknown"
                and not location_str.rstrip().upper().endswith(lead.state_abbr)
            ):
                location_str = f"{lead.location}, {lead.state_abbr}"
            column_values[self.columns["location"]] = location_str

        # Region status column (if configured separately from groups)
        if self.columns.get("region"):
            column_values[self.columns["region"]] = {"label": lead.region}

        # Sales Manager (People Column)
        user_id = self.salesperson_map.get(lead.region) or self.salesperson_map.get("Unknown")
        sales_manager_col = self.columns.get("sales_manager")
        
        if sales_manager_col and user_id:
            if not str(user_id).startswith("MONDAY_USER_ID"):
                logger.info(f"  Assigning user ID {user_id} to column '{sales_manager_col}' for region '{lead.region}'")
                column_values[sales_manager_col] = {
                    "personsAndTeams": [{"id": int(user_id), "kind": "person"}]
                }
            else:
                logger.warning(f"  Skipping assignment: User ID for region '{lead.region}' is still a placeholder.")
        else:
            logger.warning(f"  Skipping assignment: Missing column ID ('{sales_manager_col}') or user ID ('{user_id}').")

        # Source URL / link column
        if self.columns.get("source_url") and lead.source_url:
            column_values[self.columns["source_url"]] = {
                "url": lead.source_url,
                "text": "View Article",
            }

        # Date column (email received date)
        if self.columns.get("email_date") and lead.email_received_at:
            date_str = lead.email_received_at[:10]  # "YYYY-MM-DD"
            column_values[self.columns["email_date"]] = {"date": date_str}

        column_values_json = json.dumps(column_values)

        mutation = """
        mutation($board_id: ID!, $group_id: String, $item_name: String!, $column_values: JSON!) {
          create_item(
            board_id: $board_id
            group_id: $group_id
            item_name: $item_name
            column_values: $column_values
            create_labels_if_missing: true
          ) {
            id
            name
            url
          }
        }
        """
        variables = {
            "board_id": self.board_id,
            "group_id": group_id,
            "item_name": lead.project_name,
            "column_values": column_values_json,
        }

        try:
            data = self._run_query(mutation, variables)
            item = data.get("create_item", {})
            item_id = item.get("id")
            item_url = item.get("url", "")
            logger.info(
                f"Created Monday.com item: '{lead.project_name}' "
                f"(ID: {item_id}) in group '{lead.region}' -> {item_url}"
            )
            return item_id
        except Exception as e:
            logger.error(f"Failed to create Monday.com item for '{lead.project_name}': {e}")
            return None

    # ------------------------------------------------------------------
    # Notifications
    # ------------------------------------------------------------------

    def notify_salesperson(self, lead: ParsedLead, item_id: str) -> bool:
        """
        Send an in-app Monday.com notification to the salesperson assigned
        to the lead's region.

        Returns True on success, False on failure.
        """
        user_id = self.salesperson_map.get(lead.region) or self.salesperson_map.get("Unknown")
        if not user_id or user_id.startswith("MONDAY_USER_ID"):
            logger.warning(
                f"No valid Monday.com user ID configured for region '{lead.region}'. "
                "Skipping notification. Please update salesperson_by_region in config.json."
            )
            return False

        notification_text = (
            f"New lead in your region ({lead.region}): "
            f"'{lead.project_name}' — {lead.location}. "
            f"{lead.summary}"
        )

        mutation = """
        mutation($user_id: ID!, $target_id: ID!, $text: String!, $target_type: NotificationTargetType!) {
          create_notification(
            user_id: $user_id
            target_id: $target_id
            text: $text
            target_type: $target_type
          ) {
            text
          }
        }
        """
        variables = {
            "user_id": str(user_id),
            "target_id": str(item_id),
            "text": notification_text,
            "target_type": "Project",
        }

        try:
            self._run_query(mutation, variables)
            logger.info(
                f"Notification sent to user {user_id} for lead '{lead.project_name}'."
            )
            return True
        except Exception as e:
            logger.error(f"Failed to send notification to user {user_id}: {e}")
            return False

    # ------------------------------------------------------------------
    # Item Updates
    # ------------------------------------------------------------------

    def post_item_update(self, item_id: str, body: str) -> bool:
        """
        Post an update (note) on an existing item. The body supports basic
        HTML formatting (<b>, <p>, <br>, <a>).

        Returns True on success, False on failure.
        """
        mutation = """
        mutation($item_id: ID!, $body: String!) {
          create_update(item_id: $item_id, body: $body) {
            id
          }
        }
        """
        try:
            self._run_query(mutation, {"item_id": str(item_id), "body": body})
            logger.info(f"Posted update on item {item_id}.")
            return True
        except Exception as e:
            logger.error(f"Failed to post update on item {item_id}: {e}")
            return False

    # ------------------------------------------------------------------
    # Duplicate Check
    # ------------------------------------------------------------------

    def item_exists(self, project_name: str) -> bool:
        """
        Check if an item with the same project name already exists on the board.
        This prevents duplicate entries when the script is run multiple times.
        """
        query = """
        query($board_id: [ID!], $term: String!) {
          items_page_by_column_values(
            board_id: $board_id
            columns: [{column_id: "name", column_values: [$term]}]
            limit: 1
          ) {
            items {
              id
              name
            }
          }
        }
        """
        try:
            data = self._run_query(query, {"board_id": self.board_id, "term": project_name})
            items = data.get("items_page_by_column_values", {}).get("items", [])
            return len(items) > 0
        except Exception as e:
            logger.warning(f"Duplicate check failed (will proceed with creation): {e}")
            return False
