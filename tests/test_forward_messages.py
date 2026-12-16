"""Tests for mac/forward_messages.py, against a small fake Messages database."""

from __future__ import annotations

import importlib.util
import json
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "forward_messages", Path(__file__).resolve().parents[1] / "mac" / "forward_messages.py"
)
fm = importlib.util.module_from_spec(_SPEC)
sys.modules["forward_messages"] = fm
_SPEC.loader.exec_module(fm)

# 2026-12-15 18:00:00 UTC in Messages' clock (nanoseconds since 2001-01-01).
WHEN = int((datetime(2026, 12, 15, 18, tzinfo=timezone.utc) - fm.APPLE_EPOCH).total_seconds() * 1e9)


def _typedstream(text: str) -> bytes:
    raw = text.encode("utf-8")
    n = len(raw)
    length = bytes([n]) if n < 0x80 else b"\x81" + n.to_bytes(2, "little")
    return b"\x04\x0bstreamtyped\x81\xe8\x03\x84\x01@\x84\x84\x84\x12NSAttributedString\x00\x84\x84\x08NSObject\x00\x85\x92\x84\x84\x84\x08NSString\x01\x94\x84\x01+" + length + raw + b"\x86\x84"


def _chat_db(path: Path, rows: list[tuple]) -> Path:
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE handle (ROWID INTEGER PRIMARY KEY, id TEXT);
        CREATE TABLE message (
            ROWID INTEGER PRIMARY KEY, text TEXT, attributedBody BLOB, date INTEGER,
            service TEXT, cache_roomnames TEXT, handle_id INTEGER, is_from_me INTEGER, item_type INTEGER
        );
        INSERT INTO handle VALUES (1, '+18575550100'), (2, '88022'), (3, 'robin@example.com');
        """
    )
    conn.executemany("INSERT INTO message VALUES (?,?,?,?,?,?,?,?,?)", rows)
    conn.commit()
    conn.close()
    return path


def _msg(rowid, text="", *, blob=None, handle=1, mine=0, item=0, room=None, service="SMS"):
    return (rowid, text, blob, WHEN, service, room, handle, mine, item)


@pytest.fixture
def db(tmp_path):
    return _chat_db(
        tmp_path / "chat.db",
        [
            _msg(1, "old message"),
            _msg(2, "CHIP IN $5 before midnight to stop the radical left", handle=2),
            _msg(3, "my own reply", mine=1),
            _msg(4, "", blob=_typedstream("Hi, recruiter from Acme about a remote role")),
            _msg(5, "", handle=3, service="iMessage"),  # a photo: no words
            _msg(6, "group: dinner at 7?", room="chat123", handle=3, service="iMessage"),
            _msg(7, "renamed the group", item=2),
        ],
    )


def _sender():
    sent = []
    return sent, lambda subject, body, **kw: sent.append((subject, body, kw))


# --- pure helpers -------------------------------------------------------------


def test_apple_time_reads_seconds_and_nanoseconds():
    assert fm.apple_time(0) is None and fm.apple_time(None) is None
    assert fm.apple_time(60) == datetime(2001, 1, 1, 0, 1, tzinfo=timezone.utc)
    assert fm.apple_time(WHEN) == datetime(2026, 12, 15, 18, tzinfo=timezone.utc)


@pytest.mark.parametrize("text", ["short", "x" * 300, "émoji ✅ text"])
def test_decode_attributed_body(text):
    assert fm.decode_attributed_body(_typedstream(text)) == text


def test_decode_attributed_body_handles_junk():
    assert fm.decode_attributed_body(None) == ""
    assert fm.decode_attributed_body(b"no string here") == ""
    assert fm.decode_attributed_body(b"NSString") == ""


def test_decode_attributed_body_three_byte_length():
    raw = b"y" * 70000
    blob = b"NSString\x01+\x82" + len(raw).to_bytes(3, "little") + raw
    assert fm.decode_attributed_body(blob) == raw.decode()


@pytest.mark.parametrize(
    "handle, shown",
    [
        ("+18575550100", "(857) 555-0100"),
        ("8575550100", "(857) 555-0100"),
        ("88022", "88022"),
        ("robin@example.com", "robin@example.com"),
        ("", "unknown sender"),
    ],
)
def test_display_handle(handle, shown):
    assert fm.display_handle(handle) == shown


def test_build_email_puts_the_number_in_the_subject_and_a_cut_marker_in_the_body():
    text = fm.Text(4, "+18575550100", "Hello", "SMS", fm.apple_time(WHEN), False)
    subject, body = fm.build_email(text)
    assert subject == "[Mac text] New text message from (857) 555-0100"
    assert body.startswith("Hello\n\nThis email was sent to scbboston@gmail.com")
    group = fm.Text(6, "robin@example.com", "Hi all", "iMessage", None, True)
    assert fm.build_email(group)[0] == "[Mac text] New group text message from robin@example.com"
    assert "unknown time" in fm.build_email(group)[1]


# --- reading and sending -------------------------------------------------------


def test_first_run_starts_at_the_newest_message_and_sends_nothing(db, tmp_path, capsys):
    sent, send = _sender()
    state = tmp_path / "state.json"
    assert fm.run(["--chat-db", str(db), "--state", str(state)], send=send) == 0
    assert sent == []
    assert json.loads(state.read_text())["last_rowid"] == 7
    assert "nothing old is sent" in capsys.readouterr().out


def test_sends_only_incoming_texts_with_words_and_remembers_where_it_stopped(db, tmp_path):
    sent, send = _sender()
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"last_rowid": 1}))

    assert fm.run(["--chat-db", str(db), "--state", str(state)], send=send) == 0

    subjects = [s for s, _, _ in sent]
    assert subjects == [
        "[Mac text] New text message from 88022",
        "[Mac text] New text message from (857) 555-0100",
        "[Mac text] New group text message from robin@example.com",
    ]
    assert "Acme" in sent[1][1]  # read from attributedBody
    assert sent[0][2] == {"to": "scbboston@gmail.com", "sender": "scbboston@gmail.com"}
    assert json.loads(state.read_text())["last_rowid"] == 6  # the rename event (item_type 2) is not a text

    sent.clear()
    assert fm.run(["--chat-db", str(db), "--state", str(state)], send=send) == 0
    assert sent == []  # each message once


def test_a_failed_send_stops_and_retries_from_that_message(db, tmp_path, capsys):
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"last_rowid": 1}))
    calls = []

    def flaky(subject, body, **kw):
        calls.append(subject)
        if len(calls) == 2:
            raise RuntimeError("Mail is offline")

    assert fm.run(["--chat-db", str(db), "--state", str(state)], send=flaky) == 1
    assert json.loads(state.read_text())["last_rowid"] == 2
    assert "Stopped at message 4: Mail is offline" in capsys.readouterr().err


def test_dry_run_prints_and_saves_nothing(db, tmp_path, capsys):
    sent, send = _sender()
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"last_rowid": 1}))
    assert fm.run(["--chat-db", str(db), "--state", str(state), "--dry-run"], send=send) == 0
    assert sent == []
    out = capsys.readouterr().out
    assert "--- would send: [Mac text] New text message from 88022" in out
    assert "would send 3 text(s), skipped 1" in out
    assert json.loads(state.read_text())["last_rowid"] == 1


def test_backfill_sends_the_last_n_incoming_messages_on_the_first_run(db, tmp_path):
    sent, send = _sender()
    state = tmp_path / "state.json"
    assert fm.run(["--chat-db", str(db), "--state", str(state), "--backfill", "2"], send=send) == 0
    # The last two incoming are 7 (an event) and 6; 6 is the only text with words.
    assert [s for s, _, _ in sent] == ["[Mac text] New group text message from robin@example.com"]


def test_unreadable_database_explains_full_disk_access(tmp_path, capsys):
    assert fm.run(["--chat-db", str(tmp_path / "missing" / "chat.db"), "--state", str(tmp_path / "s.json")]) == 2
    err = capsys.readouterr().err
    assert "needs Full Disk Access" in err and "Privacy & Security" in err


def test_send_via_mail_passes_values_as_arguments_not_script_text():
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    fm.send_via_mail('Quote " and \\ backslash', "Body", to="a@b.c", sender="", run=fake_run)
    cmd = calls[0]
    assert cmd[:2] == ["osascript", "-e"]
    assert cmd[3:] == ['Quote " and \\ backslash', "Body", "a@b.c", ""]


def test_send_via_mail_raises_on_failure():
    def failing(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 1, "", "Not authorized to send Apple events to Mail.")

    with pytest.raises(RuntimeError, match="Not authorized"):
        fm.send_via_mail("s", "b", run=failing)


def test_state_file_round_trip_and_bad_json(tmp_path):
    path = tmp_path / "deep" / "state.json"
    assert fm.load_state(path) == {}
    fm.save_state(path, {"last_rowid": 9})
    assert fm.load_state(path) == {"last_rowid": 9}
    path.write_text("{not json")
    assert fm.load_state(path) == {}


def test_python_app_path_is_a_string():
    assert isinstance(fm.python_app_path(), str) and fm.python_app_path()
