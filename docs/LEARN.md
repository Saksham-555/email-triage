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
