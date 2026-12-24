#!/usr/bin/env python3
"""Forward new texts from Messages on this Mac to Gmail for the voice-text classifier.

Texts to Shawn's mobile number reach the iPhone, and through iCloud the
Messages app on this Mac; Google Voice never sees them. This script reads new
incoming messages from the Messages database (~/Library/Messages/chat.db) and
emails each one to scbboston@gmail.com over Gmail's SMTP server, with a subject the
Apps Script classifier picks up ("[Mac text] New text message from …"), so
they get the same Voice/Political, Voice/Personal, … labels as Google Voice
texts.

It only reads chat.db (opened read-only) and only sends mail. It remembers the
last message it handled in a small state file, so each message is sent once.
The first run starts from the newest message and sends nothing old, unless
--backfill N asks for the last N messages.

It used to send through Mail.app. Mail stopped answering after about 70
scripted sends (each left a helper process behind) until it was quit and
reopened, so the forwarder fell days behind (found 2026-12-23).

Needs, once: Full Disk Access for the Python that runs it (to read chat.db),
and a Google app password for the sending account, kept outside the repo in
~/.config/voice-text-classifier/smtp-app-password (readable by you only) or in
the login Keychain. See mac/install.sh.

Gmail lets a personal account send about 500 messages a day, and that
allowance is shared with everything else the account sends: Shawn's own mail
and the copies the classifier forwards on. On 2026-12-23 a backlog used it up
after 214 sends. So the forwarder stops at DAILY_CAP in any 24 hours and
carries on later, and when Gmail says the limit is reached it waits
LIMIT_PAUSE_HOURS before trying again.

Usage:
    python3 mac/forward_messages.py            # send what's new
    python3 mac/forward_messages.py --dry-run  # print what would be sent
    python3 mac/forward_messages.py --backfill 20
"""

from __future__ import annotations

import argparse
import json
import re
import smtplib
import sqlite3
import stat
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path

CHAT_DB = Path.home() / "Library" / "Messages" / "chat.db"
STATE_FILE = Path.home() / ".config" / "voice-text-classifier" / "messages-forwarder.json"
TO = "scbboston@gmail.com"
SENDER = "scbboston@gmail.com"
SUBJECT_TAG = "[Mac text]"
APPLE_EPOCH = datetime(2001, 1, 1, tzinfo=timezone.utc)
BATCH_LIMIT = 200
PASSWORD_FILE = Path.home() / ".config" / "voice-text-classifier" / "smtp-app-password"
KEYCHAIN_SERVICE = "voice-text-classifier-smtp"
SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 465
DAILY_CAP = 150
# After Gmail answers "Daily user sending limit exceeded" (5.4.5), wait this
# long before trying again, so the account's allowance can recover.
LIMIT_PAUSE_HOURS = 3

PASSWORD_HELP = (
    "No app password for {sender}. Create one at https://myaccount.google.com/apppasswords, then either\n"
    "  save it as the only line of {file} and run: chmod 600 {file}\n"
    "or store it in the Keychain:\n"
    "  security add-generic-password -U -s {service} -a {sender} -w"
)

FULL_DISK_ACCESS_HELP = (
    "Can't read {db}: this Python needs Full Disk Access.\n"
    "System Settings → Privacy & Security → Full Disk Access → + → "
    "Command+Shift+G → {app}"
)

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


def read_password(sender: str = SENDER, *, file: Path = PASSWORD_FILE, run=subprocess.run) -> str:
    """The app password: from the file if there is one, else the login Keychain.
    "" when neither has it. A file other users can read is refused."""
    try:
        mode = file.stat().st_mode
    except OSError:
        pass
    else:
        if mode & (stat.S_IRWXG | stat.S_IRWXO):
            raise PermissionError(f"{file} is readable by other users; run: chmod 600 {file}")
        return "".join(file.read_text(encoding="utf-8").split())
    result = run(
        ["/usr/bin/security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", sender, "-w"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    return result.stdout.strip() if result.returncode == 0 else ""


class SmtpSender:
    """Sends each text as an email over one SMTP connection, opened on the
    first send and closed with close()."""

    def __init__(self, password: str, *, host: str = SMTP_HOST, port: int = SMTP_PORT, connect=smtplib.SMTP_SSL):
        self._password = password
        self._host, self._port, self._connect = host, port, connect
        self._smtp = None

    def __call__(self, subject: str, body: str, *, to: str = TO, sender: str = SENDER) -> None:
        if self._smtp is None:
            smtp = self._connect(self._host, self._port, timeout=30)
            smtp.login(sender, self._password)
            self._smtp = smtp
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = sender, to, subject
        msg.set_content(body)
        self._smtp.send_message(msg)

    def close(self) -> None:
        if self._smtp is not None:
            try:
                self._smtp.quit()
            except smtplib.SMTPException:
                pass
            self._smtp = None


# Copy of the political rules in VoiceTextClassifier.gs (CFG.political,
# hasPoliticalLink_), which owns them. Used only to drop political texts from a
# backlog (state "skip_political_through"); new texts are forwarded whatever
# they say, and the classifier labels them.
_POLITICAL_PARTIAL = (
    "maga", "white house", "republican", "senate", "trump", "secretary", "democrat",
    "vance", "rubio", "kennedy", "donate", "donation", "gop", "sharia", "nrsc", "scotus",
    "pride", "impeach", "doge", "obama", "treason", "clinton", "reagan", "sayed",
    "mamdani", "tulsi", "communis", "hannity", "woke", "liberal", "socialis", "schumer",
    "hegseth", "rfk", "patriot", "election",
    "winred", "actblue", "chip in", "stop2end", "stop to end", "nrcc", "dccc",
    "stop=end", "stop = end",
)  # fmt: skip
_POLITICAL_WHOLE = ("war", "rep", "dems", "aoc", "dei", "dsa", "elect", "bush", "miller", "rnc", "dnc", "pac")


def _alternatives(terms: tuple[str, ...]) -> str:
    return "|".join(re.sub(r"\\\s+|\s+", r"\\s+", re.escape(t)) for t in terms)


_POLITICAL_RE = re.compile(
    f"(?:{_alternatives(_POLITICAL_PARTIAL)})|\\b(?:{_alternatives(_POLITICAL_WHOLE)})s?\\b", re.I
)
_DOMAIN_RE = re.compile(r"\b(?:[a-z0-9-]+\.)+[a-z]{2,}(?=/|\b)", re.I)
_POLITICAL_DOMAIN_PART = re.compile(r"gop|maga|vter|truthwin|^(?:red|rep)$|^\d{1,3}red$", re.I)
_POLITICAL_DOMAINS = {"r-vt.info", "tsred.co"}


def is_political(body: str) -> bool:
    """True when the classifier's keyword or link rules would label this text political."""
    if _POLITICAL_RE.search(body or ""):
        return True
    for domain in _DOMAIN_RE.findall(body or ""):
        host = domain.lower()
        if host in _POLITICAL_DOMAINS:
            return True
        if any(_POLITICAL_DOMAIN_PART.search(part) for part in re.split(r"[.-]", host)[:-1]):
            return True
    return False


def sent_last_day(state: dict, now: datetime) -> int:
    """How many texts were emailed in the 24 hours before `now`. Counts are
    kept per hour in state["sent_by_hour"]; older hours are dropped here."""
    cutoff = (now - timedelta(hours=24)).strftime("%Y-%m-%dT%H")
    kept = {hour: n for hour, n in (state.get("sent_by_hour") or {}).items() if hour > cutoff}
    state["sent_by_hour"] = kept
    return sum(kept.values())


def count_sent(state: dict, now: datetime) -> None:
    hours = state.setdefault("sent_by_hour", {})
    hour = now.strftime("%Y-%m-%dT%H")
    hours[hour] = hours.get(hour, 0) + 1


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


def run(argv: list[str] | None = None, *, send=None, now=lambda: datetime.now(timezone.utc)) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--chat-db", type=Path, default=CHAT_DB)
    ap.add_argument("--state", type=Path, default=STATE_FILE)
    ap.add_argument("--to", default=TO)
    ap.add_argument("--sender", default=SENDER, help="Gmail account to send from")
    ap.add_argument("--dry-run", action="store_true", help="Print what would be sent; send nothing, save nothing")
    ap.add_argument("--backfill", type=int, default=0, help="On the first run, also send the last N incoming messages")
    ap.add_argument("--limit", type=int, default=BATCH_LIMIT)
    ap.add_argument("--daily-cap", type=int, default=DAILY_CAP, help="Most emails to send in any 24 hours")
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

    smtp = None
    if send is None and not args.dry_run and any(t.body for t in texts):
        try:
            password = read_password(args.sender)
        except PermissionError as exc:
            print(exc, file=sys.stderr)
            return 2
        if not password:
            print(
                PASSWORD_HELP.format(sender=args.sender, file=PASSWORD_FILE, service=KEYCHAIN_SERVICE),
                file=sys.stderr,
            )
            return 2
        send = smtp = SmtpSender(password)

    paused_until = state.get("paused_until") or ""
    if paused_until > now().isoformat() and not args.dry_run:
        print(f"Waiting until {paused_until}: Gmail's daily sending limit was reached.")
        return 0

    room = args.daily_cap - sent_last_day(state, now())
    skip_political_through = int(state.get("skip_political_through") or 0)
    sent = skipped = political = 0
    held = False
    try:
        for text in texts:
            if not text.body:
                skipped += 1  # an attachment, sticker or reaction with no words
            elif text.rowid <= skip_political_through and is_political(text.body):
                political += 1  # backlog clean-up: not forwarded
            else:
                subject, body = build_email(text, args.to)
                if args.dry_run:
                    print(f"--- would send: {subject}\n{body}\n")
                elif sent >= room:
                    held = True
                    break
                else:
                    try:
                        send(subject, body, to=args.to, sender=args.sender)
                    except Exception as exc:  # leave it for the next run
                        print(f"Stopped at message {text.rowid}: {exc}", file=sys.stderr)
                        if "5.4.5" in str(exc):
                            state["paused_until"] = (now() + timedelta(hours=LIMIT_PAUSE_HOURS)).isoformat()
                            save_state(args.state, state)
                        return 1
                    count_sent(state, now())
                sent += 1
            if not args.dry_run:
                state["last_rowid"] = text.rowid
                save_state(args.state, state)
    finally:
        if smtp is not None:
            smtp.close()

    verb = "would send" if args.dry_run else "sent"
    print(f"{verb} {sent} text(s), skipped {skipped} with no words, up to message {state['last_rowid']}.")
    if political:
        print(f"Left out {political} political text(s) from the backlog (up to message {skip_political_through}).")
    if held:
        print(f"Holding the rest: {args.daily_cap} emails sent in the last 24 hours.")
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
