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

## Editing keywords

Edit `CFG.political` / `CFG.charity`:

- `partial` terms match anywhere inside a word (`impeach` → impeachment)
- `wholeWord` terms match whole words only, plural allowed (`rep` → rep/reps, not report)

Then `clasp push`.

## Reclassifying

Remove the message's `Voice/Processed` and `Voice/<category>` labels, then run `classifyVoiceMessages`.

## Secrets

The Anthropic API key lives in Script Properties, never in code. `.clasprc.json` (Google OAuth) is git-ignored.
