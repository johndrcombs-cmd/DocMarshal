# Architecture and release builds

DocMarshal is a single-user Windows desktop app. Tk owns the interface. Worker results flow through the event queue so background operations do not update widgets directly. A Windows mutex coordinates normal launches. Practice launches use private, temporary workspaces.

| Area | Main files | Responsibility |
| --- | --- | --- |
| Startup | launch_gui.pyw, onboarding.py, preferences.py | Select a profile, collect first-run choices and initialize an isolated workspace |
| Presentation | gui.py, ui_layout.py, ui, experience.py | Navigation, theme, widget bindings, keyboard focus and PDF previews |
| Intake | document_import.py, scanner.py, analysis.py, processor.py | Stage files, preserve originals and produce review suggestions |
| Approval | gui_model.py, sort_workspace.py, review.py | Stable intake identity, edits, preview state, file verification and audit |
| Records | database.py, assets.py, training.py, tools_database.py | SQLite transactions, workbook validation and course and tool history |
| Read views | binder.py, dashboard.py | Resolve available records and expose the source of each work item |
| Maintenance | maintenance.py, recovery.py, backup_dot_pilot.py | Background jobs, checked copies, diagnostics and activity history |

## Build on Windows x64

Use Python 3.11 with Tk. In PowerShell from the project root, create a dedicated environment.

```powershell
python -m venv .release-venv
.\.release-venv\Scripts\python.exe -m pip install -r requirements-build.txt
.\.release-venv\Scripts\python.exe -m pip check
.\.release-venv\Scripts\python.exe -m pytest -q
.\.release-venv\Scripts\python.exe scripts\build_release.py
```

The builder reads VERSION, packages application modules and selected artwork with PyInstaller, scans the output for private file types, runs a temporary demo verification, checks a pinned Inno Setup compiler archive and creates the per-user installer and SHA-256 checksum in dist. Keep a complete matching source archive with the release, including the build scripts, dependency notices and licenses.

For an installation rehearsal, pass `--rehearsal` to build a separate installer without shortcuts, uninstall registration or post-install actions. Choose an unused directory. Check installation, replacement, the packaged `--verify` command, and uninstall with an external test profile. A rehearsal must never point to production folders.

## Release checklist

1. Check the version, change log, local links, example workbooks and test results. Inspect the proposed Git diff and all untracked files for private data.
2. Verify the installer checksum. Rehearse on a separate Windows profile without Python. Test both enabled and absent dependencies, scanner and print dialogs, mapped-drive interruption, and an upgrade from the previous public layout.
3. Exercise keyboard-only navigation, scaling, a failed write and state recovery with matching PDFs.
4. Verify signing and redistribution materials before distribution. The beta installer is unsigned.
5. The package workflow saves build artifacts for review. It has read-only repository permissions and no publication step.
