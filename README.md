**Author's Note:** I made this to help me find the best jobs based on the ton of resumes I create and rewrite for job postings. It would take me an hour to submit a single app. With this, I can knock out the ones where my resumes already fit pretty well.

# LockedIn

Upload a few versions of your resume. LockedIn pulls fresh job postings, scores each against every resume, and gives you the best matches, grouped by which resume to send.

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
