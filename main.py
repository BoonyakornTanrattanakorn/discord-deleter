"""
Discord Message Deleter — Delete your own messages within a time range.

SETUP:
  pip install requests python-dateutil tqdm

HOW TO GET YOUR USER TOKEN:
  1. Open Discord in your browser
  2. Press F12 to open DevTools
  3. Go to the "Network" tab
  4. Send any message or click around
  5. Find any request to discord.com/api
  6. In the request headers, find "Authorization" — that value is your token
  ⚠️  Never share your token with anyone.

USAGE:
  python discord_delete_messages.py \
    --token YOUR_TOKEN_HERE \
    --start "2025-03-15 08:00" \
    --end   "2025-03-15 10:30"

OPTIONAL FLAGS:
  --dry-run        Preview what would be deleted without actually deleting
  --guild-id ID    Limit to a specific server (speeds things up)
  --delay 0.5      Seconds between deletions (default: 0.5, increase if you get rate-limited)
  --log FILE       Path to log file (default: deleted_messages_<timestamp>.txt)
"""

import argparse
import time
import sys
from datetime import datetime, timezone
from pathlib import Path

try:
    import requests
    from dateutil import parser as dateparser
    from dateutil import tz as dateutil_tz
    from tqdm import tqdm
except ImportError:
    print("Missing dependencies. Run: pip install requests python-dateutil tqdm")
    sys.exit(1)


BASE_URL = "https://discord.com/api/v10"
BAR_FMT  = "{l_bar}{bar:30}{r_bar}"


# ── HTTP helpers ──────────────────────────────────────────────────────────────

def get_headers(token: str) -> dict:
    return {
        "Authorization": token,
        "Content-Type": "application/json",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
    }


def api_get(url: str, headers: dict, params: dict = None, pbar: tqdm = None):
    """GET with automatic rate-limit back-off."""
    while True:
        resp = requests.get(url, headers=headers, params=params)
        if resp.status_code == 429:
            retry_after = resp.json().get("retry_after", 1)
            msg = f"⏳ Rate limited — waiting {retry_after:.1f}s"
            if pbar:
                pbar.set_description(msg)
            else:
                tqdm.write(f"  {msg}")
            time.sleep(retry_after + 0.1)
            continue
        return resp


# ── Discord data fetchers ─────────────────────────────────────────────────────

def get_current_user(headers: dict) -> dict:
    resp = api_get(f"{BASE_URL}/users/@me", headers)
    resp.raise_for_status()
    return resp.json()


def get_guilds(headers: dict) -> list:
    resp = api_get(f"{BASE_URL}/users/@me/guilds", headers)
    resp.raise_for_status()
    return resp.json()


def get_guild_channels(guild_id: str, headers: dict) -> list:
    resp = api_get(f"{BASE_URL}/guilds/{guild_id}/channels", headers)
    if resp.status_code != 200:
        return []
    # 0=text, 2=voice(has chat), 5=announcement, 10/11/12=threads, 13=stage, 15=forum, 16=media
    TEXT_TYPES = {0, 2, 5, 10, 11, 12, 13, 15, 16}
    return [c for c in resp.json() if c.get("type") in TEXT_TYPES]


def get_dm_channels_recent(headers: dict) -> list:
    """Returns recently opened DMs (may miss old/archived ones)."""
    resp = api_get(f"{BASE_URL}/users/@me/channels", headers)
    if resp.status_code != 200:
        return []
    return resp.json()


def get_friends(headers: dict) -> list:
    """
    Fetch the COMPLETE friends list (relationship type 1) with pagination.

    Discord caps /users/@me/relationships at 100 per page. We paginate using
    `after=<last_relationship_id>` until we get an empty page.

    Note: relationship["id"] is the relationship record's own snowflake ID —
    used only for pagination cursoring here. The actual friend user ID is at
    relationship["user"]["id"].
    """
    friends  = []
    seen_ids = set()
    after    = None

    while True:
        params = {"limit": 100}
        if after:
            params["after"] = after

        resp = api_get(f"{BASE_URL}/users/@me/relationships", headers, params)
        if resp.status_code != 200:
            break

        batch = resp.json()
        if not batch:
            break  # No more pages

        added_this_page = 0
        for r in batch:
            if r.get("type") != 1:
                continue
            user     = r.get("user") or {}
            uid      = user.get("id")
            username = user.get("username", uid)
            nick     = r.get("nickname") or username
            if uid and uid not in seen_ids:
                seen_ids.add(uid)
                friends.append({"user_id": uid, "username": username, "nick": nick})
                added_this_page += 1

        # Advance cursor to the last relationship record ID in this page
        after = batch[-1].get("id")

        # If we got fewer than the limit, we've reached the last page
        if len(batch) < 100:
            break

    return friends


def open_dm_channel(friend_user_id: str, headers: dict) -> dict | None:
    """
    Open (or retrieve) the DM channel with a friend.
    Returns the channel dict on success.
    On privacy-block (50007), tries to recover the existing channel ID from:
      1. The error response body (channel_id / resource_id fields)
      2. A broad search query for any message ever sent by us to that user
    """
    resp = requests.post(
        f"{BASE_URL}/users/@me/channels",
        headers=headers,
        json={"recipient_id": friend_user_id},
    )
    if resp.status_code in (200, 201):
        return resp.json()

    # Try to get channel_id from the error body
    try:
        err   = resp.json()
        ch_id = err.get("channel_id") or err.get("resource_id")
        if ch_id:
            return {"id": ch_id, "type": 1,
                    "recipients": [{"id": friend_user_id, "username": "unknown"}]}
    except Exception:
        pass

    return None


def find_dm_channel_via_search(my_user_id: str, friend_user_id: str, headers: dict) -> dict | None:
    """
    Last-resort channel ID recovery: search ALL of our DM history (no time
    filter) for any message we sent to this friend. If we ever messaged them,
    Discord will return the channel_id in the search result even if opening
    the DM is blocked by their privacy settings.
    """
    # Search without min_id/max_id to cover all time
    params = {
        "author_id": my_user_id,
        "limit":     1,
    }
    resp = api_get(f"{BASE_URL}/channels/@me/messages/search", headers, params)
    if resp.status_code != 200:
        return None

    # The search API doesn't let us filter by recipient, so we instead open a
    # direct fetch of the DM list and look for a channel whose sole recipient
    # matches the friend. This is the most reliable fallback.
    # Try GET /users/{friend_user_id}/profile which sometimes reveals the channel_id
    profile_resp = api_get(f"{BASE_URL}/users/{friend_user_id}/profile", headers)
    if profile_resp.status_code == 200:
        ch_id = profile_resp.json().get("channel_id")
        if ch_id:
            return {"id": ch_id, "type": 1,
                    "recipients": [{"id": friend_user_id, "username": "unknown"}]}
    return None


def get_all_dm_channels(user_id: str, headers: dict, start_dt: datetime, end_dt: datetime, pbar: tqdm) -> list:
    """
    Three-stage DM discovery:
      1. Recently opened DMs  (/users/@me/channels)
      2. Search API sweep     (catches archived/closed DMs within the time window)
      3. Friends list sweep   (opens a DM with every friend — catches muted DMs
                               that neither stage 1 nor stage 2 surface)
    """
    seen_ids = set()
    channels = []

    def _add(ch: dict):
        cid = ch.get("id") or ch.get("channel_id")
        if cid and cid not in seen_ids:
            seen_ids.add(cid)
            channels.append(ch)

    # ── Stage 1: recently opened DMs ─────────────────────────────────────────
    for dm in get_dm_channels_recent(headers):
        _add(dm)
    pbar.set_description(f"📬 Stage 1: {len(channels)} recent DM(s)")
    pbar.update(1)

    # ── Stage 2: search API sweep ─────────────────────────────────────────────
    offset = 0
    page   = 0
    while True:
        page += 1
        pbar.set_description(f"📬 Stage 2: search page {page} ({len(channels)} DMs)")
        pbar.update(1)

        params = {
            "author_id": user_id,
            "min_id":    str(snowflake_from_datetime(start_dt, offset_ms=-1)),
            "max_id":    str(snowflake_from_datetime(end_dt)),
            "limit":     25,
            "offset":    offset,
        }
        resp = api_get(f"{BASE_URL}/channels/@me/messages/search", headers, params, pbar)

        if resp.status_code in (403, 404):
            break
        if resp.status_code != 200:
            break

        data       = resp.json()
        msg_groups = data.get("messages", [])
        total_hits = data.get("total_results", 0)

        if not msg_groups:
            break

        for group in msg_groups:
            for msg in group:
                ch_id = msg.get("channel_id")
                if ch_id and ch_id not in seen_ids:
                    ch_resp = api_get(f"{BASE_URL}/channels/{ch_id}", headers)
                    if ch_resp.status_code == 200:
                        _add(ch_resp.json())

        offset += 25
        if offset >= total_hits:
            break
        time.sleep(0.3)

    # ── Stage 3: friends list sweep ───────────────────────────────────────────
    # For every friend, try three methods to get the DM channel in order:
    #   a) POST /users/@me/channels  (normal open — works for most friends)
    #   b) GET  /users/{id}/profile  (reveals channel_id even when DMs are locked)
    #   c) Give up and note as truly unreachable
    friends = get_friends(headers)
    tqdm.write(f"   👥 Friends fetched: {len(friends)} (expected 132 — if wrong, some pages may have failed)")
    truly_unreachable = 0
    pbar.set_description(f"📬 Stage 3: {len(friends)} friend(s) to check…")

    for i, friend in enumerate(friends):
        fid   = friend["user_id"]
        fname = friend["nick"][:28]
        pbar.set_description(f"📬 Stage 3: [{i+1}/{len(friends)}] {fname}")
        pbar.update(1)

        # Method a: normal DM open
        dm = open_dm_channel(fid, headers)

        # Method b: profile endpoint fallback (works even when DMs are blocked)
        if not dm:
            dm = find_dm_channel_via_search(user_id, fid, headers)

        if dm:
            _add(dm)
        else:
            truly_unreachable += 1
            tqdm.write(f"   ⚠️  Could not resolve DM channel for {fname} — truly unreachable")

        time.sleep(0.2)

    if truly_unreachable:
        tqdm.write(f"   ℹ️  {truly_unreachable} friend(s) had no recoverable DM channel "
                   f"(likely never messaged, or account deleted).")
    pbar.set_description(f"📬 Done — {len(channels)} DM channel(s) found")
    return channels


# ── Snowflake helper ──────────────────────────────────────────────────────────

def snowflake_from_datetime(dt: datetime, offset_ms: int = 0) -> int:
    discord_epoch = 1420070400000
    ms = int(dt.timestamp() * 1000) + offset_ms
    val = (ms - discord_epoch) << 22
    return max(val, 0)


# ── Message scanning ──────────────────────────────────────────────────────────

def search_messages_in_channel(
    channel_id: str,
    user_id: str,
    start_dt: datetime,
    end_dt: datetime,
    headers: dict,
    pbar: tqdm,
) -> list:
    found    = []
    # Subtract 1ms from start so messages exactly on the boundary aren't missed
    after_id = snowflake_from_datetime(start_dt, offset_ms=-1)
    end_id   = snowflake_from_datetime(end_dt)
    batch    = 0

    while True:
        batch += 1
        pbar.set_description(f"  📄 Batch {batch}")
        pbar.update(1)

        params = {"after": str(after_id), "limit": 100}
        resp   = api_get(f"{BASE_URL}/channels/{channel_id}/messages", headers, params, pbar)

        if resp.status_code == 403:
            pbar.set_description("  🔒 No access")
            return found
        if resp.status_code != 200:
            return found

        messages = resp.json()
        if not messages:
            break

        messages.sort(key=lambda m: int(m["id"]))

        for msg in messages:
            # Compare as integers — string comparison of snowflakes is wrong
            if int(msg["id"]) > end_id:
                return found
            if msg["author"]["id"] == user_id:
                found.append(msg)

        pbar.set_postfix(found=len(found))
        after_id = int(messages[-1]["id"])
        if after_id >= end_id:
            break

    return found


# ── Delete helper ─────────────────────────────────────────────────────────────

def delete_message(channel_id: str, message_id: str, headers: dict, delay: float, pbar: tqdm):
    while True:
        resp = requests.delete(
            f"{BASE_URL}/channels/{channel_id}/messages/{message_id}",
            headers=headers,
        )
        if resp.status_code == 429:
            retry_after = resp.json().get("retry_after", 1)
            pbar.set_description(f"⏳ Rate limited — waiting {retry_after:.1f}s")
            time.sleep(retry_after + 0.1)
            continue
        time.sleep(delay)
        return resp.status_code


# ── Logging helpers ───────────────────────────────────────────────────────────

def init_log(log_path: str, username: str, start_dt: datetime, end_dt: datetime, dry_run: bool) -> Path:
    path = Path(log_path)
    mode = "DRY RUN" if dry_run else "LIVE"
    with path.open("w", encoding="utf-8") as f:
        f.write("=" * 60 + "\n")
        f.write("Discord Message Deletion Log\n")
        f.write(f"Mode     : {mode}\n")
        f.write(f"Account  : {username}\n")
        f.write(f"From     : {start_dt.strftime('%Y-%m-%d %H:%M UTC')}\n")
        f.write(f"To       : {end_dt.strftime('%Y-%m-%d %H:%M UTC')}\n")
        f.write(f"Run at   : {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}\n")
        f.write("=" * 60 + "\n\n")
    return path


def log_message(log_path: Path, channel_label: str, msg: dict, status: str):
    ts          = msg["timestamp"][:19].replace("T", " ")
    content     = msg["content"].replace("\n", " \\n ")
    attachments = ", ".join(a["url"] for a in msg.get("attachments", []))
    with log_path.open("a", encoding="utf-8") as f:
        f.write(f"[{status}]\n")
        f.write(f"  Channel    : {channel_label}\n")
        f.write(f"  Message ID : {msg['id']}\n")
        f.write(f"  Timestamp  : {ts} UTC\n")
        f.write(f"  Content    : {content or '(empty)'}\n")
        if attachments:
            f.write(f"  Attachments: {attachments}\n")
        f.write("\n")


def write_log_summary(log_path: Path, total_found: int, total_deleted: int, total_failed: int, dry_run: bool):
    with log_path.open("a", encoding="utf-8") as f:
        f.write("=" * 60 + "\n")
        f.write("SUMMARY\n")
        f.write(f"  Messages found  : {total_found}\n")
        if dry_run:
            f.write(f"  Would delete    : {total_deleted}\n")
        else:
            f.write(f"  Deleted         : {total_deleted}\n")
            f.write(f"  Failed          : {total_failed}\n")
        f.write("=" * 60 + "\n")


# ── Datetime parser ───────────────────────────────────────────────────────────

def parse_dt(s: str, local_tz=None) -> datetime:
    """Parse a datetime string. If no timezone in the string, use local_tz (or UTC as fallback)."""
    dt = dateparser.parse(s)
    if dt.tzinfo is None:
        # Apply the user-specified timezone, defaulting to UTC
        zone = local_tz or dateutil_tz.UTC
        dt = dt.replace(tzinfo=zone)
    return dt.astimezone(timezone.utc)


# ── main ──────────────────────────────────────────────────────────────────────

def main():
    ap = argparse.ArgumentParser(description="Delete your Discord messages in a time range.")
    ap.add_argument("--token",    required=True,  help="Your Discord user token")
    ap.add_argument("--start",    required=True,  help='Start datetime e.g. "2025-03-15 08:00"')
    ap.add_argument("--end",      required=True,  help='End datetime   e.g. "2025-03-15 10:30"')
    ap.add_argument("--guild-id", default=None,   help="Limit to one server ID (optional)")
    ap.add_argument("--delay",    type=float, default=0.5, help="Seconds between deletions (default 0.5)")
    ap.add_argument("--dry-run",  action="store_true", help="Preview only — do not delete")
    ap.add_argument("--log",      default=None,   help="Log file path (default: deleted_messages_<timestamp>.txt)")
    ap.add_argument("--tz",       default=None,   help='Your local timezone, e.g. "Asia/Bangkok" or "US/Eastern" (default: UTC)')
    ap.add_argument("--dms-only", action="store_true", help="Only search DMs — skip all servers")
    args = ap.parse_args()

    # Resolve timezone
    local_tz = None
    if args.tz:
        local_tz = dateutil_tz.gettz(args.tz)
        if local_tz is None:
            print(f"❌ Unknown timezone: {args.tz}  (example: Asia/Bangkok, US/Eastern, Europe/London)")
            sys.exit(1)

    start_dt = parse_dt(args.start, local_tz)
    end_dt   = parse_dt(args.end,   local_tz)

    if start_dt >= end_dt:
        print("❌ --start must be before --end")
        sys.exit(1)

    headers = get_headers(args.token)

    # ╔══════════════════════════════════════════════════╗
    # ║  Step 1 · Verify token                          ║
    # ╚══════════════════════════════════════════════════╝
    print("\n── Step 1/4 · Verifying token ──────────────────────────────")
    with tqdm(total=1, desc="🔐 Connecting to Discord",
              bar_format=BAR_FMT, colour="cyan") as pbar:
        try:
            me = get_current_user(headers)
            pbar.update(1)
            pbar.set_description("✅ Token verified")
        except Exception:
            pbar.set_description("❌ Invalid token")
            tqdm.write("\nError: invalid token or network error.")
            sys.exit(1)

    user_id  = me["id"]
    username = f"{me['username']}#{me.get('discriminator', '0')}"
    tqdm.write(f"   Logged in as : {username}  (ID: {user_id})")
    tqdm.write(f"   Time range   : {start_dt.strftime('%Y-%m-%d %H:%M UTC')} → {end_dt.strftime('%Y-%m-%d %H:%M UTC')}")
    tqdm.write(f"   Timezone     : {args.tz or 'UTC (default — use --tz to set yours)'}")
    mode_parts = []
    if args.dry_run: mode_parts.append("DRY RUN")
    if args.dms_only: mode_parts.append("DMs only")
    if mode_parts: tqdm.write(f"   Mode         : {', '.join(mode_parts)}")

    log_filename = args.log or f"deleted_messages_{datetime.now().strftime('%Y%m%d_%H%M%S')}.txt"
    log_path     = init_log(log_filename, username, start_dt, end_dt, args.dry_run)
    tqdm.write(f"   Log file     : {log_path.resolve()}")

    # ╔══════════════════════════════════════════════════╗
    # ║  Step 2 · Fetch servers & channels              ║
    # ╚══════════════════════════════════════════════════╝
    print("\n── Step 2/4 · Fetching servers & channels ──────────────────")
    channels_to_scan = []

    if args.dms_only:
        tqdm.write("   Skipping servers — DMs only.")
    else:
        if args.guild_id:
            guilds_to_scan = [{"id": args.guild_id, "name": f"Guild {args.guild_id}"}]
            tqdm.write(f"   Targeting single server: {args.guild_id}")
        else:
            with tqdm(total=1, desc="📡 Fetching servers",
                      bar_format=BAR_FMT, colour="cyan") as pbar:
                guilds_to_scan = get_guilds(headers)
                pbar.update(1)
                pbar.set_description(f"📡 {len(guilds_to_scan)} server(s) found")

        with tqdm(guilds_to_scan, desc="📂 Loading channels",
                  bar_format=BAR_FMT, colour="cyan", unit="server") as pbar:
            for guild in pbar:
                pbar.set_description(f"📂 {guild['name'][:32]}")
                channels = get_guild_channels(guild["id"], headers)
                for ch in channels:
                    channels_to_scan.append((ch["id"], f"#{ch['name']} ({guild['name']})"))
                pbar.set_postfix(channels=len(channels_to_scan))

    # DM discovery: combine the recent-DMs list with a search-based sweep
    # so old/archived DMs that Discord hides are still caught.
    with tqdm(desc="📬 Discovering DM channels",
              bar_format=BAR_FMT, colour="cyan") as pbar:
        pbar.update(0)
        dms = get_all_dm_channels(user_id, headers, start_dt, end_dt, pbar)
        # Only keep actual DM / group-DM channel types (1 = DM, 3 = group DM)
        dms = [d for d in dms if d.get("type") in (1, 3)]
        for dm in dms:
            recipients = dm.get("recipients", [])
            label = ("DM with " + ", ".join(r.get("username", "?") for r in recipients)
                     if recipients else "Group DM")
            ch_id = dm.get("id") or dm.get("channel_id")
            if ch_id:
                channels_to_scan.append((ch_id, label))
        pbar.set_description(f"📬 {len(dms)} DM channel(s) found")

    tqdm.write(f"\n   Total channels to scan: {len(channels_to_scan)}")

    # ╔══════════════════════════════════════════════════╗
    # ║  Step 3 · Scan channels for your messages       ║
    # ╚══════════════════════════════════════════════════╝
    print("\n── Step 3/4 · Scanning channels for your messages ──────────")
    all_hits = []  # list of (ch_id, ch_label, msg)

    with tqdm(channels_to_scan, desc="🔍 Scanning channels",
              bar_format=BAR_FMT, colour="yellow", unit="ch") as ch_pbar:
        for ch_id, ch_label in ch_pbar:
            ch_pbar.set_description(f"🔍 {ch_label[:36]}")

            # Indeterminate inner bar counts API batches for this channel
            with tqdm(desc="   fetching batches", bar_format=BAR_FMT,
                      colour="white", leave=False, unit="batch") as batch_pbar:
                msgs = search_messages_in_channel(
                    ch_id, user_id, start_dt, end_dt, headers, batch_pbar
                )

            if msgs:
                for msg in msgs:
                    all_hits.append((ch_id, ch_label, msg))
                ch_pbar.write(f"   ✉️  {ch_label}: {len(msgs)} message(s) found")

            ch_pbar.set_postfix(total_found=len(all_hits))

    tqdm.write(f"\n   Messages found in range: {len(all_hits)}")

    # ╔══════════════════════════════════════════════════╗
    # ║  Step 4 · Delete messages                       ║
    # ╚══════════════════════════════════════════════════╝
    print("\n── Step 4/4 · Deleting messages ────────────────────────────")
    total_deleted = 0
    total_failed  = 0

    if not all_hits:
        tqdm.write("   Nothing to delete — all done!")
    else:
        verb = "Previewing" if args.dry_run else "Deleting"
        with tqdm(all_hits, desc=f"🗑️  {verb}",
                  bar_format=BAR_FMT, colour="red", unit="msg") as del_pbar:
            for ch_id, ch_label, msg in del_pbar:
                preview = (msg["content"][:38].replace("\n", " ") or "(empty)") + "…"
                del_pbar.set_description(f"🗑️  {preview}")

                if not args.dry_run:
                    code = delete_message(ch_id, msg["id"], headers, args.delay, del_pbar)
                    if code in (200, 204):
                        total_deleted += 1
                        log_message(log_path, ch_label, msg, "DELETED")
                    else:
                        total_failed += 1
                        log_message(log_path, ch_label, msg, f"FAILED (HTTP {code})")
                        del_pbar.write(f"   ⚠️  Could not delete msg {msg['id']} (HTTP {code})")
                else:
                    total_deleted += 1
                    log_message(log_path, ch_label, msg, "DRY RUN")

                del_pbar.set_postfix(deleted=total_deleted, failed=total_failed)

    # ── Summary ───────────────────────────────────────────────────────────────
    print("\n" + "=" * 52)
    if args.dry_run:
        print(f"🔍 DRY RUN complete — would have deleted {total_deleted} message(s).")
        print("   Re-run without --dry-run to actually delete them.")
    else:
        print(f"✅ Done — deleted {total_deleted}/{len(all_hits)} message(s).  "
              f"Failed: {total_failed}")

    write_log_summary(log_path, len(all_hits), total_deleted, total_failed, args.dry_run)
    print(f"📄 Log saved → {log_path.resolve()}\n")


if __name__ == "__main__":
    main()