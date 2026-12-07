# መጽሐፍ ቅዱስ · Amharic Bible (Android)

Android port of the desktop Amharic Bible app. The web UI (`assets/web`) runs in a WebView and the original Python
backend (`app/src/main/python`) runs inside the app via [Chaquopy](https://chaquo.com/chaquopy/). Fully offline: no
INTERNET permission.

## Status: not yet built on a device
The Python backend and the web UI are tested (see below). The Kotlin shell and the Gradle build have **not** been
compiled or run by the author of this port; expect to fix a few errors on the first build.

## Run it
1. Install Android Studio (Koala+), JDK 17 and **Python 3.12** (Chaquopy needs it on the build machine).
2. Open this folder, sync Gradle, run `app` on an arm64 phone or x86_64 emulator (API 26+).
3. First launch unpacks the databases (about 160 MB) and takes a few seconds.

## Layout
```
app/src/main/
  python/android_entry.py   Android replacement for main.py: same API names/results, JSON dispatcher
  python/*.py               unchanged backend (bible_data, dictionary_lookup, word_aligner, importers ...)
  assets/web/               the UI. js/android-bridge.js recreates window.pywebview.api; css/android.css = phone layout
  assets/data/*.gz          bible.db / dictionary.db as gzip parts (GitHub's 100 MB file limit)
  java/app/amharicbible/
    MainActivity.kt         WebView host, JS bridge, file pickers (SAF), print, Back button
    PyHost.kt               starts Python, unpacks the databases on first run
    Reminder.kt             daily reminder (alarm + notification, survives reboot / time-zone change)
tools/dev_server.py         preview the UI in a desktop browser with the real backend (use phone-size device mode)
tools/dbparts.py            pack / unpack the database parts
tests/test_backend.py       backend tests: python3 -m unittest discover -s tests -v
```

## What changed from the desktop app
| Desktop | Android |
|---|---|
| pywebview + Python in one process | WebView -> Kotlin bridge -> Chaquopy Python (one request at a time) |
| native open/save dialogs | system file picker (import translation, backup, restore, save verse image) |
| Windows toast + Task Scheduler | AlarmManager + notification (inexact: can be a few minutes late; Android 13+ asks permission) |
| right-click highlight menu | long-press selection opens the same menu |
| Alt+Left / Esc | Android Back closes panels, then goes back, then leaves the app |
| window.print | Android print service |
Your data lives in the app's private storage and survives updates. Built-in text fixes in future versions would need a
migration step (the desktop "refresh built-in content" is disabled here) — add it in `PyHost`/`android_entry`.

## Updating the database
`python3 tools/dbparts.py pack path/to/bible.db` (and `dictionary.db`), then rebuild.

## GitHub build
Same as FidelKeys: create an empty repo `AmharicBible`, run `update_repo.bat` (enter a tag like `v1.0` to publish a
Release). Actions runs the backend tests, then builds debug + release APKs. Optional signing secrets:
`ANDROID_KEYSTORE_BASE64`, `ANDROID_KEYSTORE_PASSWORD`, `ANDROID_KEY_ALIAS`, `ANDROID_KEY_PASSWORD`.
Without them the committed key in `signing/` is used (fine for sideloading; use your own upload key for Google Play).

## Before publishing
- Check you may redistribute every text (NAST 2001 in particular), the bundled fonts and the study data
  (SBLGNT CC-BY, OSHB CC-BY, Strong's CC-BY-SA need attribution).
- Play requires a current target API level: bump `compileSdk`/`targetSdk` (and AGP) first.
- 32-bit-only phones are unsupported (Chaquopy Python 3.12 is arm64 / x86_64 only).
