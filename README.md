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

## One channel only

The first `login.bat` saves the channel's id as `CHANNEL_ID` in `.env`. After that the program
works only with that channel: if a later sign-in picks another channel of the same Google
account, the sign-in is not saved, and if the saved sign-in ever belongs to another channel,
nothing is uploaded or changed. When Google asks "Choose an account or brand account", pick the
channel named in `CHANNEL_ID`.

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
4. To see what would happen without uploading anything, double-click `preview.bat`.

### Cuts from LongCut

Set `LONGCUT_FOLDER` in `.env` to LongCut's `output\jobs` folder (for example `C:\Users\anton\supoclip\longcut\output\jobs`). Then `upload.bat` also sends every finished cut, with what LongCut made for it:

- `cut_01.txt` → title (the part after `TITLE`) and description (the part after `DESCRIPTION`, with chapters, credits and links). Its hashtags also become the video's tags.
- `cut_01.jpg` → thumbnail.

LongCut's files stay where they are. The program remembers what it already sent (in `data/state.json`), so each cut goes only once. To skip the cuts that exist today and send only new ones, run `start.bat skip-existing` once.

### Short clips from SupoClip

SupoClip keeps its clips inside Docker, so the program gets them from SupoClip's own API. SupoClip must be running.

1. In SupoClip, open **Settings → API keys**, create a key and copy it.
2. In `.env`, set `SUPOCLIP_URL=http://127.0.0.1:8000` and paste the key after `SUPOCLIP_API_KEY=`.

Then `upload.bat` also sends every clip of every finished SupoClip task, with:

- the clip's **hook title** as the title,
- the **description** SupoClip writes for social posts (summary, source, your social accounts, hashtags). If SupoClip has not written it yet, the program asks it to; a clip without a description waits for the next run,
- SupoClip's **thumbnail** (its best frame).

Clips you mark **"Don't post"** in SupoClip (button in the clip's panel, next to the description) are never sent, neither to YouTube nor to TikTok. Click it again to undo.

Clips of **1 min 30 s or longer are for TikTok** and are not sent to YouTube (`check.bat` shows how many). Change the limit with `SHORTS_MAX_SECONDS` (in seconds; `0` sends everything). LongCut cuts are not affected.

The clips are downloaded to `data\supoclip` only while they upload, then deleted. `start.bat skip-existing` also marks the SupoClip clips that exist today as done.

### Videos already on the channel

Before uploading, the program reads the list of videos on your channel and skips any LongCut cut or SupoClip clip that is already there: same title (capitals, accents and punctuation don't matter), a very close title, or a fairly close title with the same length. SupoClip clips found this way are not even downloaded. `check.bat` shows how many were found. `SKIP_ALREADY_POSTED=false` turns this off.

### Titles in capitals

With `CAPS_WORDS=2` (the default), the two strongest words of each title go in capitals, for example "Cortella: O PERIGO de confundir informação com CONHECIMENTO". Names and the part before `:` are left alone, and so is a title that already has a word in capitals. `CAPS_WORDS=0` turns it off. Only the title changes, never the description.

### Playlists

Each video goes into the playlist of the thinker it talks about (Cortella, Clóvis de Barros, Karnal, Pondé; change the list with `PLAYLIST_PEOPLE`). The program looks for the name in the title and description. If your channel already has a playlist with that name in its title, it uses it; if not, it creates "Cortes de <name>" (`PLAYLIST_TITLE`). **`playlists.bat`** does the same for the videos already on the channel. `preview.bat` shows which playlist each video will go to. `PLAYLISTS=false` turns it off.

### Mixed generations

Cuts from different source videos (each LongCut job, each SupoClip video) are interleaved: first one cut from generation 1, then one from 2, then 3, and back to 1. Shorts and long videos are mixed this way, each on its own schedule. `preview.bat` shows the order and the times without uploading anything.

### Subtitles

A `.srt` or `.vtt` file with the same name as the video (LongCut writes `cut_01.srt` next to `cut_01.mp4`) is added to the video as a subtitle track, in the language set by `CAPTION_LANGUAGE` (default `pt-BR`). This needs the YouTube permission `youtube.force-ssl`: if you signed in before this feature existed, run `login.bat` once more. `captions.bat` lists the subtitle tracks of the LongCut videos already uploaded (language, status, draft, errors) and sends the `.srt` again to any video that has none (each check costs 50 quota units, each send 400). The track only shows in YouTube Studio after the video finishes processing: Studio, left menu "Subtitles", then the video. SupoClip has no subtitle files (its clips have the subtitles burned into the picture), so only LongCut cuts and your own files get a subtitle track.

Settings are in `.env` (created the first time from `config.example.env`). With `PUBLISH_TIMES=07:00,10:30,17:30`, each short video without its own `publish:` line gets the next free time, and YouTube makes it public at that moment by itself. Long videos (LongCut) follow their own schedule: `LONG_PUBLISH_TIME=20:00` and `LONG_EVERY_DAYS=3` publish one at 20:00 every 3 days. The program remembers the last scheduled time of each kind, so the next run continues from there. `UPLOAD_FOLDER` can point to the folder where your cutting tool saves its videos.

## Instagram

Every Short also goes to Instagram as a Reel **as soon as it is public on YouTube** (long LongCut videos don't): when its scheduled time comes, or when you release it by hand in YouTube Studio. A Short still private on YouTube waits. Shorts released by hand that are not in the queue are taken again from SupoClip (it must be running). Nothing already on Instagram (your last 100 Reels, or posted by yt2insta) is posted again. Instagram's API cannot schedule posts, so the program keeps a copy of each Short in `data\instagram` and posts it when its time comes. The caption is the title (with the words in capitals) and the description.

1. Put `IG_ACCESS_TOKEN` (and `IG_USER_ID`) from your Meta app in `.env`. Run **`instagram-check.bat`** to test.
2. Run **`instagram-schedule.bat`** once. It creates a Windows task that runs every 15 minutes without opening a window and posts the Reels whose time has come. The PC must be on and you signed in to Windows; if it was off, the late Reels go out on the next run. `instagram-unschedule.bat` removes the task.
3. Shorts uploaded to YouTube before this was set up: **`instagram-queue-existing.bat`** (SupoClip running) queues the ones still scheduled on YouTube.

`instagram-check.bat` lists the Reels waiting and any errors. `instagram-post.bat` posts the due ones right now. A Reel that fails 5 times stays in `data\instagram` and is not tried again.

## TikTok

`tiktok-upload.bat` posts on TikTok the SupoClip clips of **1 min 30 s or longer** (the ones that don't go to YouTube, see `SHORTS_MAX_SECONDS`), with the caption: the clip's title with some words in CAPITALS, then SupoClip's description. It uses TikTok's official Content Posting API.

### Setup (only once)

1. Go to <https://developers.tiktok.com>, sign in with your TikTok account and open **Manage apps → Connect an app** (owner: individual).
2. Fill in the app: icon (1024×1024), name, category and description. Platform: **Desktop**.
3. Create a **Sandbox** for the app (no review needed to try it).
4. In the sandbox, **Add products**: **Login Kit** and **Content Posting API**. In Content Posting API, turn on **Direct Post**.
5. In Login Kit, on the **Desktop** tab, add the redirect URI `http://127.0.0.1:*/callback/`.
6. Under **Scopes**, make sure `user.info.basic`, `video.publish` and `video.upload` are on.
7. Under **Target users**, add your TikTok account (only target users can sign in to a sandbox app).
8. Copy the sandbox **Client key** and **Client secret** into `.env` (`TIKTOK_CLIENT_KEY`, `TIKTOK_CLIENT_SECRET`).
9. Double-click **`tiktok-login.bat`**, sign in to TikTok and allow access. The sign-in is saved in `data/tiktok_token.json` and lasts a year.

### Posting

Double-click **`tiktok-upload.bat`** (SupoClip must be running). `start.bat tiktok-upload --dry-run` shows what would be posted. `start.bat tiktok-check` tests the connection.

### TikTok limits

- **Only you can see it until TikTok audits the app.** With `TIKTOK_MODE=direct`, TikTok posts from unaudited apps as "only me". Open the video in the TikTok app and change **Who can watch** to Everyone. To post publicly by itself, submit the app for TikTok's audit (it can take weeks).
- If TikTok answers `unaudited_client_can_only_post_to_private_accounts`, use `TIKTOK_MODE=draft`: the video goes to your TikTok **inbox**, you open the notification and post it, pasting the caption saved in `data\tiktok-captions`. At most 5 drafts can wait in the inbox per 24 hours.
- At most 6 posts per minute; the program waits between posts.

## Limits you need to know

- **Private until Google audits the app.** YouTube locks every video uploaded through an API project that has not passed Google's audit as **private**, and it can't be made public. To lift this, fill in the YouTube API audit form (<https://support.google.com/youtube/contact/yt_api_form>) describing the program as a personal tool that uploads to your own channel. Until then, the uploads work but stay private, so it is good for testing.
- **Daily quota:** up to 100 uploads a day per Google project, and each thumbnail costs 50 of the 10,000 daily units. It resets at midnight Pacific time (4 or 5 AM in Brasília). If the limit is reached, the program stops and keeps the rest in the folder for next time.

## Tests

From the `app` folder: `uv run pytest`.
