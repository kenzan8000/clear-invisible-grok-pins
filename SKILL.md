---
name: clear-invisible-grok-pins
description: Recover Grok Build when pinning is blocked because archived drafts and other invisible ids fill cursor/pinnedComposers. Use when the user cannot pin a chat, sees "Pin limit reached. Unpin an agent to pin another.", or asks to clear hidden, ghost, or invisible pins. The sidebar may show only a few pinned chats while the saved list is full. Dry-run first, then write only after Grok Build has quit.
---

# Clear invisible Grok Build pins

Grok Build counts every id in `cursor/pinnedComposers` toward the pin cap (75). The sidebar draws an id only when that chat still has a header and is not an archived draft. Archived drafts stay in the saved list and are not shown, so the toast tells the user to unpin an agent that is not on screen.

This recovery removes those invisible ids and leaves the chats that are still listed. It does not fix the product bug. A later archived draft can fill the cap again.

The script uses only the Python 3 standard library. Paths are relative to this skill's folder.

## What it drops and what it keeps

Drop:

- a local id with no chat header
- an id whose headers are all archived drafts (`isArchived` and `isDraft`)

Keep:

- a chat that is still listed, including a draft that is not archived
- an archived chat that is not a draft, because it can still be unpinned from Archived
- a `bc-` cloud id with no local record, so a cloud chat this database does not describe is not unpinned

## Step 1: Dry-run

```bash
python3 scripts/clear_invisible_pins.py
```

Read the report. For each pin list it prints how many ids are saved, how many it would keep, how many it would drop, and why.

Tell the user those counts in their language, in a few sentences. Name the window (`empty-window` is the Glass window). Say that listed archived chats are left in place.

If nothing would be dropped, say so and stop.

## Step 2: Write only after the app has quit

The open window keeps the pin list in memory and writes it back on exit. A write made while Grok Build is running is overwritten.

When the user has asked to clear the invisible pins and the dry-run only drops archived drafts and local ids with no header:

1. Tell them to quit Grok Build completely, not only the window.
2. Start the writer so it applies after the process is gone:

```bash
python3 scripts/clear_invisible_pins.py --wait --apply
```

If the dry-run already shows that Grok Build is not running, run `python3 scripts/clear_invisible_pins.py --apply` instead.

The script copies each database with SQLite's backup API before it changes a list. The backup sits next to `state.vscdb` as `state.vscdb.bak-<time>`. Tell the user that path.

Then report how many ids remain saved. They can pin again after reopening.

Do not delete the whole `cursor/pinnedComposers` row. That would unpin the chats that are still on screen.

## Where the data lives

- Pins: `cursor/pinnedComposers` in `workspaceStorage/<id>/state.vscdb`
- Headers: the `composerHeaders` table, and any leftover `composer.composerHeaders` blob, in `globalStorage/state.vscdb`

On macOS the User directory is `~/Library/Application Support/Cursor/User`. On Linux it is `~/.config/Cursor/User`. On Windows it is `%APPDATA%\Cursor\User`.
