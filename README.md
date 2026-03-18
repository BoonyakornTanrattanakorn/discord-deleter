# Discord Message Deleter

- Have you ever get your discord hacked and sent crypto scam messages to everything and everyone?
- If so, then this is for you.

**Disclaimer**
- You might get banned by discord for this so, use at your own risk.

**Known Limitations**
- It is able to delete every message in the servers and everyone that is in your DM.
- However, it is not possible to delete message sent to people that aren't in your DM (including people you have talked to but haven't added as friend).

**Requirements**
- Python 3.10 or newer
- pip packages: `requests`, `python-dateutil`, `tqdm`

Install dependencies:

```bash
pip install requests python-dateutil tqdm
```

Alternatively, create a virtual environment first:

```bash
python -m venv .venv
.venv\Scripts\activate    # Windows
pip install -r requirements.txt
```

**Usage**

Run the script with your Discord user token and a start/end datetime (ISO-like or human-friendly):

How to find your token: https://www.youtube.com/watch?v=x6adJbVcc9I

```bash
python main.py \
  --token YOUR_TOKEN_HERE \
  --start "2025-03-15 08:00" \
  --end   "2025-03-15 10:30"
```

Recommended first run (preview only):

```bash
python main.py --token YOUR_TOKEN_HERE --start "2025-03-15 08:00" --end "2025-03-15 10:30" --dry-run
```

**Important flags**
- `--token` (required): Your Discord user token. Keep this secret.
- `--start` (required): Start datetime (local timezone assumed unless `--tz` provided)
- `--end` (required): End datetime
- `--dry-run`: Preview which messages would be deleted without deleting them
- `--guild-id ID`: Limit scanning to a specific server (speeds up server scans)
- `--delay N.N`: Seconds to wait between delete requests (default `0.5`)
- `--log PATH`: Path for the run log (default `deleted_messages_<timestamp>.txt`)
- `--tz ZONE`: Local timezone (e.g. `Asia/Bangkok`, `US/Eastern`) — otherwise UTC is assumed
- `--dms-only`: Only search direct messages and skip servers

**Examples**

- Preview deletions for March 15 (dry run):

```bash
python main.py --token "ABC..." --start "2025-03-15 00:00" --end "2025-03-16 00:00" --dry-run
```

- Delete messages in a single server:

```bash
python main.py --token "ABC..." --start "2025-03-15 08:00" --end "2025-03-15 10:30" --guild-id 123456789012345678
```

**Logs**
The script writes a human-readable log (default `deleted_messages_<timestamp>.txt`) that lists each message found and whether it was deleted or skipped. The log path is printed at runtime.

**Security & warnings**
- Your Discord token is highly sensitive. Do not share it or commit it to source control.
- Using a user token to automate actions may violate Discord's Terms of Service. Use at your own risk.
- Start with `--dry-run` to confirm the script finds the messages you expect before actually deleting.

**Notes**
- This script relies on the Discord HTTP API and includes basic rate-limit handling. If you hit rate limits, increase `--delay`.
- The script may attempt several methods to discover DM channels; it can take longer for accounts with many friends.

**Files**
- Main script: `main.py`
- Example logs: `deleted_messages_YYYYMMDD_HHMMSS.txt`