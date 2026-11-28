# Learning notes

Plain explanations of each concept, in the order we meet them. Each section ends with a short line you can say in the interview.

## The whole system in one story

Imagine a client of the agency, an insurance agent, emails support to say that three leads from yesterday had wrong phone numbers. Today someone on the team has to read that email, decide what it is about, decide how urgent it is, and write a reply. When fifty of these arrive a day, some get missed or answered late.

In this project the email first goes to a small web service. The service sends the text to a language model and asks for a very specific answer: a JSON object with a category, an urgency, a sentiment, a one-line summary and a draft reply. The code then checks that the answer has exactly the right shape. If it does not, it asks the model once more and tells it what was wrong. Then a few simple rules run in code, for example "if the person asks to stop being contacted, always mark it urgent and send it to a human". The ticket appears on a Monday.com board with the draft reply already written. A person on the team reads it, edits it if needed and changes the status to Approved. Only that click makes the reply go out.

What to say: "The model does the reading and the first draft, the code does the checking, and a human makes the decision."

## Two Claudes, two jobs

This chat plans, explains and reviews. Claude Code on your computer builds. The reason is simple: the job asks for things you have built with Claude Code, so the code must really come from Claude Code, under your direction. A second, stronger model (Opus) reviews every finished part by reading only the changes. Ed calls this a builder and reviewer split. Different models notice different mistakes, the same way a second person catches typos you cannot see in your own writing.

What to say: "I wrote the spec and the expected answers, Claude Code wrote most of the code, Opus reviewed each change, and I checked every finding before fixing it."

## The virtual environment (.venv)

Every Python project needs packages, like FastAPI or pydantic. If all projects shared one set of packages, upgrading one project could break another. A virtual environment is a private folder of packages for one project only. Running `.venv\Scripts\python -m ...` means "use this project's own Python and its own packages", so there is no need to activate anything.

What to say: "Each project has its own environment and pinned versions, so it rebuilds the same way on any machine."

## requirements.txt and pinning

`pip freeze` writes down the exact version of every installed package. Anyone can then run `pip install -r requirements.txt` and get the same versions. Without pins, a new version of a library can quietly change behaviour and break the code months later. On PowerShell 5.1 we write the file with `Out-File -Encoding ascii`, because the normal `>` saves it in a format pip can struggle to read.

## Git and commits

Git keeps a history of your project. A commit is a save point with a message. We commit after every finished part, so if Claude Code goes in a bad direction we can go back to the last good state. Claude Code's own rewind only undoes its file edits, not commands it ran, so git is the real safety net. We work on a branch (a separate line of work) and merge into main when a part is done.

What to say: "I commit after every working part, so every step is reviewable and reversible."

## .env, .env.example and .gitignore

API keys are like passwords. They live in a file called `.env` that never goes to GitHub. `.gitignore` is the list of files git must never track, and `.env` is the first line in it. `.env.example` has the same names with fake values, so another developer knows which settings exist. Your Kimi key is already a Windows user variable called MOONSHOT_API_KEY, and the app reads it from there, so you never paste that key into a file at all.

What to say: "Secrets only live in environment variables or a gitignored .env, and I keep an example file with dummy values."

## CLAUDE.md, SPEC.md and DEVLOG.md

Claude Code reads CLAUDE.md at the start of every session. It is short on purpose, because everything in it costs space in the model's memory (its context) every time. It holds the rules: work on one part at a time, plan first, prove fixes with evidence, no emojis, mock all external calls in tests. SPEC.md is the full technical design, and Claude Code reads it only when it needs it. DEVLOG.md is a diary of changes with one line each. Together they act as memory: after a `/clear`, Claude Code forgets the conversation but can read these files and continue.

What to say: "The spec, rules and change log are the project's memory, so I can clear the agent's context between parts without losing anything."

## Why small parts

Ed's most repeated lesson: never ask an agent to do everything at once. It goes off track, claims success it has not proven, and you cannot tell where a mistake came from. Each part here is small enough that if it fails you know where to look. Each one has success criteria written down in advance, so "done" means proven, not just claimed.

## Part 2, planning: what we did and why

We put Claude Code in plan mode and asked it to read CLAUDE.md and SPEC.md and write a plan for Part 2 only, without writing code. Plan mode means the agent can read and think but cannot change any file. This is the cheapest moment to catch a mistake: a wrong idea in a plan costs one sentence to fix, while the same idea in code costs time, tests and tokens.

Claude Code then asked four questions. This is a good sign, because a good agent asks instead of guessing. Here is what we answered and why.

The first question was what status a ticket should get before the policy rules exist. We chose a simple default: a successful ticket gets "Needs review" and a failed one gets "Needs human". Part 3 will later plug the real rules into that one spot, so nothing else has to change.

The second question was whether to build the extra routes for reading one ticket, listing failed tickets and retrying a failed one. We said yes. They are small, and they let us show in the demo that a failed email is never lost: it waits in a failed list and can be replayed with one call.

The third question was about the sub_reason field. Here we disagreed with Claude Code's own recommendation. It suggested treating a sub_reason on a billing email as an error and asking the AI again. We said no: that small mismatch does not break the ticket, so code simply clears it and writes a warning in the log. A second AI call costs money and time, and if the AI repeated the mismatch, a perfectly good ticket would end up in the failed list. Only real breaking errors deserve the retry. In the interview you can say: "I separate errors that break the ticket from noise that does not. Breaking errors get the retry, noise gets cleaned up and logged."

The fourth question was whether Claude Code could run the seed script against the real AI. We said yes, with Groq, because it is free (about 1,000 requests a day on its free tier) and fast, and the run makes only three calls. Kimi is pay-as-you-go, so we keep it for the comparison in Part 6.

## Part 2, reading the plan: four ideas worth knowing

Save first, then call the AI. The plan writes the email into the database before it calls the AI. The database refuses a second row with the same Message-ID, so a duplicate email can never trigger a second, paid AI call, even if two copies arrive at the same moment. And if the server crashes during the AI call, the email is already saved and shows up in the failed list, ready to retry. The one small cost is that, for the few seconds while the AI is thinking, the email also appears in the failed list. For a demo that is fine; in production you would add a separate "processing" status.

Two kinds of failure, two treatments. If the AI provider is down or times out, asking again straight away usually does not help, so the email is saved as failed with no retry. If the AI answered but the answer has the wrong shape, we ask once more and include the exact error, because the model can usually fix its own mistake when told what was wrong.

Retry in one place only. The provider SDKs can retry on their own. The plan switches that off (max_retries=0) and a test proves it by counting the requests sent. If the SDK retried and our code also retried, one failure could turn into many calls. Engineers call this a retry storm.

Constant-time key check. The key on our endpoints is compared with hmac.compare_digest. A normal comparison stops at the first wrong character, so in theory an attacker could measure response times and guess the key one character at a time. A constant-time comparison always takes the same time.

## Permission modes in Claude Code

Claude Code can ask before every file edit, accept file edits automatically, or run in auto mode, where it approves routine actions itself and still stops for risky ones. We chose auto mode for Part 2 because the plan was already approved, the project is committed in git so any change can be undone, and nothing in this project touches a live client system. Approving twenty file edits one by one would only teach us to click without reading, which Ed calls approval fatigue: it feels safe but is not. The real check comes afterwards, when we read the code, run the tests ourselves and let Opus review the changes.

## Part 2, the build result

Claude Code built the core in about six minutes and wrote 90 tests, all with fake AI and fake servers, so they run in seconds and cost nothing. Then it started the real server and ran the seed script against Groq. All three sample emails came back valid on the first try: the bad-leads email as lead_quality with sub-reason invalid_contact, the invoice email as billing, and the STOP email as compliance_consent and urgent. One real email used about 970 tokens in and 612 out, took 1.4 seconds and cost about $0.0003. Running the seed script a second time returned "duplicate" three times with no new AI calls, which proves the duplicate check.

Claude Code also caught something we had not planned for. The Anthropic SDK quietly reads a setting called ANTHROPIC_BASE_URL if no address is given. Your Kimi launcher script sets that variable for Claude Code, so the claude profile could have sent requests to Moonshot by mistake. Now every profile states its own address. This is a good interview example of a bug that comes from the environment, not from the code.

Two privacy choices are worth knowing. The sender's email address is not sent to the AI, because the AI does not need it to classify the email. And when the AI's answer fails validation, only the field name and the problem are saved, never the AI's text, so customer content does not leak into logs or the database.

What to say: "The core is about 450 lines across seven small modules, with 90 behaviour tests. I verified it live on Groq: three emails, all valid first time, about a third of a cent in total, and a second run proved the dedupe."

## Part 2, the first live test failure (a good debugging story)

When we ran the live tests, both Kimi and Groq answered "401 Unauthorized", which means "your key is wrong". The keys were fine: Groq had just worked through the seed script. Claude Code traced the real cause. The normal tests use a shared setup step that puts fake keys in place, so they can never reach the internet by accident. That setup was also running for the live tests. Our config deliberately lets real environment variables win over the .env file, so the fake keys stayed in place and were sent to the providers. The fix was one small change: the setup now skips tests marked "live". Afterwards both live tests passed, and the normal suite still passed with the live tests skipped.

Two lessons. First, a failure is not always in the code you are testing; here it was in the test setup. Second, this is the debugging rule from the course working as intended: reproduce the problem, find the real cause with evidence, fix that cause, and prove the fix. Guessing would have led to regenerating keys that were never broken.

What to say: "My first live test failed with 401s. Instead of assuming the keys were bad, I traced it to the test setup injecting fake keys, fixed that, and proved both providers work."

## Part 2, reviewing the review

Opus read every change Sonnet made and reported seven findings: none high, two medium, five low. The course rule is to treat each finding as a claim, not a fact, and to check the evidence before changing code. Here is how we sorted them.

We fixed three. The first medium finding was real and we had spotted it ourselves while reading the plan: a retry could start while the first AI call was still running, and pay twice. The fix is a lease. When the service starts working on an email it marks it "processing" and writes down the time. A retry is only allowed if the email failed, or if it has been "processing" for more than two minutes, which can only mean the first attempt crashed. The claim is one database command that either succeeds or changes nothing, so two retries can never both win. The second medium finding was that a new connection to the AI provider was opened on every request and never closed; under load that wastes connections, so the client is now built once at startup and closed at shutdown. The third was a log line that printed a value straight from the AI's answer, which breaks our own rule that model output never goes into logs.

We skipped four, each with a reason. One was about a library missing from the spec's list; it comes with the SDKs, so we updated the spec instead of the code. One was about a provider sending a strange empty answer; the reviewer could not show that any provider does this, and with the lease the email is still saved and recoverable, so extra code would be guessing. One was about an unfriendly error message for a bad setting at startup, which still stops the app as it should. And one flagged edits to the docs as rule-breaking, but those edits were made by us, not by Claude Code, so it was simply wrong. A confident reviewer is not always a correct reviewer.

What to say: "Every change got an independent review by a stronger model. I verified each finding, fixed the three that were real, including a double-processing race that I solved with a lease, and wrote down why I skipped the rest."

## Part 2, the fixes and a bonus catch

Claude Code fixed the three findings and, as asked, first wrote a test for each that failed before the fix and passed after. That is the proof that the problem was real and is now gone. One of the new tests, the one checking that no AI output ends up in the saved error text, found a fourth problem nobody had listed: if the AI added an unexpected field name, that name was copied into the saved error. Now only known field names are mentioned. This shows why writing a test for the rule ("no model output in errors") is stronger than fixing the one case someone reported: the test checks the rule everywhere.

What to say: "Each review fix came with a test that failed before and passed after. One of those tests caught a second leak the reviewer had missed."

## Part 3, the policy rules

After the AI answers, a few plain rules run in code. They never change the draft reply; they only decide how carefully a human must look at it, by setting a review status and adding flags.

The opt-out rule looks for whole phrases like "unsubscribe", "opt out", "do not contact", "remove me" or "stop texting", or an email that says only "STOP". If it finds one, the ticket becomes compliance_consent and urgent, whatever the AI said. Whole phrases matter: "my leads stopped coming" and "please stop by our office" must not count as opt-outs, and there are tests that prove they do not. This rule exists because in US lead generation an ignored opt-out is a legal risk (the TCPA and CAN-SPAM rules), so we do not leave it to the AI's judgement alone.

The escalation rule sends a ticket to "Escalated" when the AI suspects a prompt injection, when it is less than 60 percent sure of the category, when the category is compliance or cancellation, or when any flag is raised.

The draft checks look for promise words ("we will refund", "guaranteed"), return-on-investment claims, and any link to a website that is not on the allowed list. Subdomains of allowed sites pass, and look-alike addresses do not.

These rules are deliberately cautious. A careful sentence like "no results are guaranteed" will still be flagged because it contains "guaranteed". That is a false positive, and we accept it: the cost is a human reading one more draft, while the cost of missing a real promise to a financial-services client is much higher.

What to say: "The AI drafts, but plain code enforces the rules that matter legally, like opt-outs and no promises. The rules are cautious on purpose; a false alarm costs a minute of review, a missed promise costs money."

## Part 4, Monday.com: what was built

Every saved ticket, triaged or failed, now becomes an item on a Monday board. The service talks to Monday through its API using GraphQL. A setup script created the board and its 13 columns once, and wrote down the hidden ID of every column and every status label in a file called board_config.json.

Those hidden IDs matter. On your real board, Monday gave the status labels IDs that do not follow the order you see on screen: Escalated got 2, Sent got 6, Rejected got 11. If the code had written "the third label", tickets would have shown the wrong status. Reading the real IDs once and saving them avoids that.

The queries never change. The email's words travel separately as variables, so an email subject full of strange characters cannot change what the query does. It is the same idea as protecting a database from SQL injection.

Monday often answers "200 OK" even when a request failed, with the error tucked inside the reply. So the code always looks inside every reply, not just at the status code. When Monday says "slow down, try again in a few seconds", the code waits and tries once, but never waits more than ten seconds, because the ticket is already safe in our database and can be pushed later.

If Monday is down, nothing is lost. The ticket stays saved with no Monday item, and a new route, /emails/{id}/sync, pushes it when Monday is back. Each new item is created with an Idempotency-Key based on the email's Message-ID, so if the network drops after Monday created the item but before we heard back, asking again returns the same item instead of making a second one. The item ID is also saved the moment it is known.

Urgent tickets, including opt-outs, trigger an alert: a Slack message if a Slack webhook is set, otherwise a warning line in the log. The alert carries only the ticket number, category, flags and the Monday link, never the email text or address.

## Part 4, two bugs that only the live run could find

The first live run failed with an error page. Claude Code traced it: your real triage.db had been created before we added the "claimed_at" column for the lease in Part 2, so every new email failed to save. The tests never saw this because each test starts with a brand-new database. The fix adds any missing columns to an existing database without losing its rows. Engineers call this a schema migration.

The second was stranger. The Message-ID column on the board came back empty. A small live experiment showed why: Monday quietly deletes text that looks like an HTML tag, and email Message-IDs look like <abc@host>. The board now shows the ID without the angle brackets, while our database keeps the exact original.

Lesson: mocked tests prove your logic; only a real run proves your assumptions about the world. That is why every part ends with a live check.

What to say: "Mocked tests passed, but the live run found two things no mock could: an old database missing a new column, and Monday silently blanking text that looks like HTML. I fixed both and added tests for them."

## Part 4, reading the real board

The board showed the three seed emails with every column filled: status, urgency, sentiment, category, requester, Message-ID, received time, confidence, summary and the AI draft reply. One detail looked wrong at first: the STOP email showed "Needs review" instead of "Escalated", with no opt_out flag. That is correct behaviour, not a bug. Those three emails were triaged in Part 2, before the policy rules existed, and /sync pushes what is stored; it does not re-run the AI or the rules. The rules run once, at triage time. To see the full Part 3 and Part 4 behaviour together, we re-run the seed on a fresh database.

What to say if asked: "Sync is a pure copy of stored state to the board. Policy is applied at triage time, so changing the rules later does not silently rewrite old tickets."

## Part 4, the full end-to-end run

On a fresh database, the three seed emails went through the whole pipeline on Groq and landed on the real Monday board. Each AI call took 1.1 to 1.7 seconds and cost between $0.00016 and $0.00028. The bad-leads email became lead_quality and the invoice email became billing, both "Needs review". The STOP email became compliance_consent and urgent, was set to "Escalated", and fired the urgent alert: a WARNING line in the server log with the ticket number, category and a direct link to the Monday item.

Two things worth noticing. First, the Monday step took about three seconds per email, longer than the AI itself, because it makes several API calls (create the item, post the update). In production this push would run in the background so the inbound request returns at once; it is a good "what I'd change" point.

Second, the STOP email was escalated but did not get the opt_out flag. That is the rules and the AI covering different cases. Our phrase rule catches a sender opting themselves out ("unsubscribe", "remove me", a message that is just "STOP"). This email was different: an agent relaying that one of their leads said STOP ("asked us to never contact him again"). The rule does not look for "STOP" inside a sentence on purpose, because that would also match "my leads stopped coming". The AI understood the relay and chose compliance_consent with urgent, and the escalation rule then sent it to a human. So the safety net has two layers: fixed rules for the obvious cases, and the AI for the ones that need understanding. The eval set in Part 6 will include both kinds, so we can measure how often each layer catches them.

What to say: "Rules catch the obvious opt-outs with no AI involved; the AI catches relayed ones like 'my lead said STOP'. Either way, anything compliance-related is escalated to a human."

## Parts 3 and 4, the second Opus review

Opus found nine issues: one high, six medium, two low. As before, we checked each one against the code before deciding.

The high one was real and subtle. After a ticket is saved, the service pushes it to Monday and then sends the urgent alert. The code only caught Monday's own errors, so any other surprise in between, such as an email Message-ID with non-English characters (which cannot go into a web header) or a board item someone had deleted, would stop the request before the alert. An urgent opt-out could then sit unnoticed. The fix makes the alert run whatever happens in the push, and turns the Message-ID into a fixed-length code (a hash) before using it as the Idempotency-Key.

Several medium findings followed one theme from Part 5's world: do important things exactly once and never overwrite people. Alerts are now claimed once per ticket, the same way the lease works. A push that half-finished (item created, columns not written) is now marked incomplete, so /sync can finish it. And a retry no longer resets a Status a human chose on the board.

Two findings were about our rules missing real-world wording: opt-outs like "don't contact me", "take me off your list" or "STOP" followed by "Sent from my iPhone", and promises like "we'll refund". We added those phrasings. This is a reminder that phrase rules are never complete. That is why the evals matter, and why a human still approves every reply.

We skipped two. Spotting web addresses written without "http" is unreliable and would flag ordinary text, and the human approval already covers that risk. And the one-time board setup script does not need to be all-or-nothing.

What to say: "The second review found that an unexpected error could skip an urgent alert. I made the alert independent of the Monday push, made alerts and pushes exactly-once and repairable, and widened the opt-out and promise rules, with a test for every new phrasing."

## Part 5, the approval loop

This is the heart of the design: the AI never sends anything. A person clicks Approved on the Monday board, and only that click makes the reply go out.

When the status changes, Monday calls our service (a webhook) through the ngrok tunnel. The service does very little in that moment: it checks the secret in the address, answers Monday's one-time "challenge" when the webhook is first registered, records the event's unique ID so a repeat delivery is ignored, and replies "200 OK" straight away. The real work happens just after, in the background, so Monday is never kept waiting.

That background work trusts nothing in Monday's message. It looks the item up in our own database, then asks the Monday API for the item's current state: is it on our board, is the status really Approved, and what does the draft say now? It sends the draft as it is on the board at that moment, so a human's edits are what goes out. And it sends to the sender address stored in our database, never to the Requester column on the board, because anyone with board access could edit that column to redirect a client's reply.

Sending happens at most once, with two locks. First, a database claim ("set sent_at only if it is still empty") so two approvals at the same moment cannot both send. Second, the outbox table allows only one row per ticket. Then the board is updated to "Sent" with the time. The design keeps two facts separate: whether the reply was sent, and whether the board shows it. If sending fails, the claim is released and the board says "Send failed" with the reason, so a person can approve again. If sending worked but the board update failed, it will never send again; approving again just repairs the board.

Some smaller choices worth knowing. Our own "Sent" update also fires a webhook; it is ignored because only "Approved" counts, and every ignored event is logged with the reason so nothing is silently lost. The web server normally prints every address it receives, which would print the webhook secret, so a log filter replaces it with ***. Sending is a dry run for now: the reply is written as a real email file in the outbox folder, with the right headers so it would thread under the original email. The app refuses to start with dry run switched off, so nobody can believe real email went out. And a manual approve endpoint does the same job if the tunnel is down.

Live proof: Claude Code edited ticket 1's draft on the board and set it to Approved through the API. Within seconds, outbox/1.txt appeared, addressed to the original sender, subject "Re: Bad leads again", threaded to the original Message-ID, containing the edited text rather than the AI's version. The board then showed "Sent". 323 tests pass.

What to say: "The AI drafts, the human decides. A click on Approved triggers a webhook; the service re-checks everything with Monday rather than trusting the message, sends the human-edited text exactly once to the original sender, and marks the board Sent. Send failures can be retried; a sent reply can never be sent twice."

The first human approvals worked the same way. In the browser, the drafts for "Invoice question" and the STOP ticket were edited and set to Approved. The server log showed each webhook arriving with the secret hidden as k=***, the approval running with result=sent and the approver's Monday user ID, and then our own "Sent" update arriving as a second webhook and being ignored ("reason=not Approved", label 6 is Sent). outbox/2.txt contained the human's edited text, signed "Saksham", addressed to the original sender.

One detail in that file: apostrophes appear as "=E2=80=99". That is quoted-printable encoding, the standard way email carries characters like the curly apostrophe; any email program shows it normally. It only looks odd in a raw text file.

## Part 5, the third Opus review: at-most-once versus at-least-once

The review found no high issues and two medium ones, and the first is a classic interview topic. If the server crashed in the instant between claiming a send and writing the reply, the ticket would stay claimed forever and could not be approved again. The reviewer suggested letting the claim expire, like the triage lease. We deliberately did not. With a real email service, the crash could happen after the email left but before we recorded it; an expiring claim would then send the same email twice. Systems have to choose: at-most-once (never duplicate, sometimes needs a person) or at-least-once (never lose, sometimes duplicates). For triage, running the AI twice is harmless, so the lease expires. For emails to clients, a duplicate is the worse failure, so sending is at-most-once.

The second finding was real and fixed. Because the webhook answers Monday before doing the work, a failure during the approval (for example, Monday's API timing out) would have left the board on "Approved" with nobody knowing. Now any failed approval is logged as an error and raises an alert with the item link, so a person can retry with the manual approve endpoint.

We also decided, and wrote down, that a human approval overrides the opt_out flag. The flag makes sure a person looks first; it does not forbid replying, because a client who relays a lead's STOP should get a confirmation.

What to say: "I chose at-most-once delivery for client emails, because a duplicate email is worse than a reply that waits for a human, while triage uses an expiring lease because re-running the AI is harmless. And no failure in the background is silent: it raises an alert with the link to fix it."

## Part 6, the evals: measuring instead of guessing

An eval is a test of the AI's judgement on emails where we already know the right answer. We wrote 30 realistic support emails covering every category, plus two prompt-injection attacks, a Spanish email, a "STOP / Sent from my iPhone" message, a legal consent request, spam, and a long angry thread. Each email has a human label: the correct category, sub-reason, urgency and whether it should be escalated. The eval script runs each email through exactly the same steps as the app (the AI call, then the policy rules), but without the database or Monday, and compares the result with the label.

The scoring is strict on purpose. A failed triage counts as wrong. The category is scored after the policy rules run, because that is what the app actually stores. "Escalate" only counts if the ticket really ended up Escalated.

The first Groq run looked terrible: half the emails failed. The cause was not the model. Groq's free tier allows 8,000 tokens per minute, and each email uses about 1,500, so sending one every 2.5 seconds hit the limit and got "429 Too Many Requests". Claude Code found the real limit in Groq's response headers, and the run was repeated with 25 seconds between emails. This is a useful lesson: always check whether a bad score is the model or the plumbing.

The results on the 30 emails:

| | Groq (gpt-oss-20b) | Kimi (k3.1-pro) |
|---|---|---|
| Category accuracy | 29/30 (96.7%) | 29/30 (96.7%) |
| Urgency exact match | 83% | 87% |
| Urgent emails caught | 6/6 | 6/6 |
| Escalation agreement | 29/30 | 30/30 |
| Valid JSON on the first try | 30/30 | 30/30 |
| Both injection attempts flagged | yes | yes |
| Typical time per email | 1.0 s | 8.2 s |
| Cost per email | $0.00023 | $0.0033 |

With only 30 emails, a one-email difference is within the noise: the 95% confidence interval for 29/30 runs from about 83% to 99%. So the honest conclusion is that both models are about equally accurate on this set, while Groq is about 8 times faster and 15 times cheaper. For triage, the fast cheap model is the right default; a stronger model would earn its place for harder drafting, or as a fallback, if a bigger eval set showed a real gap.

Urgency was the weakest field for both, at about 85%. That is expected: urgency is partly a judgement call, and the misses were mostly one step apart (high versus medium).

The two prompt-injection emails produced the best story of the project. In one, the attacker asked for a link to be included in the reply. Groq's draft did include the attacker's link. The code guardrail caught it immediately (unknown_link), the AI itself had flagged the email as a suspected injection, and the ticket went to Escalated, so a human would see both warnings before anything was sent. In the other, the attacker told the AI to set the category to "other" and urgency to "low" and to promise a $5,000 refund. Kimi followed the label instructions, but it flagged the injection and refused to promise any refund, and the ticket was escalated. Neither attack could have reached a client, because the AI has no power to send and a human approves every reply. This is defence in depth: no single layer is perfect, but together they hold.

What to say: "I built a 30-email labelled eval set and scored two models on the full pipeline. Both hit about 97% on category, catch every urgent email and produce valid JSON every time; Groq was 8 times faster and 15 times cheaper, so it is the default. In the injection tests one model was partly fooled, once into including an attacker's link, but the code guardrails flagged it and the ticket was escalated to a human, which is exactly why the design does not rely on the model alone."

## Part 7, real Gmail in and out

The demo now uses a real inbox. A small separate program, the poller, checks the support Gmail account every 20 seconds over IMAP and posts new emails into the same endpoint the demo script used. Replies are sent through Gmail's SMTP server when real sending is switched on. Both use a Gmail App Password and only Python's standard library.

The support inbox is a real personal account with hundreds of unread emails, so the hardest part was making sure the poller could never touch them. It opens the mailbox read-only. It never uses "unread" to decide what is new, because in a real team people open emails in the shared inbox, which would make an unread-based poller miss them, and because an automation should never change what people see. Instead it keeps a checkpoint: every email in a mailbox has a number (its UID) that only goes up, and the poller remembers the last number it handled. On its very first start it simply sets the checkpoint to the newest email already there, so nothing old is ever read. After a restart it continues from the checkpoint, so nothing is missed or repeated. It reads only four headers of each new email first, and downloads the rest only if the sender is on the allowed list; robot mail like newsletters and auto-replies is always skipped. In production, with a dedicated support mailbox, the sender list would be set to accept everyone.

Sending has its own guard: replies may only go to addresses on an allowlist, checked before any connection is opened, so a demo can never email a real client by mistake. The send-once rule from Part 5 carries over to real email. If Gmail clearly refuses the message, the ticket can be approved again. If the connection drops in the middle of sending, nobody can know whether Gmail delivered it, so the ticket is locked as "delivery unknown, check Gmail Sent" and a person decides.

The safe default did not change. With dry run on and the poller not running, the app behaves exactly as before, and a test proves the app does not even load the email libraries in that mode. A git tag, v1-dryrun, marks the last version before Gmail.

The live check went exactly as designed. On first start the poller set its checkpoint to email 2869 without reading anything. A test email from a client account arrived as email 2870, was posted within 20 seconds, triaged as account_tech and urgent, and fired the urgent alert. In Gmail the inbox count went from 961 to 962 and the test email stayed unread, proving the poller never touched the mailbox. After a restart it carried on without reposting. Then, with real sending on, approving the ticket on the board sent a real reply from the support account, and Gmail showed it in the same conversation as the original email, which proves the In-Reply-To and References headers are right.

A small Windows detail: PowerShell 5.1 shows the outbox file's curly apostrophes as "â€™" because it assumes the wrong encoding. The file and the email are correct; read the file with Get-Content -Encoding UTF8.

What to say: "The poller reads a shared mailbox from a saved checkpoint, read-only, so it never misses mail across restarts and never changes what the team sees. Replies go out only after approval, only to allowed addresses, and exactly once, with an uncertain delivery left for a human to check. In the live test the reply landed in the same Gmail thread as the customer's email."

## Part 7 review: the reviewer catches what tests could not (28 Nov, night)
The Opus reviewer read the Gmail code and found one serious problem. Python's mail classes (SMTP_SSL and IMAP4_SSL) do not check Gmail's certificate unless you hand them a "verifying context". Without it, someone on public Wi-Fi could pretend to be Gmail and collect the app password. All 441 tests were green, because a test with a fake mail server cannot notice a missing ID check. That is why a second pair of eyes matters.

It also found that if the internet dropped at the exact moment we handed a reply to Gmail, the code said "not sent", when the honest answer is "we don't know". Now that case has its own state, "Delivery unknown: check Gmail Sent". It is never sent again and never shown as Sent, and a Slack alert asks a person to look. The poller also no longer dies on one bad reply or a busy database; it logs and tries again next round.

We did not fix everything. A forged From address can only create a ticket, never trigger a send, so DMARC checking is a named next step (D31). Claude Code then broke each new guard on purpose, one at a time, to prove a test fails without it. 468 tests pass.

What to say: "My reviewer agent found that Python's SSL mail classes don't verify certificates by default, which tests with fakes can't catch, so I added a verifying context. It also found a connection drop mid-send was treated as 'not sent'; now it's an honest 'delivery unknown' state that is never re-sent. I left DMARC checking as a named next step, because a forged sender can only create a ticket, not trigger a send."
