#!/usr/bin/env python3
"""
fix_aw_artwork.py — Achievement Watcher artwork repair tool
============================================================

Repairs blank or broken game artwork in Achievement Watcher caused by Steam's
2024 CDN migration. AW's cached schema files still point at the dead host
`cdn.akamai.steamstatic.com`, so headers, backgrounds, and portraits don't
load. This script asks Steam's official storefront API for each game's
current image URLs and rewrites the cache.

Usage:
    Just double-click the script, or run:
        python fix_aw_artwork.py

    Advanced (CLI flags):
        python fix_aw_artwork.py --yes              # skip confirmation
        python fix_aw_artwork.py --dry-run          # preview only
        python fix_aw_artwork.py --appid 2215200    # one specific game
        python fix_aw_artwork.py --fields header,background,portrait,icon
        python fix_aw_artwork.py --dir "C:\\some\\path\\schema"  # custom dir
        python fix_aw_artwork.py --debug-assets 730 # dump API response for one game

Safety:
    - Confirms before writing anything by default.
    - Backs up every modified file as <file>.bak.
    - Skips fields that already look current.
    - No external dependencies (pure Python stdlib).

Requires: Python 3.8+
Project:  https://github.com/<your-username>/aw-artwork-fix
License:  MIT
"""

import argparse
import glob
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

API_ENDPOINT = "https://api.steampowered.com/IStoreBrowseService/GetItems/v1/"
ASSET_HOST   = "https://shared.steamstatic.com/store_item_assets/"
ICON_HOST    = "https://cdn.akamai.steamstatic.com/steamcommunity/public/images/apps/"

# URLs containing any of these are AW's broken cached values.
STALE_MARKERS = (
    "akamai.steamstatic.com",
    "steamcdn-a.akamaihd.net/steam/apps",
)

# Map AW schema field -> ordered list of API asset keys to try.
# Higher-resolution _2x variants come first; falls back to 1x for older games.
ASSET_KEY_MAP = {
    "header":     ["header_2x", "header"],
    "background": ["library_hero_2x", "library_hero", "page_background", "raw_page_background"],
    "portrait":   ["library_capsule_2x", "library_capsule"],
    # 'icon' is handled specially -- see build_icon_url().
}

BATCH_SIZE = 25
THROTTLE_SECONDS = 1.0
TIMEOUT = 25

DEFAULT_FIELDS = ("header", "background", "portrait")  # icon left alone by default
ALL_FIELDS = tuple(ASSET_KEY_MAP.keys()) + ("icon",)


# ---------------------------------------------------------------------------
# Pretty output helpers
# ---------------------------------------------------------------------------

def banner():
    print("=" * 60)
    print(" Achievement Watcher Artwork Fixer")
    print("=" * 60)
    print()

def ok(msg):    print(f"  \u2713 {msg}")
def warn(msg):  print(f"  ! {msg}")
def err(msg):   print(f"  X {msg}")
def info(msg):  print(f"    {msg}")

def confirm(prompt, default_no=True):
    suffix = "[y/N]" if default_no else "[Y/n]"
    try:
        ans = input(f"  ? {prompt} {suffix}: ").strip().lower()
    except EOFError:
        return False
    if not ans:
        return not default_no
    return ans in ("y", "yes")

def pause_if_interactive():
    """Keep window open when launched by double-click."""
    if sys.stdin.isatty() and sys.stdout.isatty():
        try:
            input("\n  Press Enter to exit...")
        except EOFError:
            pass


# ---------------------------------------------------------------------------
# Directory detection
# ---------------------------------------------------------------------------

def find_schema_dir(custom=None):
    """Return the path to AW's schema cache or None if not found."""
    if custom:
        return custom if os.path.isdir(custom) else None

    candidates = []
    appdata = os.environ.get("APPDATA")
    if appdata:
        candidates.append(os.path.join(appdata, "Achievement Watcher", "steam_cache", "schema"))
    # Some users may have manually placed AW somewhere else; surface common spots
    home = os.path.expanduser("~")
    candidates += [
        os.path.join(home, "AppData", "Roaming", "Achievement Watcher", "steam_cache", "schema"),
    ]
    for c in candidates:
        if os.path.isdir(c):
            return c
    return None


def help_locate():
    print()
    err("Could not find Achievement Watcher's schema cache.")
    info("Expected location (Windows):")
    info(r"  %APPDATA%\Achievement Watcher\steam_cache\schema")
    info("")
    info("If Achievement Watcher is installed elsewhere, run with:")
    info("  python fix_aw_artwork.py --dir \"C:\\path\\to\\schema\"")
    info("")
    info("If AW isn't installed, get it from https://xan105.github.io/Achievement-Watcher/")


# ---------------------------------------------------------------------------
# Steam storefront API
# ---------------------------------------------------------------------------

def fetch_assets(appids):
    """Batch-call IStoreBrowseService/GetItems. Returns {appid_str: assets_dict}."""
    input_json = json.dumps({
        "ids": [{"appid": int(a)} for a in appids],
        "context": {"country_code": "US"},
        "data_request": {"include_assets": True},
    }, separators=(",", ":"))
    url = API_ENDPOINT + "?input_json=" + urllib.parse.quote(input_json)
    req = urllib.request.Request(url, headers={
        "User-Agent": "fix-aw-artwork/1.0",
        "Accept": "application/json",
    })
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.HTTPError, urllib.error.URLError,
            json.JSONDecodeError, TimeoutError) as e:
        warn(f"API batch failed (starting at appid {appids[0]}): {e}")
        return {}

    items = (payload.get("response") or {}).get("store_items") or []
    out = {}
    for it in items:
        appid = it.get("appid")
        if appid is None:
            continue
        out[str(appid)] = it.get("assets") or {}
    return out


def build_asset_url(assets, asset_key):
    if not assets:
        return None
    fmt = assets.get("asset_url_format")
    value = assets.get(asset_key)
    if not fmt or not value:
        return None
    return ASSET_HOST + fmt.replace("${FILENAME}", value)


def build_icon_url(assets, appid):
    icon_hash = (assets or {}).get("community_icon")
    if not icon_hash:
        return None
    return f"{ICON_HOST}{appid}/{icon_hash}.jpg"


def resolve_field(assets, field, appid):
    if field == "icon":
        url = build_icon_url(assets, appid)
        return (url, "community_icon") if url else (None, None)
    for key in ASSET_KEY_MAP.get(field, []):
        url = build_asset_url(assets, key)
        if url:
            return url, key
    return None, None


def url_looks_stale(url):
    return not url or any(m in url for m in STALE_MARKERS)


# ---------------------------------------------------------------------------
# Schema scanning + apply
# ---------------------------------------------------------------------------

def collect_targets(schema_dir, only_appids, fields):
    files = sorted(set(
        glob.glob(os.path.join(schema_dir, "**", "*.db"),   recursive=True) +
        glob.glob(os.path.join(schema_dir, "**", "*.json"), recursive=True)
    ))
    entries = []
    for path in files:
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (json.JSONDecodeError, OSError):
            continue
        appid = data.get("appid")
        img = data.get("img")
        if not appid or not isinstance(img, dict):
            continue
        if only_appids and str(appid) not in only_appids:
            continue
        # For non-icon fields, only target if current URL is stale.
        # For icon, always check (compare later).
        targets = []
        for f in fields:
            if f == "icon":
                targets.append(f)
            elif url_looks_stale(img.get(f, "")):
                targets.append(f)
        if targets:
            entries.append((path, data, targets))
    return entries, files


def run_fix(schema_dir, fields, only_appids, dry_run):
    print(f"Scanning {schema_dir} ...")
    queue, all_files = collect_targets(schema_dir, only_appids, fields)
    info(f"Found {len(all_files)} schema files.")
    if not queue:
        ok("Everything already looks current. Nothing to do.")
        return 0, 0, 0

    info(f"{len(queue)} game(s) need updates.")
    print()

    # Batch the API calls.
    appid_to_entry = {str(d.get("appid")): (path, d, targets)
                      for path, d, targets in queue}
    appids = list(appid_to_entry.keys())

    fixed = unchanged = failed = 0
    pending_writes = []  # collect changes; only commit if not dry_run

    total_batches = (len(appids) + BATCH_SIZE - 1) // BATCH_SIZE
    for bi in range(0, len(appids), BATCH_SIZE):
        batch = appids[bi:bi + BATCH_SIZE]
        bn = bi // BATCH_SIZE + 1
        print(f"Querying Steam API: batch {bn}/{total_batches} ({len(batch)} games)...")
        assets_by_appid = fetch_assets(batch)
        if bn < total_batches:
            time.sleep(THROTTLE_SECONDS)

        for appid in batch:
            path, data, targets = appid_to_entry[appid]
            img = data["img"]
            assets = assets_by_appid.get(appid)
            name = (data.get("name") or "").strip()[:50]

            if not assets:
                err(f"{appid}  {name}  — not returned by API (delisted/region-locked?)")
                failed += 1
                continue

            changes = {}
            missing = []
            for f in targets:
                url, used_key = resolve_field(assets, f, appid)
                if not url:
                    missing.append(f)
                    continue
                if f == "icon" and url == img.get("icon", ""):
                    continue  # already correct
                changes[f] = url

            if not changes:
                unchanged += 1
                continue

            ok(f"{appid}  {name}  ({', '.join(changes.keys())})")
            pending_writes.append((path, data, changes))
            fixed += 1

    print()
    if dry_run:
        info(f"Dry run: would update {fixed} game(s).")
        return fixed, unchanged, failed

    # Commit writes.
    print(f"Writing {fixed} update(s)...")
    write_failures = 0
    for path, data, changes in pending_writes:
        try:
            if not os.path.exists(path + ".bak"):
                with open(path + ".bak", "w", encoding="utf-8") as bak:
                    json.dump(data, bak, ensure_ascii=False, indent=2)
            for k, v in changes.items():
                data["img"][k] = v
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except OSError as e:
            err(f"write failed for {path}: {e}")
            write_failures += 1
    ok(f"{fixed - write_failures} schema file(s) updated.")
    if write_failures:
        warn(f"{write_failures} file(s) could not be written "
             "(is Achievement Watcher still running?)")
    info("Backups saved alongside originals as <file>.bak.")
    return fixed - write_failures, unchanged, failed + write_failures


def debug_assets(appid):
    """Dump the raw API response for one appid (useful for diagnosing issues)."""
    print(f"Querying API for appid {appid}...\n")
    result = fetch_assets([appid])
    if not result:
        err("No data returned. App ID may be invalid or region-locked.")
        return
    assets = result.get(str(appid))
    if not assets:
        warn(f"Game {appid} returned, but no 'assets' in response.")
        return
    print("Raw asset keys returned:")
    for k, v in sorted(assets.items()):
        print(f"  {k!r}: {v!r}")
    print("\nResolved URLs:")
    for field in ALL_FIELDS:
        url, key = resolve_field(assets, field, str(appid))
        if url:
            print(f"  {field}  (via '{key}'):\n    {url}")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def parse_args():
    p = argparse.ArgumentParser(
        description="Repair Achievement Watcher artwork via Steam's storefront API.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--dir", default=None,
                   help="Path to AW's schema cache (auto-detected if omitted).")
    p.add_argument("--yes", "-y", action="store_true",
                   help="Skip the confirmation prompt and apply changes.")
    p.add_argument("--dry-run", action="store_true",
                   help="Preview changes without writing anything.")
    p.add_argument("--appid", default=None,
                   help="Only process specific App IDs (comma-separated).")
    p.add_argument("--fields", default=",".join(DEFAULT_FIELDS),
                   help=f"Fields to fix. Default: {','.join(DEFAULT_FIELDS)}. "
                        f"Choices: {','.join(ALL_FIELDS)}. "
                        "Add 'icon' to also rewrite icons (existing ones usually still work).")
    p.add_argument("--debug-assets", type=int, default=None, metavar="APPID",
                   help="Print Steam's raw asset data for one game and exit.")
    return p.parse_args()


def main():
    args = parse_args()
    banner()

    # Debug mode: dump and quit
    if args.debug_assets:
        debug_assets(args.debug_assets)
        pause_if_interactive()
        return 0

    # Locate schema directory
    print("Locating Achievement Watcher cache...")
    schema_dir = find_schema_dir(args.dir)
    if not schema_dir:
        help_locate()
        pause_if_interactive()
        return 1
    ok(f"Found: {schema_dir}")
    print()

    # Validate fields
    fields = tuple(f.strip() for f in args.fields.split(",") if f.strip())
    invalid = [f for f in fields if f not in ALL_FIELDS]
    if invalid:
        err(f"Unknown field(s): {', '.join(invalid)}")
        info(f"Valid: {', '.join(ALL_FIELDS)}")
        pause_if_interactive()
        return 2

    only = set(a.strip() for a in args.appid.split(",")) if args.appid else None

    # Warn about AW being open
    if not args.dry_run:
        print("Before continuing:")
        info("Close Achievement Watcher (including the AchievementWatcher.exe")
        info("and node.exe background process) so the cache files aren't locked.")
        print()
        if not (args.yes or confirm("Have you closed Achievement Watcher?", default_no=False)):
            print()
            info("No changes made. Re-run after closing Achievement Watcher.")
            pause_if_interactive()
            return 0
        print()

    # Always do a scan/dry pass first to show what would change
    dry = args.dry_run or not args.yes
    fixed, unchanged, failed = run_fix(schema_dir, fields, only, dry_run=dry)
    print()

    if args.dry_run:
        info("(--dry-run was set; no files written.)")
        pause_if_interactive()
        return 0

    if dry and fixed > 0:
        # We did a dry pass; now ask to apply
        if not confirm(f"Apply these {fixed} update(s)?", default_no=False):
            info("Cancelled. No files were modified.")
            pause_if_interactive()
            return 0
        print()
        print("Applying changes...")
        fixed2, _, failed2 = run_fix(schema_dir, fields, only, dry_run=False)
        print()
        ok(f"Done: {fixed2} game(s) updated.")
        if failed2:
            warn(f"{failed2} game(s) failed — check the output above.")
        info("Now restart Achievement Watcher to see the new artwork.")

    pause_if_interactive()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n\nInterrupted by user.")
        sys.exit(130)