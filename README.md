# GitViz

A desktop Git client written in Python (PySide6): branch graph, changes, commits and push.

## Features
- Commit graph with branches, merges, tags and search
- Branches: checkout, create, delete, merge, favorite branches
- Changes: stage / unstage, syntax-highlighted diff, commit (amend), commit + push
- Fetch / Pull / Push run in the background, the UI never freezes
- Multiple projects: a list of repositories, groups, live status of each (branch, changes, ahead/behind)
- Picking a folder that contains repositories automatically creates a project group
- Per-project accent color, commit message drafts and open tab are remembered
- Russian and English interface — switch in **Settings → Language** (follows the system language on first run)

## Download
Grab the standalone `GitViz.exe` (Windows, no Python needed) from the
[Releases](https://github.com/levonyan021/GitViz/releases) page.
`git` must be installed and available in `PATH`.

## Run from source
```
pip install -r requirements.txt
python main.py [path-to-repository]
```
On Windows you can also just run `run.bat`.

## Build the .exe
Run `build_exe.bat` — it produces `dist\GitViz.exe` (single file, no console window).

## Project layout
- `main.py` — entry point and dark theme
- `gitviz/gitcore.py` — thin wrapper around the git CLI
- `gitviz/graph.py` — lane layout for the commit graph
- `gitviz/widgets.py` — graph view and diff viewer
- `gitviz/mainwindow.py` — main window
- `gitviz/icon.py` — app icon drawn in code
- `gitviz/i18n.py`, `gitviz/translations_en.py` — translations (source strings are Russian, English is looked up by key)
