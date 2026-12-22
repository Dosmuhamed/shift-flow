# ShiftFlow

Convert and edit files with a liquid-glass radial menu. Start dragging any file, press **Shift**, and drop it on a slice.

Based on [DragShift](https://github.com/llamaboi55/DragShift) (MIT, see [LICENSE](LICENSE)).

## How to use

1. Start dragging a file (image, PDF, Word or text file) in Finder or on the desktop.
2. Press **Shift**. The menu opens under your cursor.
3. Drop the file on a slice. The result is saved **next to the original**; the original is never changed.
4. To switch between **Convert** and **Tools**, tap **Shift** again.

Each action ends with a notification (*"2.4 MB → 610 KB"*) with **Open**, **Show in folder** and **Undo** (moves the new file to the Trash).

Other ways in: the menu bar icon → **Open a file…**, or right-click a file → **Open With → ShiftFlow** (works when installed as an app).

ShiftFlow lives in the menu bar and has no Dock icon. Click the menu bar icon for **Settings…** (trigger key, output folder, quality, open at login) and **Quit**.

## What it does

| File | Convert to | Tools |
|---|---|---|
| Images (JPG, PNG, WEBP, HEIC, AVIF, TIFF, BMP, GIF, ICO) | Any of those, or PDF (several images become one PDF) | Compress · Resize · Crop · Edit · Annotate · Redact · Add BG · Metadata |
| PDF | JPG or PNG (one per page), DOCX, TXT | Compress · Split · Rotate · Merge · Protect · Extract images · Metadata |
| Word (.docx) | PDF, TXT | — |
| Text (.txt, .md, .csv…) | PDF, DOCX | — |

### Image tools

Every preview shows what will be saved. In Crop, Annotate, Redact and Compress, pinch (or ⌘-scroll) to zoom and scroll with two fingers to move around.

- **Resize**: pull a corner to scale, an edge to stretch, Shift + corner for a free shape. Presets and exact pixels are below the picture.
- **Crop**: drag the handles; Shift keeps the proportions, arrow keys nudge the selection, double-click resets.
- **Compress**: drag the divider to compare the original with the result; the size shown is the real one.
- **Edit**: hold the mouse button on the picture to see the original; double-click a slider to reset it.
- **Annotate**: choose **Move** to drag, recolour, resize or delete what you've drawn; double-click a text to change it.
- **Redact**: hidden areas can be moved, resized and deleted until you save.

## Run from source

Requires Python 3.11–3.13 (PySide6 and PyMuPDF may not have wheels for newer versions).

```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m shiftflow
```

Tests: `pip install pytest`, then `python -m pytest -q`

In PyCharm: set the interpreter to `.venv/bin/python`, then add a run configuration of type **Python** with **Module name** = `shiftflow`.

## Build the Mac app and the installer

```bash
scripts/build-mac.sh
```

This produces, in `dist/`:

- `ShiftFlow.app`: the standalone app (no Python needed to run it).
- `ShiftFlow-<version>-mac-<arch>.dmg`: the installer. Open it and drag **ShiftFlow** onto **Applications**. The window (background, arrow, icon layout) is built with [dmgbuild](https://github.com/dmgbuild/dmgbuild) from `scripts/dmg_settings.py` and `scripts/make_dmg_background.py`; edit those to change how it looks.

To also install the app on your own Mac in one go (quit ShiftFlow first):

```bash
scripts/build-mac.sh --install
```

The build runs PyInstaller with [ShiftFlow.spec](ShiftFlow.spec) and takes about a minute. Rebuild after every code change you want in the installed app. Quit the running ShiftFlow before replacing `/Applications/ShiftFlow.app`.

Check a build without opening any window: `dist/ShiftFlow.app/Contents/MacOS/ShiftFlow --selftest`, then read the last lines of the log (below). It should end with `SELFTEST OK`.

### Sending the app to a friend

Send them `dist/ShiftFlow-<version>-mac-arm64.dmg`.

- The build is for the Mac chip you built on. A `mac-arm64` dmg runs on Apple Silicon (M1 and newer) only. For an Intel Mac, build on an Intel Mac.
- The app is not signed with an Apple Developer ID or notarized, so macOS warns on first launch. Your friend should:
  1. Open the .dmg and drag **ShiftFlow** to **Applications**.
  2. Open ShiftFlow once and dismiss the warning.
  3. Go to **System Settings → Privacy & Security**, scroll down to *"ShiftFlow was blocked…"* and click **Open Anyway**.
  
  Or, in Terminal: `xattr -dr com.apple.quarantine /Applications/ShiftFlow.app`
- To remove the warning for everyone you need a paid Apple Developer account (signing + notarization).

## Open at login

Menu bar icon → **Settings…** → **Open ShiftFlow at login**. This writes `~/Library/LaunchAgents/com.shiftflow.app.plist`, pointing at whatever is running ShiftFlow right now. Turn it on from the installed `/Applications/ShiftFlow.app`, not from a source checkout, or it will point at the wrong thing. If you moved or rebuilt the app, switch the setting off and on again.

## Permissions (Mac)

- The Shift + drag trigger needs **no** special permission.
- **Screen Recording** is optional. With it, the glass refracts the windows behind the menu; without it, the glass shows your wallpaper. Nothing is ever saved or sent. Grant it in System Settings → Privacy & Security → Screen & System Audio Recording, to **ShiftFlow** (or to Terminal/PyCharm when running from source).

## App icon

The icon is drawn by code: `python scripts/make_icon.py` regenerates `shiftflow/assets/shiftflow.png`, `.icns` and `.ico`. Edit the script to change colours or shapes, then rebuild the app.

## Logs

`~/Library/Logs/ShiftFlow/log.txt` on Mac, `~/.local/share/ShiftFlow/log.txt` on Linux, `%LOCALAPPDATA%\ShiftFlow\log.txt` on Windows. The packaged app has no console, so its output (including `--selftest`) goes here.

## Project layout

```
run.py                 entry point for the packaged app
shiftflow/             the app (PySide6 UI, trigger, tools)
  convert.py           format conversions (Pillow, pillow-heif, PyMuPDF, python-docx)
  imaging.py           image/PDF tools
shiftflow/assets/      icon files
scripts/               build-mac.sh, make_icon.py, make_dmg_background.py, dmg_settings.py
tests/                 pytest suite
ShiftFlow.spec         PyInstaller config
```

No external binaries are used: everything runs on Python libraries.
