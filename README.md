# Whop Clipping Studio (free edition)

A self-hosted tool that will turn a ~20-minute video plus a campaign brief into five
vertical (9:16) clips for Whop Content Rewards, for you to review and approve by hand.
It never publishes anything and never adds a watermark.

**Free-only rules for this project:** no paid APIs, no paid hosting, no subscriptions, no
credit card. Open-source tools only (Python, FFmpeg, local AI models). GitHub Codespaces'
free allowance is used for development and testing only.

## Status: Phase 1 (projects and source videos)

What works now:

- A mobile web app made for iPhone Safari (it can also be added to the Home Screen).
- Projects with a content type: Gaming, GTA 6, Podcast, Interview, Business or General.
- **Three ways to add the source video**, all on the same screen:
  1. **Upload file:** an MP4/MOV from your iPhone (up to 8 GB), sent in small pieces with
     automatic resume if the connection drops.
  2. **Paste link: direct file, Dropbox or public Google Drive.** The server checks the
     link and imports the video itself, so it never goes through your phone. Shows progress,
     can be cancelled, and continues while your phone is locked.
  3. **Paste link: YouTube.** The app identifies the video (title, channel, thumbnail) and
     saves the link on the project as a reference. It does **not** download from YouTube
     (see "Platform terms" below) and shows you how to get the authorised file instead.
- A required **permission checkbox** for every video ("I own this video or have permission
  to use it for this campaign"). Each project records where the video came from and when you
  confirmed permission.
- The campaign brief as pasted text and/or a file (PDF, PNG, JPG, HEIC, WEBP, TXT, MD).
- Playback of the source video, its length, and free disk space.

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

### Getting updates

When new code is published, open the Codespaces terminal and run:

```bash
bash scripts/update.sh
```

It downloads the latest code and restarts the app with it. (If you used `git pull`
yourself, run `bash scripts/start.sh`: it notices the running app is older and restarts it.)
If the page and the server ever get out of step, the page shows a **"Restart needed"**
banner with these instructions.

## Adding the source video on iPhone

Open a project. Under **Step 1 · Source video** choose **Upload file** or **Paste link**,
and tick **"I own this video or have permission…"** first.

### Upload file

1. Tap **Choose video file** → **Browse** → pick the MP4/MOV in the Files app.
   (Avoid the Photos library: it can shrink the video before upload. To move a video into
   Files: Photos → Share → **Save to Files**.)
2. Keep Safari open on this screen until it reaches 100%. If you leave, it pauses and
   resumes when you come back.

### Paste a direct, Dropbox or Google Drive link

1. Copy the link (in Dropbox or Google Drive: **Share → Copy link**).
   - Google Drive: the file must be shared as **"Anyone with the link"**.
   - Folder links don't work; share the single video file.
2. Tap **Paste link** → **Paste** (or long-press the box → Paste) → **Check link**.
3. You'll see **✓ Video file found** with its name and size, or a clear reason why not.
4. Large Google Drive files show Google's "can't scan for viruses" warning. Only if you
   trust the source, tick **Download anyway**.
5. Tap **Import video**. You can lock your phone; the server keeps going.

### Paste a YouTube link

1. In YouTube tap **Share → Copy link**, then paste it here and tap **Check link**.
   Works for normal videos, Shorts, and finished livestreams (`/live/` links).
2. The app shows the title, channel and thumbnail and saves the link on the project.
3. Follow the on-screen guide to get the authorised file:
   - **Your own video or livestream:** YouTube Studio → the video → **⋮ → Download**
     (in Safari you may need **aA → Request Desktop Website**, or use a computer), then
     **Upload file**.
   - **The campaign's video:** paste the campaign's source-file link (usually Google Drive
     or Dropbox) under **Paste link**.
   - **Someone gave you permission:** ask them for the original file as a Drive/Dropbox link.

## Troubleshooting

**A YouTube link shows "Not found" or "Restart needed".** The app was updated but the old
server was still running, so it didn't know the new "check link" feature. Run
`bash scripts/start.sh` in the terminal (or `bash scripts/update.sh`) and reload the page.

**A YouTube link says "unverified" or "restricted".** The link is still saved. The grey
**Details** line says exactly what happened (for example "YouTube oEmbed answered HTTP 429"
or "Network: timed out"). Tap **Check again** later. Only when YouTube itself answers
"not found" does the app say it can't find the video.

**See every step of a link check** (nothing is downloaded):

```bash
python3 -m clipper.diagnose "https://youtu.be/VIDEO_ID"
```

It shows whether the app is running and up to date, how the link was read, whether
YouTube (or the file's website) can be reached, YouTube's raw answer, and what the app
will display. It works for Dropbox, Google Drive and direct links too.

## Platform terms and what the app will not do

- **YouTube:** YouTube's Terms of Service allow downloading only through YouTube's own
  features (or with YouTube's written permission). Third-party downloaders such as yt-dlp also
  work around YouTube's download protections ("Proof of Origin" tokens) and, from cloud
  servers, often need your logged-in cookies. So this app **never downloads from YouTube**,
  even for your own videos: use YouTube Studio's download. Check the current terms at
  youtube.com/t/terms.
- **Twitch, Vimeo, TikTok, Instagram and similar:** links to their pages are refused, with a
  hint on how to get the file legitimately (for example Twitch's Creator Dashboard download).
- **No logins, cookies or passwords** are ever sent. If a site says "login required" or
  "access denied", the app stops and asks you to upload the file instead.
- **Safety:** only `https://`/`http://` links; links (and every redirect) that point to
  private or local network addresses are blocked.
- **Your responsibility:** the permission checkbox is a reminder and a record. The app can't
  verify who owns a video.

## Staying inside the free allowance

GitHub Free accounts get a monthly allowance of Codespaces compute hours and storage.
At the time of writing this is about 120 core-hours (around 60 hours on a 2-core machine)
and 15 GB of storage. Check the current numbers and your usage at
**github.com/settings/billing**.

- Make sure your Codespaces **spending limit is $0** (the default if you have never
  added a payment method). Then GitHub stops Codespaces when the allowance runs out
  instead of charging you.
- **Stop the codespace when you're done** (github.com/codespaces → ⋯ → Stop).
  Projects stay saved while it's stopped; **deleting** the codespace deletes them.
- Storage counts even while a codespace is stopped. A 20-minute video is roughly 1–4 GB,
  so delete old projects. The app shows free disk space on the home screen.

## Run the tests

```bash
python3 -m unittest discover -s tests -v
```

The link tests use a local fake website, so they run offline and never contact YouTube,
Google or Dropbox.

## Roadmap: what's free, what isn't, and the free substitute

| Feature | Free approach | Limitation in the free version |
|---|---|---|
| Transcription | `faster-whisper` or `whisper.cpp`, running locally | On a 2-core codespace a 20-minute video may take tens of minutes |
| Reading PDF briefs | `pypdf` | Scanned PDFs need OCR (below) |
| Reading screenshot briefs | Tesseract OCR (open source) | Less accurate on stylised images; you confirm the extracted rules |
| Understanding brief rules | Pattern matching for hashtags, @mentions, lengths and banned words, plus a checklist you confirm | No paid AI; optional small local model (Ollama) is possible but slow on CPU |
| Finding 5 moments | Scoring from transcript keywords, loudness peaks, laughter/shouting, scene cuts and motion; optional local model | Less "taste" than a large paid AI model; you can swap moments in review |
| Gaming / GTA 6 with little speech | Audio peaks, scene cuts and motion | No free vision AI fast enough on CPU to "watch" gameplay |
| 9:16 reframing | FFmpeg, plus OpenCV/MediaPipe face tracking | Slower on CPU; gaming uses a fixed layout |
| Captions and hooks burned in | FFmpeg with word-timed subtitles from Whisper | None: fully free |
| TikTok captions, YouTube titles, hashtags | Templates from the transcript and brief, optional local model | Simpler wording; you edit before approving |
| Rule check before review | Automatic checks plus a manual checklist for judgement rules | Judgement rules are confirmed by you |
| Manual approval, no auto-publish, no watermark | Built in: there is no posting feature at all | None |
| Private Google Drive files | Later: optional "Sign in with Google Drive" (free Drive API) | Postponed; for now share as "Anyone with the link" |
| Hosting for everyday use | Your own computer running this same app, opened from your iPhone on home Wi-Fi | Codespaces is for development and testing only |

Each later phase will list exactly what it needs to install and wait for your go-ahead first.

## Project layout

```
clipper/            Python server (standard library only)
  server.py         HTTP routes, video streaming with Range support
  storage.py        projects, resumable uploads, permission and source records
  remote.py         link recognition, safe fetching, YouTube identify-only, Drive/Dropbox
  imports.py        background server-side imports with progress and cancel
  diagnose.py       step-by-step link check for troubleshooting
  web/              the iPhone web app (HTML, CSS, JS, icons)
tests/              end-to-end tests (real server + a local fake website)
scripts/start.sh    starts the app (restarts it if an older version is running)
scripts/update.sh   gets the latest code and restarts the app
data/               your videos and briefs (not committed to git)
```
