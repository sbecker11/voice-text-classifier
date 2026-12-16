#!/usr/bin/env python3
"""Forward new texts from Messages on this Mac to Gmail for the voice-text classifier.

Texts to Shawn's mobile number reach the iPhone, and through iCloud the
Messages app on this Mac; Google Voice never sees them. This script reads new
incoming messages from the Messages database (~/Library/Messages/chat.db) and
emails each one to scbboston@gmail.com through Mail.app, with a subject the
Apps Script classifier picks up ("[Mac text] New text message from …"), so
they get the same Voice/Political, Voice/Personal, … labels as Google Voice
texts.

It only reads chat.db (opened read-only) and only sends mail. It remembers the
last message it handled in a small state file, so each message is sent once.
The first run starts from the newest message and sends nothing old, unless
--backfill N asks for the last N messages.

Needs, once: Full Disk Access for the Python that runs it (to read chat.db),
and permission to control Mail (macOS asks on the first send). See
mac/install.sh.

Usage:
    python3 mac/forward_messages.py            # send what's new
    python3 mac/forward_messages.py --dry-run  # print what would be sent
    python3 mac/forward_messages.py --backfill 20
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

CHAT_DB = Path.home() / "Library" / "Messages" / "chat.db"
STATE_FILE = Path.home() / ".config" / "voice-text-classifier" / "messages-forwarder.json"
TO = "scbboston@gmail.com"
SENDER = "scbboston@gmail.com"
SUBJECT_TAG = "[Mac text]"
APPLE_EPOCH = datetime(2001, 1, 1, tzinfo=timezone.utc)
BATCH_LIMIT = 200

FULL_DISK_ACCESS_HELP = (
    "Can't read {db}: this Python needs Full Disk Access.\n"
    "System Settings → Privacy & Security → Full Disk Access → + → "
    "Command+Shift+G → {app}"
)

_SEND_SCRIPT = """
on run argv
    set theSubject to item 1 of argv
    set theBody to item 2 of argv
    set theTo to item 3 of argv
    set theSender to item 4 of argv
    tell application "Mail"
        set m to make new outgoing message with properties {subject:theSubject, content:theBody, visible:false}
        if theSender is not "" then set sender of m to theSender
        tell m to make new to recipient at end of to recipients with properties {address:theTo}
        send m
    end tell
end run
"""


@dataclass
class Text:
    rowid: int
    handle: str
    body: str
    service: str
    received: datetime | None
    group: bool


def apple_time(value) -> datetime | None:
    """Messages stores seconds since 2001-01-01, or nanoseconds on newer macOS."""
    if value in (None, 0, ""):
        return None
    v = int(value)
    seconds = v / 1e9 if abs(v) > 10**11 else float(v)
    return APPLE_EPOCH + timedelta(seconds=seconds)


def decode_attributed_body(blob: bytes | None) -> str:
    """The plain text inside `attributedBody` (newer macOS leaves `text` empty).

    The blob is an NSArchiver "typedstream": after the NSString class name and a
    '+' marker comes a length (one byte, or 0x81 + 2 bytes, or 0x82 + 3 bytes,
    little-endian) and then the UTF-8 text."""
    if not blob:
        return ""
    try:
        data = blob[blob.index(b"NSString") + len(b"NSString") :]
        data = data[data.index(b"+") + 1 :]
        length, start = data[0], 1
        if length == 0x81:
            length, start = int.from_bytes(data[1:3], "little"), 3
        elif length == 0x82:
            length, start = int.from_bytes(data[1:4], "little"), 4
        return data[start : start + length].decode("utf-8", "replace")
    except (ValueError, IndexError):
        return ""


def display_handle(handle: str) -> str:
    """'(857) 555-0100' for a US number, the code for a short code, the address for an email."""
    h = (handle or "").strip()
    if "@" in h or not h:
        return h or "unknown sender"
    digits = re.sub(r"\D", "", h)
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    if len(digits) == 10:
        return f"({digits[:3]}) {digits[3:6]}-{digits[6:]}"
    return digits or h


def fetch_new(conn: sqlite3.Connection, after_rowid: int, limit: int = BATCH_LIMIT) -> list[Text]:
    """Incoming messages after `after_rowid`, oldest first."""
    rows = conn.execute(
        """
        SELECT m.ROWID AS rowid, m.text, m.attributedBody, m.date, m.service,
               m.cache_roomnames, h.id AS handle
          FROM message m
          LEFT JOIN handle h ON h.ROWID = m.handle_id
         WHERE m.ROWID > ? AND m.is_from_me = 0 AND COALESCE(m.item_type, 0) = 0
         ORDER BY m.ROWID
         LIMIT ?
        """,
        (after_rowid, limit),
    ).fetchall()
    out = []
    for r in rows:
        body = (r["text"] or "").strip() or decode_attributed_body(r["attributedBody"]).strip()
        out.append(
            Text(
                rowid=r["rowid"],
                handle=r["handle"] or "",
                body=body.replace("￼", "").strip(),
                service=r["service"] or "",
                received=apple_time(r["date"]),
                group=bool(r["cache_roomnames"]),
            )
        )
    return out


def newest_rowid(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT COALESCE(MAX(ROWID), 0) FROM message").fetchone()[0])


def build_email(text: Text, to: str = TO) -> tuple[str, str]:
    """Subject and body for one text. The classifier reads the number from the
    subject; its body cleaner cuts at "This email was sent to"."""
    who = display_handle(text.handle)
    subject = f"{SUBJECT_TAG} New {'group ' if text.group else ''}text message from {who}"
    when = text.received.astimezone().strftime("%Y-%m-%d %H:%M %Z") if text.received else "unknown time"
    body = (
        f"{text.body}\n\n"
        f"This email was sent to {to} by the Messages forwarder on this Mac "
        f"({text.service or 'text'}, received {when}, from {text.handle or 'unknown sender'})."
    )
    return subject, body


def send_via_mail(subject: str, body: str, *, to: str = TO, sender: str = SENDER, run=subprocess.run) -> None:
    """Send through Mail.app, so no password lives in this script."""
    result = run(
        ["osascript", "-e", _SEND_SCRIPT, subject, body, to, sender],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if result.returncode != 0:
        raise RuntimeError(f"Mail.app send failed: {(result.stderr or result.stdout).strip()}")


def load_state(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def open_chat_db(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("SELECT 1 FROM message LIMIT 1")
    return conn


def python_app_path() -> str:
    base = Path(sys.base_prefix)
    app = base / "Resources" / "Python.app"
    return str(app if app.exists() else Path(sys.executable).resolve())


def run(argv: list[str] | None = None, *, send=send_via_mail) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--chat-db", type=Path, default=CHAT_DB)
    ap.add_argument("--state", type=Path, default=STATE_FILE)
    ap.add_argument("--to", default=TO)
    ap.add_argument("--sender", default=SENDER, help="Mail account to send from ('' for Mail's default)")
    ap.add_argument("--dry-run", action="store_true", help="Print what would be sent; send nothing, save nothing")
    ap.add_argument("--backfill", type=int, default=0, help="On the first run, also send the last N incoming messages")
    ap.add_argument("--limit", type=int, default=BATCH_LIMIT)
    args = ap.parse_args(argv)

    try:
        conn = open_chat_db(args.chat_db)
    except sqlite3.Error as exc:
        print(FULL_DISK_ACCESS_HELP.format(db=args.chat_db, app=python_app_path()), file=sys.stderr)
        print(f"({exc})", file=sys.stderr)
        return 2

    with conn:
        state = load_state(args.state)
        if "last_rowid" not in state:
            start = newest_rowid(conn)
            if args.backfill > 0:
                ids = [
                    r[0]
                    for r in conn.execute(
                        "SELECT ROWID FROM message WHERE is_from_me = 0 ORDER BY ROWID DESC LIMIT ?",
                        (args.backfill,),
                    )
                ]
                start = (min(ids) - 1) if ids else start
            state["last_rowid"] = start
            if not args.dry_run:
                save_state(args.state, state)
            if args.backfill <= 0:
                print(f"First run: starting after message {start}; nothing old is sent.")
                return 0

        texts = fetch_new(conn, int(state["last_rowid"]), args.limit)

    sent = skipped = 0
    for text in texts:
        if not text.body:
            skipped += 1  # an attachment, sticker or reaction with no words
        else:
            subject, body = build_email(text, args.to)
            if args.dry_run:
                print(f"--- would send: {subject}\n{body}\n")
            else:
                try:
                    send(subject, body, to=args.to, sender=args.sender)
                except Exception as exc:  # leave it for the next run
                    print(f"Stopped at message {text.rowid}: {exc}", file=sys.stderr)
                    return 1
            sent += 1
        if not args.dry_run:
            state["last_rowid"] = text.rowid
            save_state(args.state, state)

    verb = "would send" if args.dry_run else "sent"
    print(f"{verb} {sent} text(s), skipped {skipped} with no words, up to message {state['last_rowid']}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
