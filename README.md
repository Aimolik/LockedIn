** Author's Note:** I made this to help me find the best jobs based on the ton of resumes I create and rewrite for job postings. It would take me an hour to submit a single app. With this, I can knock out the ones where my resumes already fit pretty well.

# LockedIn

Your daily batch of the best-matching, most recent job postings, grouped by which version of your resume to send.

Upload several versions of your resume and set a batch size. Every morning LockedIn fetches fresh postings, scores each one against every resume, and gives you the top N. Press **Find jobs now** to pull another batch whenever you like. Each posting shows a percent match score, a short explanation of the score, the skills you match and the ones you're missing, and an **Apply** link. Postings are grouped by resume, so applying means: click Apply, upload that group's resume, submit.

## Run it

```bash
./run.sh
```

Then open http://localhost:8642. The first run creates a Python virtual environment and installs dependencies.

## How postings are scored

Every posting is scored for free, with no API key:

- **Requirements.** LockedIn reads each posting's years of experience (required vs preferred), degree, seniority, security clearance, citizenship, visa sponsorship and salary. It compares them with your resume: it works out your years from the dates on the resume (overlaps merged, education left out), and finds your degree. The card shows flags like "5+ yrs required · you ~2.4" and "Bachelor's ✓". Settings → Requirements can hide postings far beyond your experience, or ones that don't sponsor visas.
- **Meaning, not just words.** A small local embedding model (`bge-small`, about 130 MB, downloaded once) matches job titles by meaning ("Software Developer" ≈ "Software Engineer") and counts near-synonym skills ("react.js" ≈ "react").
- **Keywords.** The skills the posting names that your resume shows.

Then an AI reads the **whole posting** for the best matches (Settings → AI scoring):

- **Ollama on this Mac** (default): free and private. Install [Ollama](https://ollama.com), pick a model in Settings and press Download. `gemma4:12b` (7.7 GB) is recommended. LockedIn starts Ollama when it needs it. It reads one posting at a time, so a batch takes about 10–30 minutes on an M4 Pro.
- **Anthropic Claude**: add your key in Settings (encrypted, never shown again). It's faster and sharper, and costs money per batch.

AI scores are cached, so a later batch only reads postings it hasn't read before. The AI reads the top `batch size × 2` postings by default.

## How a day works

1. **Fetch.** Every target job title of every resume (up to 30, near-duplicates merged) is searched on Remotive, Himalayas, Jobicy and Adzuna (once you save your free Adzuna keys). The Remote OK feed and the company boards are pulled whole: LockedIn's list of about 165 companies in `lockedin/companies.py` (Greenhouse, Lever, Ashby, SmartRecruiters, Workable) plus any you add in Settings. Postings older than your age limit are skipped as they arrive.
2. **Filter.** Drops postings older than your age limit, outside your locations, with excluded title words, or already shown on an earlier day (also across boards).
3. **Score.** Requirements, title meaning and keywords against every resume. Each posting goes to its best-fitting resume. Postings beyond your limits (Settings → Requirements) are hidden.
4. **AI read** (if on). The AI reads the shortlist in full. When two resumes are close, it judges both.
5. **Deliver** the top N at or above your minimum score, newest first among ties.

The automatic run happens at the time set in Settings (default 07:00) while the app is running. If the app was closed at that time, it runs as soon as you start it.

## Applying fast

- **Apply ↗** (or `a`) opens the application *and copies that resume's file path*. In the upload dialog on a Mac, press `⌘⇧G`, paste, Return.
- `d` marks applied, `s` skips, `u` undoes, `j`/`k` move, `o` shows the full posting.
- Company boards (Greenhouse, Lever, Ashby, SmartRecruiters, Workable) link straight to the company's own form, which is usually the quickest to submit. Add companies you like in Settings.
- **Adzuna** gathers postings from across the web, including local on-site jobs. Get free keys at developer.adzuna.com and save them in Settings (stored encrypted, like the Claude key). Its API gives only a short summary of each posting, so those cards say *Summary only* and score on less information; when a company board has the same posting, LockedIn keeps the board's full copy. Adzuna's terms require the "Jobs by Adzuna" link shown on those cards. Free keys are for personal use: offering LockedIn as a paid service needs a licence from Adzuna.

## Files

- `lockedin/`: the server (FastAPI). `sources.py` is the job boards, `matcher.py` keyword scoring, `ai.py` Claude scoring, `pipeline.py` the daily run.
- `static/`: the web page.
- `data/`: your database and resume files (not shared anywhere).

Several job boards ask that you credit them: the "via …" link on each posting does that. Keep usage personal and light.

## Admin mode

`admin` is on by default (see `DEFAULT_SETTINGS` in `lockedin/db.py`). With it on, every press of **Find jobs now** delivers another full batch, with no daily cap. With it off, the batch size becomes a daily cap: once that many postings have been delivered in a day, the button locks until tomorrow. That is the hook for limiting a paid plan later. There's no switch for it in the app.

## Security of saved API keys

- **Encrypted at rest:** AES-256-GCM, bound to the user and provider. The encryption key is kept apart from the database, in the macOS Keychain, or `LOCKEDIN_MASTER_KEY` on a server. A copy of `data/` alone reveals nothing.
- **Write-only:** after saving, the app only ever shows the provider and the last 4 characters. The key is checked with Anthropic before it's stored, and it's only ever sent to Anthropic.
- **Paid feature:** saving a key requires a paid plan or admin. `plan` and `admin` can't be changed from the browser.
- **Request checks:** the server answers only to `localhost`, which blocks DNS rebinding. Changes need a custom header, which other websites can't send. Pages can't be framed, and a strict Content Security Policy only allows the app's own script.
- **Errors:** error replies never echo submitted values or stack traces, and the logs record only the last 4 characters.

