"""Work lists for the dashboard. Only approved documents supply expiration dates."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
import tkinter as tk
from tkinter import ttk

from .database import list_unit_records
from .gui_model import record_key
from .tools_database import list_tools, certification_histories
from .tool_calibration import history_status
from .training import list_employees, employee_training_summaries
from .experience import sortable

LABELS = {"active": "Review queue", "dot": "DOT inspections", "INS": "Insurance",
          "REG": "Registration", "tools": "Calibration", "training": "Training gaps",
          "approved": "Recent filings", "backup": "State backups"}


def parse_date(value):
    for pattern in ("%Y-%m-%d", "%m/%d/%Y", "%m-%d-%Y", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(str(value), pattern).date()
        except (ValueError, TypeError):
            continue


def workload(db, results, prefs, today=None):
    today = today or date.today()
    sections = {key: [] for key in LABELS}
    latest = {}
    for item in results:
        kind, status = item.get("document_type"), item.get("status")
        label = Path(item.get("source_file") or "").name
        if status in {"ready_for_review", "needs_review", "failed"}:
            name = {"DOT": "DOT inspection", "RP": "Repair or maintenance", "INS": "Insurance", "REG": "Registration",
                    "CAL": "Calibration", "TRAINING": "Training attendance"}.get(kind, kind or "Unclassified")
            state = {"ready_for_review": "Ready to file", "needs_review": "Needs review", "failed": "Failed"}[status]
            sections["active"].append((label, name, state, record_key(item)))
        if status != "approved":
            continue
        stamp = str(item.get("approved_at_utc") or "")
        sections["approved"].append((item.get("proposed_filename") or label, kind or "Document", stamp[:10], record_key(item)))
        if kind in ("INS", "REG") and item.get("unit"):
            key = (kind, str(item["unit"]))
            if key not in latest or latest[key][0] <= stamp:
                latest[key] = (stamp, item)
    sections["approved"] = sorted(sections["approved"], key=lambda row: row[2], reverse=True)[:20]

    def add_date(section, unit, value, target):
        due = parse_date(value)
        if due and due > today + timedelta(days=30):
            return
        status = "Missing date" if not due else "Overdue" if due < today else "Today" if due == today else "Due soon"
        sections[section].append(("Unit " + str(unit), str(due) if due else "Verify date", status, target))

    if prefs["fleet_enabled"]:
        for asset in list_unit_records(db):
            add_date("dot", asset["display_unit"], asset.get("next_dot"), asset["id"])
        for (kind, unit), (_, item) in latest.items():
            add_date(kind, unit, item.get("controlling_date"), record_key(item))
        for key in ("INS", "REG", "dot"):
            sections[key].sort(key=lambda row: row[1])
    if prefs["tools_enabled"]:
        histories = certification_histories(db)
        for tool in list_tools(db):
            if not tool["active"]:
                continue
            history = histories.get(tool["id"], [])
            status = history_status(history, required=tool["calibration_required"])
            if status.code not in {"current", "exempt"}:
                sections["tools"].append((tool["display_tool_id"], tool["description"], status.label, tool["id"]))
    if prefs["training_enabled"]:
        employees = list_employees(db)
        summaries = employee_training_summaries(db, employees, as_of=today)
        for person in employees:
            s = summaries[person["id"]]
            if s["expired"] + s["due_soon"] + s["not_started"]:
                sections["training"].append((person["display_name"], f"{s['expired']} expired, {s['due_soon']} due soon",
                                              f"{s['not_started']} not started", person["id"]))
    return sections


class Dashboard:
    def _build_dashboard(self):
        page = self.dashboard_tab
        self.dashboard_rows = {}
        self.dashboard_section = "active"
        self.dashboard_tiles = {}
        self.dashboard_values = {}
        title = ttk.Frame(page, padding=(16, 12))
        title.pack(fill="x")
        ttk.Label(title, text=self.prefs["organization"] or "Workspace overview",
                  font=("Segoe UI", 16, "bold")).pack(side="left")
        ttk.Button(title, text="Refresh", style="PolishSecondary.TButton",
                   command=self._refresh_dashboard).pack(side="right")
        ttk.Label(title, text="Due within 30 days, overdue or missing dates",
                  foreground=self.theme["secondary"]).pack(side="right", padx=18)
        tiles = ttk.Frame(page)
        tiles.pack(fill="x", padx=10)
        for key, label in LABELS.items():
            if ((key in ("INS", "REG", "dot") and not self.prefs["fleet_enabled"])
                    or (key == "training" and not self.prefs["training_enabled"])
                    or (key == "tools" and not self.prefs["tools_enabled"])):
                continue
            i = len(self.dashboard_tiles)
            tiles.columnconfigure(i%4, weight=1, uniform="cards")
            card = tk.Frame(tiles, bg=self.theme["raised"], highlightthickness=1,
                            highlightbackground=self.theme["border"])
            card.grid(row=i//4, column=i%4, sticky="nsew", padx=5, pady=4)
            tile = ttk.Button(card, text=label, style="Metric.TButton", width=12, takefocus=True,
                              command=lambda name=key: self._choose_section(name))
            tile.pack(fill="x")
            value = tk.Label(card, anchor="w", text="…", bg=self.theme["raised"],
                             fg=self.theme["text"], padx=15, cursor="hand2",
                             font=("Segoe UI", 16 if key != "backup" else 12, "bold"))
            value.pack(fill="both", expand=True, pady=(0, 6))
            value.bind("<Button-1>", lambda _, w=tile: w.invoke())
            self.dashboard_tiles[key] = tile
            self.dashboard_values[key] = value
        panel = ttk.Frame(page, padding=12, style="GlassContent.TFrame")
        panel.pack(fill="both", expand=True, padx=15, pady=10)
        self.dashboard_heading = ttk.Label(panel, style="PaneTitle.TLabel")
        self.dashboard_heading.pack(anchor="w", pady=(0, 10))
        self.dashboard_note = ttk.Label(panel, style="Glass.TLabel", foreground=self.theme["secondary"])
        self.dashboard_note.pack(side="bottom", anchor="w", pady=(10, 0))
        table = self.dashboard_table = ttk.Treeview(panel, show="headings", columns=("name", "detail", "status"),
                                                    height=5, selectmode="browse", style="Modern.Treeview")
        scroll = ttk.Scrollbar(panel, command=table.yview, style="Thin.Vertical.TScrollbar")
        scroll.pack(side="right", fill="y")
        table.configure(yscrollcommand=scroll.set)
        table.pack(fill="both", expand=True)
        for key, text, width in (("name","Record",320), ("detail","Details",260), ("status","Status or date",180)):
            table.heading(key, text=text, anchor="w")
            table.column(key, width=width)
        sortable(table)
        for tag, color in (("alert","danger"), ("review","warning"), ("ok","teal")):
            table.tag_configure(tag, foreground=self.theme[color])
        table.bind("<Return>", self._open_work)
        table.bind("<Double-1>", self._open_work)

    def _refresh_dashboard(self):
        if not hasattr(self, "dashboard_tiles"):
            return
        self.dashboard_heading.configure(text="Checking your records…")
        records = list(self.model.results)
        def collect():
            data = workload(self.database, records, self.prefs)
            data["backup"] = self._backup_rows()
            return data
        def ready(data):
            self.dashboard_rows = data
            for key, tile in self.dashboard_tiles.items():
                count = len(data[key])
                value = str(count)
                if key == "backup":
                    value = data[key][0][0][:10] if count else "No snapshot"
                color = "text"
                if count:
                    color = "teal" if key in ("approved", "backup") else "cyan" if key == "active" else "warning"
                self.dashboard_values[key].configure(text=value, fg=self.theme[color])
            self._choose_section(self.dashboard_section)
        self._read_async("dashboard", collect, ready, lambda e: self.dashboard_heading.configure(
            text=f"Dashboard unavailable — {e}"))

    def _choose_section(self, key):
        self.dashboard_section = key
        for name, tile in self.dashboard_tiles.items():
            tile.configure(style="ActiveMetric.TButton" if name == key else "Metric.TButton")
            bg = self.theme["selected" if name == key else "raised"]
            self.dashboard_values[name].configure(bg=bg)
            tile.master.configure(bg=bg, highlightbackground=self.theme["cyan" if name == key else "border"])
        table = self.dashboard_table
        table.delete(*table.get_children())
        rows = self.dashboard_rows.get(key, [])
        self.dashboard_heading.configure(text=LABELS[key] + ("   ·   Select a row and press Enter to open" if rows else "   ·   No matching records"))
        for i, row in enumerate(rows):
            status = row[2].lower()
            tag = "alert" if status in ("expired", "failed", "overdue") else "review" if key not in ("backup","approved") and status != "ready to file" else "ok"
            table.insert("", "end", iid=str(i), values=row[:3], tags=(tag,))
        notes = {"active":"Refresh Incoming in Sort to check for new files.",
                 "dot":"Based on Next DOT in Fleet Assets. Missing dates need review.",
                 "training":"One row per employee with outstanding or upcoming requirements.",
                 "approved":"Up to 20 recent approvals from the review session. Dates are UTC.",
                 "backup":"State only. Back up your binder and archive PDFs separately.",
                 "tools":"Active tools with a calibration due, missing evidence or unresolved results."}
        self.dashboard_note.configure(text=notes.get(key, "Latest approved expiration per unit in this session. Units with no recorded policy are outside this count."))

    def _open_work(self, event=None):
        selected = self.dashboard_table.selection()
        if not selected:
            return
        section = self.dashboard_section
        target = self.dashboard_rows[section][int(selected[0])][3]
        if section == "backup":
            self._maintenance()
        elif section in ("dot", "tools", "training"):
            if section == "training":
                self.training_filter = None
                self.training_search_var.set("")
                self.navigation.select(self.training_tab)
                self._refresh_training_employees()
                table, row = self.training_employee_table, f"employee-{target}"
            else:
                tools = section == "tools"
                kind = "tool" if tools else "asset"
                if not self._confirm_editor_change(kind):
                    return
                if tools:
                    self._tool_baseline = None
                else:
                    self._asset_baseline = None
                (self.tools_search_var if tools else self.database_search_var).set("")
                self.navigation.select(self.database_tab)
                self._show_database_view("tools" if tools else "fleet")
                table, row = (self.tools_table if tools else self.database_table), f"{kind}-{target}"
            def select_target():
                if table.exists(row):
                    table.selection_set(row)
                    table.see(row)
                    table.focus(row)
                    table.focus_set()
            self.root.after_idle(select_target)
        else:
            self.navigation.select(self.sort_tab)
            self.sort_search_var.set("")
            self.filter_var.set("Active" if section == "active" else "Approved")
            self._refresh_table()
            for row, key in self.row_sources.items():
                if key == target:
                    self.table.selection_set(row)
                    self.table.see(row)
                    self.table.focus(row)
                    self.table.focus_set()
                    break
