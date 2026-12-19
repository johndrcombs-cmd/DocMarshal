# Getting started with DocMarshal

## Take the tour

Watch the [20-second walkthrough](../assets/docmarshal-tour.mp4), or try the workflow yourself. In the Start menu, choose **Try DocMarshal**. From a source checkout, use the demo option on the welcome screen or launch with `--demo`.

1. In **Sort**, select **Inspection-91.pdf**. Look for the highlighted inspection date and compare it with the date in Review details. The print date is different.
2. Check the proposed binder folder and filename, then choose **Approve and file copy**.
3. Open **Virtual Binder → Unit 91 → Annual DOT**. Try **Thumbnails** and **Recent**. The approved PDF should be there.
4. Open **Dashboard → DOT inspections** and double-click a row to see the exact fleet record. Click **Training gaps** to open an employee's course list.
5. Return to Sort. The work order includes two possible dates. Save a correction as a draft. For the training sheet, select the listed employee and topic before recording attendance.

Demo changes disappear on exit. Only use sample files in the demo. Exported files that you explicitly save outside the demo folder remain there.

## Create your workspace

Run **DocMarshal**. Name the organization and the two ownership groups. Choose a new folder on a local drive with enough space for both working copies and archived originals. Choose the workspaces you want visible. At least one of Fleet and Tools must remain available. These choices control the interface and do not restrict access to files.

Select optional Excel workbooks. Each workbook template has headings and no records. Keep the headings and sheet names. Format identifier columns as text to preserve leading zeros.

| Workbook | First entries to fill in |
| --- | --- |
| [Fleet](../examples/templates/Fleet.xlsx) | Unit #, Tag or Vin, Asset Owner, Next DOT |
| [Tools](../examples/templates/Tools.xlsx) | Tool ID, Description, Calibration Required and Interval Months |
| [Employees](../examples/templates/Employees.xlsx) | Name, Hire Date, Position and a stable Employee ID |
| [Courses](../examples/templates/Courses.xlsx) | Topic, Frequency and Rule on the Internal sheet. Try `Every year` and `All` |

Use YYYY-MM-DD for dates. Review all workbook changes in the app before committing. Later roster and course list imports can deactivate omitted entries. Start with a test workspace.

After setup, use **Settings → Validate Paths**. Confirm your first destination before filing. Choose **Preferences**, apply your changes and **Save Settings**. Reopen the app to apply the new settings.

## Understand the dashboard

![The dashboard with sample records](../assets/docmarshal-dashboard.png)

- Review queue shows the active session. Use **Refresh incoming** in Sort to pick up external changes.
- DOT uses Next DOT from the fleet database. Filing an inspection does not calculate a new due date. Missing dates are flagged.
- Insurance and registration use the most recently approved expiration for each unit in the session. Units without a recorded approval are outside those counts. A zero cannot establish coverage.
- Calibration includes unresolved failures, missing evidence and upcoming or expired records. Training counts employees with gaps. The Training tab counts individual requirements.
- Recent filings shows up to 20 approvals. Select a row and press Enter or double-click to open it. Use F1 for keyboard help.

## Storage and recovery

Use **Settings → Maintenance** to check database integrity and save a verified state snapshot. New workspaces default to a daily backup on the first launch of the day with 30 days of retention. Existing installations keep their previous backup routine unless enabled. The default folder is Backups beside the configuration, separated by profile. Choose a separate backup location in Preferences for better protection against disk loss.

**Back up all PDF folders separately.** Snapshots include the SQLite database, configuration and available review, registry and activity files. Include incoming files, approved, removed and duplicate archives, scan originals and all binder roots in a document backup. Protect copies like the originals.

To rehearse recovery, choose **Restore snapshot to a new folder**. Select the directory containing manifest.json, then a parent directory for the recovered state. DocMarshal checks file hashes and SQLite integrity. It writes a separate folder and calls the recovered configuration original-config.json so opening DocMarshal cannot activate it accidentally. Restore the matching PDFs separately. Reconcile the audit trail, review records and actual paths before changing any live settings. Session recovery in Sort handles an unreadable review session only.

### Upgrading

- Close DocMarshal. Back up state and PDFs first. Run the new installer under the same Windows account. The application lives under LocalAppData → Programs → DocMarshal. The installed configuration lives under LocalAppData → DocMarshal. Uninstalling removes the installed application. Workspace data is stored separately.
- The source launcher continues to use its original config.json, plus optional docmarshal.local.json preferences. Moving to the installed build is optional. It does not automatically adopt the source profile. To test a migration, start with separate copies, resolve relative paths against the original checkout, review all paths, and keep only one writer. Existing sessions retain references to their original documents.
- **Help → Check for updates** contacts GitHub only after confirmation. It compares the installed version with the latest stable release. Installation remains manual.

## If something goes wrong

Check Maintenance for missing integrations. Without scanner software, use PDF import. Without OCR, start with searchable documents. If the print dialog cannot open, use Open PDF and print through your usual viewer. For a lost connection, restore storage access and check the queue, audit trail and destination before retrying a filing.

Diagnostics contain version information, integration availability and recent error types and code locations. Review exported files before sharing. Activity history records the local account for new actions. Keep the activity log private.
