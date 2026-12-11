# Getting your own API apps approved

All-Around Uploader runs on your own computer with **your own** Google, TikTok and Meta
developer apps. Each platform reviews those apps before they can post publicly or at full
quota. This folder helps you prepare those reviews.

> Every review is about *your* app: use your own app name, website, accounts and
> recordings. Do not reuse someone else's screenshots or videos.

## Before you start

1. **Fork this repository** and turn on GitHub Pages (Settings → Pages → branch `main`,
   folder `/docs`). The `docs/` folder is a complete website (home, features, get started,
   FAQ, support, Privacy Policy, Terms of Service). Edit it so it names **you** as the
   operator: the contact link in `support.html`, `terms.html` and `privacy.html`, and the
   channel link in `index.html`.
2. Use the **same icon** everywhere: the app icon you upload to each developer portal must be
   the one in `docs/icon.png` and the favicons (`docs/favicon.ico`, `favicon-32.png`,
   `icon-192.png`, `apple-touch-icon.png`). TikTok rejects apps whose icon does not match the
   website's favicon.
3. Use the **same app name** everywhere (portal, OAuth consent screen, website). Google does
   not allow "YouTube" or "YT" in the app name.
4. Give the portals your **home page URL** (for example
   `https://<you>.github.io/all-around-uploader/`), not a single page or a login page.

## YouTube Data API (Google)

- Enable *YouTube Data API v3*, create an OAuth client of type **Desktop app**, and set the
  consent screen to **In production** (otherwise sign-ins expire after 7 days).
- Scopes used: `youtube.upload`, `youtube.readonly`, `youtube.force-ssl` (subtitles,
  video language, playlists).
- API calls used: `videos.insert`, `thumbnails.set`, `captions.insert`, `captions.list`,
  `videos.update`, `playlists.list`, `playlists.insert`, `playlistItems.insert`,
  `playlistItems.list`, `channels.list`, `videos.list`.
- The audit / quota form is at <https://support.google.com/youtube/contact/yt_api_form>.
  Google has said that uploading public videos does **not** need an audit by itself: the form
  is for more quota. If your uploads are "locked as private", check your channel's status in
  YouTube Studio first.
- `youtube-user-flow.png` in this folder is a generic diagram of the user flow and the API
  calls at each step. You can attach it to the form.

**Use-case text (edit before sending):**

> All-Around Uploader is a personal desktop app for Windows. I run it on my own computer to
> upload my own video clips to my own YouTube channel. It uploads each video with its title,
> description, tags, thumbnail and subtitle file, schedules when it goes public, sets the
> video language and adds it to my playlists. It lists my channel's own videos so the same
> clip is never uploaded twice. There is no server: the OAuth token is stored only on my
> computer, and no data from other users is read or stored.

## TikTok (Login Kit + Content Posting API)

- Products: **Login Kit** (platform: Desktop) and **Content Posting API**.
- Scopes: `user.info.basic` (show which account is connected), `video.upload` (send a
  draft to the TikTok inbox), `video.publish` (post directly).
- Redirect URI for the desktop login: `http://127.0.0.1/callback/` (the app picks a free
  port on 127.0.0.1).
- URL verification: TikTok gives you a `tiktok....txt` file; put it in `docs/` and push.
- Before approval, TikTok accepts direct posts only as **"only me"**. For your demo, make your
  TikTok account private and set `TIKTOK_MODE=direct` and `TIKTOK_PRIVACY=SELF_ONLY` in
  `.env`. Set `TIKTOK_MODE=draft` again afterwards if you prefer drafts.

**Demo video (MP4, up to 50 MB per file, up to 5 files).** Record, in this order:

1. Your website in the browser, with the address bar visible.
2. `tiktok-login.bat`: TikTok's authorization page with the scopes, then *Continue*, then the
   app saying the account is connected.
3. `tiktok-upload.bat` in draft mode: upload progress and the "in your TikTok inbox" message.
4. On the phone: TikTok's notification, opening the draft, editing and publishing it.
5. `tiktok-upload.bat` in direct mode: `PUBLISH_COMPLETE`, then the new video on your profile.
6. On the phone: Settings and privacy → Security and permissions → Apps and services
   permissions → your app → *Remove all access* (show the confirmation).

Short title cards in English naming each step, product and scope help the reviewer. Cut
loading screens and errors.

## Instagram (Meta)

- Uses the Instagram API with Instagram Login / Graph API to publish Reels on your own
  professional account. Your Meta app needs `instagram_business_basic` and
  `instagram_business_content_publish` (or the Facebook-login equivalents), and App Review
  only if other people will use your app.

## Keep private data out of the repository

Keep your own recordings, screenshots and filled-in forms in `audit/private/`, which is
ignored by git. Before sharing any recording, blur your e-mail address, your real name (it
appears in File Explorer and on Google's consent screen), other apps and chats on screen,
and never show your `.env` file or any token.
