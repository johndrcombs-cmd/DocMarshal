<p align="center">
  <img src="assets/docmarshal-wordmark.png" alt="DocMarshal" width="680">
</p>

# DocMarshal

**Track fleet records, tool calibration and employee training in one Windows app.** Open the dashboard to see which inspections are due, which tools need attention and who still needs a course.

Review a scanned PDF against the source page before you approve a copy for a vehicle or tool. For a class, select everyone who attended and the topics covered. Approve attendance once to update each employee’s training record and archive the sign-in sheet.

[**Download for Windows x64**](https://github.com/johndrcombs-cmd/DocMarshal/releases/download/v1.1.0b2/DocMarshal-Setup.exe) · [Beta 2 release notes and checksum](https://github.com/johndrcombs-cmd/DocMarshal/releases/tag/v1.1.0b2) · [Getting started](docs/GETTING_STARTED.md) · [20-second tour](assets/docmarshal-tour.mp4)

The beta installer is unsigned. It includes Python and a temporary practice workspace. Your documents stay in the folders you choose.

![Reviewing a sample inspection in Sort](assets/docmarshal-sort.png)

## Try it with sample data

Run `DocMarshal-Setup.exe` and choose **Try DocMarshal** in the Start menu. You can also [run the source](#run-from-source) and choose the demo in the welcome window. File the inspection for Unit 91, then open it in Virtual Binder. The demo uses fictional records and resets on exit.

This is a beta. Verify important records against the originals and test your storage before moving production files. Keep a separate backup of your binder and archive PDFs.

## Workspaces

| Workspace | What you can do |
| --- | --- |
| Sort | Drop PDFs, scan, run OCR, verify suggestions, correct a draft and file individual or selected copies. |
| Dashboard | Open the queue, due dates, calibration issues, training gaps, recent filings and state backups. |
| Database | Manage two named ownership groups, fleet assets, tools, custom fields and certification history. |
| Training | Check employee requirements, enter attendance and export a gap report. |
| Virtual Binder | Browse by unit or tool, preview thumbnails and return to recently viewed documents. |
| Settings | Check storage, configure the scanner, choose a theme, adjust backup retention and run diagnostics. |

## Screenshots

Select a screenshot for the full-size view. All seven screens show the built-in demo.

| Dashboard · Open a deadline or review item | Virtual Binder · Find the filed inspection |
| --- | --- |
| [![Dashboard with review queue, deadlines and training gaps](assets/docmarshal-dashboard.png)](assets/docmarshal-dashboard.png) | [![Virtual Binder showing the approved copy for Unit 91](assets/docmarshal-binder.png)](assets/docmarshal-binder.png) |
| **Fleet · Review a vehicle record** | **Tools · Check calibration history** |
| [![Fleet records with the selected vehicle's details](assets/docmarshal-fleet.png)](assets/docmarshal-fleet.png) | [![Tool details and calibration certificate history](assets/docmarshal-tools.png)](assets/docmarshal-tools.png) |
| **Training · Find missing courses** | **Light theme · Compare dates on a scan** |
| [![Employee course requirements and completion status](assets/docmarshal-training.png)](assets/docmarshal-training.png) | [![Sort workspace in the light theme](assets/docmarshal-light.png)](assets/docmarshal-light.png) |

## How the review flow works

1. In **Sort**, use **Import PDFs**, **Scan**, or **Refresh incoming**. Separator mode saves a complete copy under **Processed / Scan Originals** and shows thumbnails before publishing the split files. Uncheck a proposed separator to keep the page.
2. Pick a queue row. Check the PDF, the page and label supporting each suggestion, and the proposed destination. Use **OCR PDF** for image pages. Searchable pages are preserved.
3. Edit the unit or tool, document type, date and optional page suffix. **Enter** advances between fields. **Save draft** or **Ctrl+S** retains a correction for later. **Undo edits** restores the last saved fields.
4. Choose **Approve and file copy** or press **Ctrl+Enter**. The original moves from Incoming to Approved. The copy goes to the binder. **Duplicate** and **Remove** have separate archives. Choose the corresponding filter to restore a mistaken disposition.
5. To file multiple documents, select rows or use **Select shown** after filtering. Check the eligible and excluded lists, then confirm the exact destinations. Training forms require separate attendance approval.

If a session is unreadable, **Recover session** lets you select a saved review snapshot. The original damaged file is preserved. If a session write fails after filing, leave the PDF in place and restore write access. Closing the app retries the session save.

DocMarshal compares SHA-256 fingerprints before sensitive filing and archive operations. It also avoids overwriting existing destination files. These checks reduce the chance of filing or removing the wrong file, but they do not replace backups.

## Employee training

The Training workspace stores employee and course records in the configured local SQLite database. Use **Import workbook** to choose a roster, rules or history. Use **Import Employee Roster** for a workbook with `NAME`, `HIRE DATE`, and `Position` columns. Use **Import Training Rules** for the training workbook. Its `Internal` sheet is the authoritative list of frequencies and job-title requirements, while `Tracker` and `Video Links` provide media, duration, and course-link details. Roster employees and Internal-sheet courses omitted from a later authoritative import are marked inactive. Their completion history is preserved. Course links are limited to credential-free HTTP or HTTPS URLs.

Use **Add Employee** for a new hire who is not yet on the imported roster. Use **Archive Employee** when someone leaves. Archiving preserves every completion and manual requirement. Enable **Show archived** to review former employees and use **Restore Employee** if someone returns. Manually added employees remain active across roster imports until they are explicitly archived or become matched by a later roster.

Roster imports accept an optional `Employee ID` or `Staff ID` column. Use stable IDs across imports. Without one, matching uses normalized names. Review deactivations and hire date changes before applying a workbook.

DocMarshal calculates Current, Due Soon, Expired, and Not Started status from verified completions on or after the hire date. Historical automatic hire-date credits remain in the database for review and no longer count as completed training. Check the **Evidence** column before scheduling follow-up. Rules that can be matched safely from the position are assigned automatically. Ambiguous rules such as `Based on Title`, `As Needed`, and customer-specific training remain manual. Select **Show all courses** and use **Assign / Remove Requirement** rather than allowing the application to guess.

Training attendance sheets can be classified as **Training Record** in Sort. Select every catalog topic covered by the class and every active employee who attended, enter the completion date and instructor, then choose **Record attendance and archive**. DocMarshal updates every selected employee/topic combination as one database transaction and archives the fingerprint-verified source PDF in Approved.

Use **Export Gap Report** to create a scheduling workbook with Summary, Expired, Due Soon, Not Started, and All Gaps sheets. Each line identifies the employee, position, course, last completion, due date, frequency, applicability, and available course link.

Use **Import History** to preview legacy employee-per-sheet tracking workbooks before changing the database. The importer is intentionally fail-closed: it reads only a bounded training area, accepts only active employees and recognized course aliases, ignores ambiguous topics and unmatched former employees, rejects future or invalid dates and completions before the roster hire date, preserves source provenance, and skips records already imported.

## Installation

The 64-bit Windows installer includes Python. Run the setup program, then follow the first-run wizard. Select a **new** local folder. The wizard creates the database and working directories. Excel imports are optional. Use the [blank workbook templates](examples/templates) or save them from **Help**.

A packaged installation uses `%LOCALAPPDATA%\DocMarshal\config.json`. The source launcher keeps its own configuration beside `launch_gui.pyw`. Upgrades of the installed app reuse its profile. Moving from a source checkout is a separate operation. See [storage and recovery](docs/GETTING_STARTED.md#storage-and-recovery).

### Optional integrations

- Tesseract adds OCR to imported PDFs. Searchable PDFs work without it.
- NAPS2 Console runs scanning. Choose a scanner, driver, paper source, resolution and color under **Settings → Preferences → Scanner**. Enable scanner controls in Workspace.
- Adobe Acrobat or Reader opens the print dialog for the selected binder PDF.

### Run from source

On Windows with Python 3.11, run `Setup DocMarshal.bat`, then `Launch DocMarshal.bat`. A missing profile opens the setup wizard. Existing profiles open directly. For a temporary demo, run `.venv\Scripts\python.exe launch_gui.pyw --demo`.

## Main configuration paths

| Setting | Used for |
|---|---|
| `scan_incoming` | PDFs waiting for review |
| `scan_processed` | Processed and duplicate archives |
| `scan_approved` | Approved-document archive |
| `scan_exceptions` | Removed-document and exception archives |
| `scan_review` | Review session, audit log, and related working records |
| `fleet_workbook` | Optional source workbook for fleet imports |
| `fleet_database` | Local SQLite fleet database |
| `manual_assets_registry` | Assets added through DocMarshal |
| `unit_folders_root` | Main fleet document folders |
| `farm_asset_folders_root` | Secondary ownership group |
| `tool_folders_root` | Tool calibration and certification binders |

## Maintenance and recovery

Fleet imports merge by unit and retain the types of custom fields. Tool imports update supplied columns. Review the proposed field changes before applying them. Calibration history is ordered by performed date. Unknown or limited results need review. A failed result requires a later pass.

Use **Settings → Maintenance** to create a verified snapshot, check the database or restore state to a new folder. Back up the archive and binder PDFs separately. Restore both to an isolated copy and verify the fingerprints before using recovered records. Retention only removes snapshots with a matching DocMarshal manifest. Older backups without that marker are retained.

## File names

DocMarshal uses short, predictable names:

| Record | Pattern |
|---|---|
| DOT inspection | `{UNIT}_DOT_{MM-DD-YYYY}.pdf` |
| Repair or maintenance | `{UNIT}_RP_{MM-DD-YYYY}.pdf` |
| Registration | `{UNIT}_REG_{MM-DD-YYYY}.pdf` |
| Title | `{UNIT}_TITLE_{MM-DD-YYYY}.pdf` |
| Certificate of origin | `{UNIT}_CERTORIGIN_{MM-DD-YYYY}.pdf` |
| CAB Card | `{UNIT}_CAB_{MM-DD-YYYY}.pdf` |
| Insurance | `{UNIT}_INS_{MM-DD-YYYY}.pdf` |
| Other supported record | `{UNIT}_MISC_{MM-DD-YYYY}.pdf` |

Continuation pages add `_PG2`, `_PG3`, and so on before `.pdf`.

## Development

```bash
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt
.venv/Scripts/python -m pytest -q
.venv/Scripts/python -m compileall -q dotdocs tests
```

The Windows workflow runs compilation and the full suite. See the [architecture and build guide](docs/ARCHITECTURE.md), [contribution guide](CONTRIBUTING.md) and [change log](CHANGELOG.md).

## Project artwork

Application artwork lives in `assets/`:

- `docmarshal-icon.png` is the transparent square icon.
- `docmarshal.ico` contains the Windows icon sizes.
- `docmarshal-wordmark.png` is the wordmark shown above.

The source conversion is documented in `scripts/build_brand_assets.py`.

## License

Copyright © 2026 John Combs.

DocMarshal is free software under the GNU General Public License, version 3 or, at your option, any later version. See [LICENSE](LICENSE).

The software comes without a warranty. The license has the full terms. The Windows build includes a Third-party notices folder with dependency licenses and source links, including the [GNU Affero GPL v3](docs/AGPL-3.0.txt) for PyMuPDF.
