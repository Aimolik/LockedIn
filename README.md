**Author's Note:** I made this to help me find the best jobs based on the ton of resumes I create and rewrite for job postings. It would take me an hour to submit a single app. With this, I can knock out the ones where my resumes already fit pretty well.

# LockedIn

Your daily batch of the best-matching, most recent job postings, grouped by which version of your resume to send.

Upload several versions of your resume and set a batch size. Every morning LockedIn fetches fresh postings, scores each one against every resume, and gives you the top N. Press **Find jobs now** to pull another batch whenever you like. Each posting shows a percent match score, a short explanation of the score, the skills you match and the ones you're missing, and an **Apply** link. Postings are grouped by resume, so applying means: click Apply, upload that group's resume, submit.

## Run it

```bash
./run.sh
```

Then open http://localhost:8642.

## AI scoring (optional)

- **Free, on your Mac:** install [Ollama](https://ollama.com), then download a model in Settings (`gemma4:12b` recommended).
- **Claude:** add your Anthropic key in Settings.

Without either, postings are still scored on skills, titles and requirements.

## Job sources

Remotive, Jobicy, Remote OK, Himalayas, and about 165 company boards (Greenhouse, Lever, Ashby, SmartRecruiters, Workable). Add more boards in Settings, or edit `lockedin/companies.py`.

For more postings, get free [Adzuna keys](https://developer.adzuna.com/signup) and add them in Settings.

## Files

- `lockedin/`: the server
- `static/`: the web page
- `data/`: your database and resumes (stays on your machine)
