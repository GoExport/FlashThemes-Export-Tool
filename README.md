# FlashThemes Export Tool

Save FlashThemes projects before the site closes. You get editable project ZIPs, not rendered video recordings.

**[Download the latest release](https://github.com/GoExport/FlashThemes-Export-Tool/releases/latest)**

> [!NOTE]
> This project utilizes artificial intelligence (AI) as an assistive tool throughout its development. AI may be used for code generation, debugging, optimization, documentation, and research.
>
> The use of AI does not replace human oversight, decision-making, or responsibility. The maintainer remains responsible for the project's development, direction, and maintenance.
>
> This disclosure is provided in the interest of transparency with users, contributors, and the wider open-source community.

**New in 1.1.0** Added a disclaimer of AI usage. The tool itself works the same as 1.0.9.

**New in 1.0.9** The tool scrolls to the More button and can activate it directly if something covers it. If your last backup stopped at 10 videos, run again in the same folder and check that the dashboard count reaches your total.

## Which file should I download?

Open **Assets** on the release page. Skip the two files called Source code unless you want to run Python.

| Your computer | Choose the download containing |
| --- | --- |
| Most Windows 10 or 11 PCs, including Intel and AMD | Windows-x64.zip |
| Mac with an M-series chip | Mac-Apple-Silicon.tar.gz |
| Mac with an Intel processor | Mac-Intel.tar.gz |
| Linux on Intel or AMD | Linux-x64.tar.gz |
| Linux on ARM64 | Linux-ARM64.tar.gz |

## Start here

1. Install Chrome if needed. Keep your computer online.
2. On Windows, right-click the ZIP and choose **Extract All**. Open the extracted folder and double-click **FlashThemes-Export-Tool.exe**. Keep the folder together. On Mac, extract the archive and open **Start Export.command**. On Linux, extract it and run `./FlashThemes-Export-Tool` in a terminal from that folder.
3. Sign in on the FlashThemes website in the new browser window. Complete any verification there. Never send anyone your password or cookies.
4. Open **Dashboard > Videos**. If the tool asks, switch back to its window and press **Enter** once.
5. Leave both windows open. Each page gets one screenshot per run. On feeds, the tool clicks More up to three times before saving one picture. It leaves numbered Next buttons alone. The page may scroll while it saves screenshots. The tool prints the exact account folder at the end. When finished, open **FlashThemes-backup** in your home folder, then open the numbered folder. On Windows, press Windows + R and enter `%USERPROFILE%\FlashThemes-backup`.

If your computer blocks the unsigned app, ask a trusted adult or use the Python instructions below. Do not disable your security settings.

## Check your backup

If the dashboard stalls, the tool tries up to three times and waits up to 45 seconds after each click. If the count still looks wrong, press Enter to stop and rerun in the same folder. Type **PARTIAL** only if you want to save what was found now. The tool temporarily disables QuickEdit in supported Windows consoles. If you see Select in the title bar, press Esc.

Open **videos** and compare the ZIP count with your dashboard, including drafts. Keep **originals** too. Check **report.json** for missing files. **pages** contains screenshots. Keep the whole folder private and copy it to another drive. Run again in the same location to resume. Use a fresh output folder for a new snapshot after editing projects.

**Imports can be incomplete.** The tool tries to list starters, backgrounds, imported characters, props, fonts, videos and sounds. If the Studio field is missing, the tool automatically tries the XML library. That fallback is experimental. Automatic Studio access can fail even when your dashboard works. Check **imports/index.json** for errors. An empty list after a catalog error does not mean you have no uploads. The tested fallback uses saved catalog responses. Starters have their own **Starters** folder.

This tool does not unlock protected assets or copy the full Community Library. Missing thumbnails, unsupported fonts and unavailable character parts can affect playback in other editors. Keep the originals even if a project fails to open.

## Character Creator designs

A normal export and a live `--imports-only` run automatically save your Character Creator designs, including unused ones. The separate imported SWF count can be zero even if you have designs. The tool checks each theme returned by the site and saves each character ID once. It does not download the stock theme libraries. To run just this step, open PowerShell in the extracted folder and run

    .\FlashThemes-Export-Tool.exe --characters-only --out "$HOME\FlashThemes-backup"

From source use `py backup.py --characters-only` in the same folder as your previous run. Choose the same output directory so the tool can reuse original project ZIPs. The tool checks the theme list, family, cc2 and themes in existing projects. Add another known ID with `--cc-theme ID`. Check the counts against Studio. A theme omitted by the site may be missed. Use `--skip-characters` to skip this pass. Local `--catalog-dir` runs only process the supplied listings.

Check **Characters/index.json**. Each character gets a folder named after its ID with a thumbnail and a ugc.char XML file when available. Counts for different themes can overlap. A thumbnail alone cannot restore a character. A project snapshot can be older than your latest edits. The tool keeps XML references to unavailable parts and skips protected components.

## Open a project in Wrapper: Offline 2.1.0

Open **videos** for movies or **Starters** for starters. Import the ZIP directly. The tool automatically repairs projects during export. Keep **originals** for recovery. Older backup folders may still contain a Wrapper Offline subfolder from a previous version. The tool leaves those files alone.

The repair step uses new asset IDs, substitutes matching stock parts for likely custom parts when possible, and keeps characters editable. Supported imported-font captions become transparent pictures. You cannot edit their wording in Wrapper. Some MP3s are resampled to 44.1 kHz. Missing parts, unsupported fonts or effects can still prevent playback. Repeating an export replaces generated copies, so save your edits elsewhere.

Already have a ZIP? Run `py backup.py --convert "My Movie.zip"` from source to save `My Movie (repaired).zip` beside it without signing in. The packaged executable also accepts `--convert`.

## Python and advanced options

Source installs on Linux need Cairo development files and pkg-config. On macOS install cairo and pkg-config with Homebrew. The packaged app includes the conversion tools.

Use Python 3.12. From the source folder run the following commands. Replace `py` with `python3` on Mac or Linux. A virtual environment is recommended.

    py -m pip install -r requirements.txt
    py backup.py

Command-line runs save into the current folder by default. Use `--out` to choose a different location. To reuse the Windows app's output in PowerShell, append `--out "$HOME\FlashThemes-backup"`.

- `--browser firefox` or `--browser edge` selects another browser. Use `--driver` with a matching local driver if automatic setup fails, especially on ARM Linux. Older browsers are experimental.
- `--screenshot-more all` keeps expanding supported feeds until More disappears, progress stops or the image approaches the size limit. This can take a long time. Use `--screenshot-more 0` for the initial view or choose a number. This does not limit video downloads.
- `--skip-home` skips the news feed. `--no-screenshots` skips all page captures.
- `--skip-imports` saves dashboard projects and pages only.
- `--imports-only --catalog-dir catalogs` reads local listings and still uses the signed-in browser for files. Use only your own responses. Save only Response bodies from the editor's Network panel. Never save requests, headers or cookies. Use Starters-0.json, Backdrops-0.json, Characters-0.json, Props-0.json, Text-0.json, Videos-0.json and Sound-0.json. Increase the number for additional pages. Characters uses getUserAssetsXml and Text uses getUserFontList. The others use assets/imported with movie, bg, prop, prop with video subtype, and sound respectively.
- `--help` lists all options. Run `python -m unittest` for offline tests.

The optional community.py script is an experimental conversion helper. It can change character behavior. Use separate copies.

## Building

The GitHub Actions workflow tests Python, builds native console apps with PyInstaller and checks each executable. Updating VERSION on master requests a new release. Windows and Linux publish first. Mac packages are attached separately as they finish. See LICENSE for GPLv3.
