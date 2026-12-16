const fs=require('fs');
const src=fs.readFileSync(require("path").join(__dirname, "..", "VoiceTextClassifier.gs"),'utf8');
const cfg=src.slice(src.indexOf('const CFG'), src.indexOf('/**\n * Builds'));
const mk=src.slice(src.indexOf('function makeRegex_'), src.indexOf('\n}\n', src.indexOf('function makeRegex_'))+3);
const hp=src.slice(src.indexOf('function hasPoliticalLink_'), src.indexOf('\n}\n', src.indexOf('function hasPoliticalLink_'))+3);
eval(mk+hp+cfg.replace('const CFG','global.CFG'));
const pol=b=>CFG.political.test(b)||hasPoliticalLink_(b);
const spam=[
"Finalization Required: Your MAGA Profile was flagged for inactivity. gopusa.org/vj6b2d stop=end",
"With just days left before we lose our country, Greg Gutfeld cut the jokes to issue this warning. We're in BIG TROUBLE: https://gop-us.info/N8dCUoq3 Stop=end",
"You worked SO hard for this, Shawn!! Please accept your spot on our advisory board before we reassign your position: us-gop.co/ffuQn Stop2End",
"Do you still want a $5k DOGE Dividend check, Shawn??? Must confirm before 11:59 PM: 26red.co/v9434f",
"Did you mean to leave question #6 empty? Republican leaders NEED to know: tsred.co/cz3px",
"[1 Message from the White House] Take a look in the next 3 min: https://g-op.com/4TVb1xSk",
"A Christmas gift for Shawn. The Capitol Ornament is a limited-run piece. Reserve yours >> rep-26.co/gfwjh15",
"(SHOCKING) Greg Gutfeld had no more chops to bust. GRAVE DANGER: https://r-vt.info/7DsZberi",
"GOP Leadership chose YOU for an Inner Circle spot. Claim it: https://repgop.com/pHlwuvgj Reply stop to end",
"Shawn, will you please accept? You deserve it: go.vter.io/0Nl5fo5xS0",
"Are you just going to walk away, Shawn? LAST CHANCE! red-us.co/f0w2l",
"Wear it proudly in the \"Keep Christ in Christmas\" shirt >> https://truthwins.co/pikFUgPc",
"Will you accept before midnight? YES: https://teamgop.app/bSU90YXLT Reply STOP to opt-out",
"Calendar Reminder: Profile Expiration TONIGHT. Renew Profile: win-gop.org/hh4n70",
];
const ham=[
"Hi Shawn, this is Michael from ConsultNet, I have a Senior Data Engineer contract in Lehi. See https://www.linkedin.com/jobs/view/123",
"Your Hired.com profile was viewed by 3 companies: https://hired.com/x",
"Redfin: new listing near you https://www.redfin.com/UT/Lehi/abc",
"Shared doc for interview prep: https://docs.google.com/document/d/abc and the report at reports.acme.io/q3",
"Your package was delivered. Track at fedex.com/track",
"Recruiter at Credit Karma here, are you open to a call? creditkarma.com/careers",
"This email was sent to scbboston@gmail.com by the Messages forwarder on this Mac",
];
let bad=0;
spam.forEach(b=>{if(!pol(b)){bad++;console.log('MISSED:',b)}});
ham.forEach(b=>{if(pol(b)){bad++;console.log('FALSE HIT:',b)}});
console.log(`${spam.length} spam, ${ham.length} ham, ${bad} wrong`); process.exit(bad ? 1 : 0);
