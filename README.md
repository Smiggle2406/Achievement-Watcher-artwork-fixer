# Achievement Watcher Artwork Fixer

A lightweight Python utility that repairs missing or broken artwork in Achievement Watcher caused by Steam's CDN migration. The script scans Achievement Watcher's cached schema files, retrieves the latest artwork URLs from Steam's official storefront API, and updates the cache automatically.

## Features

- Automatically detects the Achievement Watcher schema cache location.
- Repairs header, background, and portrait artwork.
- Optional icon updates.
- Uses Steam's official storefront API.
- Creates backups before modifying files.
- Interactive confirmation prompts.
- Dry-run mode for previewing changes.
- No third-party dependencies.

## Requirements

- Python 3.8+
- Achievement Watcher installed

## Usage

```bash
python fix_aw_artwork.py
```

### Options

```bash
python fix_aw_artwork.py --yes
python fix_aw_artwork.py --dry-run
python fix_aw_artwork.py --appid 730
python fix_aw_artwork.py --fields header,background,portrait,icon
python fix_aw_artwork.py --dir "C:\Path\To\schema"
python fix_aw_artwork.py --debug-assets 730
```

## Safety

- Prompts before making changes.
- Creates `.bak` backups of modified files.
- Skips artwork that already appears current.
- Handles API and file errors gracefully.

## How It Works

1. Scans Achievement Watcher's schema cache.
2. Detects stale Steam artwork URLs.
3. Retrieves current asset information from Steam.
4. Rewrites outdated image URLs.
5. Saves updated cache files and backups.

## License

MIT License
