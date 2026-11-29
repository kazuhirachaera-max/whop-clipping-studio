# Whop Clipping Studio (free edition)

A self-hosted tool that will turn a ~20-minute video plus a campaign brief into five
vertical (9:16) clips for Whop Content Rewards, for you to review and approve by hand.
It never publishes anything and never adds a watermark.

**Free-only rules for this project:** no paid APIs, no paid hosting, no subscriptions, no
credit card. Open-source tools only (Python, FFmpeg, local AI models). GitHub Codespaces'
free allowance is used for development and testing only.

## Status: Phase 1 (projects and uploads)

What works now:

- A mobile web app made for iPhone Safari (it can also be added to the Home Screen).
- Create projects with a content type: Gaming, GTA 6, Podcast, Interview, Business or General.
- Upload an MP4/MOV video (up to 8 GB by default) in 4 MB pieces, with **automatic resume**.
  If the connection drops or Safari goes to the background, it continues where it stopped.
- Add the campaign brief as pasted text and/or a file (PDF, PNG, JPG, HEIC, WEBP, TXT, MD).
- Play back the uploaded video, see its length, and see free disk space.
- Delete projects to free space.

Phase 1 uses **only Python's standard library**, so it needs no installs.

## Run it in GitHub Codespaces (from your iPhone)

1. In Safari, sign in to github.com and open this repository.
2. Tap **Code → Codespaces → Create codespace** on the
   `claude/whop-ai-video-clipping-aqn507` branch. Choose the **2-core** machine type,
   which uses the free hours most slowly.
3. Wait for the editor to load. The app starts by itself (`scripts/start.sh`).
   If it doesn't, open the terminal and run `python3 -m clipper`.
4. Open the **Ports** tab, find **Clipping Studio (8000)** and tap the globe icon to open it.
   Keep the port **Private**: then only your signed-in GitHub account can open it.
5. Bookmark that address. It stays the same for this codespace.

Tips:

- Pick the video with **Browse → Files** rather than the Photos library. Photos can
  shrink the video before upload. To make the video available in Files, save it there
  first (Photos → Share → Save to Files).
- Keep Safari open on the upload screen. If you leave, the upload pauses and resumes
  when you come back (you may need to choose the same file again after a page reload).
- **Stop the codespace when you're done** (github.com/codespaces → ⋯ → Stop) so it doesn't
  use free hours while idle. Your projects stay saved while the codespace is only stopped.
  **Deleting** the codespace deletes the uploaded videos too.

### Staying inside the free allowance

GitHub Free accounts get a monthly allowance of Codespaces compute hours and storage.
At the time of writing this is about 120 core-hours (around 60 hours on a 2-core machine)
and 15 GB of storage. Check the current numbers and your usage at
**github.com/settings/billing**.

- Make sure your Codespaces **spending limit is $0** (the default if you have never
  added a payment method). Then GitHub stops Codespaces when the allowance runs out
  instead of charging you.
- Storage counts even while a codespace is stopped. A 20-minute iPhone video is roughly
  1–4 GB, so delete old projects. The app shows free disk space on the home screen.

## Run the tests

```bash
python3 -m unittest discover -s tests -v
```

## Roadmap: what's free, what isn't, and the free substitute

| Feature | Free approach | Limitation in the free version |
|---|---|---|
| Transcription | `faster-whisper` or `whisper.cpp`, running locally | On a 2-core codespace a 20-minute video may take tens of minutes; smaller models are faster but less accurate |
| Reading PDF briefs | `pypdf` | Scanned PDFs need OCR (below) |
| Reading screenshot briefs | Tesseract OCR (open source) | Less accurate on stylised images; you confirm the extracted rules |
| Understanding brief rules | Pattern matching for hashtags, @mentions, lengths and banned words, plus a checklist you confirm | No paid AI to "understand" free-form rules; optional small local model (Ollama) is possible but slow on CPU |
| Finding 5 moments | Scoring from transcript keywords, loudness peaks, laughter/shouting, scene cuts and motion; optional local model | Less "taste" than a large paid AI model; the review screen lets you swap moments |
| Gaming / GTA 6 with little speech | Audio peaks, scene cuts and motion | No free vision AI fast enough on CPU to "watch" gameplay |
| 9:16 reframing | FFmpeg, plus OpenCV/MediaPipe face tracking | Face tracking on CPU is slower; gaming uses a fixed layout |
| Captions and hooks burned in | FFmpeg with word-timed subtitles from Whisper | None: fully free |
| TikTok captions, YouTube titles, hashtags | Templates filled from the transcript and brief, optional local model | Wording is simpler than a paid AI's; you edit before approving |
| Rule check before review | Automatic checks (length, resolution, hashtags, banned words) plus a manual checklist for judgement rules | Rules that need judgement are confirmed by you |
| Manual approval, no auto-publish, no watermark | Built in: there is no posting feature at all | None |
| Hosting for everyday use | Your own computer (Windows, Mac or Linux) running this same app, opened from your iPhone on home Wi-Fi | Codespaces is for development and testing only; there's no always-on free cloud server suitable for video processing |

Each later phase will list exactly what it needs to install (for example FFmpeg and
`faster-whisper`, both free and open source) and wait for your go-ahead first.

## Project layout

```
clipper/            Python server (standard library only)
  server.py         HTTP routes, video streaming with Range support
  storage.py        projects, resumable uploads, file checks
  web/              the iPhone web app (HTML, CSS, JS, icons)
tests/              end-to-end tests that run the real server
scripts/start.sh    starts the app in Codespaces
data/               your uploads (not committed to git)
```
