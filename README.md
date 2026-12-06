# yt-uploader

A program that uploads videos from a folder on your PC to your **YouTube channel**, with title, description, tags, thumbnail and an optional publishing time. It uses the official YouTube Data API v3, runs on your own PC and costs nothing.

The code lives in `app/ytuploader/`. The upload part (`youtube.py`) does not depend on the command line, so it can move into CutForge later without a rewrite.

## Setup (only once)

### Step 1. The Google app

1. In Google Cloud (<https://console.cloud.google.com>), in your project: **APIs & Services → Library → YouTube Data API v3 → Enable**.
2. **OAuth consent screen**: type **External**, add your own Google account as a **test user**.
3. On the same screen, under **Publishing status**, click **Publish app** (to "In production"). Without this, Google ends your sign-in after 7 days. You don't need to submit it for verification to use it yourself.
4. **Credentials → Create credentials → OAuth client ID → Desktop app**. Download the JSON and put it in this folder. Its name starts with `client_secret_`. **It is a password**: the `.gitignore` already keeps it out of GitHub.

### Step 2. Install uv

If you don't have it yet (CutForge already uses it): `winget install astral-sh.uv`.

### Step 3. Connect your channel

Double-click **`login.bat`**. Your browser opens. Choose the Google account of your channel. When Google says it hasn't verified the app, click **Advanced → Go to (your app)**: it is your own app. Then allow access. The sign-in is saved in `data/youtube_token.json` (also kept out of GitHub).

`check.bat` tests the connection at any time.

## Uploading

1. Put the videos in the **`upload`** folder (it is created the first time you run `upload.bat`).
2. Optional, with the **same name** as the video:
   - `my-video.txt`: first line is the **title**, the rest is the **description**. At the end you can add lines like:
     ```
     tags: philosophy, stoicism, Seneca
     publish: 2026-12-24 18:00
     privacy: public
     ```
   - `my-video.jpg` (or `.png`): the **thumbnail** (under 2 MB; custom thumbnails need a verified channel).
   - Without a `.txt`, the title is the file name.
3. Double-click **`upload.bat`** (or drop a video or folder on it). Uploaded videos and their files move to `upload\done`.
4. To see what would happen without uploading anything, run `start.bat upload --dry-run` from a terminal in this folder.

Settings are in `.env` (created the first time from `config.example.env`). With `PUBLISH_TIMES=12:00,18:00`, each video without its own `publish:` line gets the next free time, and YouTube makes it public at that moment by itself. `UPLOAD_FOLDER` can point to the folder where your cutting tool saves its videos.

## Limits you need to know

- **Private until Google audits the app.** YouTube locks every video uploaded through an API project that has not passed Google's audit as **private**, and it can't be made public. To lift this, fill in the YouTube API audit form (<https://support.google.com/youtube/contact/yt_api_form>) describing the program as a personal tool that uploads to your own channel. Until then, the uploads work but stay private, so it is good for testing.
- **Daily quota:** up to 100 uploads a day per Google project, and each thumbnail costs 50 of the 10,000 daily units. It resets at midnight Pacific time (4 or 5 AM in Brasília). If the limit is reached, the program stops and keeps the rest in the folder for next time.

## Tests

From the `app` folder: `uv run pytest`.
