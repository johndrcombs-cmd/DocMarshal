# Change log

## 1.1.0b2 · Beta 2

- Fixed a Windows rendering issue that could hide the approval controls when returning to Sort at an unchanged window size. Scrollable editors and checkbox lists now also refresh when a tab reopens.
- Added a regression test that repeats tab changes with a 1024 × 768 desktop limit.

## 1.1.0b1 · Beta 1

### New
- Per-user Windows installer, first-run setup, workbook templates and a disposable demo.
- Sort workspace with visible source evidence, draft corrections, selected-file review and an explicit filing shortcut.
- Dashboard with links to the queue, fleet, tools, training, recent filings and backup history.
- Configurable scanner and ownership labels, appearance choices, sortable tables, thumbnails and keyboard help.
- Verified backups, recovery into a separate folder, activity history, diagnostics and optional release checks.

### Corrected
- Training forms require separate attendance approval. Earlier automatic hire-date credits remain available for review and no longer count toward verified completion.
- Conflicting dates or units stay in review. A separator scan keeps an original and lets the reviewer retain a proposed separator.
- Archived reviews, stale print targets, failed session saves, partial imports, tool calibration history and reused filenames have additional safeguards.

### Before upgrading
Use Ctrl+Enter to file. Enter advances fields. Back up your database, review data and PDFs. Existing source profiles stay in place. See [the upgrade notes](docs/GETTING_STARTED.md#upgrading).

Physical device behavior, real network storage and clean-machine installation still need environment-specific acceptance testing.
