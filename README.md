# Clear invisible Grok pins

An agent skill. When Grok Build says "Pin limit reached. Unpin an agent to pin
another." and the sidebar shows only a few pinned chats, the saved pin list is
often full of archived drafts the sidebar does not draw. This skill finds those
invisible ids and removes them, and leaves the chats that are still listed.

It does not fix the product bug. A later archived draft can fill the cap again.

The script reads Cursor's local `state.vscdb` files. A dry-run only prints what
it would drop. It writes only after Grok Build has quit, and it saves a backup
next to the database first.

## What's in here

```
clear-invisible-grok-pins/
  SKILL.md                         the skill: workflow and rules for the agent
  scripts/clear_invisible_pins.py  reads the pin list, drops invisible ids
```

The script needs only Python 3.9 or newer, with no extra packages.

## Install

`SKILL.md` uses the open Agent Skills format (a folder with a `SKILL.md` file and
`name`/`description` frontmatter). Copy or symlink the whole folder:

| Agent | Where |
| --- | --- |
| Claude Code | `~/.claude/skills/clear-invisible-grok-pins/` |
| Claude apps (phone, web, desktop) | Zip the folder and upload it in the Skills section of Settings |
| Cursor | `~/.cursor/skills/clear-invisible-grok-pins/` |
| Cursor Cloud Agents (phone, web) | Keep the folder in a repo the agent opens, under `.cursor/skills/` |
| Codex CLI | `~/.codex/skills/clear-invisible-grok-pins/` |
| Anything else | Paste `SKILL.md` into the chat or the agent's custom instructions |

Then ask something like "I can't pin a chat. Pin limit reached."

## Running the script yourself

Quit Grok Build completely before a write. Closing the window is not enough,
because the open app saves the old pin list on exit.

```bash
python3 scripts/clear_invisible_pins.py
python3 scripts/clear_invisible_pins.py --apply
python3 scripts/clear_invisible_pins.py --wait --apply
```

The first command only prints the counts. `--apply` writes after the app has
quit. `--wait --apply` waits until the app has quit, then writes.
