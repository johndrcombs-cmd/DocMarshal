"""First run creates a new workspace only. Existing profiles bypass this module."""
from __future__ import annotations

from datetime import date, timedelta
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

import fitz
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from . import database, tools_database, training
from .preferences import preferences, preference_fields
from .settings import check_settings_paths, save_user_settings
from .ui import DARK_THEME as COLORS

FOLDERS = dict(scan_incoming="Incoming", scan_processed="Processed", scan_review="Review",
               scan_approved="Approved", scan_exceptions="Exceptions", unit_folders_root="Fleet",
               farm_asset_folders_root="Secondary", tool_folders_root="Tools")
SHEETS = {
    "Fleet": ("Fleet", tuple(database.WORKBOOK_HEADERS)),
    "Tools": ("Tools", tuple(tools_database.TOOL_WORKBOOK_HEADERS)),
    "Employees": ("Employees", ("Name", "Hire Date", "Position", "Employee ID")),
    "Courses": ("Internal", ("Topic", "Frequency", "Rule")),
}


def templates(folder, *, sample=False):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    day = date.today()
    rows = {
        "Fleet": [
            ["91", "Truck", "2021", "Ford", "F-350", "Truck", "DEMO91", "SAMPLE00091", "Diesel",
             str(day + timedelta(days=18)), "Current", "Company"],
            ["92", "Truck", "2023", "Ford", "F-250", "Truck", "DEMO92", "SAMPLE00092", "Diesel",
             str(day - timedelta(days=9)), "Expired", "Company"]],
        "Tools": [["GA-301", "Pressure gauge", "Gauges", "Sample", "PX", "DEMO301", "Bay 2", "", "Yes", 12, "Yes"]],
        "Employees": [["Jordan Lee", "2023-05-10", "Technician", "E-101"],
                      ["Taylor Reed", "2022-08-01", "Driver", "E-102"]],
        "Courses": [["Fall Protection", "Every year", "All"], ["First Aid", "Every year", "All"]],
    }
    paths = {}
    for name, (title, headers) in SHEETS.items():
        book = Workbook()
        sheet = book.active
        sheet.title = title
        sheet.append(headers)
        sheet.freeze_panes = "A2"
        sheet.row_dimensions[1].height = 25
        for i, cell in enumerate(sheet[1], start=1):
            cell.font = Font(name="Calibri", color="FFFFFF", bold=True)
            cell.fill = PatternFill("solid", fgColor="16364A")
            sheet.column_dimensions[get_column_letter(i)].width = max(20, len(cell.value) + 6)
        if sample:
            for row in rows[name]:
                sheet.append(row)
        path = folder / (name + ".xlsx")
        with path.open("xb") as file:
            book.save(file)
        book.close()
        paths[name] = path
    return paths


def integrations():
    from .document_import import find_tesseract
    from .printing import _find_acrobat
    from .scanner import find_naps2_console
    result = {}
    for name, find in [("PDF text recognition", find_tesseract), ("Scanner", find_naps2_console),
                       ("Printing", _find_acrobat)]:
        try:
            find()
            result[name] = True
        except (OSError, RuntimeError, ValueError):
            result[name] = False
    return result


def create_workspace(config_path, folder, prefs, imports=None, *, demo=False):
    """Publish the profile last. Never merge first-run files into existing folders."""
    config_path, folder = Path(config_path), Path(folder)
    if config_path.exists():
        raise FileExistsError("A configuration already exists. Reopen the application to use it.")
    if not folder.is_absolute() or folder.exists():
        raise ValueError("Choose a new workspace folder. Existing folders are never replaced.")
    imports = imports or {}
    profile = {"preferences": preferences({"preferences": prefs}), "mode": "demo" if demo else "local"}
    folder.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=folder.parent, prefix=".docmarshal-setup-") as tmp:
        staged = Path(tmp)
        for key, name in FOLDERS.items():
            (staged / name).mkdir()
            profile[key] = str(folder / name)
        profile.update(fleet_database=str(folder / "fleet.db"), manual_assets_registry=str(folder / "manual_assets.json"),
                       fleet_workbook=str(imports.get("Fleet") or folder / "Fleet.xlsx"))
        db = staged / "fleet.db"
        database.ensure_management_schema(db)
        for name, load in (("Fleet", lambda src, dest: database.merge_fleet_workbook(src, dest, profile=profile)),
                           ("Tools", tools_database.import_tools_workbook), ("Employees", training.import_employee_roster),
                           ("Courses", training.import_training_catalog)):
            if imports.get(name):
                load(imports[name], db)
        if demo:
            _demo_pdfs(staged, db)
        checks = dict(profile, **{k: str(staged / v) for k, v in FOLDERS.items()},
                      fleet_database=str(db), manual_assets_registry=str(staged / "manual_assets.json"))
        errors = check_settings_paths(checks)
        if errors:
            raise ValueError("\n".join(f"{k} — {v}" for k, v in errors.items()))
        # On Windows rename refuses an existing destination. Move one complete tree.
        staged.rename(folder)
    save_user_settings(config_path, profile, {})
    return config_path


def _demo_pdfs(folder, db):
    day = date.today()
    due = day + timedelta(days=14)
    tools_database.add_tool_certification(db, tools_database.list_tools(db)[0]["id"], {
        "certificate_type": "Calibration", "performed_date": str(day - timedelta(days=351)),
        "due_date": str(due), "result": "pass"})
    for unit in ("91", "92"):
        (folder / "Fleet" / f"Unit_{unit}" / "001_Annual_DOT").mkdir(parents=True)
    def document(target, title, fields):
        with fitz.open() as doc:
            page = doc.new_page(width=560, height=720)
            ink = (.07, .16, .26)
            teal = (.04, .42, .47)
            def line(x, y, text, size, color=ink, bold=False):
                page.insert_text((x, y), text, fontsize=size, fontname="hebo" if bold else "helv", color=color)
            line(40, 50, "NORTHSTAR FLEET    /    SAMPLE", 13, teal, True)
            line(40, 104, title, 28, ink, True)
            page.draw_line((40, 128), (520, 128), color=teal, width=3)
            for i, (label, value) in enumerate(fields):
                y = 196 + i*64
                if i == len(fields)-1:
                    page.draw_rect((37, y-30, 523, y+16), color=None, fill=(1, .92, .67))
                line(46, y, label, 18)
                line(300, y, value, 18, ink, True)
                page.draw_line((40, y+23), (520, y+23), color=(.8, .86, .9))
            line(43, 564, "M. Rivera", 20)
            line(43, 598, "DEMONSTRATION COPY", 11, teal, True)
            doc.save(target)
    incoming = folder / "Incoming"
    document(incoming / "Inspection-91.pdf", "Annual vehicle inspection", [
        ("Unit No.", "91"), ("Vehicle", "2021 Ford F-350"), ("Print date", day.strftime("%m/%d/%Y")),
        ("Inspection date", (day - timedelta(days=2)).strftime("%m/%d/%Y"))])
    document(incoming / "Work order.pdf", "Repair order", [
        ("Unit No.", "92"), ("Service date", "11/02/2025"), ("Invoice date", "11/04/2025")])
    document(incoming / "Training.pdf", "Training attendance record", [
        ("Class/Event Name", "Fall Protection"), ("Instructor", "M. Rivera"), ("Attendee", "Jordan Lee"),
        ("Date/Time", day.strftime("%m/%d/%Y"))])
    document(folder / "Fleet/Unit_92/001_Annual_DOT/92_DOT_10-12-2025.pdf", "Annual vehicle inspection",
             [("Unit No.", "92"), ("Inspection date", "10/12/2025")])


def demo_workspace(base):
    folder = Path(base)
    values = preferences({}, fresh=True)
    values.update(organization="Northstar Fleet", training_location="Main shop", automatic_backup=False)
    return create_workspace(folder / "config.json", folder / "Practice", values,
                            templates(folder / "Examples", sample=True), demo=True)


class SetupWizard:
    steps = ("Welcome", "Organization", "Storage", "Workspace", "Import", "Verify")

    def __init__(self, root, config_path):
        self.result = None
        self.config = Path(config_path)
        self.window = win = tk.Toplevel(root)
        win.title("Welcome to DocMarshal")
        win.geometry("690x510")
        win.minsize(640, 480)
        win.configure(bg=COLORS["window"])
        win.protocol("WM_DELETE_WINDOW", win.destroy)
        style = ttk.Style(win)
        style.configure("Setup.TButton", padding=(14, 7))
        self.heading = tk.Label(win, bg=COLORS["navigation"], fg=COLORS["cyan"],
                                font=("Segoe UI", 10, "bold"), anchor="w", padx=28, pady=16)
        self.heading.pack(fill="x")
        self.title = tk.Label(win, bg=COLORS["window"], fg=COLORS["text"], font=("Segoe UI", 20, "bold"))
        self.title.pack(anchor="w", padx=26, pady=(16, 12))
        controls = tk.Frame(win, bg=COLORS["window"])
        controls.pack(side="bottom", fill="x", padx=28, pady=20)
        self.back = ttk.Button(controls, text="Back", command=lambda: self.show(self.step-1), style="Setup.TButton")
        self.back.pack(side="left")
        self.next = ttk.Button(controls, command=self.advance, style="Setup.TButton")
        self.next.pack(side="right")
        self.frames = []
        self.values = preferences({}, fresh=True)
        self.vars = {}
        self.imports = {}
        for name in self.steps:
            frame = ttk.Frame(win, padding=(22, 18))
            self.frames.append(frame)
            if name in ("Organization", "Workspace"):
                preference_fields(frame, name, self.values, self.vars)
            elif name == "Welcome":
                ttk.Label(frame, text="Review a PDF, verify its destination and file a copy.\nManage fleet records, tool calibration and employee training in one place.",
                          wraplength=510, font=("Segoe UI", 12)).pack(anchor="w", pady=12)
                ttk.Button(frame, text="Try demo with fictional records", command=self.demo, style="Setup.TButton").pack(anchor="w", pady=10)
                ttk.Label(frame, text="The demo uses temporary folders. Changes disappear when you exit.").pack(anchor="w")
            elif name == "Storage":
                self.folder = tk.StringVar(win, value=str(Path.home() / "Documents" / "DocMarshal Records"))
                ttk.Label(frame, text="Choose a new folder on a local drive. We'll create the database,\nIncoming, Review, archives and three binder folders inside.").pack(anchor="w")
                ttk.Entry(frame, textvariable=self.folder).pack(fill="x", pady=12)
                ttk.Button(frame, text="Choose parent folder…", command=self.browse).pack(anchor="w")
            elif name == "Import":
                for i, label in enumerate(SHEETS):
                    var = self.imports[label] = tk.StringVar(win)
                    ttk.Label(frame, text=label).grid(row=i, column=0, sticky="w")
                    ttk.Entry(frame, textvariable=var, width=40).grid(row=i, column=1, padx=10, pady=6, sticky="ew")
                    ttk.Button(frame, text="Browse…", command=lambda v=var: self.pick(v)).grid(row=i, column=2)
                frame.columnconfigure(1, weight=1)
                ttk.Label(frame, text="Leave any field empty to start fresh. The original workbooks stay unchanged.").grid(
                    row=5, columnspan=3, sticky="w", pady=12)
            elif name == "Verify":
                self.summary = ttk.Label(frame, wraplength=530, justify="left")
                self.summary.pack(anchor="w")
        self.show(0)

    def browse(self):
        path = filedialog.askdirectory(parent=self.window)
        if path:
            self.folder.set(str(Path(path) / "DocMarshal Records"))

    def pick(self, var):
        path = filedialog.askopenfilename(parent=self.window, filetypes=[("Excel workbook", "*.xlsx")])
        if path:
            var.set(path)

    def demo(self):
        self.result = "demo"
        self.window.destroy()

    def show(self, step):
        for frame in self.frames:
            frame.pack_forget()
        self.step = step
        self.heading.configure(text=f"DocMarshal     /     {step+1} of {len(self.steps)}     /     {self.steps[step]}")
        self.title.configure(text=("Let's get started", "Name your groups", "Choose your storage",
                                   "Set up your workspace", "Import optional workbooks", "Review your setup")[step])
        self.frames[step].pack(fill="both", expand=True, padx=28)
        self.back.configure(state="normal" if step else "disabled")
        self.next.configure(text=("Create workspace" if step == 5 else "Set up DocMarshal" if not step else "Continue"))
        if step == 5:
            info = "\n".join(f"{name}    ·    {'Available' if ok else 'Optional software missing'}"
                             for name, ok in integrations().items())
            self.summary.configure(text=f"{self.folder.get()}\n{sum(bool(v.get()) for v in self.imports.values())} workbooks selected\n\n{info}"
                                  "\n\nFolder permissions and workbook formats are checked before saving. "
                                  "Select a device in Settings to use scanning.")

    def advance(self):
        try:
            prefs = preferences({"preferences": dict(self.values, **{k: v.get() for k, v in self.vars.items()})})
            path = Path(self.folder.get())
            if self.step == 2 and (not path.is_absolute() or path.exists()):
                raise ValueError("Choose a new folder with an absolute path.")
            if self.step < 5:
                self.show(self.step+1)
                return
            self.result = create_workspace(self.config, path, prefs, {k: v.get() for k, v in self.imports.items()})
        except Exception as error:
            messagebox.showerror("Check setup", str(error), parent=self.window)
            return
        self.window.destroy()
