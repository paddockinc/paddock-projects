# Google Alerts → Outlook → Monday.com Lead Automation

Automatically reads Google Alerts emails from Outlook, extracts construction/development
project leads with OpenAI, and creates items on a Monday.com board — sorted into
region groups, assigned to the regional salesperson, and annotated with an
article summary for the sales team.

## How it works

```
Google Alerts email
      │
      ▼
┌─────────────────┐   Unread emails in a chosen folder
│ outlook_client  │   (Microsoft Graph, MSAL browser login)
└─────────────────┘
      │
      ▼
┌─────────────────┐   GPT extracts each project: name, city, state,
│  lead_parser    │   summary, source URL. State → sales region.
│                 │   Optionally fetches the article and summarizes it.
└─────────────────┘
      │
      ▼
┌─────────────────┐   Creates a board item in the region's group,
│  monday_client  │   assigns the salesperson, posts the article
│                 │   summary as an update, sends a notification.
└─────────────────┘
      │
      ▼
  Email marked read + moved to the processed folder
```

## Files

| File | Purpose |
|---|---|
| `main.py` | Orchestrates the pipeline. Run this. |
| `outlook_client.py` | Microsoft Graph auth + email fetch/move |
| `lead_parser.py` | OpenAI extraction + article summarization |
| `monday_client.py` | Monday.com items, updates, notifications |
| `config.json` | **Your credentials — gitignored, never commit** |
| `config.json.example` | Template to copy |
| `token_cache.json` | Saved Microsoft login — gitignored |

## Setup

### 1. Install dependencies

```bash
pip install -r requirements.txt
```

### 2. Create your config

```bash
copy config.json.example config.json
```

Then fill in every value — see below for exactly where to get each one.

### 3. Run it

```bash
python main.py            # full run
python main.py --dry-run  # parse only, writes nothing to Monday/Outlook
python main.py --debug    # verbose logging
```

**First run:** a browser window opens for Microsoft login. Sign in with the
account whose mailbox holds the alerts. The token is cached in
`token_cache.json`, so later runs are silent.

To run on a schedule, use Windows Task Scheduler — point it at `python.exe`
with `main.py` as the argument and this folder as the working directory.

---

## Where to get each `config.json` value

### `microsoft` — the mailbox that receives the alerts

You need an **App Registration** in Microsoft Entra (Azure). This is a free
5-minute setup — no admin approval needed for these permissions.

1. Go to **entra.microsoft.com** → **Identity → Applications → App registrations**
   → **New registration**.
   - Name: anything, e.g. `Lead Automation`
   - Supported account types: **this organizational directory only**
   - Redirect URI: platform **"Mobile and desktop applications"**,
     URI: `http://localhost`
2. On the app's **Overview** page:
   - `client_id` = **Application (client) ID**
   - `tenant_id` = **Directory (tenant) ID**
3. On **API permissions** → **Add a permission** → **Microsoft Graph** →
   **Delegated permissions**, add: `Mail.Read`, `Mail.ReadWrite`, `User.Read`.
4. `user_email` = the mailbox address that receives the Google Alerts
   (e.g. `you@paddockindustries.com`).
5. `folder_name` = the mail folder the alerts land in (e.g. `"Inbox"`, or a
   subfolder name like `"Google Alerts"` if you have an Outlook rule).
6. `processed_folder_name` = where handled emails get moved. Created
   automatically if it doesn't exist.

### `openai` — the parser brain

- `api_key`: **platform.openai.com** → your profile → **API keys** →
  **Create new secret key**. The account must have billing credits —
  check **Settings → Billing**. Without credits every run returns zero leads.
- `model`: `"gpt-4o"` (or any current chat model).

### `monday` — the sales board

- `api_token`: on monday.com, click your **profile picture → Developers →
  My Access Tokens** → copy the personal API token.
- `board_id`: open the board in a browser — it's the number in the URL:
  `.../boards/18399886002`
- `columns`: the IDs of the board columns the script writes to. To see them,
  enable developer mode: **profile picture → monday.labs → enable
  "Developer Mode"** (or "Column IDs"), then open each column's settings.
  Or run this in the API playground (**Developers → API Playground**):

  ```graphql
  { boards(ids: YOUR_BOARD_ID) { columns { id title type } } }
  ```

  Required columns:

  | Config key | Column type | What it receives |
  |---|---|---|
  | `location` | Text | `City, ST` |
  | `region` | Status | Region label (auto-created if missing) |
  | `source_url` | Link | Article URL ("View Article") |
  | `email_date` | Date | Date the alert email arrived |
  | `sales_manager` | People | The assigned salesperson |

- `salesperson_by_region`: Monday **user IDs** (numbers) per region. Get them
  from the API playground:

  ```graphql
  { users { id name email } }
  ```

  Keep the region keys exactly as shown — they must match `region_mapping`
  and your group names. `"Unknown"` is the fallback assignee for leads whose
  state couldn't be determined.

### `region_mapping` — state → sales territory

Edit freely: map each two-letter state abbreviation to a region name. These
region names must match your **board group names** and the keys in
`salesperson_by_region`.

---

## Monday board setup

Create groups named for your regions, plus a catch-all first:

```
Unassigned      ← first group: receives leads with undetermined region
Northeast
Southeast
Midwest
West
Southwest
```

Matching is by group title: exact match wins, then partial match
(`"Northeast Region"` or `"NE - Northeast"` also work).

## Notes

- **Duplicates**: items are checked by name before creation — safe to re-run.
- **Article summaries**: posted as an *Update* on each item. Some sites
  (paywalls, bot-blockers) can't be fetched; the email snippet is used instead.
- **Leads with no state** land in `Unassigned` — your review queue.
- `config.json` and `token_cache.json` are in `.gitignore`. If either is ever
  committed, rotate the credentials immediately.
