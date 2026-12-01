"""
outlook_client.py
-----------------
Handles Microsoft Graph API authentication and Outlook email operations.

Updated to use MSAL Interactive Browser Login to bypass Conditional Access
policies that block the Device Code flow.
"""

import json
import logging
import os
import requests
from typing import Optional

import msal

logger = logging.getLogger(__name__)

GRAPH_BASE = "https://graph.microsoft.com/v1.0"
CACHE_FILE = "token_cache.json"
# Note: 'offline_access', 'openid', and 'profile' are reserved and added automatically by MSAL.
SCOPES = ["Mail.Read", "Mail.ReadWrite", "User.Read"]


class OutlookClient:
    """Client for interacting with Outlook via Microsoft Graph API (MSAL Interactive)."""

    def __init__(self, config: dict):
        self.client_id = config["client_id"]
        self.tenant_id = config.get("tenant_id", "common")
        self.user_email = config["user_email"]
        self.folder_name = config["folder_name"]
        self.processed_folder_name = config.get("processed_folder_name", "Google Alerts - Processed")
        
        self.authority = f"https://login.microsoftonline.com/{self.tenant_id}"
        self._access_token: Optional[str] = None
        
        # Initialize MSAL Public Client
        self.app = msal.PublicClientApplication(
            self.client_id,
            authority=self.authority,
            token_cache=self._setup_cache()
        )

    def _setup_cache(self) -> msal.SerializableTokenCache:
        """Initialize and load the token cache from file."""
        cache = msal.SerializableTokenCache()
        if os.path.exists(CACHE_FILE):
            with open(CACHE_FILE, "r") as f:
                cache.deserialize(f.read())
        return cache

    def _save_cache(self, cache: msal.SerializableTokenCache) -> None:
        """Save the token cache to file."""
        if cache.has_state_changed:
            with open(CACHE_FILE, "w") as f:
                f.write(cache.serialize())

    # ------------------------------------------------------------------
    # Authentication (Interactive Browser Flow)
    # ------------------------------------------------------------------

    def authenticate(self) -> None:
        """Authenticate using cached tokens or Interactive Browser Login."""
        # 1. Try to get token from cache silently
        accounts = self.app.get_accounts()
        result = None
        
        if accounts:
            logger.info(f"Found existing account in cache: {accounts[0]['username']}")
            result = self.app.acquire_token_silent(SCOPES, account=accounts[0])

        # 2. If no cached token, start interactive login
        if not result:
            logger.info("No valid cached token found. Opening browser for login...")
            print("\n" + "="*60)
            print(" ACTION REQUIRED: A browser window will open for Outlook login.")
            print(" If it doesn't open automatically, check your taskbar.")
            print("="*60 + "\n")
            
            result = self.app.acquire_token_interactive(scopes=SCOPES)
            
        if "access_token" in result:
            self._access_token = result["access_token"]
            self._save_cache(self.app.token_cache)
            logger.info("Authentication successful.")
        else:
            error = result.get("error")
            error_desc = result.get("error_description")
            raise RuntimeError(f"Authentication failed: {error} - {error_desc}")

    @property
    def headers(self) -> dict:
        if not self._access_token:
            raise RuntimeError("Not authenticated. Call authenticate() first.")
        return {
            "Authorization": f"Bearer {self._access_token}",
            "Content-Type": "application/json",
        }

    # ------------------------------------------------------------------
    # Folder Operations
    # ------------------------------------------------------------------

    def _get_folder_id(self, folder_name: str) -> Optional[str]:
        url = f"{GRAPH_BASE}/me/mailFolders"
        params = {"$filter": f"displayName eq '{folder_name}'", "$select": "id,displayName"}
        response = requests.get(url, headers=self.headers, params=params, timeout=30)
        response.raise_for_status()
        folders = response.json().get("value", [])
        if not folders:
            return self._search_child_folders(folder_name)
        return folders[0]["id"]

    def _search_child_folders(self, folder_name: str) -> Optional[str]:
        url = f"{GRAPH_BASE}/me/mailFolders/inbox/childFolders"
        params = {"$select": "id,displayName"}
        response = requests.get(url, headers=self.headers, params=params, timeout=30)
        response.raise_for_status()
        for folder in response.json().get("value", []):
            if folder["displayName"].lower() == folder_name.lower():
                return folder["id"]
        return None

    def _ensure_processed_folder(self) -> str:
        folder_id = self._get_folder_id(self.processed_folder_name)
        if folder_id:
            return folder_id
        
        url = f"{GRAPH_BASE}/me/mailFolders"
        payload = {"displayName": self.processed_folder_name}
        response = requests.post(url, headers=self.headers, json=payload, timeout=30)
        response.raise_for_status()
        return response.json()["id"]

    # ------------------------------------------------------------------
    # Email Retrieval
    # ------------------------------------------------------------------

    def fetch_unread_alerts(self) -> list[dict]:
        folder_id = self._get_folder_id(self.folder_name)
        if not folder_id:
            logger.warning(f"Folder '{self.folder_name}' not found.")
            return []

        url = f"{GRAPH_BASE}/me/mailFolders/{folder_id}/messages"
        params = {
            "$filter": "isRead eq false",
            "$select": "id,subject,body,receivedDateTime,sender,webLink",
            "$top": 50,
            "$orderby": "receivedDateTime asc",
        }

        messages = []
        while url:
            response = requests.get(url, headers=self.headers, params=params, timeout=30)
            response.raise_for_status()
            data = response.json()
            for msg in data.get("value", []):
                messages.append({
                    "id": msg["id"],
                    "subject": msg.get("subject", ""),
                    "body_html": msg.get("body", {}).get("content", ""),
                    "received_at": msg.get("receivedDateTime", ""),
                    "sender": msg.get("sender", {}).get("emailAddress", {}).get("address", ""),
                    "web_link": msg.get("webLink", ""),
                })
            url = data.get("@odata.nextLink")
            params = {}

        logger.info(f"Fetched {len(messages)} unread message(s).")
        return messages

    def mark_as_processed(self, message_id: str) -> None:
        url = f"{GRAPH_BASE}/me/messages/{message_id}"
        requests.patch(url, headers=self.headers, json={"isRead": True}, timeout=30).raise_for_status()

        processed_folder_id = self._ensure_processed_folder()
        move_url = f"{GRAPH_BASE}/me/messages/{message_id}/move"
        requests.post(
            move_url,
            headers=self.headers,
            json={"destinationId": processed_folder_id},
            timeout=30,
        ).raise_for_status()
        logger.info(f"Message processed.")
