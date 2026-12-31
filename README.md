# Faceless History Shorts Pipeline

This project makes one 30-40 second faceless history-mystery video every day and
publishes it to **YouTube Shorts** and **Instagram Reels** on a free schedule. It uses
original code-drawn stickman characters over painted backgrounds, a synthetic voice,
bold captions, and it checks every script before making the video.

It runs on **GitHub Actions**, so you do not need to keep a computer on. All posting
uses the official YouTube Data API and the official Instagram content publishing API.
There are no browser bots, scrapers or password logins.

> **Status:** every phase is built and the automated tests pass. A full dry run on
> GitHub Actions with the real Gemini API rendered and checked a sample video
> (30 December 2026). GitHub Pages public hosting is enabled. Live YouTube/Instagram
> uploads and real OAuth tokens have **not** been run yet because they need your
> accounts and keys. The YouTube public-upload test and the Instagram configuration
> must be checked once with your accounts (see steps below).

## What happens on each run

1. **Slot check:** it looks at the India time (`Asia/Kolkata`). If no posting slot is
   due, it exits without doing anything. A late runner can still use a slot up to
   180 minutes late.
2. **Unfinished uploads first:** if an earlier video failed on one platform, it retries
   only that platform. A platform that already succeeded is never posted again.
3. **Topic + sources:** Gemini suggests new history-mystery topics. Topics already used
   or rejected are excluded. For the chosen topic it reads Wikipedia and at least one
   independent publisher from the allowlist (Britannica, BBC, Smithsonian, NASA and
   others in `config.yaml`). Paywalled or blocked pages are skipped.
4. **Script + separate fact-check:** Gemini writes the script. A second, independent
   Gemini call fact-checks every claim against the source text. Anything unsupported,
   uncertain, unsafe, clickbait, aimed at children, or with a theory stated as fact is
   rejected. It tries at most 3 new topics. If none pass, no video is made and you get
   one alert.
5. **Render:** original stickmen and painted scenes (or FLUX backgrounds when enabled),
   synthetic narration, captions timed by faster-whisper using the script's own words,
   then FFmpeg makes a 1080x1920, 30 fps MP4.
6. **Automatic checks:** duration, resolution, frame rate, audio level/clipping, black
   frames, frozen frames and caption position. A failed check stops that video.
7. **Publish:** hosts the MP4 on GitHub Pages (needed by Instagram), uploads to YouTube
   from the local file, then publishes the Instagram Reel. Each platform is saved
   separately, so one failing does not block the other.
8. **Remember:** topics, slots, upload results, API usage and alerts are saved in
   `state/state.json` and committed. Wiped GitHub runners reload this file.

Once a week (Monday 09:00 India time) a second job collects YouTube/Instagram stats and
writes soft style hints to `state/feedback.json`. The hints only suggest topics, hooks
and openings that held viewers longer. They never weaken fact-check, safety, no-repeat,
variety or format rules. Its commit also keeps GitHub from disabling the schedules after
60 days without repository activity.

---

## What you need

| Thing | Cost | Needed? |
| --- | --- | --- |
| GitHub account and a **public** repository | Free | Yes |
| Google account with a YouTube channel | Free | Yes |
| Facebook developers account with an Instagram **professional** account (Business or Creator) | Free | Yes |
| Google AI Studio API key (Gemini) | Free tier | Yes |
| Cloudflare account for FLUX background images | Free tier | Optional. If disabled, painted backgrounds are used |
| Email app password for alerts | Free | Optional. Without it, a failed GitHub Actions run is the alert |

**If a signup page asks for a payment card, stop and tell me.** This design does not need
a card. In particular, if Cloudflare asks for one, skip Cloudflare and set the repository
variable `CLOUDFLARE_IMAGES=false`.

**Keys are private.** Never paste a key or token into a chat, code file, commit, log or
screenshot. Put values directly into GitHub repository secrets (or a local `.env` that is
never committed). The ready-made environment template is [.env.example](.env.example).

I will need one key at a time from you if you want live help. For setup, add each value
straight into GitHub as described below.

---

## Step 1: Put the code in a public GitHub repository

1. Create an empty public repository on GitHub, for example `history-shorts`.
2. Upload or push this project to the repository's default branch (`main`).
   Keep the included `.github/workflows` folder, `config.yaml`, `src/`, `assets/`,
   `examples/` and `requirements.txt`.
3. The repository must be **public** so GitHub Actions minutes and GitHub Pages are free.

All later settings are in this repository: **Settings > Secrets and variables > Actions**.

---

## Step 2: Add repository secrets and variables

In **Settings > Secrets and variables > Actions**:

### Secrets (private values)

Click **New repository secret** for each one you have. The names must match exactly.

| Secret name | What it is | Needed |
| --- | --- | --- |
| `GEMINI_API_KEY` | Google AI Studio API key | Yes |
| `YOUTUBE_CLIENT_ID` | OAuth Desktop app client ID | Yes |
| `YOUTUBE_CLIENT_SECRET` | OAuth Desktop app client secret | Yes |
| `YOUTUBE_REFRESH_TOKEN` | Created by the YouTube sign-in helper | Yes |
| `INSTAGRAM_ACCESS_TOKEN` | Long-lived Instagram token | Yes |
| `INSTAGRAM_USER_ID` | Instagram professional account ID | Yes |
| `GH_SECRETS_TOKEN` | Fine-grained GitHub token that can update repository secrets | Yes for automatic Instagram token renewal |
| `CLOUDFLARE_ACCOUNT_ID` | Cloudflare account ID | Optional |
| `CLOUDFLARE_API_TOKEN` | Cloudflare Workers AI token | Optional |
| `ALERT_EMAIL_TO` | Where to send failure emails | Optional |
| `SMTP_USERNAME` | Email account that sends alerts | Optional |
| `SMTP_PASSWORD` | App password for that email account | Optional |
| `SMTP_FROM` | From address (defaults to `SMTP_USERNAME`) | Optional |

Do **not** add `GH_TOKEN` or `GITHUB_REPOSITORY` as secrets. GitHub supplies them to the
workflow automatically.

### Variables (normal settings, not secret)

Click the **Variables** tab, then **New repository variable**:

| Variable | Default | Meaning |
| --- | --- | --- |
| `VIDEOS_PER_DAY` | `1` | Videos per day. Allowed: 1 to 5. Anything else stops the run with an error |
| `PAUSE_ALL` | empty | Set to `true` to stop everything without deleting anything. Set back to `false` or delete it to restart |
| `VOICE_PROVIDER` | `auto` | `auto` tries Edge TTS then offline Piper; `piper` is offline only; `edge` is Edge only |
| `CLOUDFLARE_IMAGES` | `true` | `false` disables FLUX and uses painted backgrounds only |
| `CAPTION_ALIGNER` | `whisper` | `whisper` for accurate word timing, or `proportional` for a free simpler estimate |
| `YOUTUBE_PRIVACY_STATUS` | `private` | Initial value. After the public-upload test passes, daily uploads go public unless `youtube.public_after_test` is false in `config.yaml` |

**Posting times:** jobs run every 15 minutes. Posts are spread evenly between 08:00 and
22:00 India time. With `VIDEOS_PER_DAY=1` the slot is **15:00 IST**. With 5, the slots
are 10:20, 12:40, 15:00, 17:20 and 19:40 IST. GitHub can delay a scheduled run by a few
minutes; that is normal.

---

## Step 3: Gemini API key (free)

1. Open <https://aistudio.google.com/apikey> with your Google account.
2. Create an API key and copy it.
3. Add it as the GitHub secret `GEMINI_API_KEY`.

The default model is `gemini-3.5-flash-lite` (the current stable low-cost/free-tier model
in the official docs checked on 30 December 2026). Free-tier limits can change. As a
safety guard, the pipeline makes at most **60 Gemini calls per day**, waits 4 seconds
between calls, and counts a call before sending it. One normal video uses about 3 calls:
one for topics, one for the script and one for the fact-check. Rejected attempts use
extra calls, up to 3 script attempts per run.

If the Gemini key is missing or the quota is reached, that run makes no video and sends
an alert. It tries again on the next run.

---

## Step 4: YouTube (official API only)

You need a Google Cloud project, two APIs enabled, and a refresh token created once on
your own computer.

### 4a. Google Cloud project and APIs

1. Go to <https://console.cloud.google.com/> and create a project (for example
   `history-shorts`).
2. In **APIs & Services > Library**, enable:
   - **YouTube Data API v3**
   - **YouTube Analytics API** (used by the weekly stats job)
3. Open **Google Auth Platform > Branding** (older name: OAuth consent screen):
   - Choose **External**.
   - Fill in app name, your email and developer contact email.
   - Add your own Google account as a **test user** while the app is in Testing.
4. Open **Data access** (Scopes) and add these two scopes. The sign-in helper requests
   exactly these:
   - `https://www.googleapis.com/auth/youtube.force-ssl` (upload, check and delete test video)
   - `https://www.googleapis.com/auth/yt-analytics.readonly` (weekly stats)
5. **Publishing status:** while the app is in **Testing**, Google refresh tokens can
   expire after about 7 days. To get a long-lived token for your own channel, set the
   app publishing status to **Production** (Google may show an "unverified app" warning;
   you can continue for your own account) or complete Google verification. If the token
   later stops working, the pipeline emails you a token alert; run the helper again.

### 4b. Create the OAuth client

1. In **Google Auth Platform > Clients** (older name: Credentials), create an OAuth
   client ID of type **Desktop app**.
2. Copy the client ID and client secret. Put them in a local `.env` file on your own
   computer (copy `.env.example` to `.env`; never commit `.env`):
   ```
   YOUTUBE_CLIENT_ID=...
   YOUTUBE_CLIENT_SECRET=...
   ```

### 4c. Run the sign-in helper once on your computer

You need Python 3.11 or newer installed on your computer. In the project folder:

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
pip install -e .
python -m shorts.cli youtube-auth
```

The helper prints a Google sign-in URL. Open it in a browser, choose your YouTube
account, approve access, and keep the terminal open while the local page finishes. It
writes `.secrets/youtube_refresh_token.txt` with restricted permissions.

Copy the contents of that file into the GitHub secret `YOUTUBE_REFRESH_TOKEN`, then
delete `.secrets/youtube_refresh_token.txt` from your computer. The helper never puts the
refresh token in a log.

### 4d. Run the public-upload test (required once)

In GitHub: **Actions > Daily Shorts > Run workflow**, choose mode **`youtube-test`**, run.

What it does:
- Uploads a 4-second test video as **public**, with subscriber notifications off.
- Checks that YouTube actually kept it public.
- Deletes the test video immediately.
- On success it marks YouTube as verified in state. Daily uploads can then go public.

**If YouTube forces the test video to private**, the pipeline deletes it, pauses all
uploads and alerts you. This usually means your API project needs Google OAuth
verification / the YouTube API audit before it may upload public videos. Finish that in
Google Cloud, then run mode **`resume`**, then run **`youtube-test`** again. Uploads stay
locked until the test passes.

Upload limit: YouTube's default dedicated uploads bucket allows 100 uploads per project
per day, which is far above 1-5 per day. Each upload costs 1 quota unit.

---

## Step 5: Instagram professional account

Instagram's official content publishing API requires an **Instagram professional
account** (Business or Creator), not a personal account.

### 5a. Meta app and token

1. Go to <https://developers.facebook.com/apps/> and create an app. Choose the
   **Instagram** use case / "Other" then "Business" if asked.
2. Add the **Instagram** product and open **API setup with Instagram login** (this
   pipeline uses `instagram_login` / `graph.instagram.com` by default).
3. Connect your Instagram professional account and add it as a tester if the page asks.
4. Generate an access token with these permissions:
   - `instagram_business_basic` (account access)
   - `instagram_business_content_publish` (publish Reels)
   - `instagram_business_manage_insights` (weekly stats; optional but recommended)
5. Copy the **Instagram professional account ID** into the GitHub secret
   `INSTAGRAM_USER_ID`, and the long-lived access token into
   `INSTAGRAM_ACCESS_TOKEN`.
6. If Meta's page gives you a short-lived token, exchange it for a long-lived token using
   Meta's token debugger/exchange tool (about 60 days), or use the "Generate token" flow
   for your professional account and confirm it is long-lived.

Long-lived tokens last about 60 days and can be refreshed only after they are at least
24 hours old. The pipeline refreshes the token about every **20 days**, then saves the new
value directly into the GitHub secret `INSTAGRAM_ACCESS_TOKEN`. It never writes the token
to state or logs.

**This automatic save needs `GH_SECRETS_TOKEN`:**
1. Open GitHub **Settings > Developer settings > Personal access tokens > Fine-grained
   tokens** and create a token limited to your shorts repository.
2. Repository permission **Secrets: Read and write** is required. (A classic token with
   `repo` scope also works, but fine-grained is safer.)
3. Set an expiry you will remember, and add the token as the GitHub secret
   `GH_SECRETS_TOKEN`. When it expires, Instagram token renewal will fail with a clear
   alert; create a new token and replace the secret.

Facebook Login alternative: set repository variable `INSTAGRAM_API_STYLE=facebook_login`
and add `INSTAGRAM_APP_ID` and `INSTAGRAM_APP_SECRET` secrets. The default
`instagram_login` flow is what the setup above describes.

### 5b. Public video hosting on GitHub Pages (needed by Instagram)

Instagram does not accept a file upload. It downloads the Reel from a public URL. This
project uses **GitHub Pages**, which is free, needs no card, and serves MP4 files with the
correct content type.

Do this once, before your first real publish (already done for the current repository):

1. In your repository, open the branch list (the button next to `main`), choose
   **New branch**, name it exactly **`gh-pages`** from `main`, and create it.
2. Open **Settings > Pages**.
3. Under **Build and deployment**, choose **Deploy from a branch**.
4. Choose branch **`gh-pages`** and folder **`/ (root)`**, then **Save**.
5. Wait for the first Pages deployment to finish (about a minute).

How it works: on a publish day the pipeline clones `gh-pages` into `.cache/pages-repo`,
copies the MP4 into `/media/<date>-<slug>.mp4`, removes MP4 files older than 3 days,
commits and pushes. It then checks that the URL returns `video/mp4` before giving it to
Instagram. The public media URL is not secret; it is deleted after a few days.

If Pages is not enabled, hosting fails with an alert and Instagram is skipped, but
YouTube still publishes from the local file. After fixing Pages, run mode `run-now` (or
wait for the next daily run) to retry only the unfinished platform.

Do not put private information in this repository: everything on the `gh-pages` branch is
public. GitHub Pages limits are 1 GB per site and a soft 100 GB/month bandwidth, which is
plenty for a few 15-25 MB videos kept for 3 days.

### 5c. Instagram limits and policy

- The Instagram API allows 100 API posts per 24 hours. `VIDEOS_PER_DAY` is capped at 5.
- A Reel must pass Instagram's content rules. If Instagram rejects one for a policy or
  content reason, the pipeline **pauses all uploads automatically** and alerts you. Check
  the message, fix the content/account issue, then run mode `resume`.
- If the token expires or permissions are missing, you get a token alert. The other
  platform still publishes.

---

## Step 6: Optional FLUX backgrounds (Cloudflare free tier)

Without this step, backgrounds are painted by the Python code and still look rich. FLUX
adds AI-painted scenes without people or text.

1. Create a free Cloudflare account at <https://dash.cloudflare.com/>. If it asks for a
   card, stop and leave Cloudflare off (`CLOUDFLARE_IMAGES=false`).
2. Open **Workers & Pages** and copy your **Account ID** into the secret
   `CLOUDFLARE_ACCOUNT_ID`.
3. Go to **My Profile > API Tokens** and create a token with **Workers AI** permission.
   To be safe, use a custom token limited to Workers AI (Read is enough for the model
   call; choose Read/Edit if the dashboard only offers that). Add it as
   `CLOUDFLARE_API_TOKEN`.

The model is `@cf/black-forest-labs/flux-1-schnell` at 4 steps. The free allowance is
**10,000 neurons per day**. The code logs an estimated 64 neurons per image (actual is
57.6) before each call, keeps a 500-neuron reserve, and stops making new FLUX images
when the guard is reached. Remaining beats use painted backgrounds, so a video can still
finish. If FLUX is used, the upload is marked as containing synthetic/altered content.

---

## Step 7: Optional email alerts

Without email setup, a failed GitHub Actions run is your alert (GitHub emails workflow
failures by default).

To get direct email, create these secrets:
- `ALERT_EMAIL_TO`: your email address.
- `SMTP_USERNAME`: the Gmail address that sends the alert.
- `SMTP_PASSWORD`: a Gmail **App Password** (requires 2-step verification on that
  account). Do not use your normal password.
- `SMTP_FROM` (optional): from address, defaults to `SMTP_USERNAME`.

Emails are sent **only** when something breaks, a token needs re-approval, or a policy
error pauses uploads. Routine successful runs send no email. Repeated copies of the same
ongoing problem are limited to one every 18 hours. If SMTP is not set or fails, the
workflow exits with an error so GitHub's own failure email acts as the backup.

---

## Step 8: First real run and daily operation

1. **Dry run first.** GitHub: **Actions > Daily Shorts > Run workflow > mode `dry-run`**.
   This generates a script, renders a full video, runs all checks, and **uploads
   nothing**. Download the MP4 from the run's **Artifacts** area. A first run takes a few
   minutes extra to download the whisper voice-timing model.
2. **YouTube test:** run mode `youtube-test` (Step 4d) and confirm it passes.
3. **First real post:** run mode `run-now`. This bypasses the daily time slot but still
   respects `PAUSE_ALL`, uploads once per platform, and counts toward today's limit.
4. After that, the 15-minute schedule posts at the India-time slot automatically.

### Workflow modes

| Mode | What it does |
| --- | --- |
| `daily` | Normal scheduled mode: checks slot, retries unfinished uploads, publishes if due |
| `dry-run` | Generates and renders a video, runs checks, never hosts or uploads. Keeps MP4 as a 3-day artifact |
| `run-now` | Publishes immediately, ignoring the time slot, respecting the daily cap and pause switches |
| `youtube-test` | Uploads a 4-second public test, verifies, deletes it. Unlocks public YouTube uploads |
| `resume` | Clears an automatic policy pause. Works only if `PAUSE_ALL` is not true |
| `pause` | Manual pause of uploads (same effect as an automatic policy pause) |
| `weekly` | Collects stats, updates feedback, prunes old hosted media |
| `demo` | Renders the included hand-written Mary Celeste script with no AI, no upload |
| `status` | Prints pause state, today's slots, recent videos, API usage and last alert |

Scheduled runs do nothing outside slots, so most of the 96 daily runs end in seconds.

### Pausing and resuming

- **Everything off:** set repository variable `PAUSE_ALL=true`. Set it back to `false`
  (or delete the variable) to turn it on again.
- **Uploads paused automatically (policy error) or with mode `pause`:** fix the cause,
  then run mode `resume`. `PAUSE_ALL=true` still blocks everything even after `resume`.
- A rejected or failed video is never forced through. A topic that was rejected or used
  is never used again.

---

## What happens on failures (no human review)

| Situation | What the pipeline does |
| --- | --- |
| Topic picker, research or Gemini fails | No video. One alert. Tries again next run |
| Script fails shape, safety, variety or fact-check | Rejects that topic, tries a new topic, max 3 scripts. No video if none pass. One alert |
| Render or any quality check fails | No upload. One alert. Topic stays used so it is not repeated |
| Temporary platform error or rate limit | Other platform still publishes. Failed platform retries first on later runs, up to 3 attempts, then is marked blocked and alerted |
| YouTube/Instagram token needs attention | Alert. Other platform still publishes. Fix the token/permission and it retries |
| YouTube forces a public upload private | Policy error: all uploads pause (current video's YouTube part is blocked, Instagram part waits), alert explains verification/audit |
| Instagram rejects a Reel for policy/content | Policy error: all uploads pause, alert explains. Resume only after you fix it |
| Public video hosting fails | Alert. YouTube still publishes. Instagram retries next run once hosting works |

Exit codes from the CLI: `0` success / nothing due / paused, `1` error or token alert,
`2` policy pause.

---

## Local use (optional)

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
pip install -e .
```

Local rendering also needs **FFmpeg** with `ffmpeg` and `ffprobe` on your PATH (GitHub's
`ubuntu-latest` runners already have it).

```bash
# 1. Offline render of the hand-written sample (no keys needed; uses Edge TTS or Piper)
python -m shorts.cli render --script examples/mary_celeste.json --out outputs/mary-celeste.mp4

# 2. Run the automated tests (use your virtualenv's pytest)
python -m pytest -q

# 3. Automatic dry run (needs GEMINI_API_KEY and internet; never uploads)
python -m shorts.cli run --mode dry-run

# 4. First live run from your computer (needs keys in .env and state commit token)
python -m shorts.cli run --mode run-now

# 5. Check state, slots, usage and last alert
python -m shorts.cli status
```

For local live uploads, copy `.env.example` to `.env` and fill values. Add
`AUTO_COMMIT_STATE=true` plus `GH_TOKEN` only if you want local state commits pushed.
For local hosting, `GH_TOKEN` needs contents write on this repository.

### Voice options and licence caveat

- `VOICE_PROVIDER=auto` (default): tries Edge TTS, then falls back to offline Piper
  (`en_US-ljspeech-high`).
- **Voice variety:** `voice.edge_voices` in `config.yaml` lists free Edge TTS narrators
  (`en-US-GuyNeural`, `en-US-AriaNeural`, `en-US-ChristopherNeural`, `en-US-JennyNeural`,
  `en-GB-RyanNeural`, `en-GB-SoniaNeural`, `en-AU-NatashaNeural`). Each video gets the
  next voice in the list and never repeats a voice from the last 5 videos. Edit the list
  to add or remove voices from MoneyPrinterTurbo's voice list.
- **Edge TTS terms:** `edge-tts` uses Microsoft's online Read Aloud endpoint through an
  unofficial library. Its commercial-use terms are **not confirmed**. For a clear
  commercial path, set `VOICE_PROVIDER=piper` (fully offline, Piper is MIT licensed and
  the LJSpeech voice dataset is public domain; check the voice card).
- `CAPTION_ALIGNER=whisper` downloads the small `tiny.en` faster-whisper model on first
  use (cached on GitHub Actions). It provides word timestamps only; the caption text
  shown is always the script's own words. `proportional` avoids the model if you prefer.

---

## Project map

| Path | Purpose |
| --- | --- |
| `config.yaml` | All limits, model names, schedule, thresholds, prompts' style settings |
| `.github/workflows/shorts.yml` | Daily job every 15 minutes and manual modes |
| `.github/workflows/weekly.yml` | Monday stats/feedback job and weekly heartbeat commit |
| `src/shorts/llm.py` | Gemini client with budget guard and JSON parsing |
| `src/shorts/research.py` | Wikipedia + allowlisted independent source collection |
| `src/shorts/validation.py` | Deterministic script, safety, variety and fact-check rules |
| `src/shorts/scriptgen.py` | Topic choice, script writing, separate fact-check, retries |
| `src/shorts/backgrounds.py` | Painted scenes, palettes and FLUX call with neuron guard |
| `src/shorts/art.py` | Original stickman characters, costumes, faces, poses, camera moves |
| `src/shorts/voice.py` | Edge/Piper voice providers and audio assembly |
| `src/shorts/captions.py` | 2-4 word chunking, script-word caption timing and per-word timing for the word-by-word pop animation |
| `src/shorts/render.py` | Pillow frames and FFmpeg encode |
| `src/shorts/quality.py` | Automatic MP4, audio, freeze, black-frame and caption checks |
| `src/shorts/youtube.py` | OAuth helper, upload, privacy verification, public-upload test |
| `src/shorts/hosting.py` | GitHub Pages MP4 hosting, verification, pruning |
| `src/shorts/instagram.py` | Reel container flow, errors, token refresh, secret update |
| `src/shorts/schedule.py` | India-time slots and grace window |
| `src/shorts/state.py` | Persistent state: topics, videos, usage, slots, pause, alerts |
| `src/shorts/alerts.py` | Optional SMTP email alerts and state recording |
| `src/shorts/analytics.py` | YouTube Analytics/Data API and Instagram insights |
| `src/shorts/feedback.py` | Weekly soft preferences without weakening hard rules |
| `src/shorts/pipeline.py` | Daily orchestration, hosting, independent uploads, retries, pause |
| `src/shorts/cli.py` | Command line and GitHub workflow entry point |
| `examples/mary_celeste.json` | Hand-written verified sample script used by `demo`/`render` |
| `state/state.json` | Saved state (topics, videos, usage, slots, pause, alerts) |
| `state/feedback.json` | Weekly soft style hints (created by the weekly job) |
| `docs/SOURCES_AND_RULES.md` | Official doc links, access date, hard rules, licences, limits |
| `tests/` | Automated tests (no live accounts needed) |

---

## Before you change settings or upgrade

- Re-check official limits in [docs/SOURCES_AND_RULES.md](docs/SOURCES_AND_RULES.md). The
  docs were checked on 30 December 2026 and free tiers can change.
- Never lower the fact-check thresholds, safety checks or banned-term rules to "get a
  video out". Weekly feedback is intentionally soft and cannot change hard rules.
- `config.yaml` holds no secrets. Put secrets only in GitHub Secrets or a local `.env`.
- Model names (`gemini-3.5-flash-lite`, `@cf/black-forest-labs/flux-1-schnell`) are
  configurable. If Google or Cloudflare retires one, update `config.yaml` after checking
  the current docs.

## Licence notes

- Project code is original. The Anton font is SIL OFL 1.1 (`assets/fonts/OFL.txt`).
- No music or third-party sound is used.
- Wikipedia source text is used internally for research and fact-checking; descriptions
  link the sources. Wikipedia text is CC BY-SA.
- Edge TTS terms are unconfirmed for commercial use; see the voice section above.
- FLUX outputs and platform publishing are subject to their own terms; this README is
  not legal advice.
