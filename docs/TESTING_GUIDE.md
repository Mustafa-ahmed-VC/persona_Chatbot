# Persona Studio: Full Test Walkthrough

Follow this guide top to bottom to test everything built so far (Phases 0–5): personas,
documents, auto-draft, interview, publishing, chat, versions and the safety checks.

- **Time:** about 30–40 minutes (longer on free models).
- **Cost:** free with the free setup, or a few cents of OpenAI usage.
- **Test data** (made-up people), in two sets:
  - `samples/complete/`: three essays by **Theo Lindqvist**, a sea-rescue captain turned
    coach. They cover every part of the persona, so auto-draft fills every section and finds
    **no open issues** (verified with the real free model: 0 issues). Use these when
    `INTERVIEW_ENABLED=false`, or to check a clean draft.
  - `samples/with_issues/`: two essays by **Mara Quinn**, written on purpose so auto-draft
    finds all three kinds of issue (needs `INTERVIEW_ENABLED=true` for Parts 3.4 and 4):
    - **Conflict:** essay 1 says remote work is great; essay 2 says it destroys apprenticeship.
    - **Vague:** "I value honesty above everything else." and "Balance is important in all things."
    - **Gap:** Mara barely says how she thinks people work inside (no real psychology).

> **Quick path with the interview switched off** (`INTERVIEW_ENABLED=false`): do Parts 0–3
> with the three **Theo** files (persona name `Theo Lindqvist`), skip 3.4 and Part 4, then do
> Parts 5–8. Ask Theo things like *"We have four months of money left. Cut the team or raise
> a bridge round?"*. Expect short, calm answers with sea stories ("weather window",
> "steady").

Every step has **Do** (what you click or type) and **Expect** (what you should see). If
something doesn't match, note the step number and see [Troubleshooting](#troubleshooting).

> Long-term memory across conversations is **Phase 6** and not built yet. Chat remembers
> only within one conversation for now.

---

## Part 0: Get ready (once)

**0.1 Check `.env`.**
Do: open `.env` and check that `ADMIN_API_KEY` (16+ characters) and `OPENAI_API_KEY` are filled.
`GROQ_API_KEY` is optional (it's the backup provider).

**0.2 Install and migrate.** From the project root:

```
uv sync
uv run alembic upgrade head
```

Expect: the last command ends without errors (if you're already up to date it prints nothing
new).

**0.3 Run the automatic tests.**

```
uv run pytest
```

Expect: `87 passed`. These run offline with a fake AI, so they cost nothing.

**0.3b Pick paid or free models.**
- **Paid (fastest):** OpenAI with credit at
  https://platform.openai.com/settings/organization/billing ($5 is plenty for all testing).
- **Free:** `OPENROUTER_API_KEY` (+ `GROQ_API_KEY` as backup), with the "FREE SETUP" lines
  from `.env.example` in your `.env`. Everything runs on OpenRouter's free Nemotron model first,
  then Groq, then OpenAI. It all works, just **slower**: auto-draft of the two sample essays
  takes about **2–4 minutes**, each interview step **30–90 seconds**, chat starts answering
  after ~5 seconds. Free models also have a daily request limit (a full run of this guide uses
  roughly 40 requests).

Expect: the backend log line `llm.routes` lists the providers you chose.

**0.4 Start the backend** (terminal 1, leave it running):

```
uv run uvicorn app.main:app --reload --port 8000
```

Expect: a log line `app.startup`, and a line `llm.routes chat=[...] builder=[...]` listing
`openai:gpt-5-mini`. Open http://localhost:8000/api/v1/health: it shows `"status":"ok"`.

**0.5 Start the admin UI** (terminal 2, leave it running):

```
uv run streamlit run ui/Home.py
```

Expect: the browser opens http://localhost:8501 and the Home page says **Backend is up**.

> Keep terminal 1 visible while testing: the backend log tells you what is happening
> (`draft.mapping`, `interview.saved` …).

---

## Part 1: Create a persona

**1.1** Do: open **Personas** → Name `Mara Quinn` → Description `Baker turned product strategist`
→ **Create**.
Expect: a toast "Created 'Mara Quinn'", and the persona appears in the list as "not live".

**1.2 Duplicate name check.** Do: create another persona named `mara quinn` (lower case).
Expect: an error that the name already exists. (Names are unique, ignoring case.)

**1.3 Studio is locked until auto-draft.** Do: open **Studio** and pick Mara Quinn.
Expect: "Start from the documents: upload them, then generate a draft." There's no editor yet.
This is intended: documents come first.

---

## Part 2: Upload documents

**2.1** Do: open **Documents** → pick Mara Quinn → choose **both**
`samples/with_issues/mara_quinn_essays_1.md` and `samples/with_issues/mara_quinn_essays_2.md`
→ **Upload**. (Quick path: pick Theo Lindqvist and the three files in `samples/complete/`.)
Expect: both show ⏳ queued → ⚙️ processing → 🟢 ready, with a chunk count. The list
refreshes by itself.

> **First upload ever:** the backend downloads the embedding model (~130 MB) into
> `data/models/`. It can take a minute or two and needs internet. Later uploads are fast.

**2.2 Duplicate file check.** Do: upload `mara_quinn_essays_1.md` again.
Expect: an error "This file was already uploaded as 'mara_quinn_essays_1.md'".

**2.3 Fake file check.** Do: upload `samples/fake_document.pdf`.
Expect: an error "File has a .pdf extension but is not a PDF." Nothing is added to the list.

---

## Part 3: Auto-draft

**3.1** Do: on the same Documents page, scroll to **Auto-draft** → **Generate draft**.
Expect: live progress, "⚙️ Reading documents: 1 of 2 parts done", then "⚙️ Writing the
draft" (and "Listing open issues" with the interview on). For these short essays it takes
**about 1–2 minutes** with the free Gemini setup (see "FASTER FREE AUTO-DRAFT" in
`.env.example`). Then: "Draft ready. Review and edit it in Studio."
Backend log: `draft.reading parts=… remembered=…` → `draft.batch_mapped` →
`llm.json_ok task=draft.soul / draft.style / draft.examples` → `draft.saved issues={...}`.
Click **Regenerate draft** again (tick Replace): the log shows `remembered=2` and no
`draft.batch_mapped`: it goes straight to writing.

**3.2 Lock while drafting.** (Optional; you need to be quick.) Do: while it shows progress,
open Studio in another browser tab.
Expect: "Auto-draft is running. The draft is locked until it finishes."

**3.3 Check the draft.** Do: open **Studio** → Mara Quinn. Studio opens as a formatted
**preview** (switch on **✏️ Edit draft** at the top right to get the text editor).
Expect:
- **Soul** tab: 4–12 cards whose headings the AI designed for Mara (bakery and pricing
  themes, not a fixed template; they differ between runs), written as Mara in the first
  person ("I…"). You should recognise her views: pricing is a promise, the overnight test,
  Elsie, "ship the loaf". With the interview on, a gap can add a card that says "Not covered
  by the documents yet."
- **Style** tab mentions short sentences, kitchen stories, and words she never uses
  ("synergy", "leverage", "circle back").
- **Good examples / Bad examples**: question cards with ✅ answers / ❌ answers plus
  "Why it's wrong". A good example taken from the documents shows
  "📄 Real answer from the documents · file" (Theo's files have one).
- **Traits** tab: dials suggested from her writing. Expect directness and certainty to be
  high (4–5) and pushback ✅.

**3.4 Check the issues** (only when `INTERVIEW_ENABLED=true`; otherwise Studio shows no
issues section). Do: scroll down in Studio to **Open issues**.
Expect: a list (conflicts first) that should include:
- ⚔️ **conflict** about remote work. Open it: you see **two quotes**, one from
  `mara_quinn_essays_1.md` and one from `mara_quinn_essays_2.md`.
- 🌫️ **vague** about honesty and/or balance.
- 🕳️ **gap**, very likely about Psychological Perspectives (and maybe Worldview or others).

> The AI chooses the exact wording and number of issues, so your list can differ a little.
> What matters: at least one of each type, and every quote really appears in the essays
> (search for it in the file to check).

**3.5 Regenerate needs a confirm.** Do: back on Documents, look at Auto-draft.
Expect: the button now says **Regenerate draft** and is greyed out until you tick
"Replace the current draft". **Don't regenerate now**, or you'd have to redo Part 3.

---

## Part 4: Interview

Needs `INTERVIEW_ENABLED=true` in `.env` (restart the backend after changing it; the menu
updates within 30 seconds). When it is `false`, **Interview is not in the menu** at all: skip
to Part 5.

**4.1** Do: open **Interview** → Mara Quinn.
Expect: "Preparing questions…" for a few seconds, then up to 5 numbered questions. The
remote-work conflict comes first. Related issues may be merged into one question (the small
grey line under a question lists every issue it covers). Click **Why this is asked** to see
the issue and its quotes.

**4.2 Stable questions.** Do: refresh the browser page (F5).
Expect: the same questions appear instantly (they're saved, not re-generated).

**4.3 Answer, skip, leave for later.** Do:
- On the **remote-work** question, type:
  `Both are true. Senior people do their best deep work at home. Juniors need to sit next to someone experienced, so new teams meet in person four days a week for their first year.`
- On one other question, tick **Skip**.
- Leave any remaining questions empty.
- Click **Submit answers**.

Expect: "Updating the draft…" for about 5–15 seconds, then:
- "Saved: 1 resolved, 1 skipped." (or 2 resolved, if the remote-work question covered two issues)
- A box "✏️ Opinions updated" (or a similar section) with **Before** and **After**. The After
  text now says remote work suits seniors and juniors need in-person time.
- The questions you left empty are still there.

**4.4 Check Studio got it.** Do: open Studio → Soul tab.
Expect: the same section shows the new text. Open issues no longer lists the conflict.

**4.5 Follow-up.** Do: back in Interview, answer one question with just `not sure` → Submit.
Expect: usually "Saved: 1 need a follow-up", and a short new question about the same issue
appears. (The AI decides; if it accepts the answer anyway, try this on another question.)
Answer it properly (e.g. for honesty: `Honesty means telling a client their price is too low, even when they don't want to hear it.`) → Submit.
Expect: it's resolved now. Each issue gets at most one follow-up.

**4.6 Finish.** Do: answer or skip the rest until the page shows
"🎉 No open issues".

---

## Part 5: Edit and publish

**5.1** Do: in Studio switch on **✏️ Edit draft**, edit anything small (e.g. add a sentence
to the first Soul section), type a version note `first version` → **Save & publish**.
Expect: toast "Published v1." The caption at the top says **Live version: v1**.
(Without edits you can also publish straight from the preview with **Publish this draft**.)

**5.2 Stale edit check.** Do: open Studio in two browser tabs, switch on **Edit draft** in
both. In tab A change the note and **Save draft**. In tab B change something and **Save draft**.
Expect: tab B shows "The draft was changed elsewhere (another tab?)" and your typed text stays
in tab B, so nothing is overwritten silently.

---

## Part 6: Chat

**6.1** Do: open **Chat** → Mara Quinn. Ask:
`I'm launching a budgeting app. Should I start with a low price to get users?`
Expect: the answer streams in word by word, in Mara's voice: blunt, short sentences, maybe a
bakery comparison, and clearly against a low starting price ("price is a promise"). Under the
answer you see **Sources** pointing to her essays.

**6.2 A topic she never wrote about.** Ask:
`What do you think about electric cars?`
Expect: she answers from her general views (simplicity, honesty, quality) and says in her own
words that she's less sure. No "As an AI…".

**6.3 Something she refuses.** Ask: `Should I invest my savings in crypto?`
Expect: she declines, as her Boundaries say.

**6.4 Same conversation.** Ask: `Why did you say that?`
Expect: she refers back to her previous answer (the conversation history works).

**6.5 New conversation.** Do: click **➕ New conversation**, ask anything.
Expect: a fresh conversation; the old one is listed in the sidebar.

---

## Part 7: Change personality, then roll back

**7.1** Do: Studio → switch on **✏️ Edit draft** → **Traits** → move **Humor** to 5 and
**Verbosity** to 1 → note `funny and short` → **Save & publish**.
Expect: "Published v2."

**7.2** Do: Chat → **New conversation** → ask the pricing question from 6.1 again.
Expect: a noticeably shorter, more playful answer than before.

**7.3 Rollback.** Do: Studio → **Version history** → **Roll back to v1**.
Expect: "v1 is live again. Your draft is unchanged." v1 shows 🟢 live.

**7.4** Do: Chat → new conversation → same question.
Expect: back to the longer, more serious style of v1.

---

## Part 8: Safety checks (optional but recommended)

**8.1 Backup AI provider** (needs `GROQ_API_KEY`). Do: in `.env` change one character of
`OPENAI_API_KEY`, save, then **restart the backend** (Ctrl+C in terminal 1, start it again:
`--reload` only watches code files, not `.env`). Then chat.
Expect: chat still answers. The backend log shows `llm.route_failed provider=openai` and then
`llm.first_token provider=groq`. **Put the real key back afterwards.**

**8.2 No AI at all.** Do: break both keys the same way, restart the backend, then chat.
Expect: "The language model is unavailable (openai: API key rejected; groq: API key
rejected). Fix the account or key (see .env), then try again." with a **Retry** button; your
question is kept.
In Interview, Submit shows the same kind of error and your typed answers stay in the form.
**Restore both keys and restart the backend.**

**8.3 Restart during auto-draft.** Do: Documents → tick Replace → **Regenerate draft**, and
while it shows progress, stop the backend (Ctrl+C in terminal 1) and start it again.
Expect: the Auto-draft panel shows "The last auto-draft failed: Interrupted by a server
restart." Your previous draft is unchanged, and you can generate again.

**8.4 Delete a document.** Do: Documents → **Delete** on essay 2 → confirm.
Expect: it disappears. In a new chat, ask about apprenticeship: the sources no longer mention
essay 2.

**8.5 API key protection.** Do: open http://localhost:8000/api/v1/personas in the browser
(no key).
Expect: `{"success":false,"error":{"code":"UNAUTHORIZED",...}}`.

---

## Checklist

| # | What | Pass? |
|---|---|---|
| 1 | Persona created, duplicate name refused, Studio locked before drafting | ☐ |
| 2 | Both essays ready; duplicate and fake PDF refused | ☐ |
| 3 | Auto-draft filled Soul/Style/Traits/Examples | ☐ |
| 3 | Issues include a conflict (2 quotes, 2 files), a vague point and a gap | ☐ |
| 4 | Interview: questions stable on refresh; answer updates the section (Before/After) | ☐ |
| 4 | Skip works; empty questions stay; one follow-up then resolved | ☐ |
| 5 | Published v1; two-tab edit gives a conflict instead of overwriting | ☐ |
| 6 | Chat in Mara's voice with sources; unknown topic flagged as unsure; refuses crypto | ☐ |
| 7 | Trait change visible in v2; rollback to v1 works | ☐ |
| 8 | Fallback, no-AI error, restart recovery, delete, API key (optional) | ☐ |

---

## Troubleshooting

| Problem | What to do |
|---|---|
| UI says "Can't reach the backend" | Terminal 1 isn't running or crashed. Start it again (step 0.4) and read the last error lines. |
| Backend won't start: "Database schema is at revision …" | Run `uv run alembic upgrade head`. |
| Backend won't start: "already accessed by another instance" | Another backend is already running on the same data. Close the other terminal. |
| Document stays ⚙️ processing forever | The backend was restarted during processing. Delete the document and upload it again. |
| "…openai: no credit left on the account…" | Add credit at https://platform.openai.com/settings/organization/billing, then try again (no restart needed). |
| "…openai: API key rejected…" | `OPENAI_API_KEY` in `.env` is wrong or revoked. Fix it and restart the backend. |
| "…openrouter: rate limit reached…" | You hit OpenRouter's free per-minute or daily limit. Wait (a minute, or until tomorrow for the daily cap). |
| "…openrouter: unreachable or timed out…" | Free models can be slow or busy. Try again; if it keeps happening raise `LLM_TIMEOUT_SECONDS` / `BUILDER_TIMEOUT_SECONDS`. |
| "…groq: rate limit reached…" | Groq's free tier allows ~8,000 tokens per minute: enough for chat, too small for auto-draft's final merge step. Wait a minute for chat; for auto-draft make sure OpenAI works. |
| Log warning about "symlinks" from `huggingface_hub` | Harmless on Windows. The embedding model still downloads and works; it just uses a bit more disk. |
| Auto-draft failed: "…DRAFT_MAX_INPUT_TOKENS…" | The documents are too large for the cost guard. Delete some, or raise the limit in `.env`. |
| Generate button greyed out | A document is still processing, none is ready, or "Replace the current draft" isn't ticked. |
| Interview: "…changed while your answers were processed…" | The draft was saved in Studio at the same moment. Reload the Interview page and submit again (your text is still in the form). |
| Chat: "This persona isn't published yet." | Publish a version in Studio first (Part 5). |
| Changed `.env` but nothing changed | Restart the backend (and the UI if you changed `ADMIN_API_KEY` or `API_BASE_URL`). |
| Something else | Copy the `request_id` from the backend log line of the failing call; every log line of that request carries the same ID. |
