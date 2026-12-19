"""Portable preferences, independent of storage paths and stable database keys."""
from __future__ import annotations

import json
from pathlib import Path
import tkinter as tk
from tkinter import ttk, messagebox

from .assets import ASSET_OWNERS, LEGACY_OWNERS
from .scanner import DEFAULT_SCANNER_DEVICE

PAGES = {
    "Organization": [
        ("organization", "Organization name", ""),
        ("primary_label", "Primary ownership group", "Company"),
        ("secondary_label", "Secondary ownership group", "Other"),
        ("training_location", "Training location", ""),
        ("attendance_location", "Attendance location (optional)", ""),
    ],
    "Workspace": [
        ("startup", "Open on launch", ("Sort", "Dashboard")),
        ("appearance", "Appearance", ("Dark", "Light", "System")),
        ("fleet_enabled", "Fleet records", True),
        ("tools_enabled", "Tools and calibration", True),
        ("training_enabled", "Training", True),
        ("scan_enabled", "Scanner controls", True),
    ],
    "Scanner": [
        ("scanner_device", "Scanner name in NAPS2", ""),
        ("scanner_driver", "Driver", ("twain", "wia")),
        ("scanner_source", "Paper source", ("duplex", "feeder", "glass")),
        ("scanner_dpi", "Resolution (DPI)", ("300", "200", "400", "600")),
        ("scanner_color", "Color", ("color", "gray", "bw")),
    ],
    "Backups": [
        ("automatic_backup", "Daily backup on startup", False),
        ("retention_days", "Keep snapshots for (days)", ("30", "7", "14", "60", "90", "180", "365")),
        ("backup_root", "State backup folder (optional)", ""),
    ],
}


def preferences(config, *, fresh=False):
    values = {key: choices[0] if isinstance(choices, tuple) else choices
              for fields in PAGES.values() for key, _, choices in fields}
    if not fresh and "preferences" not in config:
        values.update(scanner_device=DEFAULT_SCANNER_DEVICE, scanner_dpi="600")
    if fresh:
        values.update(automatic_backup=True, scan_enabled=False)
    values.update(config.get("preferences", {}))
    for fields in PAGES.values():
        for key, label, choices in fields:
            value = values[key]
            if isinstance(choices, tuple):
                if value not in choices:
                    raise ValueError(f"Choose a valid value for {label}.")
            elif isinstance(choices, bool):
                if type(value) is not bool:
                    raise ValueError(f"Invalid preference for {label}.")
            else:
                if not isinstance(value, str) or len(value) > (1000 if key == "backup_root" else 160):
                    raise ValueError(f"Check {label}.")
                values[key] = value.strip()
    if not (values["fleet_enabled"] or values["tools_enabled"]):
        raise ValueError("Enable Fleet or Tools for the database and binder.")
    if values["backup_root"] and not Path(values["backup_root"]).is_absolute():
        raise ValueError("Choose an absolute backup folder.")
    labels = [values["primary_label"], values["secondary_label"]]
    if labels[0].casefold() == labels[1].casefold():
        raise ValueError("Use different names for the two ownership groups.")
    for i, label in enumerate(labels):
        if not label or len(label) > 40 or label.startswith(("=", "+", "-", "@")) or label.casefold() in (
                ASSET_OWNERS[1-i].casefold(), LEGACY_OWNERS[1-i].casefold()):
            raise ValueError("Choose a distinct ownership name of 1 to 40 characters.")
    return values


def read_profile(config_path):
    path = Path(config_path)
    config = json.loads(path.read_text(encoding="utf-8-sig"))
    local = path.with_name("docmarshal.local.json")
    if local.is_file():
        private = json.loads(local.read_text(encoding="utf-8-sig"))
        private.pop("employee_aliases", None)
        config.setdefault("preferences", private)
    config["preferences"] = preferences(config)
    return config


def owner_labels(profile):
    prefs = preferences(profile)
    return prefs["primary_label"], prefs["secondary_label"]


def owner_label(profile, key):
    for name, old, label in zip(ASSET_OWNERS, LEGACY_OWNERS, owner_labels(profile)):
        if key in (name, old):
            return label
    return key or ""


def owner_key(profile, label, existing=None):
    if existing and owner_label(profile, existing) == label:
        return existing
    for name, value in zip(ASSET_OWNERS, owner_labels(profile)):
        if label.casefold() == value.casefold():
            return name
    return label


def training_site(config, attendance=False):
    prefs = preferences(config)
    return (prefs["attendance_location"] if attendance else "") or prefs["training_location"]


def devices(driver):
    import subprocess
    from .scanner import find_naps2_console
    result = subprocess.run([str(find_naps2_console()), "--listdevices", "--driver", driver],
                            capture_output=True, text=True, timeout=15, check=True,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def preference_fields(parent, page, values, variables):
    from tkinter import filedialog
    parent.columnconfigure(1, weight=1)
    for row, (key, label, choices) in enumerate(PAGES[page]):
        var = (tk.BooleanVar if isinstance(choices, bool) else tk.StringVar)(parent, value=values[key])
        variables[key] = var
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", padx=(0, 14), pady=6)
        if isinstance(choices, bool):
            field = ttk.Checkbutton(parent, variable=var, text="Enabled")
        elif isinstance(choices, tuple):
            field = ttk.Combobox(parent, textvariable=var, values=choices, state="readonly", width=18)
        elif key == "scanner_device":
            field = ttk.Combobox(parent, textvariable=var, width=22)
            def detect(box=field):
                try:
                    found = devices(variables["scanner_driver"].get())
                    box.configure(values=found)
                    if found:
                        box.focus_set()
                        box.event_generate("<Down>")
                    else:
                        messagebox.showinfo("Scanner", "No devices found. Check the driver or enter the name.", parent=parent)
                except Exception as exc:
                    messagebox.showerror("Scanner unavailable", str(exc), parent=parent)
            ttk.Button(parent, text="Detect", command=detect).grid(row=row, column=2, padx=(6, 0))
        else:
            field = ttk.Entry(parent, textvariable=var, width=24)
            if key == "backup_root":
                def choose(v=var):
                    folder = filedialog.askdirectory(parent=parent, title="State backup folder")
                    if folder:
                        v.set(folder)
                ttk.Button(parent, text="Browse", command=choose).grid(row=row, column=2)
        field.grid(row=row, column=1, sticky="ew", pady=5)
    if page == "Backups":
        ttk.Label(parent, wraplength=480, text="Snapshots contain local state. Back up binder PDFs and archives separately. "
                  "With no folder selected, snapshots go beside your configuration.").grid(row=5, columnspan=3, sticky="w", pady=12)

def local_employee_aliases(config_path):
    """Private roster exceptions never travel with public builds or saved preferences."""
    if not config_path:
        return {}
    local = Path(config_path).with_name("docmarshal.local.json")
    if not local.is_file():
        return {}
    aliases = json.loads(local.read_text(encoding="utf-8-sig")).get("employee_aliases", {})
    if not isinstance(aliases, dict) or any(not isinstance(value, str) for value in aliases.values()):
        raise ValueError("Check the private employee aliases for this workspace.")
    return aliases
