"""Background workbook actions, help and local maintenance."""
from __future__ import annotations

from collections import deque
from concurrent.futures import Future
from datetime import datetime
import json
import os
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText
import webbrowser
import urllib.request
import urllib.error
from packaging.version import Version

from . import recovery
from .onboarding import integrations, templates

RELEASES = "https://github.com/johndrcombs-cmd/DocMarshal/releases"
HELP = """Sort a document

Import PDFs or drop them into the preview. Check the unit, date and destination before filing. Save draft keeps a correction for later. Training attendance requires a course, attendees, instructor and date.

Keyboard shortcuts

Ctrl+1     Sort                         Ctrl+2     Database
Ctrl+3     Training                  Ctrl+4     Settings
Ctrl+5     Virtual Binder         Ctrl+6     Dashboard
Ctrl+F     Find in Sort             Ctrl+O     Open the PDF
Ctrl+S     Save draft               Ctrl+D     Mark duplicate
Ctrl+Enter     Approve and file the selected document
Tab and Shift+Tab     Move between controls
Enter     Open a dashboard row or advance a review field
F1     Show this guide

Keep a separate copy of binder and archive PDFs. Settings → Maintenance manages database and review snapshots. Changes to settings take effect on restart.
"""


def newer_release():
    """Read only release metadata. No user profile, records or current version are sent."""
    request = urllib.request.Request("https://api.github.com/repos/johndrcombs-cmd/DocMarshal/releases/latest",
                                     headers={"User-Agent": "DocMarshal-Desktop"})
    try:
        with urllib.request.urlopen(request, timeout=6) as response:
            release = json.loads(response.read(512000))
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise
    latest = Version(release["tag_name"].lstrip("v"))
    return str(latest) if latest > Version(recovery.VERSION) else None


def history(review):
    rows = []
    for filename in ("activity.jsonl", "audit.jsonl"):
        path = Path(review) / filename
        if not path.is_file():
            continue
        with path.open(encoding="utf-8-sig") as stream:
            for line in deque(stream, maxlen=250):
                try:
                    item = json.loads(line)
                    stamp = (item.get("at") or item.get("timestamp_utc") or "")[:19].replace("T", " ")
                    title = (item.get("action") or item.get("event") or "Change").replace("_", " ")
                    target = item.get("detail") or Path(item.get("source_file") or "").name or item.get("unit", "")
                    rows.append(f"{stamp}   {item.get('user', '—')}   {title}   {target}")
                except (TypeError, AttributeError, ValueError):
                    rows.append("Unreadable activity entry")
    return "\n".join(sorted(rows, reverse=True)[:250]) or "Activity will appear after your first change."


class Maintenance:
    def _install_support(self):
        self.job_running = False
        self._backup_failure = None
        if self.root is self.root._root():
            self.root.report_callback_exception = self._report_error
        menu = tk.Menu(self.root, tearoff=False)
        menu.add_command(label="Getting started and keyboard shortcuts", accelerator="F1", command=self._help)
        menu.add_command(label="Save workbook templates…", command=self._templates)
        menu.add_command(label="Activity history", command=self._activity_dialog)
        menu.add_command(label="Backups and diagnostics", command=self._maintenance)
        menu.add_separator()
        menu.add_command(label="Check for updates…", command=self._check_updates)
        menu.add_command(label="About DocMarshal", command=self._about)
        self.help_button = ttk.Menubutton(self.header, text="Help", menu=menu)
        self.help_button.configure(width=5)
        self.help_button.pack(side="right", padx=4)
        self.header.bind("<Configure>", self._compact_navigation, add="+")
        self.root.bind("<F1>", lambda _: self._help())
        if self.config.get("mode") == "demo":
            ttk.Label(self.header, text="DEMO", style="Navigation.TLabel", foreground=self.theme["warning"]).pack(side="right")
        elif self.prefs["automatic_backup"] and self.config_path and not self.session_load_error:
            self.root.after_idle(lambda: self._backup(True))

    def _compact_navigation(self, event):
        compact = event.width < 1150
        if compact == getattr(self, "_compact_header", None):
            return
        self._compact_header = compact
        for _, button in self.segmented_navigation.buttons:
            button.configure(padding=(5 if compact else 14, 7))
        self.help_button.configure(width=4 if compact else 6)

    def _report_error(self, kind, error, tb):
        recovery.error_record(self.review_folder, error)
        messagebox.showerror("Action interrupted", f"{kind.__name__} — check the current record before retrying.\n"
                             "Use Help → Backups and diagnostics to export details.", parent=self.root)

    def _record_change(self, action, detail=""):
        if not hasattr(self, "review_folder"):
            return
        try:
            recovery.activity(self.review_folder, action, detail)
        except (OSError, KeyError) as error:
            self.status_var.set(f"Saved, but the activity log was unavailable. {error}")

    def _background_job(self, label, operation, complete, *, daily=False):
        if self._busy():
            if daily:
                self.root.after(1500, lambda: self._backup(True))
            else:
                messagebox.showinfo("Work in progress", "Wait for the active operation to finish.", parent=self.root)
            return
        self.job_running = True
        progress = self.job_window = tk.Toplevel(self.root)
        progress.title("DocMarshal")
        progress.transient(self.root)
        progress.protocol("WM_DELETE_WINDOW", lambda: None)
        progress.configure(bg=self.theme["window"])
        ttk.Label(progress, text=label, font=("Segoe UI", 11, "bold")).pack(padx=24, pady=(20, 10))
        indicator = ttk.Progressbar(progress, length=320, mode="indeterminate")
        indicator.pack(padx=24, pady=(0, 20))
        indicator.start(15)
        progress.grab_set()
        def finish():
            self.job_running = False
            indicator.stop()
            progress.destroy()
        def done(value):
            finish()
            complete(value)
        def failed(error):
            finish()
            recovery.error_record(self.review_folder, error)
            if daily:
                self._backup_failure = str(error)
                self.settings_status_var.set("Backup failed. Check Maintenance.")
            messagebox.showerror(label, str(error), parent=self.root)
        self._read_async("maintenance", operation, done, failed)

    def _ask_in_window(self, callback, *args):
        """Workers send a preview to the event loop and wait for the reviewer's decision."""
        response = Future()
        self.events.put(("confirm_workbook", response, callback, args))
        return response.result()

    def _import_job(self, label, operation, status, refresh):
        def finished(summary):
            if summary is None:
                status.set(f"{label} cancelled. No changes were made.")
                return
            detail = "   ·   ".join(f"{value} {key.replace('_', ' ')}" for key, value in summary.items()
                                    if type(value) is int)
            self._record_change(label, detail)
            refresh()
            status.set(f"{label} complete   ·   {detail}")
        self._background_job(label, operation, finished)

    def _worker_confirm(self, counts, changes):
        return self._ask_in_window(self._confirm_import, counts, changes)

    def _text_window(self, title, body):
        top = tk.Toplevel(self.root)
        top.title(title)
        top.transient(self.root)
        top.geometry("670x490")
        top.configure(bg=self.theme["surface"])
        text = ScrolledText(top, bg=self.theme["surface"], fg=self.theme["text"],
                            font=("Segoe UI", 11), relief="flat", wrap="word", padx=18, pady=16)
        text.pack(fill="both", expand=True)
        text.insert("1.0", body)
        text.configure(state="disabled")
        top.bind("<Escape>", lambda _: top.destroy())
        return top

    def _activity_dialog(self):
        self._text_window("Recent activity   ·   UTC", history(self.review_folder))

    def _about(self):
        messagebox.showinfo("About DocMarshal", f"DocMarshal  {recovery.VERSION}\nFleet records, tools and employee training\n\n"
                            "© 2026 John Combs\nGNU GPL version 3 or later\n"
                            "Provided without warranty.", parent=self.root)

    def _help(self):
        self._text_window("DocMarshal   ·   Quick guide", HELP)

    def _check_updates(self):
        if not messagebox.askyesno("Check for updates", f"Installed version  {recovery.VERSION}\n\n"
                                   "Contact GitHub to check for a newer stable version?", parent=self.root):
            return
        def notify(latest):
            if not latest:
                messagebox.showinfo("DocMarshal", "No newer stable release was found.", parent=self.root)
            elif messagebox.askyesno("Update available", f"DocMarshal {latest} is available. Open the releases page?",
                                     parent=self.root):
                webbrowser.open(RELEASES)
        self._read_async("updates", newer_release, notify,
                         lambda e: messagebox.showwarning("Update check failed", str(e), parent=self.root))

    def _templates(self):
        chosen = filedialog.askdirectory(parent=self.root, title="Save blank workbook templates")
        if chosen:
            dest = Path(chosen) / "DocMarshal Templates"
            try:
                dest.mkdir()
                templates(dest)
                os.startfile(dest)
            except OSError as error:
                messagebox.showerror("Templates could not be saved", str(error), parent=self.root)

    def _backup(self, daily=False):
        if not self.config_path or self.session_load_error or self._session_dirty:
            messagebox.showwarning("Cannot back up", "Resolve the session or configuration error before backing up.", parent=self.root)
            return
        def done(folder):
            self._backup_failure = None
            self.settings_status_var.set("Verified snapshot   ·   " + folder.name)
            if not daily:
                self._record_change("State snapshot", folder.name)
                messagebox.showinfo("Verified state snapshot", f"{folder}\n\nBack up binder and archive PDFs separately.", parent=self.root)
        self._background_job("Verifying daily backup" if daily else "Saving state backup",
                             lambda: recovery.backup(self.config_path, self.config, self.prefs, daily=daily),
                             done, daily=daily)

    def _restore_copy(self):
        source = filedialog.askdirectory(title="Select a snapshot containing manifest.json", parent=self.root)
        if not source:
            return
        parent = filedialog.askdirectory(title="Choose a destination for a new recovery folder", parent=self.root)
        if not parent:
            return
        target = Path(parent) / ("DocMarshal Recovery " + datetime.now().strftime("%Y%m%d-%H%M%S"))
        def done(folder):
            self._record_change("State restored to separate folder", folder.name)
            messagebox.showinfo("Recovered a verified copy", f"{folder}\n\nYour active setup is unchanged. "
                                "Recover PDFs separately and review original-config.json before switching.", parent=self.root)
        self._background_job("Verifying and restoring a copy", lambda: recovery.restore_copy(source, target), done)

    def _diagnostics(self):
        path = filedialog.asksaveasfilename(parent=self.root, title="Save local diagnostics", defaultextension=".json",
                                           initialfile="DocMarshal-diagnostics.json", filetypes=[("JSON", "*.json")])
        if path:
            try:
                with Path(path).open("x", encoding="utf-8") as file:
                    json.dump(recovery.diagnostics(self.review_folder), file, indent=2)
            except OSError as error:
                messagebox.showerror("Choose a new file", str(error), parent=self.root)

    def _maintenance(self):
        top = tk.Toplevel(self.root)
        top.title("Maintenance")
        top.transient(self.root)
        panel = ttk.Frame(top, padding=22)
        panel.pack(fill="both", expand=True)
        ttk.Label(panel, text="Backups and recovery", font=("Segoe UI", 14, "bold")).pack(anchor="w")
        summary = tk.StringVar(top, value="Checking available snapshots…")
        ttk.Label(panel, textvariable=summary, wraplength=500).pack(anchor="w", pady=8)
        def action(caption, callback):
            ttk.Button(panel, text=caption, style="PolishSecondary.TButton",
                       command=lambda: (top.destroy(), callback())).pack(fill="x", pady=3)
        action("Create and verify a backup", self._backup)
        action("Restore snapshot to a new folder…", self._restore_copy)
        ttk.Label(panel, text="Snapshots exclude PDFs. Keep a separate backup of every document folder.",
                  wraplength=480, foreground=self.theme["warning"]).pack(anchor="w", pady=10)
        ttk.Label(panel, text="System health", font=("Segoe UI", 13, "bold")).pack(anchor="w", pady=(6, 4))
        ttk.Label(panel, text="    ·    ".join(f"{k}  {'Ready' if v else 'Unavailable'}" for k, v in integrations().items()),
                  wraplength=500).pack(anchor="w", pady=6)
        action("Check database integrity", lambda: self._background_job("Checking database",
               lambda: recovery.check_db(self.database), lambda msg: messagebox.showinfo("Database", msg, parent=self.root)))
        action("Export diagnostics…", self._diagnostics)
        action("View recent activity", self._activity_dialog)
        def show(rows):
            if top.winfo_exists():
                summary.set(("Latest snapshot   ·   " + rows[0][0] if rows else "No backups found") +
                            ("   ·   Daily backup enabled" if self.prefs["automatic_backup"] else "   ·   Manual backups"))
        self._read_async("snapshots", self._backup_rows, show, lambda err: summary.set(str(err)))
        top.grab_set()
        top.bind("<Escape>", lambda _: top.destroy())
