# voice-text-classifier

Google Apps Script that labels Google Voice voicemail transcripts and forwarded text messages in Gmail.

Each message gets one label:

| Label | How it's decided |
|---|---|
| `Voice/Existing Lead` | Sender's number is in the Google Contacts label **Leads** |
| `Voice/Personal` | Sender's number is in the Google Contacts label **Personal** |
| `Voice/Political` | Keyword match (see `CFG.political`) |
| `Voice/Charity` | Keyword match (see `CFG.charity`) |
| `Voice/New Lead` / any of the above | Claude classifies anything the rules don't decide |
| `Voice/Unclassified` | No API key, or the API call failed |

Processed threads also get `Voice/Processed`, so nothing is labeled twice.

## Setup

1. In Google Voice (same Gmail account), turn on **Get voicemail via email** and **Forward messages to email**.
2. Push the script:
   ```bash
   npm install -g @google/clasp
   clasp login
   clasp push
   ```
3. In the Apps Script editor (`clasp open`):
   - **Services +** → add **People API**
   - **Project Settings → Script Properties** → `ANTHROPIC_API_KEY` (optional)
   - Run `setup()` once and approve permissions. It creates the labels and a 5-minute trigger.

## Texts to your mobile number (mac/)

Google Voice only sees texts sent to the Google Voice number. Texts to the
mobile number reach the iPhone and, through iCloud, Messages on mini1.
`mac/forward_messages.py` reads new incoming messages from Messages
(`~/Library/Messages/chat.db`, read-only) and emails each one to
scbboston@gmail.com over Gmail's SMTP server as `[Mac text] New text message from …`.
The classifier's search includes that subject, so these texts get the same
labels as Google Voice texts.

```bash
./mac/install.sh                              # LaunchAgent, every 2 minutes
python3 mac/forward_messages.py --dry-run     # see what would be sent
./mac/install.sh --remove                     # stop it
```

- The first run starts from the newest message and sends nothing old
  (`--backfill N` sends the last N incoming messages once).
- Each message is sent once; the last one handled is kept in
  `~/.config/voice-text-classifier/messages-forwarder.json`.
- Messages with no words (photos, stickers, reactions) and group-chat events
  are skipped. Your own messages are never sent.
- Needs Full Disk Access for the Python that runs it (`install.sh` prints the
  exact path), and a Google app password for scbboston@gmail.com
  (https://myaccount.google.com/apppasswords) saved as the only line of
  `~/.config/voice-text-classifier/smtp-app-password` with `chmod 600`, or in
  the login Keychain (`security add-generic-password -U -s
  voice-text-classifier-smtp -a scbboston@gmail.com -w`). The password is
  never stored in this repo.
- Sends at most 150 emails in any 24 hours (`--daily-cap`). Gmail allows
  about 500 a day for the whole account, shared with your own mail and the
  classifier's forwards; the rest wait and go out later. If Gmail reports the
  daily limit reached, the forwarder waits 3 hours before trying again.
- To drop political texts from a backlog, set `"skip_political_through": <message id>`
  in the state file: texts up to that id that match the classifier's political
  rules are not forwarded. Later texts are forwarded as usual.
- It does not use Mail.app. It did until 2026-12-23: Mail stopped answering
  after about 70 scripted sends until it was reopened, and texts piled up.
- Log: `~/Library/Logs/voice-text-classifier/messages-forwarder.log`.
- Tests: `python3 -m pytest tests`.

## Editing keywords

Edit `CFG.political` / `CFG.charity`:

- `partial` terms match anywhere inside a word (`impeach` → impeachment)
- `wholeWord` terms match whole words only, plural allowed (`rep` → rep/reps, not report)

Then `clasp push`.

## Reclassifying

Remove the message's `Voice/Processed` and `Voice/<category>` labels, then run `classifyVoiceMessages`.

## Secrets

The Anthropic API key lives in Script Properties, never in code. `.clasprc.json` (Google OAuth) is git-ignored.
