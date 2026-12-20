# All-Around Uploader

A desktop publishing app for video creators: publish the videos you made on your computer to
your **TikTok**, **YouTube** and **Instagram** accounts, with your caption, privacy choices and
posting times.

**Website:** <https://antoniogab-dev.github.io/all-around-uploader/>

## Download

Get the latest version on the [Releases page](https://github.com/antoniogab-dev/all-around-uploader/releases/latest)
(the `All-Around-Uploader-<version>.zip` file). Windows 10 and 11.

## Quick start

1. Unzip the file into a folder on your computer.
2. Install the free uv runtime once: in PowerShell, run `winget install astral-sh.uv`.
3. **TikTok:** double-click `tiktok-studio.bat` and click *Continue with TikTok*. Then pick a
   video, write the caption, choose who can watch it and click *Post* (or *Send to TikTok
   inbox*).
4. **YouTube** (one-time setup): create a Google Cloud project with the YouTube Data API v3,
   make an OAuth client of type *Desktop app* and put its `client_secret_....json` file in the
   app's folder ([step by step](https://antoniogab-dev.github.io/all-around-uploader/get-started.html#youtube)).
   Then double-click `login.bat`, put videos in the `upload` folder and double-click `upload.bat`.
5. **Instagram** (one-time setup): fill in `IG_ACCESS_TOKEN` and `IG_USER_ID` in the `.env` file,
   run `instagram-check.bat`, then `instagram-schedule.bat` once
   ([step by step](https://antoniogab-dev.github.io/all-around-uploader/get-started.html#instagram)).

More in the [Get started guide](https://antoniogab-dev.github.io/all-around-uploader/get-started.html).

## Help

- Questions and bug reports: [open an issue](https://github.com/antoniogab-dev/all-around-uploader/issues/new).
  Never post tokens, passwords or your `.env` file.
- [Pricing](https://antoniogab-dev.github.io/all-around-uploader/pricing.html) ·
  [Privacy Policy](https://antoniogab-dev.github.io/all-around-uploader/privacy.html) ·
  [Terms of Service](https://antoniogab-dev.github.io/all-around-uploader/terms.html)

This repository holds the website and the downloads. The app's source code is kept private.
