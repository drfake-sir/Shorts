# Sources, limits and rules

All official documentation below was accessed on **30 December 2026**. Free tiers and
API rules change; re-check the links before you change `config.yaml` or rely on a limit.

## Official documentation checked

### YouTube
- Upload a video (`videos.insert`, `part=snippet,status`, resumable upload):
  https://developers.google.com/youtube/v3/docs/videos/insert
- Video resource (`status.selfDeclaredMadeForKids`, `status.containsSyntheticMedia`):
  https://developers.google.com/youtube/v3/docs/videos
- Uploading videos and OAuth:
  https://developers.google.com/youtube/v3/guides/uploading_a_video
- Quota cost and the dedicated uploads bucket (default 100 uploads per project per day):
  https://developers.google.com/youtube/v3/determine_quota_cost
  and https://developers.google.com/youtube/v3/getting-started
- YouTube Analytics API metrics (`views`, `estimatedMinutesWatched`,
  `averageViewDuration`, `averageViewPercentage`):
  https://developers.google.com/youtube/analytics/metrics
- Altered or synthetic content disclosure:
  https://support.google.com/youtube/answer/14328491

What the code does with this:
- Uploads with `part="snippet,status"` and checks the stored privacy status afterwards.
- If a requested public upload is forced to `private`, it raises a policy error, pauses
  uploads and asks you to finish Google's OAuth verification / YouTube API audit.
- Sets `selfDeclaredMadeForKids=false` and `containsSyntheticMedia=true` when FLUX
  backgrounds are used or the script marks `realistic_scenes`. Code-drawn art alone is
  not labelled as realistic.
- Public uploads stay locked until `youtube-test` confirms a real public upload.

### Instagram
- Content publishing (Instagram API with Instagram Login):
  https://developers.facebook.com/docs/instagram-platform/content-publishing/
- Instagram API with Instagram Login (professional account, tokens):
  https://developers.facebook.com/docs/instagram-platform/instagram-api-with-instagram-login/
- Refresh a long-lived token (after at least 24 hours):
  https://developers.facebook.com/docs/instagram-platform/instagram-api-with-instagram-login/refresh-token
- Media reference (`media_type=REELS`, `video_url`, `share_to_feed`, `is_ai_generated`):
  https://developers.facebook.com/docs/instagram-platform/reference/instagram-media/
- Rate limits and publishing limit:
  https://developers.facebook.com/docs/graph-api/overview/rate-limiting

What the code does with this:
- Uses Graph API `v27.0` at `graph.instagram.com` by default (`instagram_login`).
- Creates a `REELS` container from a public `video_url`, waits for processing, then
  publishes it. Preflight checks the 24-hour publishing limit (100 API posts/24h).
- Refreshes the long-lived token about every 20 days and saves the new value to the
  GitHub secret `INSTAGRAM_ACCESS_TOKEN` using `GH_SECRETS_TOKEN`.
- `is_ai_generated=true` on every automatic upload (AI-written script and synthetic voice).
- Instagram must be able to fetch the MP4 without login. GitHub Pages serves it publicly.

### Gemini
- Models: https://ai.google.dev/gemini-api/docs/models
- Pricing and free tier: https://ai.google.dev/gemini-api/docs/pricing
- Rate limits: https://ai.google.dev/gemini-api/docs/rate-limits

What the code does with this:
- Default script and fact-check model: `gemini-3.5-flash-lite`. It was the stable
  low-cost/free-tier model in the official docs on 30 December 2026.
- The fact-check is a separate call with a different system prompt and low temperature.
- Self-imposed guard: 40 calls per day and 4 seconds between calls. Each call is counted
  **before** it is sent, so a timeout still uses budget.
- Free-tier quotas can change or be unavailable in some countries. If the API fails,
  that run makes no video and alerts you.

### Cloudflare Workers AI (FLUX.1 [schnell])
- Pricing and free neurons: https://developers.cloudflare.com/workers-ai/platform/pricing/
- Model: https://developers.cloudflare.com/workers-ai/models/flux-1-schnell/
- Limits: https://developers.cloudflare.com/workers-ai/platform/limits/

What the code does with this:
- Calls `@cf/black-forest-labs/flux-1-schnell` with 4 steps and reads `result.image`.
- Free allowance: 10,000 neurons per day. The estimate is 64 neurons per image
  (actual 57.6 for 1024x1024 at 4 steps), with a 500-neuron reserve. Usage is logged in
  `state/state.json` before the call. When the guard is reached, the video uses drawn
  painted backgrounds instead of failing.
- Prompts ask for painted scenes with no people, text or logos; prompts are excluded
  from logs and state. FLUX use sets the synthetic-media disclosure.
- If Cloudflare asks for a payment card, do not continue: set `CLOUDFLARE_IMAGES=false`.

### GitHub Actions, state and Pages
- Scheduled workflows (15-minute cron, default branch, delays possible):
  https://docs.github.com/en/actions/using-workflows/events-that-trigger-workflows#schedule
- Scheduled workflows in public repositories are disabled after 60 days without
  repository activity:
  https://docs.github.com/en/actions/managing-workflow-runs-and-deployments/managing-workflow-runs/disabling-and-enabling-a-workflow
- GitHub Pages limits (1 GB site, soft 100 GB/month bandwidth):
  https://docs.github.com/en/pages/getting-started-with-github-pages/github-pages-limits
- Repository secrets API (used for Instagram token rotation):
  https://docs.github.com/en/rest/actions/secrets
- Fine-grained personal access tokens (needs "Secrets" repository permission: write):
  https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens

What the code does with this:
- `shorts.yml` runs every 15 minutes; the pipeline decides whether a local India-time
  slot is due and uses a 180-minute late grace for delayed runners.
- State lives in `state/state.json` and `state/feedback.json`, committed to the default
  branch. Wiped runners reload it from git.
- Each platform result is committed separately. A failure on one platform never repeats
  a successful upload on the other.
- State is saved before each network upload and after each success. Rare edge case: if a
  runner is killed after a platform accepted a video but before the reply was saved, that
  one platform can receive a duplicate on the next run.
- Weekly job writes feedback and state every Monday, which is repository activity and
  keeps the 60-day schedule disable rule away.
- GitHub Pages serves `/media/<date>-<slug>.mp4` as `video/mp4`. Files older than
  `hosting.keep_media_days` (3) are deleted on publish and during the weekly job.

## Content and safety rules (hard rules; weekly stats never weaken them)

1. Topic must be a real, documented history mystery from settled history (before 2001)
   with a Wikipedia article and at least one independent publisher from the allowlist
   (`research.second_source_domains` in `config.yaml`). Paywalled, blocked or tiny pages
   are skipped.
2. Every factual claim must be supported by the supplied source text. The fact-checker is
   a separate Gemini call. Any `unsupported`/`uncertain` claim, any score below its
   threshold, any policy flag, any invented quote, or any theory stated as fact means the
   script is rejected. There is no human review and no "approve anyway" path.
3. At most three script attempts per run, each with a new topic. Rejected and used topics
   are stored and never suggested again. A failed run makes no video and sends one alert.
4. Format: 1080x1920, 30 fps, 30-40 seconds; strangest verified fact in the first 3
   seconds (hook at most 8 words); theories are worded as theories; the last line loops
   into the first; captions are 2-4 word chunks in white bold with a black outline inside
   the lower-middle safe area.
5. Visual style: original code-drawn stickmen with round white heads, simple faces, thin
   legs and era costumes, over richer painted backgrounds. Each beat changes scene,
   palette and camera. FLUX prompts exclude people and text.
6. Variety: the next script must differ from the last video in opening scene, opening
   palette, opening camera, narrative structure and hook style. Weekly feedback only adds
   a soft preference hint; it cannot relax variety, fact-check, safety, no-repeat or
   format rules.
7. No graphic violence, gore, hate, sexual content, current politics, religious disputes,
   medical/legal/financial advice, clickbait or content aimed at children. Videos are
   marked not made for kids. No licensed music or sound is used.
8. Publishing failures: temporary errors retry on later runs (max 3 attempts per
   platform, then blocked and alerted). One platform failing never blocks the other.
   Policy errors stop all uploads and alert you. Token problems alert you but do not stop
   the other platform. You resume manually after fixing the cause.
9. Secrets never go in code, logs, state or commits. Tokens are redacted from stored
   errors; the new Instagram token is stored only as an encrypted GitHub secret.

## Voice, captions, font and licences

- **Edge TTS** (`edge-tts`): uses Microsoft's online Read Aloud endpoint through an
  unofficial library. Its commercial-use terms are not confirmed. It is the default in
  `auto` mode for convenience only. For a clear commercial path use
  `VOICE_PROVIDER=piper` (fully offline). This is not legal advice; check current terms.
- **Piper TTS** (`piper-tts`): MIT-licensed open-source engine. Fallback voice
  `en_US-ljspeech-high` from `rhasspy/piper-voices`; the LJSpeech dataset is public
  domain. Check the voice card before commercial use.
  https://github.com/OHF-Voice/piper1-gpl and https://huggingface.co/rhasspy/piper-voices
- **faster-whisper**: MIT-licensed speech timing. Timestamps come from Whisper, but the
  caption text drawn on screen is always the script's own words. If alignment fails,
  length-weighted timings inside each beat are used.
- **Font**: Anton, SIL Open Font License 1.1. Licence text is in `assets/fonts/OFL.txt`.
- **Music**: none.
- **FLUX.1 [schnell]**: outputs are subject to Cloudflare Workers AI and Black Forest Labs
  terms; check them for your use.
- **Wikipedia**: source text is used for research and fact-checking, not copied into
  videos. Descriptions link the source articles; Wikipedia text is CC BY-SA.

## Known limits of this delivery

- The hand-written sample (`outputs/mary-celeste.mp4`) was rendered and checked locally.
- Live uploads, real Gemini calls, FLUX calls, Instagram acceptance of the GitHub Pages
  URL and real OAuth tokens could not be tested here because no accounts or keys were
  available. Phase 3-6 code is covered by automated tests with fake services.
- An unverified Google OAuth app may have uploads forced to private; the public-upload
  test detects this and keeps uploads paused. Verification/audit is done in Google Cloud.
- Instagram only accepts a public `video_url`. If Pages is not enabled, Instagram uploads
  fail (with an alert and retry) while YouTube can still publish from the local file.
- GitHub cron runs can be delayed by several minutes; the 180-minute grace covers normal
  delays. Runs are not queued if the repository is unused for a long time; the weekly job
  keeps the schedules active.
