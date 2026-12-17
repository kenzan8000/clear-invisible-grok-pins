#!/usr/bin/env python3
"""Clear Grok Build pin ids the sidebar cannot show.

The pin limit counts every id in cursor/pinnedComposers. The sidebar draws an
id only when a chat header for it still exists and is not an archived draft.
This script drops archived-draft ids and local ids with no header. It keeps
chats that are still listed, including archived chats that are not drafts,
because those can still be unpinned from Archived. A cloud id (bc-...) with
no local record is kept.

Dry-run is the default. --apply writes the database only when Grok Build has
quit, after saving a consistent backup. --wait blocks until the app has quit,
then applies.

    python3 scripts/clear_invisible_pins.py
    python3 scripts/clear_invisible_pins.py --apply
    python3 scripts/clear_invisible_pins.py --wait --apply
    python3 scripts/clear_invisible_pins.py self-test
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import sqlite3
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

PIN_KEY = "cursor/pinnedComposers"
HEADER_BLOB_KEY = "composer.composerHeaders"
BACKGROUND_KEYS = (
    "workbench.backgroundComposer.persistentData",
    "workbench.backgroundComposer.workspacePersistentData",
)
HEADER_TABLE = "composerHeaders"
WAIT_SECONDS = 30 * 60


@dataclass(frozen=True)
class Header:
    archived: bool
    draft: bool


@dataclass(frozen=True)
class Decision:
    pin_id: str
    action: str
    reason: str


def truthy(value: object) -> bool:
    return value in (True, 1, "1", "true", "True")


def decode(raw: object) -> str | None:
    if raw is None:
        return None
    if isinstance(raw, bytes):
        return raw.decode("utf-8", "replace")
    if isinstance(raw, str):
        return raw
    return None


def parse_json(raw: object) -> object | None:
    text = decode(raw)
    if text is None:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


def user_data_dirs() -> list[Path]:
    home = Path.home()
    system = platform.system()
    candidates: list[Path] = []
    if system == "Darwin":
        candidates.append(home / "Library/Application Support/Cursor/User")
    elif system == "Windows":
        appdata = os.environ.get("APPDATA")
        if appdata:
            candidates.append(Path(appdata) / "Cursor" / "User")
    else:
        config = os.environ.get("XDG_CONFIG_HOME")
        root = Path(config) if config else home / ".config"
        candidates.append(root / "Cursor" / "User")
    return [path for path in candidates if path.is_dir()]


def state_databases(user_dir: Path) -> list[Path]:
    found: list[Path] = []
    global_root = user_dir / "globalStorage"
    if global_root.is_dir():
        direct = global_root / "state.vscdb"
        if direct.is_file():
            found.append(direct)
        for child in sorted(global_root.iterdir()):
            db = child / "state.vscdb"
            if child.is_dir() and db.is_file():
                found.append(db)
    workspace_root = user_dir / "workspaceStorage"
    if workspace_root.is_dir():
        for child in sorted(workspace_root.iterdir()):
            db = child / "state.vscdb"
            if db.is_file():
                found.append(db)
    return found


def workspace_label(db: Path) -> str:
    folder = db.parent
    name = folder.name
    meta = folder / "workspace.json"
    if not meta.is_file():
        return name
    parsed = parse_json(meta.read_text(encoding="utf-8", errors="replace"))
    if not isinstance(parsed, dict):
        return name
    folder_uri = parsed.get("folder")
    if isinstance(folder_uri, str) and folder_uri:
        return f"{name} ({folder_uri})"
    return name


def app_running() -> list[str]:
    try:
        output = subprocess.check_output(
            ["ps", "-ax", "-o", "pid=,command="],
            text=True,
            errors="replace",
        )
    except (OSError, subprocess.CalledProcessError):
        return []
    hits: list[str] = []
    for line in output.splitlines():
        command = line.strip().partition(" ")[2].strip()
        if is_app_command(command):
            hits.append(command)
    return hits


def is_app_command(command: str) -> bool:
    if not command or "clear_invisible_pins.py" in command:
        return False
    if ".cursor-server" in command or "cursor-agent" in command:
        return False
    if "Cursor.app" in command or "Cursor.exe" in command:
        return True
    executable = command.split()[0]
    return os.path.basename(executable).lower() in {"cursor", "cursor.exe"}


def connect(db: Path) -> sqlite3.Connection:
    uri = db.resolve().as_uri() + "?mode=rw"
    connection = sqlite3.connect(uri, uri=True, timeout=2)
    connection.row_factory = sqlite3.Row
    return connection


def table_names(connection: sqlite3.Connection) -> set[str]:
    rows = connection.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
    )
    return {row["name"] for row in rows}


def item_value(connection: sqlite3.Connection, key: str) -> object | None:
    if "ItemTable" not in table_names(connection):
        return None
    row = connection.execute(
        "SELECT value FROM ItemTable WHERE key = ?", (key,)
    ).fetchone()
    if row is None:
        return None
    return parse_json(row["value"])


def load_pins(connection: sqlite3.Connection) -> list[str] | None:
    parsed = item_value(connection, PIN_KEY)
    if not isinstance(parsed, list):
        return None
    pins: list[str] = []
    for item in parsed:
        if isinstance(item, str) and item:
            pins.append(item)
    return pins


def header_from_object(obj: object, archived_column: object | None = None) -> tuple[list[str], Header] | None:
    if not isinstance(obj, dict):
        return None
    ids: list[str] = []
    composer_id = obj.get("composerId")
    if isinstance(composer_id, str) and composer_id:
        ids.append(composer_id)
    bc_id = obj.get("bcId")
    if isinstance(bc_id, str) and bc_id:
        ids.append(bc_id)
    created = obj.get("createdFromBackgroundAgent")
    if isinstance(created, dict):
        created_id = created.get("bcId")
        if isinstance(created_id, str) and created_id:
            ids.append(created_id)
    if not ids:
        return None
    if "isArchived" in obj:
        archived = truthy(obj.get("isArchived"))
    elif archived_column is not None:
        archived = truthy(archived_column)
    else:
        archived = False
    draft = truthy(obj.get("isDraft")) or obj.get("source") == "draft"
    return ids, Header(archived=archived, draft=draft)


def add_header(index: dict[str, list[Header]], obj: object, archived_column: object | None = None) -> None:
    parsed = header_from_object(obj, archived_column)
    if parsed is None:
        return
    ids, header = parsed
    for pin_id in ids:
        index.setdefault(pin_id, []).append(header)


def walk_known_blobs(parsed: object, index: dict[str, list[Header]]) -> None:
    if isinstance(parsed, dict):
        composers = parsed.get("allComposers")
        if isinstance(composers, list):
            for item in composers:
                add_header(index, item)
        background = parsed.get("backgroundComposers")
        if isinstance(background, list):
            for item in background:
                add_header(index, item)
        if "composerId" in parsed or "bcId" in parsed:
            add_header(index, parsed)
    elif isinstance(parsed, list):
        for item in parsed:
            add_header(index, item)


def load_headers(connection: sqlite3.Connection, index: dict[str, list[Header]]) -> None:
    names = table_names(connection)
    if HEADER_TABLE in names:
        columns = {
            row["name"]
            for row in connection.execute(f"PRAGMA table_info({HEADER_TABLE})")
        }
        archived_sql = "isArchived" if "isArchived" in columns else "NULL"
        value_sql = "value" if "value" in columns else "NULL"
        id_sql = "composerId" if "composerId" in columns else "NULL"
        rows = connection.execute(
            f"SELECT {id_sql} AS composerId, {archived_sql} AS isArchived, {value_sql} AS value FROM {HEADER_TABLE}"
        )
        for row in rows:
            parsed = parse_json(row["value"])
            if isinstance(parsed, dict):
                add_header(index, parsed, row["isArchived"])
                continue
            composer_id = row["composerId"]
            if isinstance(composer_id, str) and composer_id:
                add_header(
                    index,
                    {"composerId": composer_id, "isArchived": truthy(row["isArchived"])},
                )
    if "ItemTable" not in names:
        return
    blob = item_value(connection, HEADER_BLOB_KEY)
    walk_known_blobs(blob, index)
    for key in BACKGROUND_KEYS:
        walk_known_blobs(item_value(connection, key), index)


def classify(pin_id: str, index: dict[str, list[Header]]) -> Decision:
    records = index.get(pin_id, [])
    if not records:
        if pin_id.startswith("bc-"):
            return Decision(pin_id, "keep", "cloud id with no local record")
        return Decision(pin_id, "drop", "no chat header")
    if any(not record.archived for record in records):
        return Decision(pin_id, "keep", "chat is still listed")
    if all(record.draft for record in records):
        return Decision(pin_id, "drop", "archived draft")
    return Decision(pin_id, "keep", "archived chat still listed under Archived")


def decisions_for(pins: list[str], index: dict[str, list[Header]]) -> list[Decision]:
    return [classify(pin_id, index) for pin_id in pins]


def kept_ids(pins: list[str], decisions: list[Decision]) -> list[str]:
    drop = {item.pin_id for item in decisions if item.action == "drop"}
    return [pin_id for pin_id in pins if pin_id not in drop]


def count_reasons(decisions: list[Decision], action: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in decisions:
        if item.action == action:
            counts[item.reason] = counts.get(item.reason, 0) + 1
    return counts


def format_counts(counts: dict[str, int]) -> str:
    if not counts:
        return "none"
    return ", ".join(f"{count} {reason}" for reason, count in counts.items())


def backup_database(connection: sqlite3.Connection, db: Path) -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    destination = db.with_name(f"{db.name}.bak-{stamp}")
    if destination.exists():
        destination = db.with_name(f"{db.name}.bak-{stamp}-{os.getpid()}")
    saved = sqlite3.connect(destination)
    try:
        connection.backup(saved)
    finally:
        saved.close()
    return destination


def write_pins(connection: sqlite3.Connection, pins: list[str]) -> None:
    payload = json.dumps(pins, separators=(",", ":"))
    connection.execute("BEGIN IMMEDIATE")
    try:
        connection.execute(
            "UPDATE ItemTable SET value = ? WHERE key = ?",
            (payload, PIN_KEY),
        )
        connection.commit()
    except Exception:
        connection.rollback()
        raise


def open_readonly(db: Path) -> sqlite3.Connection:
    # mode=ro cannot read a WAL database while Cursor has it open, and the
    # first query then raises "unable to open database file". A normal
    # connection reads the WAL. query_only blocks writes.
    connection = sqlite3.connect(db.resolve(), timeout=5)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only = ON")
    return connection


def gather(databases: list[Path]) -> tuple[dict[str, list[Header]], list[tuple[Path, list[str]]]]:
    index: dict[str, list[Header]] = {}
    pin_lists: list[tuple[Path, list[str]]] = []
    for db in databases:
        if not db.is_file() or db.stat().st_size == 0:
            continue
        try:
            connection = open_readonly(db)
        except sqlite3.Error as error:
            print(f"{db}: could not read ({error})", file=sys.stderr)
            continue
        try:
            load_headers(connection, index)
            pins = load_pins(connection)
        except sqlite3.Error as error:
            print(f"{db}: could not read ({error})", file=sys.stderr)
            continue
        finally:
            connection.close()
        if pins is not None:
            pin_lists.append((db, pins))
    return index, pin_lists


def report(db: Path, pins: list[str], decisions: list[Decision]) -> None:
    dropped = [item for item in decisions if item.action == "drop"]
    print(f"{workspace_label(db)}")
    print(f"  database: {db}")
    print(f"  saved: {len(pins)}")
    print(f"  keep: {len(pins) - len(dropped)} ({format_counts(count_reasons(decisions, 'keep'))})")
    print(f"  drop: {len(dropped)} ({format_counts(count_reasons(decisions, 'drop'))})")
    examples = dropped[:5]
    if examples:
        print("  examples: " + ", ".join(item.pin_id for item in examples))


def apply_changes(
    pin_lists: list[tuple[Path, list[str]]],
    index: dict[str, list[Header]],
) -> int:
    changed = 0
    for db, pins in pin_lists:
        decisions = decisions_for(pins, index)
        kept = kept_ids(pins, decisions)
        if kept == pins:
            continue
        try:
            connection = connect(db)
        except sqlite3.Error as error:
            print(f"{db}: not written ({error})", file=sys.stderr)
            return 2
        try:
            backup = backup_database(connection, db)
            write_pins(connection, kept)
        except sqlite3.Error as error:
            print(f"{db}: not written ({error})", file=sys.stderr)
            return 2
        finally:
            connection.close()
        changed += 1
        print(f"updated {db}")
        print(f"  backup: {backup}")
        print(f"  saved: {len(pins)} -> {len(kept)}")
    if changed == 0:
        print("No pin list needed a change.")
    return 0


def wait_until_quit() -> int:
    print("Waiting for Grok Build to quit. Quit it completely, not only the window.")
    deadline = time.monotonic() + WAIT_SECONDS
    while True:
        running = app_running()
        if not running:
            return 0
        if time.monotonic() >= deadline:
            print("Grok Build is still running. Nothing was written.", file=sys.stderr)
            return 2
        time.sleep(2)


def run(apply: bool, wait: bool) -> int:
    directories = user_data_dirs()
    if not directories:
        print("Cursor user data was not found. Nothing was written.", file=sys.stderr)
        return 1
    databases: list[Path] = []
    for directory in directories:
        databases.extend(state_databases(directory))
    if not databases:
        print("No state.vscdb was found. Nothing was written.", file=sys.stderr)
        return 1
    index, pin_lists = gather(databases)
    if not pin_lists:
        print("No cursor/pinnedComposers list was found. Nothing was written.")
        return 0
    any_drop = False
    for db, pins in pin_lists:
        decisions = decisions_for(pins, index)
        report(db, pins, decisions)
        if any(item.action == "drop" for item in decisions):
            any_drop = True
    if not apply:
        if any_drop:
            print("Dry run. Pass --apply after Grok Build has quit to write these lists.")
        else:
            print("Every saved pin still belongs to a listed chat.")
        return 0
    if app_running():
        if not wait:
            print("Grok Build is running. Quit it completely, then run again with --apply.", file=sys.stderr)
            print("Or run with --wait --apply and then quit.", file=sys.stderr)
            return 2
        status = wait_until_quit()
        if status != 0:
            return status
        index, pin_lists = gather(databases)
    return apply_changes(pin_lists, index)


def self_test() -> int:
    assert is_app_command("/Applications/Cursor.app/Contents/MacOS/Cursor")
    assert is_app_command("/usr/share/cursor/cursor")
    assert not is_app_command("/home/ubuntu/.cursor-server/bin/hash/node --port=1")
    assert not is_app_command("python3 scripts/clear_invisible_pins.py")
    assert not is_app_command("")
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        global_db = root / "globalStorage" / "state.vscdb"
        workspace = root / "workspaceStorage" / "empty-window"
        workspace.mkdir(parents=True)
        global_db.parent.mkdir()
        (workspace / "workspace.json").write_text(
            json.dumps({"folder": "file:///Users/me/demo"}),
            encoding="utf-8",
        )
        headers = [
            {"composerId": "visible", "isArchived": False, "isDraft": False, "type": "head"},
            {"composerId": "ghost-draft", "isArchived": True, "isDraft": True, "type": "head"},
            {"composerId": "old-chat", "isArchived": True, "isDraft": False, "type": "head"},
            {"bcId": "bc-live", "isArchived": False},
            {"bcId": "bc-old", "isArchived": True},
        ]
        connection = sqlite3.connect(global_db)
        connection.execute(
            "CREATE TABLE composerHeaders (composerId TEXT PRIMARY KEY, isArchived INTEGER, value TEXT)"
        )
        for header in headers:
            composer_id = header.get("composerId") or header.get("bcId")
            connection.execute(
                "INSERT INTO composerHeaders (composerId, isArchived, value) VALUES (?, ?, ?)",
                (composer_id, 1 if header.get("isArchived") else 0, json.dumps(header)),
            )
        connection.commit()
        connection.close()
        pins = ["visible", "ghost-draft", "old-chat", "missing-local", "bc-live", "bc-old", "bc-unknown"]
        workspace_db = workspace / "state.vscdb"
        connection = sqlite3.connect(workspace_db)
        connection.execute("CREATE TABLE ItemTable (key TEXT UNIQUE, value BLOB)")
        connection.execute(
            "INSERT INTO ItemTable (key, value) VALUES (?, ?)",
            (PIN_KEY, json.dumps(pins)),
        )
        connection.commit()
        connection.close()

        index, pin_lists = gather(state_databases(root))
        assert len(pin_lists) == 1
        decisions = {item.pin_id: item for item in decisions_for(pin_lists[0][1], index)}
        assert decisions["visible"].action == "keep"
        assert decisions["ghost-draft"].action == "drop"
        assert decisions["ghost-draft"].reason == "archived draft"
        assert decisions["old-chat"].action == "keep"
        assert decisions["missing-local"].action == "drop"
        assert decisions["bc-live"].action == "keep"
        assert decisions["bc-old"].action == "keep"
        assert decisions["bc-unknown"].action == "keep"
        status = apply_changes(pin_lists, index)
        assert status == 0
        check = sqlite3.connect(workspace_db)
        stored = json.loads(check.execute(
            "SELECT value FROM ItemTable WHERE key = ?", (PIN_KEY,)
        ).fetchone()[0])
        check.close()
        assert stored == ["visible", "old-chat", "bc-live", "bc-old", "bc-unknown"]
        backups = list(workspace.glob("state.vscdb.bak-*"))
        assert len(backups) == 1
        saved = sqlite3.connect(backups[0])
        original_pins = json.loads(saved.execute(
            "SELECT value FROM ItemTable WHERE key = ?", (PIN_KEY,)
        ).fetchone()[0])
        saved.close()
        assert original_pins == pins
    print("self-test passed")
    return 0


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "self-test":
        return self_test()
    parser = argparse.ArgumentParser(description="Clear Grok Build pin ids the sidebar cannot show.")
    parser.add_argument("--apply", action="store_true", help="Write the pin lists. Refuses while Grok Build is running.")
    parser.add_argument("--wait", action="store_true", help="With --apply, wait until Grok Build has quit, then write.")
    args = parser.parse_args()
    return run(apply=args.apply, wait=args.wait)


if __name__ == "__main__":
    sys.exit(main())
