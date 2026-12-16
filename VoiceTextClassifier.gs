/**
 * Voice Text Classifier — Google Apps Script for scbboston@gmail.com
 *
 * Labels Google Voice text / voicemail emails as one of:
 *   Voice/Political, Voice/Charity, Voice/New Lead, Voice/Existing Lead, Voice/Personal
 * (Voice/Unclassified if nothing decides.)
 *
 * Order of decisions:
 *   1. Sender's number is in a Google Contacts label "Leads"    -> Existing Lead
 *   2. Sender's number is in a Google Contacts label "Personal" -> Personal
 *   3. Keyword rules (political / charity)
 *   4. Claude (if ANTHROPIC_API_KEY is set in Script Properties)
 *   5. Fallback -> Unclassified
 *
 * Setup:
 *   - script.google.com (signed in as scbboston) > New project > paste this file
 *   - Services (+) > add "People API"
 *   - Project Settings > Script Properties > ANTHROPIC_API_KEY = sk-ant-... (optional)
 *   - Run setup() once and approve permissions (creates labels + 5-minute trigger)
 */

const CFG = {
  // Voicemails come from voice-noreply@google.com; texts come from <digits>@txt.voice.google.com;
  // texts to the mobile number come from mini1's Messages forwarder ("[Mac text] …", mac/).
  query: '{from:voice-noreply@google.com from:txt.voice.google.com subject:"Mac text"} -label:"Voice/Processed" newer_than:7d',
  labels: {
    POLITICAL: 'Voice/Political',
    CHARITY: 'Voice/Charity',
    NEW_LEAD: 'Voice/New Lead',
    EXISTING_LEAD: 'Voice/Existing Lead',
    PERSONAL: 'Voice/Personal',
    UNCLASSIFIED: 'Voice/Unclassified',
  },
  processed: 'Voice/Processed',
  contactGroups: { Leads: 'EXISTING_LEAD', Personal: 'PERSONAL' },
  model: 'claude-haiku-5-5',
  // Political: case-insensitive. "partial" terms match anywhere inside a word;
  // "wholeWord" terms only match as whole words (optionally plural), because as
  // partials they hit job text: war->software, rep->report, elect->electrical.
  political: makeRegex_({
    partial: [
      'maga', 'white house', 'republican', 'senate', 'trump', 'secretary', 'democrat',
      'vance', 'rubio', 'kennedy', 'donate', 'donation', 'gop', 'sharia', 'nrsc', 'scotus',
      'pride', 'impeach', 'doge', 'obama', 'treason', 'clinton', 'reagan', 'sayed',
      'mamdani', 'tulsi', 'communis', 'hannity', 'woke', 'liberal', 'socialis', 'schumer',
      'hegseth', 'rfk', 'patriot', 'election',
      // earlier defaults
      'winred', 'actblue', 'chip in', 'stop2end', 'stop to end', 'nrcc', 'dccc',
      // opt-out sign-offs used by political spam: stop=end, STOP = END
      'stop=end', 'stop = end',
    ],
    wholeWord: [
      'war', 'rep', 'dems', 'aoc', 'dei', 'dsa', 'elect', 'bush', 'miller',
      'rnc', 'dnc', 'pac',
    ],
  }),
  // Political link domains: a domain is political when any of its dot/hyphen
  // parts contains gop / maga / vter / truthwin, is exactly red or rep, or is a
  // digits + "red" (26red). Seen in spam: win-gop.org, us-gop.co,
  // red-us.co, rep-26.co, go.vter.io, truthwins.co, 26red.co, tsred.co.
  politicalDomainPart: /gop|maga|vter|truthwin|^(?:red|rep)$|^\d{1,3}red$/i,
  politicalDomains: ['r-vt.info', 'tsred.co'],
  charity: /\b(charit\w*|tunnel to towers|t2t|foundation|nonprofit|non-profit|501\(c\)|fundrais\w*|give today|gift will be matched|matching gift|veterans fund|st\.? jude|red cross)\b/i,
};

/**
 * Builds one case-insensitive regex from phrase lists.
 *   partial:   substring match anywhere ('impeach' matches 'impeachment')
 *   wholeWord: whole-word match, plural 's' allowed ('rep' matches 'rep'/'reps', not 'report')
 * Spaces in a phrase match any run of whitespace.
 */
function makeRegex_({ partial = [], wholeWord = [] }) {
  const esc = p => p.trim().replace(/[.*?+$^()[\]{}|\\]/g, '\\$&').replace(/\s+/g, '\\s+');
  const parts = [];
  if (partial.length) parts.push('(?:' + partial.map(esc).join('|') + ')');
  if (wholeWord.length) parts.push('\\b(?:' + wholeWord.map(esc).join('|') + ')s?\\b');
  return new RegExp(parts.join('|'), 'i');
}

function setup() {
  Object.values(CFG.labels).concat(CFG.processed).forEach(getOrCreateLabel_);
  ScriptApp.getProjectTriggers()
    .filter(t => t.getHandlerFunction() === 'classifyVoiceMessages')
    .forEach(t => ScriptApp.deleteTrigger(t));
  ScriptApp.newTrigger('classifyVoiceMessages').timeBased().everyMinutes(5).create();
  classifyVoiceMessages();
}

function classifyVoiceMessages() {
  const threads = GmailApp.search(CFG.query, 0, 50);
  if (!threads.length) return;
  const contacts = loadContactCategories_();
  const processed = getOrCreateLabel_(CFG.processed);

  threads.forEach(thread => {
    const msg = thread.getMessages().pop();
    const subject = msg.getSubject();
    const body = cleanBody_(msg.getPlainBody());
    const phone = normalizePhone_(subject) || senderPhoneFromTxtAddress_(msg.getFrom()) || normalizePhone_(body);
    const kind = /voicemail/i.test(subject) ? 'voicemail' : 'text message';

    const category = classify_(phone, kind, body, contacts);
    thread.addLabel(getOrCreateLabel_(CFG.labels[category]));
    thread.addLabel(processed);
  });
}

function classify_(phone, kind, body, contacts) {
  if (phone && contacts[phone]) return contacts[phone];
  if (CFG.political.test(body) || hasPoliticalLink_(body)) return 'POLITICAL';
  if (CFG.charity.test(body)) return 'CHARITY';
  const ai = classifyWithClaude_(kind, body);
  return ai || 'UNCLASSIFIED';
}

/** True when the text links to a domain that looks like a political campaign's. */
function hasPoliticalLink_(body) {
  const domains = (body || '').match(/\b(?:[a-z0-9-]+\.)+[a-z]{2,}(?=\/|\b)/gi) || [];
  return domains.some(d => {
    const host = d.toLowerCase();
    if (CFG.politicalDomains.includes(host)) return true;
    return host.split(/[.-]/).slice(0, -1).some(part => CFG.politicalDomainPart.test(part));
  });
}

function classifyWithClaude_(kind, body) {
  const key = PropertiesService.getScriptProperties().getProperty('ANTHROPIC_API_KEY');
  if (!key || !body) return null;
  const prompt =
    `Classify this ${kind} received by Shawn, a senior software/data engineer who is job hunting.\n` +
    `Categories:\n` +
    `POLITICAL - campaigns, PACs, political fundraising or advocacy\n` +
    `CHARITY - nonprofits, charitable fundraising\n` +
    `NEW_LEAD - a recruiter, staffing agency or employer reaching out about a job or contract he has not discussed before\n` +
    `EXISTING_LEAD - a recruiter or employer following up on a role, interview or application already in progress\n` +
    `PERSONAL - family, friends, appointments, deliveries, anything else\n\n` +
    `Message:\n"""${body.slice(0, 2000)}"""\n\n` +
    `Reply with only the category name.`;
  try {
    const res = UrlFetchApp.fetch('https://api.anthropic.com/v1/messages', {
      method: 'post',
      contentType: 'application/json',
      headers: { 'x-api-key': key, 'anthropic-version': '2023-06-01' },
      payload: JSON.stringify({
        model: CFG.model,
        max_tokens: 10,
        messages: [{ role: 'user', content: prompt }],
      }),
      muteHttpExceptions: true,
    });
    if (res.getResponseCode() !== 200) {
      console.warn('Claude API error', res.getResponseCode(), res.getContentText());
      return null;
    }
    const text = JSON.parse(res.getContentText()).content[0].text.trim().toUpperCase();
    const match = Object.keys(CFG.labels).find(k => text.includes(k));
    return match || null;
  } catch (e) {
    console.warn('Claude call failed', e);
    return null;
  }
}

/** Maps 10-digit phone -> category, from Contacts labels "Leads" and "Personal". */
function loadContactCategories_() {
  const groupIds = {};
  const groups = People.ContactGroups.list({ pageSize: 200 }).contactGroups || [];
  groups.forEach(g => {
    const cat = CFG.contactGroups[g.formattedName || g.name];
    if (cat) groupIds[g.resourceName] = cat;
  });

  const map = {};
  let pageToken;
  do {
    const resp = People.People.Connections.list('people/me', {
      personFields: 'phoneNumbers,memberships',
      pageSize: 1000,
      pageToken,
    });
    (resp.connections || []).forEach(p => {
      const cat = (p.memberships || [])
        .map(m => m.contactGroupMembership && groupIds[m.contactGroupMembership.contactGroupResourceName])
        .find(Boolean);
      if (!cat) return;
      (p.phoneNumbers || []).forEach(n => {
        const d = normalizePhone_(n.value);
        if (d) map[d] = cat;
      });
    });
    pageToken = resp.nextPageToken;
  } while (pageToken);
  return map;
}

function normalizePhone_(text) {
  const m = String(text).match(/\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}/);
  if (!m) return null;
  const d = m[0].replace(/\D/g, '');
  return d.slice(-10);
}

/** Text-forward addresses look like 1<yourGV>.1<sender>.<id>@txt.voice.google.com; take the sender part. */
function senderPhoneFromTxtAddress_(from) {
  const m = String(from).match(/(\d{10,11})\.(\d{10,11})\.[^@]+@txt\.voice\.google\.com/i);
  return m ? m[2].slice(-10) : null;
}

function cleanBody_(text) {
  return String(text)
    .split(/\n\s*(To respond to this|YOUR ACCOUNT|HELP CENTER|HELP FORUM|This email was sent to)/i)[0]
    .replace(/<https?:[^>]+>/g, '')
    .trim();
}

function getOrCreateLabel_(name) {
  return GmailApp.getUserLabelByName(name) || GmailApp.createLabel(name);
}
