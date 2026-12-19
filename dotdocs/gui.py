from __future__ import annotations

import json
import os
import queue
import threading
import ctypes
from ctypes import wintypes
import base64
from datetime import date, datetime, timezone
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
import webbrowser

from .experience import DesktopExperience
from .dashboard import Dashboard
from .maintenance import Maintenance
from .ui import use_light
from .preferences import (preferences, owner_labels, owner_label, owner_key, training_site, read_profile,
                          preference_fields, PAGES)
from .assets import AssetValidationError, register_manual_asset
from .binder import (
    BINDER_SECTIONS,
    TOOL_BINDER_SECTIONS,
    advance_binder_position,
    list_binder_documents,
    list_binders,
    list_tool_binders,
    render_binder_page,
    render_pdf_page,
)
from .database import (
    EDITABLE_UNIT_FIELDS,
    add_custom_field,
    export_fleet_workbook,
    list_custom_fields,
    list_unit_records,
    get_unit_record,
    merge_fleet_workbook,
    update_unit_record,
)
from concurrent.futures import ThreadPoolExecutor
from .gui_model import ARCHIVED, ReviewModel, record_key
from .sort_workspace import SortWorkspace
from .document_import import (
    find_tesseract,
    import_pdf_documents,
    ocr_candidate_paths,
    run_pdf_ocr,
)
from .intake_index import source_snapshot_matches
from .naming import DOCUMENT_TYPE_CHOICES
from .processor import ANALYSIS_VERSION, analyze_pdf, source_fingerprint
from .printing import PrintLaunchError, launch_pdf_print_dialog
from .scanner import SCAN_MODE_BLANK_SEPARATORS, SCAN_MODE_COMBINED, ScannerError, scan_to_incoming
from .settings import SETTING_DEFINITIONS, check_settings_paths, save_user_settings
from .tool_calibration import history_status
from .database import ensure_management_schema
from .tools_database import (
    add_tool_certification,
    certification_histories,
    create_tool,
    ensure_tools_schema,
    export_tools_workbook,
    get_tool,
    import_tools_workbook,
    list_tool_certifications,
    list_tools,
    update_tool,
)
from .training import (
    add_training_completion,
    archive_employee,
    create_employee,
    employee_training_summaries,
    ensure_training_schema,
    export_training_gap_report,
    get_employee_training,
    import_employee_roster,
    import_training_catalog,
    import_training_history,
    list_employees,
    list_training_courses,
    preview_training_history,
    reactivate_employee,
    record_training_document,
    set_employee_training_requirement,
    validate_course_url,
)
from .ui import DARK_THEME as _DEFAULT_THEME, UI_TOKENS, resolve_theme, resolve_ui_tokens
from .ui_layout import (
    _rounded_rectangle,
    button_role_visuals,
    RoundedSurface,
    build_application_ui,
    install_rounded_ttk_elements,
)
from .review import (
    record_training_approval,
    NON_DOT_DOCUMENT_TYPES,
    ApprovalError,
    ReviewValidationError,
    apply_correction,
    approve_document,
    load_review_session,
    mark_duplicate_document,
    mark_not_dot_document,
    record_correction,
    restore_archived_document,
    save_review_session,
)


APP_NAME = "DocMarshal"
ASSET_DIR = Path(__file__).resolve().parents[1] / "assets"
APP_ICON_PATH = ASSET_DIR / "docmarshal.ico"
APP_ICON_PNG_PATH = ASSET_DIR / "docmarshal-icon.png"
DEFAULT_DOWNLOADS_DIR = Path.home() / "Downloads"

DOCUMENT_TYPE_LABELS = {
    "DOT": "DOT Inspection",
    "RP": "Repair / Maintenance",
    "REG": "Registration",
    "TITLE": "Title",
    "CERTORIGIN": "Certificate of Origin",
    "CAB": "CAB Card",
    "INS": "Insurance",
    "MISC": "Misc",
    "CAL": "Calibration / Certification",
    "TRAINING": "Training Record",
}

DISPLAY_ACRONYMS = {"DOT", "PDF", "VIN", "OCR", "ID", "RP", "REG", "INS", "MISC", "CAL"}


def next_active_source(
    prior_order: tuple[str, ...],
    completed_source: str,
    remaining_order: tuple[str, ...],
) -> str | None:
    if not remaining_order:
        return None
    if completed_source not in prior_order:
        return remaining_order[0]
    completed_index = prior_order.index(completed_source)
    candidates = prior_order[completed_index + 1 :] + prior_order[:completed_index]
    remaining = set(remaining_order)
    return next((source for source in candidates if source in remaining), remaining_order[0])


def approved_record_path(result: dict) -> Path | None:
    if "approved_archived_file" in result and result.get("approved_archived_file"):
        archive = Path(result["approved_archived_file"])
        return archive if archive.is_file() else None
    source_value = result.get("source_file")
    source = Path(source_value) if source_value else None
    return source if source is not None and source.is_file() else None


def approved_record_file_exists(result: dict) -> bool:
    return approved_record_path(result) is not None


class DotReviewApp(SortWorkspace, DesktopExperience, Dashboard, Maintenance):
    def __init__(self, root: tk.Tk, config: dict, config_path: str | Path | None = None):
        self.root = root
        self.config = config
        self.prefs = preferences(config)
        self._pending_preferences = self.prefs.copy()
        self.config_path = Path(config_path) if config_path is not None else None
        self.incoming = Path(config["scan_incoming"])
        self.processed = Path(config["scan_processed"])
        self.approved = Path(config["scan_approved"])
        self.exceptions = Path(config["scan_exceptions"])
        self.review_folder = Path(config["scan_review"])
        self.database = Path(config["fleet_database"])
        self.manual_assets_registry = Path(
            config.get("manual_assets_registry", self.database.parent / "manual_assets.json")
        )
        self.unit_root = Path(config["unit_folders_root"])
        self.farm_unit_root = Path(config["farm_asset_folders_root"])
        self.tool_root = Path(config.get("tool_folders_root") or self.unit_root.parent / "Tools")
        config.setdefault("tool_folders_root", str(self.tool_root))
        ensure_management_schema(self.database)
        self.session_path = self.review_folder / "active_review.json"
        self.layout_path = self.review_folder / "window_layout.json"
        self._sash_positions = None
        try:
            saved = json.loads(self.layout_path.read_text(encoding="utf-8"))
            if isinstance(saved, list) and len(saved) == 2 and all(type(v) is int for v in saved):
                self._sash_positions = tuple(saved)
        except (OSError, ValueError):
            pass
        self.audit_path = self.review_folder / "audit.jsonl"
        self.preview_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="Preview")
        self._jobs = ThreadPoolExecutor(max_workers=2, thread_name_prefix="DocMarshal")
        self._pending_reads = {}
        self.preview_job = None
        self._session_dirty = False
        self.events: queue.Queue = queue.Queue()
        self.row_sources: dict[str, str] = {}
        self.scanning = False
        self.scanner_running = False
        self.ocr_running = False
        self.bulk_action_running = False
        self.session_load_error = None

        initial_results = []
        if self.session_path.exists():
            try:
                initial_results = load_review_session(self.session_path)
            except Exception as error:
                self.session_load_error = str(error)
                initial_results = []
        for item in initial_results:
            if item.get("status") == "ready_for_review" and item.get("document_type") != "TRAINING" and (
                item.get("analysis_version") != ANALYSIS_VERSION or not item.get("source_sha256")
            ):
                item.update(status="needs_review", reasons=["REFRESH_INCOMING_TO_VERIFY"],
                            proposed_filename=None, proposed_destination=None)
        self.model = ReviewModel(initial_results)

        self.theme = resolve_theme(config)
        self.root.title(APP_NAME)
        width = max(920, min(1600, root.winfo_screenwidth() - 48))
        height = max(600, min(980, root.winfo_screenheight() - 105))
        root.geometry(f"{width}x{height}")
        root.minsize(920, 600)
        self._tool_baseline = None
        self._asset_baseline = None
        self._editing_asset = None
        self._drafts = {}
        self._loading = False
        self._edited = False
        self._loaded_result = None
        self._target_valid = False
        self._primary_mode = "file"
        self._resize_timer = self._search_timer = self._edit_timer = None
        self.root.configure(background=self.theme["window"])
        self._apply_app_icon()
        self._build_ui()
        self._install_experience()
        self._install_support()
        self._apply_dark_title_bar()
        self._bind_keyboard_shortcuts()
        if self.prefs["startup"] == "Dashboard":
            self.navigation.select(self.dashboard_tab)
        self._refresh()
        self._poll_timer = self.root.after(100, self._poll_events)
        self.root.protocol("WM_DELETE_WINDOW", self._on_window_close)
        if self.session_load_error:
            self.root.after(0, self._show_session_error)

    def _recover_session(self):
        from shutil import copyfileobj
        chosen = filedialog.askopenfilename(parent=self.root, initialdir=self.review_folder,
                                             title="Choose a saved review", filetypes=[("Review snapshots", "*.json")])
        if not chosen or not self.session_load_error:
            return
        try:
            recovered = ReviewModel(load_review_session(chosen))
            if not messagebox.askyesno("Restore review", f"Restore {len(recovered.results)} records? The damaged file will be preserved."):
                return
            backup = self.session_path.with_suffix(f".{datetime.now():%Y%m%d-%H%M%S-%f}.damaged")
            with self.session_path.open("rb") as original, backup.open("xb") as saved:
                copyfileobj(original, saved)
            save_review_session(self.session_path, recovered.results)
        except Exception as error:
            messagebox.showerror("Recovery failed", str(error))
            return
        self.session_load_error = None
        self.model = recovered
        self.recover_button.pack_forget()
        self._refresh()
        self.scan_incoming()

    def _show_session_error(self) -> None:
        messagebox.showerror(
            "Review session could not be loaded",
            "The active review session is damaged or unreadable. Scanning is disabled so it is not overwritten.\n\n"
            f"File: {self.session_path}\n\nError: {self.session_load_error}\n\nChoose Recover session to load a saved snapshot.",
        )
        self.status_var.set("Scanning disabled: active review session could not be loaded.")

    def _on_window_close(self) -> None:
        """Persist sash positions and close the window cleanly."""
        if self._busy():
            self.status_var.set("Wait for the current file operation to finish before closing.")
            return
        if not self._confirm_editor_change("tool") or not self._confirm_editor_change("asset"):
            return
        if (self._edited or self._drafts) and not messagebox.askyesno(
            "Unsaved review edits", "Discard unsaved field changes and close? Saved corrections will be kept.", parent=self.root
        ):
            return
        if getattr(self, "_pending_preferences", None) != getattr(self, "prefs", None) and not getattr(self, "_preferences_saved", False):
            if not messagebox.askyesno("Workspace preferences", "Discard the preferences you have not saved?", parent=self.root):
                return
        if self._session_dirty and not self._save_state():
            return
        for token in (self._search_timer, self._edit_timer, self._resize_timer):
            if token:
                self.root.after_cancel(token)
        self._jobs.shutdown(wait=False, cancel_futures=True)
        self.preview_pool.shutdown(wait=False, cancel_futures=True)
        self._persist_sash_positions()
        if hasattr(self, "_poll_timer"):
            self.root.after_cancel(self._poll_timer)
        self.root.destroy()

    def _save_state(self, *, filed=False):
        if getattr(self, "session_load_error", None):
            return False
        try:
            save_review_session(self.session_path, self.model.results)
        except Exception as error:
            self._session_dirty = True
            detail = "Filing succeeded. Do not file this document again. " if filed else ""
            self.status_var.set(detail + "Session save failed. Closing will retry.")
            messagebox.showwarning("Session save failed", detail + f"Check the Review folder. Closing will retry.\n\n{error}")
            return False
        self._session_dirty = False
        return True

    def _busy(self):
        return any(getattr(self, key, False) for key in (
            "scanning", "scanner_running", "ocr_running", "bulk_action_running", "importing", "_approving", "job_running"
        ))

    @staticmethod
    def _scroll_canvas_with_mouse_wheel(canvas: tk.Canvas, event) -> str:
        if getattr(event, "num", None) == 4 or getattr(event, "delta", 0) > 0:
            direction = -1
        elif getattr(event, "num", None) == 5 or getattr(event, "delta", 0) < 0:
            direction = 1
        else:
            return "break"
        canvas.yview_scroll(direction, "units")
        return "break"

    def _bind_canvas_mouse_wheel(self, canvas: tk.Canvas) -> None:
        callback = lambda event: self._scroll_canvas_with_mouse_wheel(canvas, event)
        canvas.bind("<MouseWheel>", callback)
        canvas.bind("<Button-4>", callback)
        canvas.bind("<Button-5>", callback)

    def _bind_listbox_mouse_wheel(self, listbox: tk.Listbox) -> None:
        callback = lambda event: self._scroll_canvas_with_mouse_wheel(listbox, event)
        listbox.bind("<MouseWheel>", callback)
        listbox.bind("<Button-4>", callback)
        listbox.bind("<Button-5>", callback)

    def _bind_mouse_wheel_to_widget_tree(self, canvas: tk.Canvas, widget: tk.Widget) -> None:
        if getattr(widget, "_owns_mouse_wheel", False) or isinstance(widget, (tk.Listbox, tk.Text, ttk.Treeview)):
            return
        callback = lambda event: self._scroll_canvas_with_mouse_wheel(canvas, event)
        if getattr(widget, "_wheel_canvas", None) is not canvas:
            widget._wheel_canvas = canvas
            for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
                widget.bind(sequence, callback)
        for child in widget.winfo_children():
            self._bind_mouse_wheel_to_widget_tree(canvas, child)

    def _apply_app_icon(self) -> None:
        self.app_icon_image = None
        self.header_icon_image = None
        self.native_icon_handles = []
        try:
            self.app_icon_image = tk.PhotoImage(file=str(APP_ICON_PNG_PATH))
            self.header_icon_image = self.app_icon_image.subsample(12, 12)
            self.root.iconphoto(True, self.app_icon_image)
            if os.name == "nt":
                try:
                    self.root.iconbitmap(default=str(APP_ICON_PATH))
                except tk.TclError:
                    pass
                self._apply_native_windows_icons()
        except (OSError, tk.TclError):
            self.app_icon_image = None
            self.header_icon_image = None

    def _apply_native_windows_icons(self) -> None:
        WM_SETICON = 0x0080
        ICON_SMALL = 0
        ICON_BIG = 1
        IMAGE_ICON = 1
        LR_LOADFROMFILE = 0x0010
        SM_CXICON, SM_CYICON = 11, 12
        SM_CXSMICON, SM_CYSMICON = 49, 50

        try:
            self.root.update_idletasks()
            user32 = ctypes.windll.user32
            user32.LoadImageW.argtypes = (
                ctypes.c_void_p,
                ctypes.c_wchar_p,
                ctypes.c_uint,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_uint,
            )
            user32.LoadImageW.restype = ctypes.c_void_p
            user32.GetParent.argtypes = (wintypes.HWND,)
            user32.GetParent.restype = wintypes.HWND
            user32.GetSystemMetrics.argtypes = (ctypes.c_int,)
            user32.GetSystemMetrics.restype = ctypes.c_int
            user32.SendMessageW.argtypes = (
                wintypes.HWND,
                wintypes.UINT,
                wintypes.WPARAM,
                wintypes.LPARAM,
            )
            user32.SendMessageW.restype = ctypes.c_ssize_t
            window_id = user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()
            sizes = (
                (ICON_SMALL, user32.GetSystemMetrics(SM_CXSMICON), user32.GetSystemMetrics(SM_CYSMICON)),
                (ICON_BIG, user32.GetSystemMetrics(SM_CXICON), user32.GetSystemMetrics(SM_CYICON)),
            )
            for icon_kind, width, height in sizes:
                handle = user32.LoadImageW(
                    None,
                    str(APP_ICON_PATH),
                    IMAGE_ICON,
                    width,
                    height,
                    LR_LOADFROMFILE,
                )
                if handle:
                    icon_value = ctypes.cast(handle, ctypes.c_void_p).value
                    user32.SendMessageW(window_id, WM_SETICON, icon_kind, icon_value)
                    self.native_icon_handles.append(handle)
        except (AttributeError, OSError, tk.TclError):
            self.native_icon_handles = []

    @staticmethod
    def _humanize_user_text(value: object) -> str:
        text = str(value or "").strip()
        if not text:
            return ""
        if "_" not in text and "-" not in text and not text.isupper():
            return text
        words = text.replace("-", "_").split("_")
        return " ".join(
            word.upper() if word.upper() in DISPLAY_ACRONYMS else word.capitalize()
            for word in words
            if word
        )

    @staticmethod
    def _document_type_label(value: object) -> str:
        code = str(value or "").strip().upper()
        return DOCUMENT_TYPE_LABELS.get(code, DotReviewApp._humanize_user_text(code))

    @staticmethod
    def _document_type_code(value: object) -> str:
        text = str(value or "").strip()
        for code, label in DOCUMENT_TYPE_LABELS.items():
            if text == label:
                return code
        return text.upper()

    @staticmethod
    def _review_field_labels(document_type: object) -> tuple[str, str]:
        code = DotReviewApp._document_type_code(document_type)
        subject_labels = {"CAL": "Tool ID", "TRAINING": "Attendees"}
        date_labels = {
            "DOT": "Inspection Date",
            "RP": "Service / Invoice Date",
            "REG": "Expiration Date",
            "CAB": "Expiration Date",
            "INS": "Expiration Date",
            "TITLE": "Issue Date",
            "CERTORIGIN": "Issue Date",
            "MISC": "Document Date",
            "CAL": "Due / Expiration Date",
            "TRAINING": "Completed Date",
        }
        return subject_labels.get(code, "Unit"), date_labels.get(code, "Controlling Date")

    def _sync_review_field_labels(self, *_args) -> None:
        subject_label, date_label = self._review_field_labels(self.type_var.get())
        self.subject_field_label_var.set(subject_label)
        self.date_field_label_var.set(date_label)
        training_selected = self._document_type_code(self.type_var.get()) == "TRAINING"
        if hasattr(self, "training_record_frame"):
            if training_selected:
                if hasattr(self, "unit_row"):
                    self.unit_row.pack_forget()
                    self.page_group.pack_forget()
                    self.training_record_frame.pack(fill="x", before=self.review_extras)
                else:
                    self.training_record_frame.pack(fill="x", pady=(6, 0))
                self._load_training_record_choices()
            else:
                self.training_record_frame.pack_forget()
                if hasattr(self, "unit_row"):
                    self.unit_row.pack(fill="x", before=self.type_label)
                    self.page_group.pack(side="left", fill="x", expand=True, padx=(4, 0))
        if hasattr(self, "unit_entry"):
            if training_selected:
                self.unit_entry.configure(state="disabled")
                self.unit_var.set("")
            else:
                self.unit_entry.configure(state="normal")

    def _on_review_document_type_changed(self, *_args) -> None:
        previous_subject_label = self.subject_field_label_var.get()
        subject_label, _date_label = self._review_field_labels(self.type_var.get())
        if previous_subject_label and previous_subject_label != subject_label:
            self.unit_var.set("")
            self.date_var.set("")
        self._sync_review_field_labels()

    def _apply_dark_title_bar(self) -> None:
        if os.name != "nt":
            return
        try:
            self.root.update_idletasks()
            window_id = ctypes.windll.user32.GetParent(self.root.winfo_id())
            enabled = ctypes.c_int(0 if use_light(self.config) else 1)
            for attribute in (20, 19):
                if ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    window_id,
                    attribute,
                    ctypes.byref(enabled),
                    ctypes.sizeof(enabled),
                ) == 0:
                    break
        except (AttributeError, OSError):
            pass

    def _bind_keyboard_shortcuts(self) -> None:
        """Bind application-wide keyboard shortcuts."""
        def sort_shortcut(action):
            def handle(event):
                if self.navigation.select() == str(self.sort_tab) and not self._busy():
                    action()
                    return "break"
            return handle

        for key, action in (
            ("Control-f", self._focus_sort_search), ("Control-o", self.open_pdf),
            ("Control-s", self.save_correction), ("Control-d", self.mark_selected_duplicate),
            ("Control-Shift-N", self.mark_selected_not_dot), ("Control-Return", self.approve_selected),
        ):
            self.root.bind(f"<{key}>", sort_shortcut(action))
        self.root.bind("<Control-Key-1>", lambda _e: self.navigation.select(self.sort_tab))
        self.root.bind("<Control-Key-2>", lambda _e: self.navigation.select(self.database_tab))
        if self.prefs["training_enabled"]:
            self.root.bind("<Control-Key-3>", lambda _e: self.navigation.select(self.training_tab))
        self.root.bind("<Control-Key-6>", lambda _e: self.navigation.select(self.dashboard_tab))
        self.root.bind("<Control-Key-4>", lambda _e: self.navigation.select(self.settings_tab))
        self.root.bind("<Control-Key-5>", lambda _e: self.navigation.select(self.binder_tab))

    def _focus_sort_search(self) -> None:
        """Focus the quick-search field in the Sort tab and select its text."""
        self.navigation.select(self.sort_tab)
        self.root.update_idletasks()
        if hasattr(self, "sort_search_entry"):
            self.sort_search_entry.focus_set()
            self.sort_search_entry.selection_range(0, "end")

    def _configure_theme(self) -> ttk.Style:
        theme = self.theme
        style = ttk.Style(self.root)
        style.theme_use("clam")
        install_rounded_ttk_elements(self.root, style, theme)
        style.layout("Primary.TButton", style.layout("PolishPrimary.TButton"))
        style.layout("Warning.TButton", style.layout("PolishWarning.TButton"))
        style.layout("Danger.TButton", style.layout("PolishDanger.TButton"))
        self.root.option_add("*Font", "{Segoe UI} 10")
        self.root.option_add("*TCombobox*Listbox.background", theme["input"])
        self.root.option_add("*TCombobox*Listbox.foreground", theme["text"])
        self.root.option_add("*TCombobox*Listbox.selectBackground", theme["accent"])
        self.root.option_add("*TCombobox*Listbox.selectForeground", "#101925")

        for name, bg in (("Metric", theme["raised"]), ("ActiveMetric", theme["selected"])):
            style.configure(name + ".TButton", background=bg, foreground=theme["text"], anchor="w",
                            font=("Segoe UI", 10, "bold"), padding=(14, 5), borderwidth=0,
                            bordercolor=bg,
                            lightcolor=bg, darkcolor=bg, focuscolor=theme["cyan"])
            style.map(name + ".TButton", background=[("active", theme["surface_hover"])],
                      foreground=[("active", theme["cyan"])])
        style.configure("TMenubutton", background=theme["selected"], foreground=theme["text"],
                        arrowcolor=theme["cyan"], padding=(12, 6), borderwidth=0)
        style.map("TMenubutton", background=[("active", theme["surface_hover"])],
                  foreground=[("active", theme["text"])])
        style.configure("TFrame", background=theme["window"])
        style.configure("Navigation.TFrame", background=theme["navigation"])
        style.configure("Glass.TFrame", background=theme["surface"], borderwidth=0)
        style.configure("GlassContent.TFrame", background=theme["surface"], borderwidth=0)
        style.configure("Borderless.TFrame", background=theme["surface"], borderwidth=0)
        style.configure("Raised.TFrame", background=theme["raised"], borderwidth=0)
        style.configure("Toolbar.TFrame", background=theme["raised"], borderwidth=0)
        style.configure("ActionBar.TFrame", background=theme["raised"], borderwidth=0)
        style.configure("StatusBar.TFrame", background=theme["navigation"], borderwidth=0)
        style.configure("ShortDivider.TFrame", background=theme["border"], borderwidth=0)
        style.configure("TLabel", background=theme["window"], foreground=theme["text"])
        style.configure("Glass.TLabel", background=theme["surface"], foreground=theme["text"])
        style.configure("Raised.TLabel", background=theme["raised"], foreground=theme["text"])
        style.configure("Navigation.TLabel", background=theme["navigation"], foreground=theme["text"])
        style.configure("StatusBar.TLabel", background=theme["navigation"], foreground=theme["secondary"])
        style.configure("NavigationMuted.TLabel", background=theme["navigation"], foreground=theme["muted"])
        style.configure(
            "ReadyPill.TLabel",
            background="#123127",
            foreground=theme["teal"],
            padding=(10, 5),
            font=("Segoe UI", 8, "bold"),
        )
        style.configure(
            "PaneTitle.TLabel",
            background=theme["surface"],
            foreground=theme["text"],
            font=("Segoe UI", 11, "bold"),
        )
        style.configure(
            "SectionTitle.TLabel",
            background=theme["surface"],
            foreground=theme["secondary"],
            font=("Segoe UI", 10, "bold"),
        )
        style.configure(
            "Header.TLabel",
            background=theme["surface"],
            foreground=theme["text"],
            font=("Segoe UI Variable Display", 17, "bold"),
        )
        style.configure(
            "Subtitle.TLabel",
            background=theme["surface"],
            foreground=theme["secondary"],
            font=("Segoe UI", 9),
        )
        style.configure(
            "Field.TLabel",
            background=theme["surface"],
            foreground=theme["muted"],
            font=("Segoe UI", 9, "bold"),
        )
        style.configure(
            "Count.TLabel",
            background=theme["raised"], foreground=theme["text"],
            font=("Segoe UI", 10, "bold"), padding=(12, 8), anchor="w", borderwidth=0,
        )
        for name, color in (("Total", theme["cyan"]), ("Ready", theme["teal"]),
                            ("Review", theme["warning"]), ("Approved", theme["indigo"]),
                            ("Failed", theme["danger"]), ("Duplicate", theme["magenta"]),
                            ("NotDot", theme["secondary"])):
            style.configure(f"{name}.Count.TLabel", foreground=color)
        style.configure(
            "Status.TLabel",
            background=theme["navigation"],
            foreground=theme["secondary"],
            padding=(10, 6),
            borderwidth=0,
        )
        style.configure(
            "Glass.TLabelframe",
            background=theme["surface"],
            bordercolor=theme["border"],
            lightcolor=theme["border"],
            darkcolor=theme["border"],
            borderwidth=1,
            relief="solid",
        )
        style.configure(
            "Glass.TLabelframe.Label",
            background=theme["surface"],
            foreground=theme["text"],
            font=("Segoe UI", 11, "bold"),
        )

        style.configure(
            "TEntry",
            fieldbackground=theme["input"],
            foreground=theme["text"],
            insertcolor=theme["text"],
            bordercolor=theme["border_quiet"],
            lightcolor=theme["border_quiet"],
            darkcolor=theme["border_quiet"],
            padding=(8, 5),
        )
        style.map(
            "TEntry",
            bordercolor=[("focus", theme["border_focus"])],
            lightcolor=[("focus", theme["border_focus"])],
            darkcolor=[("focus", theme["border_focus"])],
        )
        style.configure(
            "Rounded.TEntry", fieldbackground=theme["input"], foreground=theme["text"],
            insertcolor=theme["text"], padding=(9, 6), borderwidth=0,
        )
        style.configure(
            "TCombobox",
            fieldbackground=theme["input"],
            background=theme["input"],
            foreground=theme["text"],
            arrowcolor=theme["muted"],
            bordercolor=theme["border_quiet"],
            lightcolor=theme["border_quiet"],
            darkcolor=theme["border_quiet"],
            padding=(7, 5),
        )
        style.map(
            "TCombobox",
            fieldbackground=[("readonly", theme["input"]), ("focus", theme["input"])],
            foreground=[("readonly", theme["text"]), ("focus", theme["text"])],
            bordercolor=[("focus", theme["border_focus"])],
            arrowcolor=[("active", theme["text"])],
        )
        style.configure(
            "Rounded.TCombobox", fieldbackground=theme["input"], background=theme["input"],
            foreground=theme["text"], arrowcolor=theme["muted"], padding=(9, 6), borderwidth=0,
        )

        style.configure(
            "TButton",
            background=theme["surface_hover"],
            foreground=theme["text"],
            bordercolor=theme["border"],
            lightcolor=theme["border"],
            darkcolor=theme["border"],
            focusthickness=2,
            focuscolor=theme["border_focus"],
            padding=(10, 6),
            font=("Segoe UI", 9, "bold"),
        )
        style.map(
            "TButton",
            background=[("active", theme["border"]), ("pressed", theme["input"]), ("disabled", theme["surface"])],
            foreground=[("disabled", theme["muted"])],
            bordercolor=[("focus", theme["border_focus"]), ("active", theme["border_focus"])],
        )
        style.configure(
            "Primary.TButton",
            background=theme["accent"],
            foreground=theme["window"],
            bordercolor=theme["accent"],
            lightcolor=theme["accent"],
            darkcolor=theme["accent"],
            padding=(13, 7),
        )
        style.map(
            "Primary.TButton",
            background=[("active", theme["accent_hover"]), ("pressed", "#D97706"), ("disabled", theme["border"])],
            foreground=[("disabled", theme["muted"])],
            bordercolor=[("focus", theme["border_focus"]), ("active", theme["accent_hover"])],
        )
        style.configure("Warning.TButton", foreground="#FFD98A")
        style.map("Warning.TButton", bordercolor=[("active", theme["warning"]), ("focus", theme["warning"])])
        style.configure("Danger.TButton", foreground="#FF9B96")
        style.map("Danger.TButton", bordercolor=[("active", theme["danger"]), ("focus", theme["danger"])])

        role_foregrounds = {
            "main": "#101925",
            "primary": theme["text"],
            "secondary": theme["text"],
            "utility": theme["secondary"],
            "warning": theme["warning"],
            "danger": theme["danger"],
        }
        for role, (normal, hover, _pressed, border) in button_role_visuals(theme).items():
            style_name = f"Polish{role.title()}.TButton"
            foreground = role_foregrounds[role]
            style.configure(
                style_name,
                background=normal,
                foreground=foreground,
                bordercolor=border,
                lightcolor=normal,
                darkcolor=normal,
                focusthickness=2,
                focuscolor=theme["border_focus"],
                width=-1, padding=(8, 5), anchor="center",
                font=("Segoe UI", 10 if role == "main" else 9, "bold" if role in {"primary", "main", "secondary"} else "normal"),
            )
            style.map(
                style_name,
                background=[("pressed", theme["input"]), ("active", hover), ("disabled", theme["surface"])],
                foreground=[("disabled", theme["muted"])],
                bordercolor=[("focus", theme["border_focus"]), ("disabled", theme["surface"])],
                lightcolor=[("pressed", theme["input"]), ("active", hover), ("disabled", theme["surface"])],
                darkcolor=[("pressed", theme["input"]), ("active", hover), ("disabled", theme["surface"])],
            )

        for style_name, foreground in (
            ("Segment.TButton", theme["muted"]),
            ("Selected.Segment.TButton", theme["text"]),
        ):
            style.configure(
                style_name, foreground=foreground, padding=(14, 7), width=-1,
                font=("Segoe UI", 9, "bold"), borderwidth=0,
            )
            style.map(style_name, foreground=[("active", theme["text"]), ("focus", theme["text"])])

        style.configure(
            "Modern.Treeview",
            background=theme["input"],
            fieldbackground=theme["input"],
            foreground=theme["text"],
            bordercolor=theme["input"],
            lightcolor=theme["input"],
            darkcolor=theme["input"],
            borderwidth=0,
            rowheight=34,
            font=("Segoe UI", 9),
        )
        style.map(
            "Modern.Treeview",
            background=[("selected", theme["selected"])],
            foreground=[("selected", theme["text"])],
        )
        style.configure(
            "Modern.Treeview.Heading",
            background=theme["surface_hover"],
            foreground=theme["text"],
            bordercolor=theme["surface_hover"],
            lightcolor=theme["surface_hover"],
            darkcolor=theme["surface_hover"],
            padding=(8, 8),
            font=("Segoe UI", 9, "bold"),
        )
        style.map("Modern.Treeview.Heading", background=[("active", theme["raised"])])
        style.configure("TProgressbar", troughcolor=theme["input"], background=theme["accent"], bordercolor=theme["border"])
        for scrollbar_style in ("TScrollbar", "Vertical.TScrollbar", "Horizontal.TScrollbar"):
            style.configure(
                scrollbar_style,
                background=theme["surface_hover"],
                troughcolor=theme["input"],
                bordercolor=theme["border"],
                lightcolor=theme["border"],
                darkcolor=theme["border"],
                arrowcolor=theme["muted"],
            )
            style.map(
                scrollbar_style,
                background=[("active", theme["border"]), ("pressed", theme["accent"])],
            )
        style.configure("Thin.Vertical.TScrollbar", width=8, arrowsize=0, borderwidth=0)
        style.configure("Thin.Horizontal.TScrollbar", width=8, arrowsize=0, borderwidth=0)
        style.configure("TPanedwindow", background=theme["window"], sashwidth=8)
        style.configure(
            "TNotebook",
            background=theme["navigation"],
            bordercolor=theme["navigation"],
            tabmargins=(0, 0, 0, 0),
        )
        style.configure("Polished.TNotebook", background=theme["window"], borderwidth=0, tabmargins=0)
        style.layout("Polished.TNotebook", [("Notebook.client", {"sticky": "nsew"})])
        style.layout("Polished.TNotebook.Tab", [])
        style.configure(
            "TNotebook.Tab",
            background=theme["navigation"],
            foreground=theme["muted"],
            bordercolor=theme["navigation"],
            lightcolor=theme["navigation"],
            darkcolor=theme["navigation"],
            padding=(22, 8),
            font=("Segoe UI", 10, "bold"),
        )
        style.map(
            "TNotebook.Tab",
            background=[("selected", theme["raised"]), ("active", theme["surface_hover"])],
            foreground=[("selected", theme["text"]), ("active", theme["text"])],
            bordercolor=[("selected", theme["cyan"])],
            lightcolor=[("selected", theme["raised"]), ("active", theme["surface_hover"])],
            darkcolor=[("selected", theme["raised"]), ("active", theme["surface_hover"])],
        )
        style.configure("TCheckbutton", background=theme["surface"], foreground=theme["text"])
        style.map("TCheckbutton", background=[("active", theme["raised"])],
                  foreground=[("disabled", theme["muted"]), ("active", theme["cyan"])])
        style.configure("Polished.TNotebook", borderwidth=0, bordercolor=theme["window"],
                        lightcolor=theme["window"], darkcolor=theme["window"])
        return style

    def _build_ui(self) -> None:
        build_application_ui(
            self,
            app_name=APP_NAME,
            theme=self.theme,
            document_type_choices=DOCUMENT_TYPE_CHOICES,
            document_type_labels=DOCUMENT_TYPE_LABELS,
        )

    def _on_tab_changed(self, _event=None) -> None:
        selected = self.navigation.select()
        if selected == str(self.dashboard_tab):
            self._refresh_dashboard()
        elif selected == str(self.sort_tab) and getattr(self, "_loaded_result", None) and not self._multiple_selected():
            if self._document_type_code(self.type_var.get()) == "TRAINING":
                self._loading = True
                try:
                    self._load_training_record_choices()
                finally:
                    self._loading = False
            self._update_target()
        elif selected == str(self.database_tab):
            if self.database_tools_frame.winfo_manager():
                if self._selected_tool_id() == self.active_tool_id:
                    self._refresh_tools_table()
            else:
                self._refresh_database_table()
        elif selected == str(self.training_tab):
            self._refresh_training_employees()
        elif selected == str(self.binder_tab):
            self._refresh_binder_shelf()

    def _scrolling_fields(self, parent):
        """Keep action buttons reachable independently of editor and window height."""
        canvas = tk.Canvas(parent, highlightthickness=0, height=120, width=200, background=self.theme["surface"])
        scroll = ttk.Scrollbar(parent, orient="vertical", command=canvas.yview, style="Thin.Vertical.TScrollbar")
        canvas.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        canvas.pack(fill="both", expand=True)
        form = ttk.Frame(canvas, style="GlassContent.TFrame")
        window = canvas.create_window((0, 0), window=form, anchor="nw")
        def update(event):
            canvas.configure(scrollregion=canvas.bbox("all"))
            self._bind_mouse_wheel_to_widget_tree(canvas, form)
        form.bind("<Configure>", update)
        canvas.bind("<Configure>", lambda event: canvas.itemconfigure(window, width=event.width))
        self._bind_canvas_mouse_wheel(canvas)
        return form

    def _build_training_tab(self) -> None:
        self.training_toolbar_surface = RoundedSurface(
            self.training_tab,
            theme=self.theme,
            radius=11,
            fill=self.theme["raised"],
            padding=8,
            elevation=1,
            auto_height=True,
        )
        self.training_toolbar_surface.pack(fill="x", padx=12, pady=(10, 6))
        toolbar = self.training_toolbar_surface.content
        ttk.Label(toolbar, text="Employees", style="Field.TLabel").pack(side="left", padx=(0, 14))
        self.training_search_var = tk.StringVar()
        search = ttk.Entry(toolbar, textvariable=self.training_search_var, width=16, style="Rounded.TEntry")
        search.pack(side="left", padx=(0, 6))
        search.bind("<Return>", lambda _event: self._refresh_training_employees())
        ttk.Button(toolbar, text="Search", command=self._refresh_training_employees, style="PolishUtility.TButton").pack(side="left", padx=3)
        ttk.Button(toolbar, text="Refresh", command=self._refresh_training_employees, style="PolishUtility.TButton").pack(side="left", padx=3)
        ttk.Button(toolbar, text="Export Gap Report", command=self._export_training_gap_report, style="PolishSecondary.TButton").pack(side="left", padx=3)
        import_menu = ttk.Menubutton(toolbar, text="Import workbook")
        menu = tk.Menu(import_menu, tearoff=False)
        for text, command in (("Import Employee Roster", self._import_employee_roster),
                              ("Import Training Rules", self._import_training_catalog),
                              ("Import History", self._import_training_history)):
            menu.add_command(label=text, command=command)
        import_menu.configure(menu=menu)
        import_menu.pack(side="right", padx=4)

        summary = ttk.Frame(self.training_tab)
        summary.pack(fill="x", padx=12, pady=(0, 6))
        self.training_filter = None
        self.training_summary_vars = {}
        for code, label, color in (
            ("current", "Current", self.theme["success"]),
            ("due_soon", "Due Soon", self.theme["warning"]),
            ("expired", "Expired", self.theme["danger"]),
            ("not_started", "Not Started", self.theme["muted"]),
        ):
            variable = tk.StringVar(value=f"{label}: 0")
            self.training_summary_vars[code] = variable
            ttk.Button(summary, textvariable=variable, style="PolishSecondary.TButton",
                       command=lambda value=code: self._filter_training(value)).pack(
                           side="left", fill="x", expand=True, padx=(0, 6))

        pane = ttk.Panedwindow(self.training_tab, orient="horizontal")
        pane.pack(fill="both", expand=True, padx=12, pady=(0, 6))
        self.training_employee_surface = RoundedSurface(
            pane, theme=self.theme, radius=11, fill=self.theme["input"], padding=6, elevation=2,
        )
        self.training_records_surface = RoundedSurface(
            pane, theme=self.theme, radius=11, fill=self.theme["surface"], padding=10, elevation=2,
        )
        pane.add(self.training_employee_surface, weight=2)
        pane.add(self.training_records_surface, weight=5)

        employee_panel = self.training_employee_surface.content
        employee_header = ttk.Frame(employee_panel, style="GlassContent.TFrame")
        employee_header.grid(row=0, column=0, columnspan=2, sticky="ew", padx=6, pady=(4, 8))
        ttk.Label(employee_header, text="Employees", style="PaneTitle.TLabel").pack(side="left")
        self.training_show_archived_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            employee_header,
            text="Show archived",
            variable=self.training_show_archived_var,
            command=self._refresh_training_employees,
        ).pack(side="right", padx=(6, 0))
        self.training_archive_button = ttk.Button(
            employee_header,
            text="Archive / Restore",
            command=self._toggle_training_employee_archive,
            style="PolishUtility.TButton",
            state="disabled",
        )
        self.training_archive_button.pack(side="right", padx=(6, 0))
        ttk.Button(
            employee_header,
            text="Add Employee",
            command=self._add_training_employee,
            style="PolishSecondary.TButton",
        ).pack(side="right")
        employee_columns = ("name", "position", "hire", "status", "attention")
        self.training_employee_table = ttk.Treeview(
            employee_panel, columns=employee_columns, show="headings", selectmode="browse", style="Modern.Treeview",
        )
        for column, label, width in (
            ("name", "Employee", 133),
            ("position", "Position", 115),
            ("hire", "Hire Date", 90),
            ("status", "Status", 75),
            ("attention", "Gaps", 70),
        ):
            self.training_employee_table.heading(column, text=label)
            self.training_employee_table.column(column, width=width, minwidth=70, anchor="w")
        employee_scroll = ttk.Scrollbar(
            employee_panel, orient="vertical", command=self.training_employee_table.yview, style="Thin.Vertical.TScrollbar",
        )
        horizontal = ttk.Scrollbar(employee_panel, orient="horizontal", command=self.training_employee_table.xview,
                                   style="Thin.Horizontal.TScrollbar")
        horizontal.grid(row=2, column=0, sticky="ew")
        self.training_employee_table.configure(yscrollcommand=employee_scroll.set, xscrollcommand=horizontal.set)
        self.training_employee_table.grid(row=1, column=0, sticky="nsew")
        employee_scroll.grid(row=1, column=1, sticky="ns")
        employee_panel.rowconfigure(1, weight=1)
        employee_panel.columnconfigure(0, weight=1)
        self.training_employee_table.bind("<<TreeviewSelect>>", self._on_training_employee_selection)
        self.training_employee_table.tag_configure("archived", foreground=self.theme["muted"])

        records_panel = self.training_records_surface.content
        records_header = ttk.Frame(records_panel, style="GlassContent.TFrame")
        records_header.pack(fill="x", pady=(0, 8))
        self.training_employee_heading_var = tk.StringVar(value="Select an employee")
        ttk.Label(records_header, textvariable=self.training_employee_heading_var, style="PaneTitle.TLabel").pack(side="left")
        self.training_show_all_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            records_header,
            text="Show all courses",
            variable=self.training_show_all_var,
            command=self._refresh_employee_training,
        ).pack(side="right")

        table_host = ttk.Frame(records_panel, style="GlassContent.TFrame")
        table_host.pack(fill="both", expand=True)
        training_columns = ("required", "topic", "frequency", "applies", "completed", "due", "status", "media", "evidence")
        self.employee_training_table = ttk.Treeview(
            table_host, columns=training_columns, show="headings",
            displaycolumns=("topic", "status", "due", "evidence", "completed", "required", "frequency", "applies", "media"), selectmode="browse", style="Modern.Treeview",
        )
        for column, label, width in (
            ("required", "Required", 72),
            ("topic", "Training Topic", 235),
            ("frequency", "Frequency", 155),
            ("applies", "Applies To", 115),
            ("completed", "Last Completed", 124),
            ("due", "Due", 100),
            ("status", "Status", 95),
            ("media", "Media", 75),
            ("evidence", "Evidence", 165),
        ):
            self.employee_training_table.heading(column, text=label)
            self.employee_training_table.column(column, width=width, minwidth=60, anchor="w")
        training_vertical = ttk.Scrollbar(
            table_host, orient="vertical", command=self.employee_training_table.yview, style="Thin.Vertical.TScrollbar",
        )
        training_horizontal = ttk.Scrollbar(
            table_host, orient="horizontal", command=self.employee_training_table.xview, style="Thin.Horizontal.TScrollbar",
        )
        self.employee_training_table.configure(yscrollcommand=training_vertical.set, xscrollcommand=training_horizontal.set)
        self.employee_training_table.grid(row=0, column=0, sticky="nsew")
        training_vertical.grid(row=0, column=1, sticky="ns")
        training_horizontal.grid(row=1, column=0, sticky="ew")
        table_host.rowconfigure(0, weight=1)
        table_host.columnconfigure(0, weight=1)
        for code, color in (
            ("current", self.theme["success"]),
            ("due_soon", self.theme["warning"]),
            ("expired", self.theme["danger"]),
            ("not_started", self.theme["muted"]),
            ("not_required", self.theme["muted"]),
        ):
            self.employee_training_table.tag_configure(code, foreground=color)

        completion = ttk.Frame(records_panel, style="GlassContent.TFrame", padding=(0, 10, 0, 0))
        completion.pack(side="bottom", fill="x", before=table_host)
        self.training_completion_header = ttk.Button(
            completion, text="▸ Record Completion", style="PolishSecondary.TButton",
            command=self._toggle_completion_form,
        )
        self.training_completion_header.grid(row=0, column=0, columnspan=8, sticky="w", pady=(0, 6))
        self.training_completion_vars = {
            "completed_date": tk.StringVar(value=date.today().isoformat()),
            "instructor": tk.StringVar(),
            "location": tk.StringVar(value=training_site(self.config)),
            "notes": tk.StringVar(),
        }
        self.training_completion_form = ttk.Frame(completion, style="GlassContent.TFrame")
        self.training_completion_form.grid(row=1, column=0, columnspan=8, sticky="ew")
        self._completion_form_expanded = False
        for index, (field, label) in enumerate((
            ("completed_date", "Completed Date (YYYY-MM-DD)"),
            ("instructor", "Instructor"),
            ("location", "Location"),
            ("notes", "Notes"),
        )):
            column = index * 2
            ttk.Label(self.training_completion_form, text=label, style="Field.TLabel").grid(row=0, column=column, columnspan=2, sticky="w")
            ttk.Entry(self.training_completion_form, textvariable=self.training_completion_vars[field], width=8, style="Rounded.TEntry").grid(
                row=1, column=column, columnspan=2, sticky="ew", padx=(0, 8), pady=(2, 7),
            )
        actions = ttk.Frame(self.training_completion_form, style="GlassContent.TFrame")
        actions.grid(row=2, column=0, columnspan=8, sticky="ew", pady=(2, 0))
        self.training_complete_button = ttk.Button(
            actions, text="Mark Complete", command=self._record_training_completion,
            style="PolishPrimary.TButton", state="disabled",
        )
        self.training_complete_button.pack(side="left")
        self.training_requirement_button = ttk.Button(
            actions, text="Assign / Remove Requirement", command=self._toggle_training_requirement,
            style="PolishSecondary.TButton", state="disabled",
        )
        self.training_requirement_button.pack(side="left", padx=6)
        ttk.Button(actions, text="Open Course", command=self._open_training_course, style="PolishUtility.TButton").pack(side="left")
        for column in range(8):
            completion.columnconfigure(column, weight=1)
            self.training_completion_form.columnconfigure(column, weight=1)
        self.training_completion_form.grid_remove()  # collapsed by default

        self.training_employee_rows: dict[str, int] = {}
        self.training_employee_records: dict[str, dict] = {}
        self.training_course_rows: dict[str, dict] = {}
        self.active_training_employee_id: int | None = None
        self.training_status_var = tk.StringVar(value="Import an employee roster and training rules to begin.")
        ttk.Label(self.training_tab, textvariable=self.training_status_var, style="Status.TLabel", anchor="w").pack(
            side="bottom", fill="x", padx=12, pady=(0, 8), before=pane,
        )

    def _add_training_employee(self) -> None:
        name = simpledialog.askstring(
            "Add Employee",
            "Employee name (Last, First):",
            parent=self.root,
        )
        if name is None:
            return
        hire_date = simpledialog.askstring(
            "Add Employee",
            "Hire date (YYYY-MM-DD):",
            initialvalue=date.today().isoformat(),
            parent=self.root,
        )
        if hire_date is None:
            return
        position = simpledialog.askstring(
            "Add Employee",
            "Position:",
            parent=self.root,
        )
        if position is None:
            return
        try:
            employee = create_employee(
                self.database,
                {"name": name, "hire_date": hire_date, "position": position},
            )
        except Exception as error:
            messagebox.showerror("Employee not added", str(error), parent=self.root)
            return
        self.active_training_employee_id = employee["id"]
        self._refresh_training_employees()
        item_id = f"employee-{employee['id']}"
        if self.training_employee_table.exists(item_id):
            self.training_employee_table.selection_set(item_id)
            self.training_employee_table.see(item_id)
            self._on_training_employee_selection()
        self._record_change("Employee added", str(employee["id"]))
        self.training_status_var.set(f"Added employee {employee['display_name']}.")

    def _toggle_training_employee_archive(self) -> None:
        employee = self._selected_training_employee_record()
        if employee is None:
            messagebox.showinfo("Select an employee", "Select an employee first.", parent=self.root)
            return
        if employee["active"]:
            confirmed = messagebox.askyesno(
                "Archive employee?",
                (
                    f"Archive {employee['display_name']}?\n\n"
                    "Their completion history and requirements will be preserved, and the employee can be restored later."
                ),
                parent=self.root,
            )
            if not confirmed:
                return
            try:
                archive_employee(self.database, employee["id"])
            except Exception as error:
                messagebox.showerror("Employee not archived", str(error), parent=self.root)
                return
            action = "Archived"
        else:
            try:
                reactivate_employee(self.database, employee["id"])
            except Exception as error:
                messagebox.showerror("Employee not restored", str(error), parent=self.root)
                return
            action = "Restored"
        self._refresh_training_employees()
        self._record_change(action + " employee", str(employee["id"]))
        self.training_status_var.set(f"{action} employee {employee['display_name']}.")

    def _filter_training(self, code):
        self.training_filter = None if self.training_filter == code else code
        self._refresh_training_employees()

    def _refresh_training_employees(self) -> None:
        if not hasattr(self, "training_employee_table"):
            return
        prior_employee_id = self.active_training_employee_id
        self.training_employee_table.delete(*self.training_employee_table.get_children())
        self.training_employee_rows.clear()
        self.training_employee_records.clear()
        totals = {code: 0 for code in self.training_summary_vars}
        try:
            ensure_training_schema(self.database)
            employees = list_employees(
                self.database,
                self.training_search_var.get(),
                include_inactive=self.training_show_archived_var.get(),
            )
            summaries = employee_training_summaries(self.database, employees)
            for employee in employees:
                summary = summaries[employee["id"]]
                if employee["active"]:
                    for code in totals:
                        totals[code] += summary[code]
                if getattr(self, "training_filter", None) and not summary[self.training_filter]:
                    continue
                attention = summary["due_soon"] + summary["expired"] + summary["not_started"]
                item_id = f"employee-{employee['id']}"
                self.training_employee_table.insert(
                    "", "end", iid=item_id, tags=(() if employee["active"] else ("archived",)),
                    values=(
                        employee["display_name"], employee["position"], employee["hire_date"],
                        "Active" if employee["active"] else "Archived",
                        attention if employee["active"] else "—",
                    ),
                )
                self.training_employee_rows[item_id] = employee["id"]
                self.training_employee_records[item_id] = employee
            labels = {"current": "Current", "due_soon": "Due Soon", "expired": "Expired", "not_started": "Not Started"}
            for code, variable in self.training_summary_vars.items():
                prefix = "✓ " if getattr(self, "training_filter", None) == code else ""
                variable.set(f"{prefix}{labels[code]}: {totals[code]}")
            active_count = sum(employee["active"] for employee in employees)
            archived_count = len(employees) - active_count
            suffix = f" and {archived_count} archived" if archived_count else ""
            self.training_status_var.set(
                f"{active_count} active employees{suffix}   ·   Select someone to see course details." if active_count or archived_count else "Choose Add Employee or import a roster and course rules."
            )
        except Exception as error:
            self._clear_training_employee_selection()
            self.training_status_var.set(f"Training database unavailable: {error}")
            return
        if prior_employee_id is not None:
            item_id = f"employee-{prior_employee_id}"
            if self.training_employee_table.exists(item_id):
                self.training_employee_table.selection_set(item_id)
                self.training_employee_table.see(item_id)
                self._on_training_employee_selection()
            else:
                self._clear_training_employee_selection()

    def _clear_training_employee_selection(self) -> None:
        self.active_training_employee_id = None
        self.training_employee_heading_var.set("Select an employee")
        self.training_course_rows.clear()
        self.employee_training_table.delete(*self.employee_training_table.get_children())
        self.training_archive_button.configure(text="Archive / Restore", state="disabled")
        self.training_complete_button.configure(state="disabled")
        self.training_requirement_button.configure(state="disabled")

    def _selected_training_employee_id(self) -> int | None:
        selected = self.training_employee_table.selection()
        return self.training_employee_rows.get(selected[0]) if selected else None

    def _selected_training_employee_record(self) -> dict | None:
        selected = self.training_employee_table.selection()
        return self.training_employee_records.get(selected[0]) if selected else None

    def _on_training_employee_selection(self, _event=None) -> None:
        employee_id = self._selected_training_employee_id()
        if employee_id is None:
            return
        employee = self._selected_training_employee_record()
        if employee is None:
            return
        self.active_training_employee_id = employee_id
        suffix = "  •  Archived" if not employee["active"] else ""
        self.training_employee_heading_var.set(f"{employee['display_name']}  •  {employee['position']}{suffix}")
        self.training_archive_button.configure(
            text="Archive Employee" if employee["active"] else "Restore Employee",
            state="normal",
        )
        action_state = "normal" if employee["active"] else "disabled"
        self.training_complete_button.configure(state=action_state)
        self.training_requirement_button.configure(state=action_state)
        self._refresh_employee_training()

    def _refresh_employee_training(self) -> None:
        if not hasattr(self, "employee_training_table"):
            return
        self.employee_training_table.delete(*self.employee_training_table.get_children())
        self.training_course_rows.clear()
        employee_id = self.active_training_employee_id
        if employee_id is None:
            return
        try:
            records = get_employee_training(
                self.database,
                employee_id,
                include_optional=self.training_show_all_var.get(),
            )
        except Exception as error:
            self.training_status_var.set(f"Employee training could not be loaded: {error}")
            return
        for record in records:
            item_id = f"training-course-{record['id']}"
            self.employee_training_table.insert(
                "", "end", iid=item_id, tags=(record["status_code"],),
                values=(
                    "Yes" if record["required"] else "No",
                    record["topic"],
                    record["frequency_label"],
                    record["applicability"],
                    record["completed_date"] or "—",
                    record["due_date"] or "—",
                    record["status_label"],
                    record["media_type"] or "—",
                    self._humanize_user_text(record.get("completion_source") or
                        ("Review hire date credit" if record.get("assumed_credit") else "No record")),
                ),
            )
            self.training_course_rows[item_id] = record
        scope = "all catalog courses" if self.training_show_all_var.get() else "required courses"
        self.training_status_var.set(f"Showing {len(records)} {scope} for the selected employee.")

    def _selected_training_course(self) -> dict | None:
        selected = self.employee_training_table.selection()
        return self.training_course_rows.get(selected[0]) if selected else None

    def _record_training_completion(self) -> None:
        employee_id = self.active_training_employee_id
        course = self._selected_training_course()
        if employee_id is None or course is None:
            messagebox.showinfo("Select training", "Select an employee and training course first.", parent=self.root)
            return
        try:
            add_training_completion(
                self.database,
                employee_id,
                course["id"],
                {field: variable.get() for field, variable in self.training_completion_vars.items()},
            )
        except Exception as error:
            messagebox.showerror("Completion not recorded", str(error), parent=self.root)
            return
        self._refresh_employee_training()
        self._refresh_training_employees()
        self._record_change("Training completion", f"Employee {employee_id}, course {course['id']}")
        self.training_status_var.set(f"Recorded completion for {course['topic']}.")

    def _toggle_training_requirement(self) -> None:
        employee_id = self.active_training_employee_id
        course = self._selected_training_course()
        if employee_id is None or course is None:
            messagebox.showinfo("Select training", "Select an employee and training course first.", parent=self.root)
            return
        required = not course["required"]
        try:
            set_employee_training_requirement(self.database, employee_id, course["id"], required)
        except Exception as error:
            messagebox.showerror("Requirement not changed", str(error), parent=self.root)
            return
        self._refresh_employee_training()
        self._refresh_training_employees()
        action = "Assigned" if required else "Removed"
        self._record_change(action + " requirement", f"Employee {employee_id}, course {course['id']}")
        self.training_status_var.set(f"{action} requirement: {course['topic']}.")

    def _open_training_course(self) -> None:
        course = self._selected_training_course()
        if course is None:
            messagebox.showinfo("Select training", "Select a training course first.", parent=self.root)
            return
        try:
            url = validate_course_url(course.get("course_url"))
        except ValueError as error:
            messagebox.showerror("Unsafe course link", str(error), parent=self.root)
            return
        if not url:
            messagebox.showinfo("No course link", "No course link is saved for this training topic.", parent=self.root)
            return
        if not webbrowser.open(url, new=2):
            messagebox.showerror("Course link not opened", f"Windows could not open this course link:\n{url}", parent=self.root)

    def _toggle_completion_form(self) -> None:
        """Expand or collapse the training completion form."""
        if not hasattr(self, "training_completion_form"):
            return
        self._completion_form_expanded = not self._completion_form_expanded
        if self._completion_form_expanded:
            self.training_completion_form.grid()
            self.training_completion_header.configure(text="▾ Record Completion")
        else:
            self.training_completion_form.grid_remove()
            self.training_completion_header.configure(text="▸ Record Completion")

    def _confirm_import(self, counts, changes):
        detail = "   ·   ".join(f"{v} {k}" for k, v in counts.items())
        return self._review_list("Review workbook changes", detail,
                                 "\n\n".join(changes) or "No deactivations or identifier changes.",
                                 "Apply import")

    def _import_employee_roster(self) -> None:
        path = filedialog.askopenfilename(
            title="Import Employee Roster",
            filetypes=(("Excel workbook", "*.xlsx"),),
            parent=self.root,
        )
        if not path:
            return
        self._import_job("Employee roster", lambda: import_employee_roster(path, self.database, confirm=self._worker_confirm),
                         self.training_status_var, self._refresh_training_employees)

    def _import_training_catalog(self) -> None:
        path = filedialog.askopenfilename(
            title="Import Required Training Rules",
            filetypes=(("Excel workbook", "*.xlsx"),),
            parent=self.root,
        )
        if not path:
            return
        self._import_job("Training rules", lambda: import_training_catalog(path, self.database, confirm=self._worker_confirm),
                         self.training_status_var, self._refresh_training_employees)

    def _import_training_history(self) -> None:
        path = filedialog.askopenfilename(
            title="Import Historical Training Completions",
            filetypes=(("Excel workbook", "*.xlsx"),),
            parent=self.root,
        )
        if not path:
            return
        def import_history():
            from .preferences import local_employee_aliases
            preview = preview_training_history(
                path, self.database, employee_aliases=local_employee_aliases(self.config_path)
            )
            if self._ask_in_window(self._confirm_history, preview):
                return import_training_history(path, self.database, preview=preview)
            return None
        self._import_job("Training history", import_history, self.training_status_var, self._refresh_training_employees)

    def _confirm_history(self, preview):
        excluded_topics = sum(preview["unmatched_topic_counts"].values())
        confirmed = messagebox.askyesno(
            "Import verified training history?",
            (
                f"DocMarshal found {preview['candidate_completions']} verified completion record(s) "
                f"across {preview['matched_employee_sheets']} matched employee sheet(s).\n\n"
                "The import will preserve the workbook and ignore:\n"
                f"• {preview['unmatched_employee_sheets']} sheet(s) not uniquely matched to an active employee\n"
                f"• {excluded_topics} row(s) whose topic is ambiguous or absent from the current catalog\n"
                f"• {preview['before_hire_date_rows']} completion date(s) before the roster hire date\n"
                f"• {preview['future_date_rows']} future date(s) and {preview['invalid_date_rows']} invalid date(s)\n\n"
                "Continue with only the verified records?"
            ),
            parent=self.root,
        )
        return confirmed

    def _export_training_gap_report(self) -> None:
        path = filedialog.asksaveasfilename(
            title="Export Training Gap Report",
            defaultextension=".xlsx",
            filetypes=(("Excel workbook", "*.xlsx"),),
            initialdir=str(DEFAULT_DOWNLOADS_DIR),
            initialfile=f"DocMarshal-Training-Gaps-{date.today():%Y-%m-%d}.xlsx",
            parent=self.root,
        )
        if not path:
            return
        try:
            summary = export_training_gap_report(self.database, path)
        except Exception as error:
            self.training_status_var.set(f"Training gap report failed: {error}")
            messagebox.showerror("Training gap report not created", str(error), parent=self.root)
            return
        self.training_status_var.set(
            f"Training gap report saved: {summary['expired']} expired, {summary['due_soon']} due soon, "
            f"and {summary['not_started']} not started • {path}"
        )

    def _build_database_tab(self) -> None:
        selector = ttk.Frame(self.database_tab, style="Navigation.TFrame", padding=(8, 6))
        selector.pack(fill="x", padx=12, pady=(10, 0))
        self.database_fleet_frame = ttk.Frame(self.database_tab)
        self.database_tools_frame = ttk.Frame(self.database_tab)
        self.database_fleet_view_button = ttk.Button(
            selector, text="Fleet Assets", style="Selected.Segment.TButton",
            command=lambda: self._show_database_view("fleet"),
        )
        self.database_fleet_view_button.pack(side="left", padx=(0, 4))
        self.database_tools_view_button = ttk.Button(
            selector, text="Tools & Calibration", style="Segment.TButton",
            command=lambda: self._show_database_view("tools"),
        )
        self.database_tools_view_button.pack(side="left")
        self.database_fleet_frame.pack(fill="both", expand=True)
        self.database_toolbar_surface = RoundedSurface(
            self.database_fleet_frame, theme=self.theme, radius=11, fill=self.theme["raised"], padding=8, elevation=1, auto_height=True,
        )
        self.database_toolbar_surface.pack(fill="x", padx=12, pady=(10, 6))
        toolbar = self.database_toolbar_surface.content
        ttk.Label(toolbar, text="Fleet", style="Field.TLabel").pack(side="left", padx=(0, 14))
        self.database_search_var = tk.StringVar()
        search = ttk.Entry(toolbar, textvariable=self.database_search_var, width=16, style="Rounded.TEntry")
        search.pack(side="left", padx=(8, 10))
        search.bind("<Return>", lambda _event: self._refresh_database_table())
        ttk.Button(toolbar, text="Search", command=self._refresh_database_table, style="PolishUtility.TButton").pack(side="left", padx=3)
        ttk.Button(toolbar, text="Refresh", command=self._refresh_database_table, style="PolishUtility.TButton").pack(side="left", padx=3)
        ttk.Button(toolbar, text="Add Trackable Field", command=self._add_database_field, style="PolishUtility.TButton").pack(side="right", padx=3)
        ttk.Button(toolbar, text="Export XLSX", command=self._export_database, style="PolishUtility.TButton").pack(side="right", padx=3)
        ttk.Button(toolbar, text="Import XLSX", command=self._import_database, style="PolishUtility.TButton").pack(side="right", padx=3)

        pane = ttk.Panedwindow(self.database_fleet_frame, orient="vertical")
        pane.pack(fill="both", expand=True, padx=12, pady=(0, 6))
        self.database_table_surface = RoundedSurface(
            pane, theme=self.theme, radius=11, fill=self.theme["input"], padding=6, elevation=2,
        )
        table_frame = self.database_table_surface.content
        self.database_editor_surface = RoundedSurface(
            pane, theme=self.theme, radius=11, fill=self.theme["surface"], padding=12, elevation=2,
        )
        actions = ttk.Frame(self.database_editor_surface.content, style="GlassContent.TFrame")
        actions.pack(side="bottom", fill="x", pady=(4, 0))
        ttk.Button(actions, text="Save Asset Updates", command=self._save_database_record, style="PolishPrimary.TButton").pack(side="right")
        ttk.Button(actions, text="Cancel", command=self._cancel_asset_edit,
                   style="PolishUtility.TButton").pack(side="right", padx=6)
        ttk.Button(actions, text="New Asset", command=lambda: self.add_new_asset(from_database=True),
                   style="PolishUtility.TButton").pack(side="left")
        editor = self._scrolling_fields(self.database_editor_surface.content)
        pane.add(self.database_table_surface, weight=4)
        pane.add(self.database_editor_surface, weight=1)
        self.asset_caption = tk.StringVar(value="Select a fleet asset or create a new one")
        ttk.Label(editor, textvariable=self.asset_caption, style="PaneTitle.TLabel").grid(
            row=0, column=0, columnspan=8, sticky="w", pady=(0, 8)
        )

        columns = ("unit", "owner", "type", "year", "make", "model", "plate", "vin", "dot")
        self.database_table = ttk.Treeview(
            table_frame, columns=columns, show="headings", selectmode="browse", style="Modern.Treeview",
        )
        headings = {
            "unit": "Unit", "owner": "Ownership", "type": "Unit Type", "year": "Year",
            "make": "Make", "model": "Model", "plate": "Plate / Tag", "vin": "VIN / Serial",
            "dot": "DOT Status",
        }
        widths = {"unit": 70, "owner": 125, "type": 100, "year": 65, "make": 110, "model": 120, "plate": 100, "vin": 180, "dot": 100}
        for column in columns:
            self.database_table.heading(column, text=headings[column])
            self.database_table.column(column, width=widths[column], minwidth=widths[column], anchor="w")
        db_vertical = ttk.Scrollbar(table_frame, orient="vertical", command=self.database_table.yview, style="Thin.Vertical.TScrollbar")
        db_horizontal = ttk.Scrollbar(table_frame, orient="horizontal", command=self.database_table.xview, style="Thin.Horizontal.TScrollbar")
        self.database_table.configure(yscrollcommand=db_vertical.set, xscrollcommand=db_horizontal.set)
        self.database_table.grid(row=0, column=0, sticky="nsew")
        db_vertical.grid(row=0, column=1, sticky="ns")
        db_horizontal.grid(row=1, column=0, sticky="ew")
        table_frame.rowconfigure(0, weight=1)
        table_frame.columnconfigure(0, weight=1)
        self.database_table.bind("<<TreeviewSelect>>", self._on_database_selection)

        self.database_field_definitions = (
            ("display_unit", "Unit Number"), ("asset_owner", "Ownership"),
            ("unit_type", "Unit Type"), ("year", "Year"),
            ("make", "Make"), ("model", "Model"),
            ("vehicle_type", "Vehicle / Equipment Type"), ("plate", "Plate / Tag"),
            ("vin", "VIN / Serial Number"), ("fuel_type", "Fuel Type"),
            ("next_dot", "Next DOT"), ("dot_status", "DOT Status"),
        )
        self.database_field_vars = {}
        for index, (field, label) in enumerate(self.database_field_definitions):
            row = (index // 4) * 2 + 1
            column = (index % 4) * 2
            ttk.Label(editor, text=label, style="Field.TLabel").grid(row=row, column=column, sticky="w", padx=(0, 6), pady=(0, 2))
            variable = tk.StringVar()
            self.database_field_vars[field] = variable
            if field == "asset_owner":
                widget = ttk.Combobox(editor, textvariable=variable, values=("", *owner_labels(self.config)), state="readonly", width=20, style="Rounded.TCombobox")
            else:
                widget = ttk.Entry(editor, textvariable=variable, width=22, style="Rounded.TEntry")
            widget.grid(row=row + 1, column=column, columnspan=2, sticky="ew", padx=(0, 12), pady=(0, 7))
        for column in range(8):
            editor.columnconfigure(column, weight=1)
        self.database_custom_frame = ttk.Frame(editor, style="GlassContent.TFrame")
        self.database_custom_frame.grid(row=7, column=0, columnspan=8, sticky="ew", pady=(2, 0))
        self.database_custom_vars: dict[int, tk.StringVar] = {}
        self.database_status_var = tk.StringVar(value="Select an asset to view or edit its database record.")
        ttk.Label(self.database_fleet_frame, textvariable=self.database_status_var, style="Status.TLabel", anchor="w").pack(
            side="bottom", fill="x", padx=12, pady=(0, 8), before=pane
        )
        self.database_rows: dict[str, int] = {}
        self._build_tools_database_view()

    def _show_database_view(self, view: str) -> None:
        self.database_fleet_frame.pack_forget()
        self.database_tools_frame.pack_forget()
        self.database_fleet_view_button.configure(style="Selected.Segment.TButton" if view == "fleet" else "Segment.TButton")
        self.database_tools_view_button.configure(style="Selected.Segment.TButton" if view == "tools" else "Segment.TButton")
        if view == "tools":
            self.database_tools_frame.pack(fill="both", expand=True)
            self._refresh_tools_table()
        else:
            self.database_fleet_frame.pack(fill="both", expand=True)
            self._refresh_database_table()

    def _build_tools_database_view(self) -> None:
        toolbar = ttk.Frame(self.database_tools_frame, style="Toolbar.TFrame", padding=(10, 8))
        toolbar.pack(fill="x", padx=12, pady=(6, 6))
        ttk.Label(toolbar, text="TOOLS & CALIBRATION", style="Field.TLabel").pack(side="left")
        self.tools_search_var = tk.StringVar()
        search = ttk.Entry(toolbar, textvariable=self.tools_search_var, width=28, style="Rounded.TEntry")
        search.pack(side="left", padx=(14, 6))
        search.bind("<Return>", lambda _event: self._refresh_tools_table())
        ttk.Button(toolbar, text="Search", command=self._refresh_tools_table, style="PolishUtility.TButton").pack(side="left", padx=3)
        ttk.Button(toolbar, text="Add Tool", command=self._add_tool_record, style="PolishSecondary.TButton").pack(side="right", padx=3)
        ttk.Button(toolbar, text="Export XLSX", command=self._export_tools_database, style="PolishUtility.TButton").pack(side="right", padx=3)
        ttk.Button(toolbar, text="Import XLSX", command=self._import_tools_database, style="PolishUtility.TButton").pack(side="right", padx=3)

        summary = ttk.Frame(self.database_tools_frame)
        summary.pack(fill="x", padx=12, pady=(0, 6))
        self.tool_status_vars = {}
        for code, label, color in (
            ("current", "Current", self.theme["success"]),
            ("due_soon", "Due Soon", self.theme["warning"]),
            ("expired", "Expired", self.theme["danger"]),
            ("no_date", "No Date", self.theme["muted"]),
            ("review", "Review", self.theme["warning"]),
            ("failed", "Failed", self.theme["danger"]),
        ):
            variable = tk.StringVar(value=f"{label}: 0")
            self.tool_status_vars[code] = variable
            ttk.Label(summary, textvariable=variable, style="Raised.TLabel", foreground=color, padding=(12, 7)).pack(side="left", fill="x", expand=True, padx=(0, 6))

        pane = ttk.Panedwindow(self.database_tools_frame, orient="vertical")
        pane.pack(fill="both", expand=True, padx=12, pady=(0, 6))
        table_frame = ttk.Frame(pane, style="Glass.TFrame", padding=6)
        editor = ttk.Frame(pane, style="Glass.TFrame", padding=12)
        pane.add(table_frame, weight=2)
        pane.add(editor, weight=3)
        columns = ("id", "description", "category", "maker", "model", "serial", "location", "due", "status")
        self.tools_table = ttk.Treeview(table_frame, columns=columns, show="headings", selectmode="browse", style="Modern.Treeview")
        headings = {"id": "Tool ID", "description": "Description", "category": "Category", "maker": "Manufacturer", "model": "Model", "serial": "Serial Number", "location": "Location", "due": "Due / Expires", "status": "Status"}
        widths = {"id": 95, "description": 190, "category": 100, "maker": 110, "model": 100, "serial": 120, "location": 110, "due": 105, "status": 105}
        for column in columns:
            self.tools_table.heading(column, text=headings[column])
            self.tools_table.column(column, width=widths[column], minwidth=70, anchor="w")
        scroll = ttk.Scrollbar(table_frame, orient="vertical", command=self.tools_table.yview, style="Thin.Vertical.TScrollbar")
        self.tools_table.configure(yscrollcommand=scroll.set)
        self.tools_table.grid(row=0, column=0, sticky="nsew")
        scroll.grid(row=0, column=1, sticky="ns")
        table_frame.rowconfigure(0, weight=1)
        table_frame.columnconfigure(0, weight=1)
        self.tools_table.bind("<<TreeviewSelect>>", self._on_tool_selection)
        for code, color in (("current", self.theme["success"]), ("due_soon", self.theme["warning"]), ("expired", self.theme["danger"]), ("no_date", self.theme["muted"]), ("failed", self.theme["danger"])):
            self.tools_table.tag_configure(code, foreground=color)

        editor.columnconfigure(0, weight=1, uniform="tool")
        editor.columnconfigure(1, weight=1, uniform="tool")
        editor.rowconfigure(0, weight=1)
        tool_panel = ttk.Frame(editor, style="GlassContent.TFrame")
        tool_panel.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        checks = ttk.Frame(tool_panel, style="GlassContent.TFrame")
        checks.pack(side="bottom", fill="x", pady=(5, 0))
        details = self._scrolling_fields(tool_panel)
        for column in range(4):
            details.columnconfigure(column, weight=1)
        history = ttk.Frame(editor, style="GlassContent.TFrame")
        history.grid(row=0, column=1, sticky="nsew")
        ttk.Label(details, text="Tool Details", style="PaneTitle.TLabel").grid(row=0, column=0, columnspan=4, sticky="w", pady=(0, 7))
        fields = (
            ("tool_id", "Tool ID"), ("description", "Description"), ("category", "Category"),
            ("manufacturer", "Manufacturer"), ("model", "Model"), ("serial_number", "Serial Number"),
            ("location", "Location"), ("custodian", "Custodian"),
            ("calibration_interval_months", "Interval Months"), ("notes", "Notes"),
        )
        self.tool_field_vars = {}
        for index, (field, label) in enumerate(fields):
            row, column = (index // 2) * 2 + 1, (index % 2) * 2
            ttk.Label(details, text=label, style="Field.TLabel").grid(row=row, column=column, columnspan=2, sticky="w")
            variable = tk.StringVar()
            self.tool_field_vars[field] = variable
            ttk.Entry(details, textvariable=variable, width=10, style="Rounded.TEntry").grid(row=row + 1, column=column, columnspan=2, sticky="ew", padx=(0, 8), pady=(2, 5))
        self.tool_required_var = tk.BooleanVar(value=True)
        self.tool_active_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(checks, text="Calibration required", variable=self.tool_required_var).pack(side="left")
        ttk.Checkbutton(checks, text="Active", variable=self.tool_active_var).pack(side="left", padx=12)
        ttk.Button(checks, text="Save Tool", command=self._save_tool_record, style="PolishPrimary.TButton").pack(side="right")
        ttk.Button(checks, text="Cancel", command=self._cancel_tool_edit, style="PolishUtility.TButton").pack(side="right", padx=4)
        self._tool_baseline = self._editor_values("tool")
        for column in range(4):
            details.columnconfigure(column, weight=1)

        header = ttk.Frame(history, style="GlassContent.TFrame")
        header.pack(fill="x", pady=(0, 7))
        ttk.Label(header, text="Calibration / Certification History", style="PaneTitle.TLabel").pack(side="left")
        ttk.Button(header, text="Add Record", command=self._add_tool_certification, style="PolishSecondary.TButton").pack(side="right")
        history_columns = ("type", "performed", "due", "result", "provider")
        self.tool_history_table = ttk.Treeview(history, columns=history_columns, show="headings", style="Modern.Treeview")
        for column, label, width in (("type", "Type", 95), ("performed", "Performed", 90), ("due", "Due", 90), ("result", "Result", 75), ("provider", "Provider", 130)):
            self.tool_history_table.heading(column, text=label)
            self.tool_history_table.column(column, width=width, anchor="w")
        history_scroll = ttk.Scrollbar(history, orient="horizontal", command=self.tool_history_table.xview, style="Thin.Horizontal.TScrollbar")
        history_scroll.pack(side="bottom", fill="x")
        self.tool_history_table.configure(xscrollcommand=history_scroll.set)
        self.tool_history_table.pack(fill="both", expand=True)
        self.tools_rows = {}
        self.active_tool_id = None
        self.tools_status_var = tk.StringVar(value="No tool records loaded.")
        ttk.Label(self.database_tools_frame, textvariable=self.tools_status_var, style="Status.TLabel").pack(side="bottom", before=pane, fill="x", padx=12, pady=(0, 8))

    def _editor_values(self, editor):
        if editor == "tool":
            return tuple(v.get() for v in self.tool_field_vars.values()) + (self.tool_required_var.get(), self.tool_active_var.get())
        return tuple(v.get() for v in (*self.database_field_vars.values(), *self.database_custom_vars.values()))

    def _confirm_editor_change(self, editor):
        saved = getattr(self, f"_{editor}_baseline", None)
        if saved is None or saved == self._editor_values(editor):
            return True
        return messagebox.askyesno("Unsaved changes", f"Discard changes to the {editor} record?", parent=self.root)

    def _cancel_tool_edit(self):
        self._tool_baseline = None
        if self._selected_tool_id() is None:
            self._new_tool_record()
        else:
            self._on_tool_selection()

    def _cancel_asset_edit(self):
        self._asset_baseline = None
        if self._selected_database_id() is None:
            self._clear_asset_editor()
        else:
            self._on_database_selection()

    def _clear_asset_editor(self):
        self._editing_asset = self._asset_baseline = None
        self.asset_caption.set("Select a fleet asset or create a new one")
        for variable in self.database_field_vars.values():
            variable.set("")
        for child in self.database_custom_frame.winfo_children():
            child.destroy()
        self.database_custom_vars.clear()

    def _tool_status(self, tool_id: int):
        history = list_tool_certifications(self.database, tool_id)
        return history_status(history, required=get_tool(self.database, tool_id)["calibration_required"])

    def _refresh_tools_table(self) -> None:
        if not hasattr(self, "tools_table"):
            return
        if not self._confirm_editor_change("tool"):
            return
        if self.active_tool_id is None:
            self._new_tool_record()
        self._tool_baseline = None if self.active_tool_id is not None else self._editor_values("tool")
        self.tools_table.delete(*self.tools_table.get_children())
        self.tools_rows.clear()
        try:
            ensure_tools_schema(self.database)
            tools = list_tools(self.database, self.tools_search_var.get())
            counts = {code: 0 for code in self.tool_status_vars}
            histories = certification_histories(self.database)
            for tool in tools:
                history = histories.get(tool["id"], [])
                status = history_status(history, required=tool["calibration_required"])
                if tool["active"] and status.code in counts:
                    counts[status.code] += 1
                due = history[0].get("due_date") if history else ""
                item_id = f"tool-{tool['id']}"
                self.tools_table.insert(
                    "", "end", iid=item_id, tags=(status.code,),
                    values=(
                        tool["display_tool_id"], tool["description"], tool["category"],
                        tool["manufacturer"], tool["model"], tool["serial_number"], tool["location"],
                        due or "—", status.label if tool["active"] else "Inactive",
                    ),
                )
                self.tools_rows[item_id] = tool["id"]
            if self.active_tool_id is not None:
                if self.active_tool_id not in self.tools_rows.values():
                    self._new_tool_record()
                else:
                    self.tools_table.selection_set(f"tool-{self.active_tool_id}")
            labels = {"review": "Review", "current": "Current", "due_soon": "Due Soon", "expired": "Expired", "no_date": "No Date", "failed": "Failed"}
            for code, variable in self.tool_status_vars.items():
                variable.set(f"{labels[code]}: {counts[code]}")
            inactive = sum(not tool["active"] for tool in tools)
            exempt = sum(tool["active"] and not tool["calibration_required"] for tool in tools)
            self.tools_status_var.set(f"{len(tools)} tools   ·   {inactive} inactive   ·   {exempt} exempt from calibration")
        except Exception as error:
            self._new_tool_record()
            self.tools_status_var.set(f"Tools database unavailable: {error}")

    def _selected_tool_id(self) -> int | None:
        selected = self.tools_table.selection()
        return self.tools_rows.get(selected[0]) if selected else None

    def _on_tool_selection(self, _event=None) -> None:
        tool_id = self._selected_tool_id()
        if tool_id is None:
            return
        if tool_id == self.active_tool_id and self._tool_baseline is not None:
            return
        if not self._confirm_editor_change("tool"):
            if self.active_tool_id is not None:
                self.tools_table.selection_set(f"tool-{self.active_tool_id}")
            else:
                self.tools_table.selection_remove(self.tools_table.selection())
            return
        try:
            tool = get_tool(self.database, tool_id)
            history = list_tool_certifications(self.database, tool_id)
        except Exception as error:
            self._new_tool_record()
            self.tools_status_var.set(f"Tool could not be loaded: {error}")
            return
        self.active_tool_id = tool_id
        for field, variable in self.tool_field_vars.items():
            key = "display_tool_id" if field == "tool_id" else field
            variable.set(tool.get(key) if tool.get(key) is not None else "")
        self.tool_required_var.set(tool["calibration_required"])
        self.tool_active_var.set(tool["active"])
        self._tool_baseline = self._editor_values("tool")
        self.tool_history_table.delete(*self.tool_history_table.get_children())
        for item in history:
            self.tool_history_table.insert(
                "", "end", values=(item["certificate_type"], item["performed_date"] or "—", item["due_date"] or "—", item["result"].title(), item["provider"]),
            )
        status = history_status(history, required=tool["calibration_required"])
        self.tools_status_var.set(f"{tool['display_tool_id']} • {status.message}")

    def _new_tool_record(self) -> None:
        self.active_tool_id = None
        self.tools_table.selection_remove(self.tools_table.selection())
        for variable in self.tool_field_vars.values():
            variable.set("")
        self.tool_required_var.set(True)
        self.tool_active_var.set(True)
        self.tool_history_table.delete(*self.tool_history_table.get_children())
        self._tool_baseline = self._editor_values("tool")
        self.tools_status_var.set("Enter the new tool details, then select Save Tool.")

    def _add_tool_record(self) -> None:
        has_new_details = self.active_tool_id is None and any(
            str(variable.get() or "").strip() for variable in self.tool_field_vars.values()
        )
        if has_new_details:
            self._save_tool_record()
        elif self._confirm_editor_change("tool"):
            self._new_tool_record()

    def _save_tool_record(self) -> None:
        values = {field: variable.get() for field, variable in self.tool_field_vars.items()}
        values["calibration_required"] = self.tool_required_var.get()
        values["active"] = self.tool_active_var.get()
        try:
            if self.active_tool_id is None:
                tool = create_tool(self.database, values)
            else:
                tool = update_tool(self.database, self.active_tool_id, values)
        except Exception as error:
            messagebox.showerror("Tool not saved", str(error), parent=self.root)
            return
        self._record_change("Tool saved", tool["display_tool_id"])
        self.active_tool_id = tool["id"]
        self._tool_baseline = None
        self._refresh_tools_table()
        item_id = f"tool-{tool['id']}"
        if self.tools_table.exists(item_id):
            self.tools_table.selection_set(item_id)
            self.tools_table.see(item_id)
            self._on_tool_selection()
        self.tools_status_var.set(f"Saved tool {tool['display_tool_id']}.")

    def _add_tool_certification(self) -> None:
        if self._tool_baseline is not None and self._tool_baseline != self._editor_values("tool"):
            messagebox.showinfo("Unsaved changes", "Save or cancel tool edits before adding a record.", parent=self.root)
            return
        tool_id = self._selected_tool_id() or self.active_tool_id
        if tool_id is None:
            messagebox.showinfo("Select a tool", "Select a tool before adding calibration history.", parent=self.root)
            return

        dialog = tk.Toplevel(self.root)
        dialog.title("Add Calibration Record")
        dialog.configure(background=self.theme["surface"])
        dialog.transient(self.root)
        dialog.resizable(False, False)
        dialog.grab_set()

        ttk.Label(dialog, text=f"Record for {get_tool(self.database, tool_id)['display_tool_id']}", style="PaneTitle.TLabel").grid(
            row=0, column=0, columnspan=2, sticky="w", padx=18, pady=(18, 12))

        fields = (
            ("certificate_type_var", "Type", "Calibration"),
            ("performed_date_var", "Performed Date (YYYY-MM-DD)", date.today().isoformat()),
            ("due_date_var", "Due / Expiration Date (YYYY-MM-DD)", ""),
            ("result_var", "Result", "unknown"),
            ("provider_var", "Provider (optional)", ""),
        )
        form_vars = {}
        for row, (name, label, default) in enumerate(fields, start=1):
            ttk.Label(dialog, text=label, style="Field.TLabel").grid(
                row=row, column=0, sticky="w", padx=(18, 10), pady=(4, 2))
            variable = tk.StringVar(value=default)
            form_vars[name] = variable
            if name == "certificate_type_var":
                widget = ttk.Combobox(dialog, textvariable=variable, values=("Calibration", "Certification"),
                                      state="readonly", style="Rounded.TCombobox", width=30)
            elif name == "result_var":
                widget = ttk.Combobox(dialog, textvariable=variable, values=("pass", "fail", "limited", "unknown"),
                                      state="readonly", style="Rounded.TCombobox", width=30)
            else:
                widget = ttk.Entry(dialog, textvariable=variable, style="Rounded.TEntry", width=32)
            widget.grid(row=row, column=1, sticky="ew", padx=(0, 18), pady=(4, 2))

        button_frame = ttk.Frame(dialog)
        button_frame.grid(row=len(fields) + 1, column=0, columnspan=2, sticky="e", padx=18, pady=(14, 18))
        ttk.Button(button_frame, text="Cancel", command=dialog.destroy, style="PolishUtility.TButton").pack(side="left", padx=(0, 8))

        def save() -> None:
            values = {name.replace("_var", ""): var.get() for name, var in form_vars.items()}
            try:
                add_tool_certification(self.database, tool_id, values)
            except Exception as error:
                messagebox.showerror("Calibration record not added", str(error), parent=dialog)
                return
            self._record_change("Calibration record saved", str(tool_id))
            dialog.destroy()
            self._refresh_tools_table()
            item_id = f"tool-{tool_id}"
            if self.tools_table.exists(item_id):
                self.tools_table.selection_set(item_id)
                self._on_tool_selection()

        ttk.Button(button_frame, text="Save Record", command=save, style="PolishPrimary.TButton").pack(side="right")
        dialog.protocol("WM_DELETE_WINDOW", dialog.destroy)
        dialog.wait_visibility()
        dialog.focus_set()

    def _import_tools_database(self) -> None:
        path = filedialog.askopenfilename(title="Import Tools & Calibration", filetypes=(("Excel workbook", "*.xlsx"),), parent=self.root)
        if not path:
            return
        self._import_job("Tool import", lambda: import_tools_workbook(path, self.database, confirm=self._worker_confirm),
                         self.tools_status_var, self._refresh_tools_table)

    def _export_tools_database(self) -> None:
        path = filedialog.asksaveasfilename(
            title="Export Tools & Calibration", defaultextension=".xlsx",
            filetypes=(("Excel workbook", "*.xlsx"),),
            initialfile=f"DocMarshal-Tools-{datetime.now():%Y-%m-%d}.xlsx", parent=self.root,
        )
        if not path:
            return
        try:
            export_tools_workbook(self.database, path)
        except Exception as error:
            messagebox.showerror("Tools export failed", str(error), parent=self.root)
            return
        self.tools_status_var.set(f"Tools and certification history exported to {path}")

    def _refresh_database_table(self) -> None:
        if not hasattr(self, "database_table"):
            return
        if not self._confirm_editor_change("asset"):
            return
        self._clear_asset_editor()
        self.database_table.delete(*self.database_table.get_children())
        self.database_rows.clear()
        try:
            records = list_unit_records(self.database, self.database_search_var.get())
        except Exception as error:
            self.database_status_var.set(f"Database unavailable: {error}")
            return
        for record in records:
            item_id = f"asset-{record['id']}"
            self.database_table.insert(
                "", "end", iid=item_id,
                values=(record["display_unit"] or "", owner_label(self.config, record["asset_owner"]), record["unit_type"] or "", record["year"] or "",
                        record["make"] or "", record["model"] or "", record["plate"] or "", record["vin"] or "", record["dot_status"] or ""),
            )
            self.database_rows[item_id] = record["id"]
        self.database_status_var.set(f"{len(records)} fleet assets   ·   Select one to edit" if records else "Use New Asset or Import XLSX to build your fleet.")

    def _selected_database_id(self) -> int | None:
        selected = self.database_table.selection()
        return self.database_rows.get(selected[0]) if selected else None

    def _on_database_selection(self, _event=None) -> None:
        unit_id = self._selected_database_id()
        if unit_id is None:
            return
        try:
            if self._editing_asset == unit_id and self._asset_baseline is not None:
                return
            if not self._confirm_editor_change("asset"):
                self.database_table.selection_set(f"asset-{self._editing_asset}")
                return
            record = get_unit_record(self.database, unit_id)
            fields = list_custom_fields(self.database)
        except Exception as error:
            self._clear_asset_editor()
            self.database_table.selection_remove(self.database_table.selection())
            self.database_status_var.set(f"Asset could not be loaded: {error}")
            return
        for field, _label in self.database_field_definitions:
            value = record.get(field) or ""
            if field == "asset_owner":
                self._stored_owner = value
                value = owner_label(self.config, value)
            self.database_field_vars[field].set(value)
        for child in self.database_custom_frame.winfo_children():
            child.destroy()
        self.database_custom_vars.clear()
        for index, field in enumerate(fields):
            column = (index % 4) * 2
            row = (index // 4) * 2
            label = f"{field['name']} ({field['field_type'].replace('_', '/')})"
            ttk.Label(self.database_custom_frame, text=label, style="Field.TLabel").grid(row=row, column=column, sticky="w", padx=(0, 6))
            variable = tk.StringVar(value=record["custom_values"].get(field["id"], ""))
            self.database_custom_vars[field["id"]] = variable
            ttk.Entry(self.database_custom_frame, textvariable=variable, style="Rounded.TEntry").grid(
                row=row + 1, column=column, columnspan=2, sticky="ew", padx=(0, 12), pady=(0, 6)
            )
        for column in range(8):
            self.database_custom_frame.columnconfigure(column, weight=1)
        self._editing_asset = unit_id
        self.asset_caption.set("Unit " + record["display_unit"] + "   ·   " + " ".join(
            str(record.get(key) or "") for key in ("year", "make", "model")).strip())
        self._asset_baseline = self._editor_values("asset")
        self.database_status_var.set(f"Editing unit {record['display_unit']}.")

    def _save_database_record(self) -> None:
        unit_id = self._selected_database_id()
        if unit_id is None:
            messagebox.showinfo("Select an asset", "Select an asset record to update.")
            return
        try:
            updated = update_unit_record(
                self.database,
                unit_id,
                {field: owner_key(self.config, variable.get(), self._stored_owner)
                 if field == "asset_owner" else variable.get() for field, variable in self.database_field_vars.items()},
                {field_id: variable.get() for field_id, variable in self.database_custom_vars.items()},
            )
        except Exception as error:
            messagebox.showerror("Asset update failed", str(error))
            return
        self._asset_baseline = None
        self._refresh_database_table()
        item_id = f"asset-{unit_id}"
        if self.database_table.exists(item_id):
            self.database_table.selection_set(item_id)
            self.database_table.see(item_id)
            self._on_database_selection()
        self._record_change("Unit updated", updated["display_unit"])
        self.database_status_var.set(f"Updated unit {updated['display_unit']}.")

    def _add_database_field(self) -> None:
        if not self._confirm_editor_change("asset"):
            return
        name = simpledialog.askstring("Add Trackable Field", "Field name:", parent=self.root)
        if not name:
            return
        field_type = simpledialog.askstring(
            "Trackable Field Type",
            "Type: text, date, number, or yes_no",
            initialvalue="text",
            parent=self.root,
        )
        if not field_type:
            return
        try:
            field = add_custom_field(self.database, name, field_type)
        except Exception as error:
            messagebox.showerror("Field not added", str(error))
            return
        self._asset_baseline = None
        self._record_change("Trackable field added", field["name"])
        self.database_status_var.set(f"Added trackable field: {field['name']}.")
        self._on_database_selection()

    def _import_database(self) -> None:
        path = filedialog.askopenfilename(
            title="Import Fleet Assets",
            filetypes=(("Excel workbook", "*.xlsx"),),
            parent=self.root,
        )
        if not path:
            return
        if not messagebox.askyesno(
            "Merge fleet workbook",
            "Validated rows will update matching unit numbers and add new units. The import is cancelled if an identifier conflict is found. Continue?",
            parent=self.root,
            icon="warning",
        ):
            return
        self._import_job("Fleet import", lambda: merge_fleet_workbook(path, self.database, profile=self.config),
                         self.database_status_var, self._refresh_database_table)

    def _export_database(self) -> None:
        path = filedialog.asksaveasfilename(
            title="Export Complete Fleet Database",
            defaultextension=".xlsx",
            filetypes=(("Excel workbook", "*.xlsx"),),
            initialfile=f"DocMarshal-Fleet-{datetime.now():%Y-%m-%d}.xlsx",
            parent=self.root,
        )
        if not path:
            return
        try:
            export_fleet_workbook(self.database, path, profile=self.config)
        except Exception as error:
            messagebox.showerror("Export failed", str(error))
            return
        self.database_status_var.set(f"Complete database exported to {path}")

    def _preferences_dialog(self):
        dialog = tk.Toplevel(self.root)
        dialog.title("Workspace preferences")
        dialog.configure(bg=self.theme["window"])
        dialog.transient(self.root)
        dialog.resizable(False, False)
        tabs = ttk.Notebook(dialog)
        tabs.pack(fill="both", expand=True, padx=16, pady=16)
        variables = {}
        for page in PAGES:
            frame = ttk.Frame(tabs, padding=18)
            tabs.add(frame, text=page)
            preference_fields(frame, page, self._pending_preferences, variables)

        def accept():
            try:
                values = preferences({"preferences": {k: var.get() for k, var in variables.items()}})
                if values["scan_enabled"] and not values["scanner_device"]:
                    raise ValueError("Choose a scanner or turn scanner controls off.")
            except ValueError as error:
                messagebox.showwarning("Check preferences", str(error), parent=dialog)
                return
            self._pending_preferences = values
            self._preferences_saved = False
            dialog.destroy()
            self.settings_status_var.set("Preferences changed. Save settings to keep them.")
        row = ttk.Frame(dialog, padding=(16, 0, 16, 16))
        row.pack(fill="x")
        ttk.Button(row, text="Apply", command=accept, style="PolishPrimary.TButton").pack(side="right")
        ttk.Button(row, text="Cancel", command=dialog.destroy).pack(side="right", padx=8)
        dialog.grab_set()

    def _build_settings_tab(self) -> None:
        self.settings_heading_surface = RoundedSurface(
            self.settings_tab, theme=self.theme, radius=11, fill=self.theme["raised"], padding=12, elevation=1, auto_height=True,
        )
        self.settings_heading_surface.pack(fill="x", padx=12, pady=(10, 6))
        heading = self.settings_heading_surface.content
        ttk.Button(heading, text="Maintenance", command=self._maintenance,
                   style="PolishSecondary.TButton").pack(side="right", padx=6)
        ttk.Button(heading, text="Preferences", command=self._preferences_dialog,
                   style="PolishPrimary.TButton").pack(side="right")
        ttk.Label(
            heading,
            text="INSTALLATION SETTINGS",
            style="Field.TLabel",
        ).pack(anchor="w")
        ttk.Label(
            heading,
            text="Storage and binder folders   ·   Changes apply after restart",
            style="Raised.TLabel",
        ).pack(anchor="w", pady=(3, 0))
        groups = ttk.Frame(self.settings_tab)
        groups.pack(fill="both", expand=True, padx=12, pady=(0, 6))
        self.settings_processing_surface = RoundedSurface(
            groups, theme=self.theme, radius=11, fill=self.theme["surface"], padding=14, elevation=2,
        )
        self.settings_processing_surface.pack(side="left", fill="both", expand=True, padx=(0, 4))
        processing_panel = self._scrolling_fields(self.settings_processing_surface.content)
        self.settings_binder_surface = RoundedSurface(
            groups, theme=self.theme, radius=11, fill=self.theme["surface"], padding=14, elevation=2,
        )
        self.settings_binder_surface.pack(side="left", fill="both", expand=True, padx=(4, 0))
        binder_panel = self._scrolling_fields(self.settings_binder_surface.content)
        ttk.Label(processing_panel, text="Document Processing", style="PaneTitle.TLabel").grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 9)
        )
        ttk.Label(binder_panel, text="Assets and Virtual Binders", style="PaneTitle.TLabel").grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 9)
        )
        self.settings_vars = {}
        self.settings_labels = {}
        processing_keys = {"scan_incoming", "scan_processed", "scan_approved", "scan_exceptions", "scan_review"}
        group_rows = {"processing": 0, "binder": 0}
        for definition in SETTING_DEFINITIONS:
            group_name = "processing" if definition["key"] in processing_keys else "binder"
            panel = processing_panel if group_name == "processing" else binder_panel
            row = group_rows[group_name]
            variable = tk.StringVar(value=str(self.config.get(definition["key"], "")))
            self.settings_vars[definition["key"]] = variable
            field_label = ttk.Label(panel, text=definition["label"], style="Field.TLabel")
            self.settings_labels[definition["key"]] = field_label
            field_label.grid(
                row=row * 2 + 1, column=0, columnspan=2, sticky="w", pady=(3, 2)
            )
            ttk.Entry(panel, textvariable=variable, style="Rounded.TEntry").grid(row=row * 2 + 2, column=0, sticky="ew", pady=(0, 7))
            ttk.Button(
                panel,
                text="Browse…",
                command=lambda item=definition: self._browse_setting(item),
                style="PolishUtility.TButton",
            ).grid(row=row * 2 + 2, column=1, padx=(8, 0), pady=(0, 7))
            group_rows[group_name] += 1
        processing_panel.columnconfigure(0, weight=1)
        binder_panel.columnconfigure(0, weight=1)
        self.settings_footer_surface = RoundedSurface(
            self.settings_tab, theme=self.theme, radius=11, fill=self.theme["navigation"], padding=8, elevation=2, auto_height=True,
        )
        self.settings_footer_surface.pack(side="bottom", fill="x", padx=12, pady=(0, 8), before=groups)
        settings_footer = self.settings_footer_surface.content
        self.settings_status_var = tk.StringVar(value="Settings are stored locally in config.json and are not published.")
        ttk.Label(settings_footer, textvariable=self.settings_status_var, style="Navigation.TLabel", anchor="w").pack(
            side="left", fill="x", expand=True
        )
        ttk.Button(settings_footer, text="Validate Paths", command=self._validate_settings_paths, style="PolishUtility.TButton").pack(side="right", padx=6)
        ttk.Button(settings_footer, text="Save Settings", command=self._save_settings, style="PolishPrimary.TButton").pack(side="right")

    def _browse_setting(self, definition: dict) -> None:
        current = self.settings_vars[definition["key"]].get()
        if definition["kind"] == "directory":
            selected = filedialog.askdirectory(title=definition["label"], initialdir=current or None, parent=self.root)
        else:
            selected = filedialog.askopenfilename(title=definition["label"], initialfile=Path(current).name if current else None, parent=self.root)
        if selected:
            self.settings_vars[definition["key"]].set(selected)

    def _save_settings(self) -> None:
        if self.config.get("mode") == "demo":
            messagebox.showinfo("Temporary demo", "Start a regular workspace to keep changes to settings.", parent=self.root)
            return
        if self.config_path is None:
            messagebox.showerror("Settings unavailable", "This DocMarshal instance was not launched from a configuration file.")
            return
        try:
            if not self._validate_settings_paths(silent=True):
                return
            save_user_settings(
                self.config_path,
                dict(self.config, preferences=self._pending_preferences),
                {key: variable.get() for key, variable in self.settings_vars.items()},
            )
        except Exception as error:
            messagebox.showerror("Settings not saved", str(error))
            return
        self._preferences_saved = True
        self._record_change("Settings saved")
        self.settings_status_var.set("Settings saved. Restart DocMarshal to apply the updated paths safely.")

    def _validate_settings_paths(self, *, silent=False):
        errors = check_settings_paths({key: var.get() for key, var in self.settings_vars.items()})
        issues = []
        for item in SETTING_DEFINITIONS:
            key = item["key"]
            if key in errors:
                issues.append(f"{item['label']} — {errors[key]}")
            if hasattr(self, "settings_labels"):
                self.settings_labels[key].configure(
                    text=item["label"] + ("  ·  Check path" if key in errors else "  ✓"),
                    foreground=self.theme["warning" if key in errors else "teal"],
                )
        self.settings_status_var.set(f"Check {len(errors)} paths." if errors else "Paths verified.")
        if issues:
            messagebox.showwarning("Check installation paths", "\n\n".join(issues), parent=self.root)
        elif not silent:
            messagebox.showinfo("Paths verified", "Folders and files are accessible.", parent=self.root)
        return not errors

    def _build_binder_tab(self) -> None:
        pane = ttk.Panedwindow(self.binder_tab, orient="horizontal")
        pane.pack(fill="both", expand=True, padx=12, pady=(10, 8))
        self.binder_shelf_surface = RoundedSurface(pane, theme=self.theme, radius=11, fill=self.theme["surface"], padding=10, elevation=2)
        shelf = self.binder_shelf_surface.content
        self.binder_viewer_surface = RoundedSurface(pane, theme=self.theme, radius=11, fill=self.theme["surface"], padding=10, elevation=2)
        viewer = self.binder_viewer_surface.content
        pane.add(self.binder_shelf_surface, weight=1)
        pane.add(self.binder_viewer_surface, weight=4)
        pane.bind("<Map>", lambda event: pane.after_idle(
            lambda: pane.sashpos(0, min(375, max(260, int(pane.winfo_width() * .26))))))
        ttk.Label(shelf, text="Virtual Binder Shelves", style="PaneTitle.TLabel").pack(anchor="w", pady=(0, 8))
        shelf_selector = ttk.Frame(shelf, style="GlassContent.TFrame")
        shelf_selector.pack(fill="x", pady=(0, 8))
        self.fleet_binder_button = ttk.Button(
            shelf_selector, text="Fleet", style="Selected.Segment.TButton",
            command=lambda: self._set_binder_mode("fleet"),
        )
        self.fleet_binder_button.pack(side="left", fill="x", expand=True, padx=(0, 3))
        self.tool_binder_button = ttk.Button(
            shelf_selector, text="Tools", style="Segment.TButton",
            command=lambda: self._set_binder_mode("tools"),
        )
        self.tool_binder_button.pack(side="left", fill="x", expand=True, padx=(3, 0))
        viewer_header = ttk.Frame(viewer, style="GlassContent.TFrame")
        viewer_header.pack(fill="x", pady=(0, 8))
        ttk.Label(viewer_header, text="Document Viewer", style="PaneTitle.TLabel").pack(side="left")
        ttk.Button(viewer_header, text="Recent", command=lambda: self._gallery(True),
                   style="PolishUtility.TButton").pack(side="right")
        ttk.Button(viewer_header, text="Thumbnails", command=self._gallery,
                   style="PolishSecondary.TButton").pack(side="right", padx=6)
        shelf_toolbar = ttk.Frame(shelf, style="GlassContent.TFrame")
        shelf_toolbar.pack(fill="x", pady=(0, 8))
        self.binder_filter_var = tk.StringVar()
        binder_filter = ttk.Entry(shelf_toolbar, textvariable=self.binder_filter_var, width=12, style="Rounded.TEntry")
        binder_filter.pack(side="left", fill="x", expand=True)
        binder_filter.bind("<Return>", lambda _event: self._refresh_binder_shelf())
        ttk.Button(
            shelf_toolbar, text="Find", command=self._refresh_binder_shelf,
            style="PolishUtility.TButton",
        ).pack(side="left", padx=(6, 0))
        shelf_frame = ttk.Frame(shelf, style="GlassContent.TFrame")
        shelf_frame.pack(fill="both", expand=True)
        self.binder_shelf = tk.Canvas(
            shelf_frame,
            width=230,
            background=self.theme["input"],
            highlightthickness=0,
        )
        shelf_scroll = ttk.Scrollbar(shelf_frame, orient="vertical", command=self.binder_shelf.yview, style="Thin.Vertical.TScrollbar")
        self.binder_shelf.configure(yscrollcommand=shelf_scroll.set)
        self._bind_canvas_mouse_wheel(self.binder_shelf)
        self.binder_shelf.pack(side="left", fill="both", expand=True)
        shelf_scroll.pack(side="right", fill="y")
        self.binder_shelf.configure(takefocus=True, highlightthickness=1, highlightbackground=self.theme["border"],
                                    highlightcolor=self.theme["border_focus"])
        self.binder_shelf.bind("<Configure>", lambda event: self._draw_binder_shelf())
        self.binder_shelf.bind("<Down>", lambda e: self._step_binder(1))
        self.binder_shelf.bind("<Up>", lambda e: self._step_binder(-1))
        self.binder_shelf.bind("<Button-1>", self._select_binder_from_shelf)
        self.binder_shelf.bind("<Motion>", self._hover_binder_shelf)
        self.binder_shelf.bind("<Leave>", self._leave_binder_shelf)
        self._binder_hover_index = None
        self._binder_selected_index = None
        self._binder_selected_identity = None

        self.binder_title_var = tk.StringVar(value="Select a binder from the shelf")
        ttk.Label(viewer, textvariable=self.binder_title_var, style="Header.TLabel").pack(anchor="w", pady=(0, 8))
        self.binder_toolbar_surface = RoundedSurface(viewer, theme=self.theme, radius=10, fill=self.theme["raised"], padding=7, elevation=1, auto_height=True)
        self.binder_toolbar_surface.pack(fill="x", pady=(0, 8))
        document_bar = self.binder_toolbar_surface.content
        ttk.Label(document_bar, text="Document", style="Field.TLabel").pack(side="left")
        self.binder_document_var = tk.StringVar()
        self.binder_document_box = ttk.Combobox(document_bar, width=5, textvariable=self.binder_document_var, state="readonly", style="Rounded.TCombobox")
        self.binder_document_box.pack(side="left", fill="x", expand=True, padx=(8, 0))
        self.binder_document_box.bind("<<ComboboxSelected>>", lambda _event: self._select_binder_document())
        ttk.Button(
            document_bar, text="Zoom Out", command=lambda: self._change_binder_zoom(-0.25),
            style="PolishUtility.TButton",
        ).pack(side="left", padx=(10, 3))
        self.binder_zoom_var = tk.StringVar(value="100%")
        ttk.Label(document_bar, textvariable=self.binder_zoom_var, style="Glass.TLabel", width=6, anchor="center").pack(side="left")
        ttk.Button(document_bar, text="Fit Page", command=self._fit_binder_page, style="PolishUtility.TButton").pack(side="left", padx=3)
        ttk.Button(
            document_bar, text="Zoom In", command=lambda: self._change_binder_zoom(0.25),
            style="PolishUtility.TButton",
        ).pack(side="left", padx=3)
        self.binder_print_button = ttk.Button(
            document_bar,
            text="Print",
            command=self.print_active_binder_document,
            style="PolishUtility.TButton",
        )
        self.binder_print_button.configure(state="disabled")
        self.binder_print_button.pack(side="right", before=self.binder_document_box, padx=(7, 0))

        page_area = ttk.Frame(viewer, style="GlassContent.TFrame")
        page_area.pack(fill="both", expand=True)
        canvas_frame = ttk.Frame(page_area, style="GlassContent.TFrame")
        canvas_frame.pack(side="left", fill="both", expand=True)
        self.binder_page_canvas = tk.Canvas(
            canvas_frame,
            background=self.theme["input"],
            highlightthickness=0,
        )
        binder_vertical = ttk.Scrollbar(canvas_frame, orient="vertical", command=self.binder_page_canvas.yview, style="Thin.Vertical.TScrollbar")
        binder_horizontal = ttk.Scrollbar(canvas_frame, orient="horizontal", command=self.binder_page_canvas.xview, style="Thin.Horizontal.TScrollbar")
        self.binder_page_canvas.configure(
            yscrollcommand=binder_vertical.set,
            xscrollcommand=binder_horizontal.set,
        )
        self._bind_canvas_mouse_wheel(self.binder_page_canvas)
        self.binder_page_canvas.grid(row=0, column=0, sticky="nsew")
        binder_vertical.grid(row=0, column=1, sticky="ns")
        binder_horizontal.grid(row=1, column=0, sticky="ew")
        canvas_frame.rowconfigure(0, weight=1)
        canvas_frame.columnconfigure(0, weight=1)
        self._set_binder_page_message("Choose a binder tab and PDF to view one page at a time.")
        self.binder_page_canvas.bind("<Configure>", self._resize_binder)
        tabs = ttk.Frame(page_area, style="GlassContent.TFrame")
        tabs.pack(side="right", fill="y", padx=(10, 0))
        self.binder_section_buttons = []
        self.binder_tabs_frame = tabs
        for label, folder in BINDER_SECTIONS:
            button = ttk.Button(
                tabs, text=label, command=lambda selected=folder: self._open_binder_section(selected),
                style="PolishUtility.TButton",
            )
            button.pack(fill="x", pady=(0, 8))
            self.binder_section_buttons.append(button)

        navigation = ttk.Frame(viewer, style="GlassContent.TFrame")
        navigation.pack(fill="x", pady=(8, 0))
        ttk.Button(
            navigation, text="‹ Previous Page", command=lambda: self._turn_binder_page(-1),
            style="PolishUtility.TButton",
        ).pack(side="left")
        self.binder_page_status_var = tk.StringVar(value="No document selected")
        ttk.Label(navigation, textvariable=self.binder_page_status_var, style="Glass.TLabel").pack(side="left", expand=True)
        ttk.Button(
            navigation, text="Next Page ›", command=lambda: self._turn_binder_page(1),
            style="PolishUtility.TButton",
        ).pack(side="right")
        self.binder_records: list[dict] = []
        self.active_binder: dict | None = None
        self.active_binder_section: str | None = None
        self.binder_document_paths: dict[str, Path] = {}
        self.active_binder_pdf: Path | None = None
        self.binder_page_index = 0
        self.binder_page_count = 0
        self.binder_page_image = None
        self.binder_zoom_factor = 1.0
        self.binder_mode = "fleet"

    def _resize_binder(self, event):
        if self.active_binder_pdf and self.binder_zoom_factor == 1:
            self._render_active_binder_page()
        elif not self.active_binder:
            self._set_binder_page_message("Choose a binder from the shelf.")

    def _binder_sections(self):
        return TOOL_BINDER_SECTIONS if getattr(self, "binder_mode", "fleet") == "tools" else BINDER_SECTIONS

    def _clear_binder_document(self):
        self.active_binder_pdf = self.active_binder_section = None
        self.binder_document_paths = {}
        self.binder_page_index = self.binder_page_count = 0
        self.binder_page_image = None
        if hasattr(self, "binder_print_button"):
            self.binder_print_button.configure(state="disabled")
            self.binder_title_var.set("Select a binder")
            self.binder_document_box.configure(values=())
            self.binder_document_var.set("")
            self._set_binder_page_message("Select a binder from the shelf.")

    def _set_binder_mode(self, mode: str) -> None:
        self._clear_binder_document()
        self.binder_mode = mode
        self.fleet_binder_button.configure(style="Selected.Segment.TButton" if mode == "fleet" else "Segment.TButton")
        self.tool_binder_button.configure(style="Selected.Segment.TButton" if mode == "tools" else "Segment.TButton")
        self._binder_selected_identity = None
        self._binder_selected_index = None
        self.active_binder = None
        self.active_binder_section = None
        self.binder_document_box.configure(values=())
        self.binder_document_var.set("")
        for button in self.binder_section_buttons:
            button.destroy()
        self.binder_section_buttons = []
        for label, folder in self._binder_sections():
            button = ttk.Button(
                self.binder_tabs_frame, text=label,
                command=lambda selected=folder: self._open_binder_section(selected),
                style="PolishUtility.TButton",
            )
            button.pack(fill="x", pady=(0, 8))
            self.binder_section_buttons.append(button)
        self._refresh_binder_shelf()
        self._set_binder_page_message("Select a binder from the shelf.")

    def _refresh_binder_shelf(self) -> None:
        if not hasattr(self, "binder_shelf"):
            return
        try:
            all_records = (
                list_tool_binders(self.database, self.tool_root)
                if getattr(self, "binder_mode", "fleet") == "tools"
                else list_binders(self.database, self.unit_root, self.farm_unit_root)
            )
        except Exception as error:
            self.binder_page_status_var.set(f"Binder shelf unavailable: {error}")
            self._clear_binder_document()
            self.binder_records = []
            self.active_binder = None
            self._binder_selected_identity = None
            self._binder_selected_index = None
            self._binder_hover_index = None
            self._draw_binder_shelf()
            return
        query = self.binder_filter_var.get().strip().casefold()
        binder_mode = getattr(self, "binder_mode", "fleet")
        identity_field = "tool_id" if binder_mode == "tools" else "unit"
        self.binder_records = [
            record for record in all_records
            if query in record[identity_field].casefold()
            or (binder_mode == "tools" and query in record["description"].casefold())
        ]
        self._binder_hover_index = None
        self._binder_selected_index = next(
            (
                index
                for index, record in enumerate(self.binder_records)
                if self._binder_identity(record) == self._binder_selected_identity
            ),
            None,
        )
        if self._binder_selected_index is None and self._binder_selected_identity is not None:
            self._binder_selected_identity = None
            self.active_binder = None
            self._clear_binder_document()
        elif self._binder_selected_index is not None:
            record = self.binder_records[self._binder_selected_index]
            if not record["available"] or (self.active_binder and self.active_binder["folder"] != record["folder"]):
                self._clear_binder_document()
            self.active_binder = record
        self._draw_binder_shelf()
        available = sum(1 for record in all_records if record["available"])
        visible = f"{len(self.binder_records)} shown • " if query else ""
        self.binder_page_status_var.set(
            f"{visible}{available} binder folder(s) available • {len(all_records)} database record(s)."
        )

    def _draw_binder_shelf(self) -> None:
        self.binder_shelf.delete("all")
        width = max(210, self.binder_shelf.winfo_width())
        y = 12
        for index, binder in enumerate(self.binder_records):
            selected = index == self._binder_selected_index
            hovered = index == self._binder_hover_index
            fill = self.theme["selected"] if selected else self.theme["surface_hover"] if hovered else self.theme["raised"]
            if self.binder_mode == "tools":
                accent = {
                    "current": self.theme["success"], "due_soon": self.theme["warning"],
                    "expired": self.theme["danger"], "failed": self.theme["danger"],
                    "no_date": self.theme["muted"], "review": self.theme["warning"], "exempt": self.theme["muted"],
                }[binder["status"].code]
            else:
                accent = self.theme["teal"] if binder["available"] else self.theme["muted"]
            tag = f"binder-{index}"
            _rounded_rectangle(self.binder_shelf, 10, y, width - 12, y + 44, radius=9, fill=fill, outline=fill, tags=("binder", tag))
            _rounded_rectangle(self.binder_shelf, 14, y + 10, 18, y + 34, radius=2, fill=accent, outline=accent, tags=("binder", tag))
            suffix = "" if binder["available"] else "  •  folder missing"
            title = f"TOOL {binder['tool_id']}" if self.binder_mode == "tools" else f"UNIT {binder['unit']}"
            if self.binder_mode == "tools":
                suffix = f"  •  {binder['status'].label}" + suffix
            self.binder_shelf.create_text(
                26, y + 21, anchor="w", text=f"{title}{suffix}",
                fill=self.theme["text"], font=("Segoe UI", 10, "bold"), tags=("binder", tag),
            )
            y += 52
        self.binder_shelf.configure(scrollregion=(0, 0, width, max(y, 1)))

    @staticmethod
    def _binder_identity(binder: dict) -> tuple[str, str]:
        return str(binder.get("tool_id", binder.get("unit", ""))), str(binder["folder"])

    def _hover_binder_shelf(self, event) -> None:
        canvas_y = self.binder_shelf.canvasy(event.y)
        index = int((canvas_y - 12) // 52) if canvas_y >= 12 else None
        if index is not None and not 0 <= index < len(self.binder_records):
            index = None
        if index != self._binder_hover_index:
            self._binder_hover_index = index
            self._draw_binder_shelf()

    def _leave_binder_shelf(self, _event=None) -> None:
        if self._binder_hover_index is not None:
            self._binder_hover_index = None
            self._draw_binder_shelf()

    def _select_binder_from_shelf(self, _event=None) -> None:
        tags = self.binder_shelf.gettags("current")
        index_tag = next((tag for tag in tags if tag.startswith("binder-")), None)
        if index_tag is None:
            return
        if hasattr(self.binder_shelf, "focus_set"):
            self.binder_shelf.focus_set()
        self._activate_binder(int(index_tag.split("-", 1)[1]))

    def _step_binder(self, step):
        if self.binder_records:
            current = self._binder_selected_index
            index = 0 if current is None else max(0, min(len(self.binder_records) - 1, current + step))
            self._activate_binder(index)
            self.binder_shelf.yview_moveto(max(0, index - 1) / len(self.binder_records))
        return "break"

    def _activate_binder(self, selected_index):
        if not 0 <= selected_index < len(self.binder_records):
            return
        self._clear_binder_document()
        self._binder_selected_index = selected_index
        binder = self.binder_records[selected_index]
        self._binder_selected_identity = self._binder_identity(binder)
        self.active_binder = binder
        self._draw_binder_shelf()
        if self.binder_mode == "tools":
            self.binder_title_var.set(f"Tool {binder['tool_id']}  •  {binder['description']}  •  {binder['status'].message}")
        else:
            self.binder_title_var.set(f"Unit {binder['unit']}  •  {owner_label(getattr(self, 'config', {}), binder['owner']) or 'Unassigned ownership'}")
        if not binder["available"]:
            self._set_binder_page_message("The canonical binder folder has not been created yet.")
            self.binder_page_status_var.set(str(binder["folder"]))
            self.binder_document_box.configure(values=())
            self.binder_document_var.set("")
            return
        self._open_binder_section(self._binder_sections()[0][1])

    def _set_binder_page_message(self, message: str) -> None:
        self.binder_page_image = None
        self.binder_page_canvas.delete("all")
        width = max(300, self.binder_page_canvas.winfo_width())
        height = max(300, self.binder_page_canvas.winfo_height())
        self.binder_page_canvas.create_text(
            width // 2,
            height // 2,
            text=message,
            fill=self.theme["muted"],
            font=("Segoe UI", 11),
            justify="center",
            width=max(260, width - 60),
        )
        self.binder_page_canvas.configure(scrollregion=(0, 0, width, height))

    def _open_binder_section(
        self,
        section_folder: str,
        *,
        document_index: int = 0,
        last_page: bool = False,
    ) -> None:
        if self.active_binder is None or not self.active_binder["available"]:
            return
        self.active_binder_pdf = None
        if hasattr(self, "binder_print_button"):
            self.binder_print_button.configure(state="disabled")
            for button, (_, folder) in zip(self.binder_section_buttons, self._binder_sections()):
                button.configure(style="Selected.Segment.TButton" if folder == section_folder else "PolishUtility.TButton")
        self.active_binder_section = section_folder
        try:
            documents = list_binder_documents(self.active_binder["folder"], section_folder)
        except Exception as error:
            self._clear_binder_document()
            self.binder_page_status_var.set(f"Binder tab unavailable: {error}")
            return
        self.binder_document_paths = {path.name: path for path in documents}
        self.binder_document_box.configure(values=tuple(self.binder_document_paths))
        self.binder_document_var.set(documents[0].name if documents else "")
        label = next(label for label, folder in self._binder_sections() if folder == section_folder)
        if not documents:
            self.active_binder_pdf = None
            self.binder_page_index = 0
            self.binder_page_count = 0
            self.binder_page_image = None
            self._set_binder_page_message(f"No PDF documents in the {label} tab.\n\nUse Next Page to continue to the next category.")
            identity = self.active_binder.get("tool_id", self.active_binder.get("unit", ""))
            self.binder_page_status_var.set(f"{identity} • {label} • 0 documents")
            return
        document_index = min(max(document_index, 0), len(documents) - 1)
        self.binder_document_var.set(documents[document_index].name)
        self._select_binder_document(last_page=last_page)

    def _select_binder_document(self, *, last_page: bool = False) -> None:
        self.active_binder_pdf = self.binder_document_paths.get(self.binder_document_var.get())
        self.binder_page_index = 0
        self._render_active_binder_page()
        self._record_recent()
        if last_page and self.binder_page_count > 1:
            self.binder_page_index = self.binder_page_count - 1
            self._render_active_binder_page()

    def _turn_binder_page(self, direction: int) -> None:
        if self.active_binder is None or self.active_binder_section is None:
            return
        section_index = next(
            index for index, (_label, folder) in enumerate(self._binder_sections()) if folder == self.active_binder_section
        )
        page_counts = []
        documents_by_section = []
        for _label, folder in self._binder_sections():
            documents = list_binder_documents(self.active_binder["folder"], folder)
            documents_by_section.append(documents)
            page_counts.append(
                tuple(
                    self.binder_page_count if path == self.active_binder_pdf and self.binder_page_count else 1
                    for path in documents
                )
            )
        current_documents = documents_by_section[section_index]
        document_index = (
            current_documents.index(self.active_binder_pdf)
            if self.active_binder_pdf in current_documents
            else None
        )
        page_index = self.binder_page_index if document_index is not None else None
        target_section, target_document, target_page = advance_binder_position(
            page_counts,
            section_index,
            document_index,
            page_index,
            direction,
        )
        if (target_section, target_document, target_page) == (section_index, document_index, page_index):
            return
        if target_section != section_index:
            self._open_binder_section(
                self._binder_sections()[target_section][1],
                document_index=target_document or 0,
                last_page=direction < 0 and target_document is not None,
            )
            return
        if target_document != document_index and target_document is not None:
            self.binder_document_var.set(current_documents[target_document].name)
            self._select_binder_document(last_page=direction < 0)
            return
        if target_page is not None:
            self.binder_page_index = target_page
            self._render_active_binder_page()

    def _change_binder_zoom(self, delta: float) -> None:
        self.binder_zoom_factor = min(4.0, max(0.25, self.binder_zoom_factor + delta))
        self.binder_zoom_var.set(f"{round(self.binder_zoom_factor * 100):d}%")
        self._render_active_binder_page()

    def _fit_binder_page(self) -> None:
        self.binder_zoom_factor = 1.0
        self.binder_zoom_var.set("100%")
        self._render_active_binder_page()

    def print_active_binder_document(self) -> None:
        current = self.active_binder_pdf
        if current is None:
            messagebox.showinfo("No PDF selected", "Select a PDF in the Virtual Binder before printing.")
            return
        current = Path(current)
        if hasattr(self, "active_binder") and (
            not self.active_binder or not self.active_binder_section or not self.binder_page_image
            or current != self.binder_document_paths.get(self.binder_document_var.get())
            or current.resolve().parent != (self.active_binder["folder"] / self.active_binder_section).resolve()
        ):
            self._clear_binder_document()
            return
        if not current.is_file():
            messagebox.showerror("PDF unavailable", f"Cannot find the current Binder PDF:\n{current}")
            return
        try:
            launch_pdf_print_dialog(current)
        except PrintLaunchError as error:
            messagebox.showerror("Print dialog unavailable", str(error))
            return
        self.binder_page_status_var.set(f"Print dialog opened for {current.name}.")

    def _render_active_binder_page(self) -> None:
        if self.active_binder_pdf is None or self.active_binder_section is None or self.active_binder is None:
            return
        expected_folder = self.active_binder["folder"] / self.active_binder_section
        width = max(300, self.binder_page_canvas.winfo_width() - 20)
        height = max(300, self.binder_page_canvas.winfo_height() - 20)
        try:
            rendered = render_binder_page(
                self.active_binder_pdf,
                expected_folder,
                self.binder_page_index,
                max_width=width,
                max_height=height,
                zoom_factor=self.binder_zoom_factor,
            )
            encoded = base64.b64encode(rendered["png"])
            self.binder_page_image = tk.PhotoImage(data=encoded)
            self.binder_print_button.configure(state="normal")
        except Exception as error:
            self.binder_page_image = None
            self._set_binder_page_message(f"This PDF page could not be rendered.\n\n{error}")
            self.binder_print_button.configure(state="disabled")
            self.binder_page_status_var.set("Page rendering failed")
            return
        self.binder_page_count = rendered["page_count"]
        self.binder_page_canvas.delete("all")
        canvas_width = max(1, self.binder_page_canvas.winfo_width())
        canvas_height = max(1, self.binder_page_canvas.winfo_height())
        x = max(10, (canvas_width - rendered["width"]) // 2)
        y = max(10, (canvas_height - rendered["height"]) // 2)
        self.binder_page_canvas.create_image(x, y, image=self.binder_page_image, anchor="nw")
        self.binder_page_canvas.configure(
            scrollregion=(
                0,
                0,
                max(canvas_width, x + rendered["width"] + 10),
                max(canvas_height, y + rendered["height"] + 10),
            )
        )
        self.binder_page_canvas.xview_moveto(0)
        self.binder_page_canvas.yview_moveto(0)
        label = next(label for label, folder in self._binder_sections() if folder == self.active_binder_section)
        self.binder_page_status_var.set(
            f"{label} • {self.active_binder_pdf.name} • Page {self.binder_page_index + 1} of {self.binder_page_count}"
        )

    def _advance_field(self, event):
        self._update_target()
        event.widget.tk_focusNext().focus_set()
        return "break"

    def import_documents(self) -> None:
        if self._busy():
            self.status_var.set("Wait for the current scan or OCR operation to finish before importing more PDFs.")
            return
        selected = filedialog.askopenfilenames(
            title="Import PDFs into DocMarshal",
            filetypes=(("PDF documents", "*.pdf"),),
            parent=self.root,
        )
        if not selected:
            return
        self._begin_import(selected)

    def _begin_import(self, selected):
        self.importing = True
        self.import_button.configure(state="disabled")
        self.status_var.set(f"Importing {len(selected)} PDF document(s)...")
        threading.Thread(target=self._import_worker, args=(tuple(selected),), daemon=True).start()

    def _import_worker(self, selected: tuple[str, ...]) -> None:
        try:
            results = import_pdf_documents(selected, self.incoming)
        except Exception as error:
            self.events.put(("import_error", str(error)))
            return
        self.events.put(("import_done", results))

    def run_ocr_on_selected(self) -> None:
        if self._busy() or self._multiple_selected():
            self.status_var.set("Wait for the current scan or OCR operation to finish before running OCR.")
            return
        result = self._selected_result()
        if not result:
            messagebox.showinfo("Select a document", "Select an Incoming PDF to run OCR.")
            return
        source = Path(result.get("source_file", ""))
        self.ocr_running = True
        self.ocr_button.configure(state="disabled")
        self.bulk_ocr_button.configure(state="disabled")
        self.status_var.set(f"Running OCR on {source.name}. This may take several minutes...")
        threading.Thread(target=self._ocr_worker, args=(source,), daemon=True).start()

    def _ocr_worker(self, source: Path) -> None:
        try:
            result = run_pdf_ocr(
                source,
                incoming_root=self.incoming,
                backup_root=self.processed / "OCR Originals",
            )
        except Exception as error:
            self.events.put(("ocr_error", source.name, str(error)))
            return
        if result["status"] == "ocr_completed":
            self._record_ocr_audit(result)
        self.events.put(("ocr_done", result))

    def _record_ocr_audit(self, result: dict) -> None:
        self.audit_path.parent.mkdir(parents=True, exist_ok=True)
        with self.audit_path.open("a", encoding="utf-8") as handle:
            handle.write(
                json.dumps(
                    {
                        "event": "ocr_completed",
                        "timestamp": datetime.now().isoformat(timespec="seconds"),
                        "source_file": result["source"],
                        "backup_file": result["backup_path"],
                        "page_count": result["page_count"],
                        "sha256_before": result["sha256_before"],
                        "sha256_after": result["sha256_after"],
                    },
                    sort_keys=True,
                )
                + "\n"
            )

    def run_ocr_on_all(self) -> None:
        if self._busy():
            self.status_var.set("Wait for the current scan or OCR operation to finish.")
            return
        candidates = ocr_candidate_paths(self.model.results, self.incoming)
        if not candidates:
            self.status_var.set("No Incoming PDFs are currently flagged as needing OCR.")
            return
        if not messagebox.askyesno(
            "Run bulk OCR",
            f"Run OCR on {len(candidates)} image-only PDF(s)?\n\n"
            "This can take a long time. Originals will be preserved under Processed\\OCR Originals.",
            parent=self.root,
        ):
            return
        self.ocr_running = True
        self.ocr_button.configure(state="disabled")
        self.bulk_ocr_button.configure(state="disabled")
        self.import_button.configure(state="disabled")
        self.scan_button.configure(state="disabled")
        self.progress.configure(maximum=len(candidates), value=0)
        self.progress_text.configure(text=f"0 of {len(candidates)}")
        self.status_var.set(f"Starting bulk OCR for {len(candidates)} PDF(s)...")
        threading.Thread(target=self._bulk_ocr_worker, args=(candidates,), daemon=True).start()

    def _bulk_ocr_worker(self, candidates: list[Path]) -> None:
        try:
            tesseract = find_tesseract()
        except Exception as error:
            self.events.put(("bulk_ocr_error", str(error)))
            return
        completed = 0
        already_searchable = 0
        errors = []
        total = len(candidates)
        for index, source in enumerate(candidates, start=1):
            try:
                result = run_pdf_ocr(
                    source,
                    incoming_root=self.incoming,
                    backup_root=self.processed / "OCR Originals",
                    tesseract_executable=tesseract,
                )
                if result["status"] == "ocr_completed":
                    completed += 1
                    self._record_ocr_audit(result)
                else:
                    already_searchable += 1
                detail = result["status"]
            except Exception as error:
                errors.append({"filename": source.name, "error": str(error)})
                detail = "failed"
            self.events.put(("bulk_ocr_progress", index, total, source.name, detail))
        summary = {
            "completed": completed,
            "already_searchable": already_searchable,
            "errors": errors,
            "total": total,
            "finished_at": datetime.now().isoformat(timespec="seconds"),
        }
        try:
            self.review_folder.mkdir(parents=True, exist_ok=True)
            report_path = self.review_folder / f"bulk_ocr_{datetime.now().strftime('%Y-%m-%d_%H%M%S')}.json"
            temporary_report = report_path.with_suffix(".tmp")
            temporary_report.write_text(json.dumps(summary, indent=2), encoding="utf-8")
            os.replace(temporary_report, report_path)
            summary["report_path"] = str(report_path)
        except OSError as error:
            summary["report_path"] = f"Unavailable ({error})"
            summary["report_error"] = str(error)
        self.events.put(("bulk_ocr_done", summary))

    def scan_incoming(self, target_files: list[Path] | None = None) -> None:
        if self._busy():
            return
        if self.session_load_error:
            self._show_session_error()
            return
        if not self.incoming.is_dir():
            messagebox.showerror("Incoming folder unavailable", f"Cannot access:\n{self.incoming}")
            return
        if not self.database.is_file():
            messagebox.showerror("Fleet database unavailable", f"Cannot access:\n{self.database}")
            return
        all_files = sorted(self.incoming.glob("*.pdf"), key=lambda path: path.name.lower())
        if target_files is None:
            files = all_files
        else:
            available = {str(path): path for path in all_files}
            files = [available[str(Path(path))] for path in target_files if str(Path(path)) in available]
            if not files:
                self.status_var.set("No newly published PDFs remain in Incoming to analyze.")
                return

        incoming_sources = {str(path) for path in all_files}
        retained = [
            item
            for item in self.model.results
            if item.get("source_file") in incoming_sources
            or (
                item.get("status") == "approved"
                and approved_record_file_exists(item)
            )
            or (
                item.get("status") == "duplicate"
                and Path(item.get("duplicate_archived_file", "")).exists()
            )
            or (
                item.get("status") == "not_dot"
                and Path(item.get("not_dot_archived_file", "")).exists()
            )
        ]
        self.model = ReviewModel(retained)
        if not files:
            self._refresh()
            if self._save_state():
                self.status_var.set("Incoming is empty.")
            return
        self.scanning = True
        self.scanner_button.configure(state="disabled")
        self.scan_button.configure(state="disabled")
        self.progress.configure(maximum=len(files), value=0)
        self.progress_text.configure(text=f"0 of {len(files)}")
        self.status_var.set("Scanning incoming documents...")
        self._refresh()
        threading.Thread(target=self._scan_worker, args=(files,), daemon=True).start()

    def scan_documents(self) -> None:
        if self._busy():
            return
        if not self.incoming.is_dir():
            messagebox.showerror("Incoming folder unavailable", f"Cannot access:\n{self.incoming}")
            return
        self.scanner_running = True
        self.scanner_button.configure(state="disabled")
        self.scan_button.configure(state="disabled")
        mode = self.scan_mode_var.get() or SCAN_MODE_COMBINED
        self._last_scan_mode = mode
        profile = getattr(self, "prefs", preferences({}))
        self.status_var.set(f"Scanning from {profile['scanner_device']} at {profile['scanner_dpi']} DPI · {mode}…")
        threading.Thread(target=self._scanner_worker, args=(mode,), daemon=True).start()

    def _choose_separators(self, previews, separators):
        response = queue.Queue(maxsize=1)
        self.events.put(("review_separators", previews, separators, response))
        return response.get()

    def _review_separators(self, previews, separators):
        dialog = tk.Toplevel(self.root)
        dialog.title("Review scan separators")
        dialog.geometry("720x580")
        dialog.configure(bg=self.theme["surface"])
        dialog.transient(self.root)
        ttk.Label(dialog, text="Check only separator pages. Uncheck a page to keep it.",
                  style="PaneTitle.TLabel").pack(anchor="w", padx=16, pady=(12, 4))
        ttk.Label(dialog, text="The complete scan is saved in Processed / Scan Originals.",
                  style="Glass.TLabel").pack(anchor="w", padx=16, pady=(0, 10))
        actions = ttk.Frame(dialog)
        actions.pack(side="bottom", fill="x", padx=12, pady=10)
        pages = self._scrolling_fields(dialog)
        images, checks = [], []
        confirmed = None
        for index, data in enumerate(previews):
            card = ttk.Frame(pages, style="GlassContent.TFrame", padding=8)
            card.grid(row=index // 3, column=index % 3, sticky="nsew")
            pages.columnconfigure(index % 3, weight=1)
            images.append(tk.PhotoImage(data=base64.b64encode(data)))
            ttk.Label(card, image=images[-1], style="Glass.TLabel").pack()
            checked = tk.BooleanVar(value=index in separators)
            checks.append(checked)
            ttk.Checkbutton(card, text=f"Page {index+1} · Separator", variable=checked).pack()
        def confirm():
            nonlocal confirmed
            confirmed = {i for i, flag in enumerate(checks) if flag.get()}
            if len(confirmed) == len(previews):
                messagebox.showwarning("No pages left", "Keep at least one page.", parent=dialog)
                confirmed = None
                return
            dialog.destroy()
        ttk.Button(actions, text="Cancel split", command=dialog.destroy, style="PolishUtility.TButton").pack(side="left")
        ttk.Button(actions, text="Publish PDFs", command=confirm, style="PolishMain.TButton").pack(side="right")
        dialog.grab_set()
        self.root.wait_window(dialog)
        return confirmed

    def _scanner_worker(self, mode: str) -> None:
        try:
            options = {"profile": self.config} if hasattr(self, "config") else {}
            if mode == SCAN_MODE_BLANK_SEPARATORS and hasattr(self, "processed"):
                options["originals_folder"] = self.processed / "Scan Originals"
                options["choose_separators"] = self._choose_separators
            scanned = scan_to_incoming(self.incoming, mode=mode, **options)
        except ScannerError as error:
            self.events.put(("scanner_error", str(error)))
            return
        except Exception as error:
            self.events.put(("scanner_error", f"Unexpected scanner error: {error}"))
            return
        self.events.put(("scanner_done", scanned))

    def _scan_worker(self, files: list[Path]) -> None:
        try:
            self._analyze_incoming(files)
        except Exception as error:
            self.events.put(("scan_error", str(error)))
        finally:
            self.events.put(("scan_done",))

    def _analyze_incoming(self, files):
        existing_sources = {item.get("source_file"): item for item in self.model.results
                            if not any(item.get(f"{key}_archived_file") for key in ARCHIVED)}
        try:
            revision = self.database.stat().st_mtime_ns
        except OSError:
            revision = None
        for index, pdf_path in enumerate(files, start=1):
            existing = existing_sources.get(str(pdf_path))
            has_snapshot = bool(
                existing
                and existing.get("source_mtime_ns") is not None
                and existing.get("source_quick_signature")
            )
            quick_match = bool(existing and (not has_snapshot or source_snapshot_matches(pdf_path, existing)))
            version_current = bool(
                existing
                and (
                    existing.get("status") in {"approved", "duplicate", "not_dot"}
                    or (existing.get("analysis_version") == ANALYSIS_VERSION
                        and existing.get("database_revision") == revision)
                )
            )
            unchanged = bool(
                existing
                and version_current
                and quick_match
                and self._source_matches_review_fingerprint(pdf_path, existing)
            )
            if unchanged:
                self.events.put(("scan_progress", index, len(files), pdf_path.name, "unchanged"))
                continue
            else:
                try:
                    result = analyze_pdf(
                        pdf_path,
                        self.database,
                        self.unit_root,
                        farm_asset_folders_root=self.farm_unit_root,
                        tool_folders_root=getattr(self, "tool_root", None),
                    )
                except Exception as error:
                    result = {
                        "source_file": str(pdf_path),
                        "status": "failed",
                        "reasons": [str(error)],
                        "unit": None,
                        "document_type": None,
                        "controlling_date": None,
                        "page_suffix": None,
                        "proposed_filename": None,
                        "proposed_destination": None,
                    }
            if existing and existing.get("manually_corrected") and result.get("source_sha256") and (
                existing.get("source_sha256") == result["source_sha256"]
            ):
                result = dict(existing, status="needs_review", proposed_destination=None, proposed_filename=None,
                              reasons=["VERIFY_SAVED_CORRECTION"], analysis_version=ANALYSIS_VERSION)
            result["database_revision"] = revision
            if existing and existing.get("review_id") and existing.get("status") not in ARCHIVED:
                result["review_id"] = existing["review_id"]
            self.events.put(("result", result, index, len(files)))

    @staticmethod
    def _source_matches_review_fingerprint(source: Path, result: dict) -> bool:
        expected_hash = result.get("source_sha256")
        expected_size = result.get("source_size")
        if not expected_hash or expected_size is None:
            return False
        try:
            current_size = source.stat().st_size
            if current_size != int(expected_size):
                return False
            current_hash, _size = source_fingerprint(source)
        except (OSError, TypeError, ValueError):
            return False
        return current_hash == expected_hash

    def _read_async(self, key, operation, success, failure):
        old = self._pending_reads.get(key)
        if old:
            old.cancel()
        task = self._jobs.submit(operation)
        self._pending_reads[key] = task
        task.add_done_callback(lambda future: self.events.put(("read_complete", key, future, success, failure)))

    def _backup_rows(self):
        from .recovery import snapshots
        if not self.config_path:
            return []
        return snapshots(self.config_path, self.prefs)

    def _poll_events(self) -> None:
        try:
            while True:
                event = self.events.get_nowait()
                if event[0] == "confirm_workbook":
                    _, response, callback, args = event
                    try:
                        self.job_window.grab_release()
                        response.set_result(callback(*args))
                    except Exception as error:
                        response.set_exception(error)
                    finally:
                        self.job_window.grab_set()
                elif event[0] == "read_complete":
                    _, key, task, success, failure = event
                    if self._pending_reads.get(key) is task:
                        del self._pending_reads[key]
                        if task.exception():
                            failure(task.exception())
                        else:
                            success(task.result())
                elif event[0] == "result":
                    _, result, index, total = event
                    self.model.replace(result)
                    self.progress.configure(value=index)
                    self.progress_text.configure(text=f"{index} of {total}")
                    self.status_var.set(f"Analyzed {Path(result['source_file']).name}")
                elif event[0] == "batch_filed":
                    self.model.replace(event[1])
                    self.progress.configure(value=event[2])
                    self.progress_text.configure(text=f"{event[2]} of {event[3]}")
                    if not self._session_dirty:
                        self._save_state(filed=True)
                elif event[0] == "batch_done":
                    _, total, errors = event
                    self._approving = False
                    self._refresh()
                    self.status_var.set(f"Filed {total - len(errors)} selected. {len(errors)} failed.")
                    if self._session_dirty:
                        self._save_state(filed=True)
                    if errors:
                        self._review_list("Filing results", "Documents still in Incoming", "\n\n".join(errors), "Close")
                elif event[0] == "scan_progress":
                    _, index, total, filename, detail = event
                    self.progress.configure(value=index)
                    self.progress_text.configure(text=f"{index} of {total}")
                    self.status_var.set(f"Checked {filename} • {detail}")
                elif event[0] == "scan_error":
                    messagebox.showerror("Incoming analysis interrupted", event[1])
                elif event[0] == "scan_done":
                    self._finish_scan()
                elif event[0] == "review_separators":
                    _, previews, separators, response = event
                    confirmed = None
                    try:
                        confirmed = self._review_separators(previews, separators)
                    finally:
                        response.put(confirmed)
                elif event[0] == "scanner_done":
                    _, scanned = event
                    self.scanner_running = False
                    self.scanner_button.configure(state="normal")
                    self.scan_button.configure(state="normal")
                    count = len(scanned)
                    detail = Path(scanned[0]).name if count == 1 else f"{count} separate PDFs"
                    if getattr(self, "_last_scan_mode", None) == SCAN_MODE_BLANK_SEPARATORS:
                        messagebox.showinfo("Scan split", f"Created {count} PDFs. Check the page breaks before filing.\n"
                                            f"Full scans are saved in {self.processed / 'Scan Originals'}.")
                    self.status_var.set(f"Saved {detail}. Refreshing Incoming...")
                    self.scan_incoming(scanned)
                elif event[0] == "scanner_error":
                    self.scanner_running = False
                    self.scanner_button.configure(state="normal")
                    self.scan_button.configure(state="normal")
                    self.status_var.set(f"Scanning failed: {event[1]}")
                    messagebox.showerror("Scanning failed", event[1])
                elif event[0] == "import_done":
                    self.importing = False
                    _, results = event
                    self.import_button.configure(state="normal")
                    copied = sum(item["status"] == "copied_verified" for item in results)
                    identical = sum(item["status"] == "already_identical" for item in results)
                    conflicts = sum(item["status"] == "destination_conflict" for item in results)
                    if conflicts:
                        messagebox.showwarning(
                            "Some PDFs were not imported",
                            f"{conflicts} file(s) had the same filename as a different Incoming PDF and were not overwritten.",
                        )
                    if copied or identical:
                        self.status_var.set(
                            f"Imported {copied} PDF(s); {identical} already present. Scanning Incoming..."
                        )
                        self.scan_incoming()
                    else:
                        self.status_var.set("No PDFs were imported.")
                elif event[0] == "import_error":
                    self.importing = False
                    self.import_button.configure(state="normal")
                    self.status_var.set(f"Import failed: {event[1]}")
                    messagebox.showerror("PDF import failed", event[1])
                elif event[0] == "ocr_done":
                    _, result = event
                    self.ocr_running = False
                    self.ocr_button.configure(state="normal")
                    self.bulk_ocr_button.configure(state="normal")
                    if result["status"] == "already_searchable":
                        self.status_var.set(f"{Path(result['source']).name} already contains searchable text.")
                    else:
                        self.status_var.set(f"OCR completed for {Path(result['source']).name}. Reanalyzing Incoming...")
                        self.scan_incoming()
                elif event[0] == "ocr_error":
                    _, filename, detail = event
                    self.ocr_running = False
                    self.ocr_button.configure(state="normal")
                    self.bulk_ocr_button.configure(state="normal")
                    self.status_var.set(f"OCR failed for {filename}: {detail}")
                    messagebox.showerror("OCR failed", f"{filename}\n\n{detail}")
                elif event[0] == "bulk_ocr_progress":
                    _, index, total, filename, detail = event
                    self.progress.configure(value=index)
                    self.progress_text.configure(text=f"{index} of {total}")
                    self.status_var.set(f"Bulk OCR {index} of {total}: {filename} • {detail}")
                elif event[0] == "bulk_ocr_done":
                    _, summary = event
                    self.ocr_running = False
                    self.ocr_button.configure(state="normal")
                    self.bulk_ocr_button.configure(state="normal")
                    self.import_button.configure(state="normal")
                    self.scan_button.configure(state="normal")
                    if summary.get("report_error"):
                        messagebox.showwarning("OCR report unavailable", summary["report_error"])
                    failures = len(summary["errors"])
                    self.status_var.set(
                        f"Bulk OCR complete: {summary['completed']} converted, "
                        f"{summary['already_searchable']} already searchable, {failures} failed."
                    )
                    if failures:
                        examples = "\n".join(
                            f"• {item['filename']}: {item['error']}" for item in summary["errors"][:3]
                        )
                        messagebox.showwarning(
                            "Bulk OCR completed with failures",
                            f"{failures} PDF(s) could not be converted. The remaining files continued normally.\n\n"
                            f"{examples}\n\nFull report: {summary['report_path']}",
                        )
                    if summary["completed"] or summary["already_searchable"]:
                        self.scan_incoming()
                elif event[0] == "bulk_ocr_error":
                    self.ocr_running = False
                    self.ocr_button.configure(state="normal")
                    self.bulk_ocr_button.configure(state="normal")
                    self.import_button.configure(state="normal")
                    self.scan_button.configure(state="normal")
                    self.status_var.set(f"Bulk OCR could not start: {event[1]}")
                    messagebox.showerror("Bulk OCR unavailable", event[1])
                elif event[0] == "bulk_not_dot_progress":
                    _, index, total, filename, detail = event
                    self.progress.configure(value=index)
                    self.progress_text.configure(text=f"{index} of {total}")
                    self.status_var.set(f"Document removal {index} of {total}: {filename} • {detail}")
                elif event[0] == "bulk_not_dot_done":
                    _, summary = event
                    self.bulk_action_running = False
                    self.not_dot_button.configure(state="normal")
                    self.select_all_button.configure(state="normal")
                    self.save_correction_button.configure(state="normal")
                    self.approve_button.configure(state="normal")
                    self.duplicate_button.configure(state="normal")
                    self.ocr_button.configure(state="normal")
                    self.bulk_ocr_button.configure(state="normal")
                    self.scan_button.configure(state="normal")
                    self.import_button.configure(state="normal")
                    self.model = ReviewModel(summary["results"])
                    if summary.get("save_error"):
                        self._save_state(filed=True)
                    self._refresh()
                    failures = summary["failed"]
                    self.status_var.set(
                        f"Document removal complete: {summary['completed']} archived, {failures} failed."
                    )
                    if failures:
                        examples = "\n".join(
                            f"• {item['filename']}: {item['error']}" for item in summary["errors"][:5]
                        )
                        messagebox.showwarning(
                            "Document removal completed with failures",
                            f"{failures} document(s) could not be archived. The remaining selections continued.\n\n{examples}",
                        )
                elif event[0] == "sort_preview_done":
                    _, generation, source, rendered = event
                    if generation == self.sort_preview_generation and source == self._selected_source():
                        self._display_sort_page(source, rendered)
                        self.preview_source = source
                        self._set_review_action_state(True)
                elif event[0] == "sort_preview_error":
                    _, generation, source, detail = event
                    if generation == self.sort_preview_generation and source == self._selected_source():
                        self.sort_page_count = 0
                        self._set_sort_page_message(f"This PDF page could not be rendered.\n\n{detail}")
                        self.sort_page_status_var.set("Page rendering failed")
        except queue.Empty:
            pass
        finally:
            if hasattr(self, "sort_status_bar"):
                show = self._busy()
                if show and not self.progress.winfo_manager():
                    self.progress_text.pack(side="right")
                    self.progress.pack(side="right")
                    self._set_review_action_state(False)
                elif not show and self.progress.winfo_manager():
                    self.progress.pack_forget()
                    self.progress_text.pack_forget()
                    self._set_review_action_state(bool(self._selected_result()))
            self._poll_timer = self.root.after(100, self._poll_events)

    def _finish_scan(self) -> None:
        self.scanning = False
        self.scanner_button.configure(state="normal")
        self.scan_button.configure(state="normal")
        self._refresh()
        if not self._save_state():
            return
        timestamp = datetime.now().strftime("%Y-%m-%d_%H%M%S_%f")
        history_path = self.review_folder / f"GUI_review_{timestamp}.json"
        try:
            save_review_session(history_path, self.model.results)
        except OSError as error:
            messagebox.showwarning("Review snapshot unavailable", str(error))
        counts = self.model.counts()
        self.status_var.set(
            f"Scan complete: {counts['ready']} ready, {counts['needs_review']} need review, "
            f"{counts['approved']} approved, {counts['failed']} failed."
        )

    def _refresh(self) -> None:
        self._refresh_table()

    def _load_training_record_choices(self) -> None:
        if not hasattr(self, "training_topics_list"):
            return
        selected_result = self._selected_result()
        selected_source = selected_result.get("source_file") if selected_result else None
        if selected_result:
            draft = getattr(self, "_drafts", {}).get(record_key(selected_result))
            if draft and draft["hash"] == selected_result.get("source_sha256"):
                selected_result = {**selected_result, **draft}
        preserve_current = selected_source == getattr(self, "_training_choice_source", None)
        selected_course_ids = (
            set(selected_result.get("training_course_ids", [])) if selected_result else set()
        )
        selected_employee_ids = (
            set(selected_result.get("training_employee_ids", [])) if selected_result else set()
        )
        if preserve_current and hasattr(self, "training_topic_choices"):
            selected_course_ids = {
                self.training_topic_choices[index]["id"]
                for index in self.training_topics_list.curselection()
                if index < len(self.training_topic_choices)
            }
        if preserve_current and hasattr(self, "_training_all_employee_choices"):
            selected_employee_ids = self._current_training_employee_ids()
        elif preserve_current and hasattr(self, "training_employee_choices"):
            selected_employee_ids.update(
                self.training_employee_choices[index]["id"]
                for index in self.training_attendees_list.curselection()
                if index < len(self.training_employee_choices)
            )
        try:
            courses = list_training_courses(self.database)
            employees = list_employees(self.database)
        except Exception as error:
            self.training_topic_choices = []
            self.training_employee_choices = []
            self._training_all_employee_choices = []
            self._training_selected_employee_ids = set()
            self.training_topics_list.delete(0, "end")
            self.training_attendees_list.delete(0, "end")
            self._training_choice_source = selected_source
            self._training_choices_load_error = str(error)
            self._update_training_selection_summary()
            self.status_var.set(f"Training choices could not be loaded: {error}")
            return
        self._training_choices_load_error = None
        self.training_topic_choices = courses
        self.training_topics_list.delete(0, "end")
        for index, course in enumerate(courses):
            self.training_topics_list.insert("end", course["topic"])
            if course["id"] in selected_course_ids:
                self.training_topics_list.selection_set(index)
        if hasattr(self, "training_employee_search_var"):
            self._training_all_employee_choices = employees
            active_employee_ids = {employee["id"] for employee in employees}
            self._training_selected_employee_ids = selected_employee_ids & active_employee_ids
            positions = tuple(sorted(
                {employee.get("position", "").strip() for employee in employees if employee.get("position", "").strip()},
                key=str.casefold,
            ))
            position_values = ("All Positions", *positions)
            self.training_position_filter_box.configure(values=position_values)
            if self.training_position_filter_var.get() not in position_values:
                self.training_position_filter_var.set("All Positions")
            self._render_training_attendees(sync_current=False)
        else:
            self.training_employee_choices = employees
            self.training_attendees_list.delete(0, "end")
            for index, employee in enumerate(employees):
                self.training_attendees_list.insert("end", employee["display_name"])
                if employee["id"] in selected_employee_ids:
                    self.training_attendees_list.selection_set(index)
        self._training_choice_source = selected_source
        self._update_training_selection_summary()

    def _current_training_employee_ids(self) -> set[int]:
        selected_ids = set(getattr(self, "_training_selected_employee_ids", set()))
        visible_choices = getattr(self, "training_employee_choices", [])
        visible_ids = {employee["id"] for employee in visible_choices}
        checked_ids = {
            visible_choices[index]["id"]
            for index in self.training_attendees_list.curselection()
            if index < len(visible_choices)
        }
        selected_ids.difference_update(visible_ids)
        selected_ids.update(checked_ids)
        self._training_selected_employee_ids = selected_ids
        return selected_ids

    def _render_training_attendees(self, *, sync_current: bool = True) -> None:
        selected_ids = (
            self._current_training_employee_ids()
            if sync_current else set(getattr(self, "_training_selected_employee_ids", set()))
        )
        query = self.training_employee_search_var.get().strip().casefold()
        query_terms = tuple(query.split())
        position_filter = self.training_position_filter_var.get().strip()
        employees = []
        for employee in getattr(self, "_training_all_employee_choices", []):
            searchable = f"{employee['display_name']} {employee.get('position', '')}".casefold()
            if query_terms and not all(term in searchable for term in query_terms):
                continue
            if position_filter and position_filter != "All Positions":
                if employee.get("position", "").casefold() != position_filter.casefold():
                    continue
            employees.append(employee)
        employees.sort(
            key=lambda employee: (
                employee["id"] not in selected_ids,
                employee["display_name"].casefold(),
            )
        )
        self.training_employee_choices = employees
        self.training_attendees_list.delete(0, "end")
        for index, employee in enumerate(employees):
            self.training_attendees_list.insert("end", employee["display_name"])
            if employee["id"] in selected_ids:
                self.training_attendees_list.selection_set(index)
        self._update_training_selection_summary()

    @staticmethod
    def _training_completed_date(value: object) -> date:
        text = str(value or "").strip()
        for pattern in ("%m/%d/%Y", "%Y-%m-%d"):
            try:
                return datetime.strptime(text, pattern).date()
            except ValueError:
                continue
        raise ValueError("Enter the completed date as MM/DD/YYYY.")

    def _select_eligible_training_attendees(self) -> None:
        try:
            completed = self._training_completed_date(self.date_var.get())
        except ValueError as error:
            messagebox.showerror("Employees not selected", str(error))
            return
        self._training_selected_employee_ids = {
            employee["id"]
            for employee in getattr(self, "_training_all_employee_choices", [])
            if date.fromisoformat(employee["hire_date"]) <= completed
        }
        self.training_employee_search_var.set("")
        self.training_position_filter_var.set("All Positions")
        self._render_training_attendees(sync_current=False)

    def _select_visible_training_attendees(self) -> None:
        selected_ids = self._current_training_employee_ids()
        selected_ids.update(employee["id"] for employee in self.training_employee_choices)
        self._training_selected_employee_ids = selected_ids
        self._render_training_attendees(sync_current=False)

    def _clear_visible_training_attendees(self) -> None:
        selected_ids = self._current_training_employee_ids()
        selected_ids.difference_update(employee["id"] for employee in self.training_employee_choices)
        self._training_selected_employee_ids = selected_ids
        self._render_training_attendees(sync_current=False)

    def _clear_all_training_attendees(self) -> None:
        self._training_selected_employee_ids = set()
        self._render_training_attendees(sync_current=False)

    def _update_training_selection_summary(self, _event=None) -> None:
        topic_count = len(self.training_topics_list.curselection())
        if hasattr(self, "_training_all_employee_choices"):
            employee_count = len(self._current_training_employee_ids())
            employee_heading = (
                f"Employees Attending  •  {employee_count} selected"
                f"  •  {len(self.training_employee_choices)} shown"
            )
        else:
            employee_count = len(self.training_attendees_list.curselection())
            employee_heading = f"Employees Attending  •  {employee_count} selected"
        self.training_topics_heading_var.set(
            f"Training Topics  •  {topic_count} selected"
        )
        self.training_attendees_heading_var.set(employee_heading)
        record_count = topic_count * employee_count
        if record_count:
            self.training_selection_summary_var.set(
                f"{topic_count} topic{'s' if topic_count != 1 else ''} × "
                f"{employee_count} employee{'s' if employee_count != 1 else ''} = "
                f"{record_count} training record{'s' if record_count != 1 else ''}"
            )
        elif topic_count:
            self.training_selection_summary_var.set(
                f"{topic_count} topic(s) selected • Select at least one employee."
            )
        elif employee_count:
            self.training_selection_summary_var.set(
                f"{employee_count} employee(s) selected • Select at least one topic."
            )
        else:
            self.training_selection_summary_var.set(
                "Select topics and employees to create training records."
            )

        if getattr(self, "_loaded_result", None) and not self._loading:
            self._review_edited()

    def _save_training_record(self, *, approve: bool = False) -> bool:
        before = self._selected_result()
        if before is None:
            messagebox.showinfo("Select a document", "Select a training record first.")
            return False
        if before.get("status") in ARCHIVED:
            messagebox.showwarning("Already approved", "This training record has already been saved.")
            return False
        current_source = before.get("source_file")
        if (
            not hasattr(self, "training_topic_choices")
            or not hasattr(self, "training_employee_choices")
            or getattr(self, "_training_choice_source", None) != current_source
            or getattr(self, "_training_choices_load_error", None)
        ):
            self._load_training_record_choices()
        choices_error = getattr(self, "_training_choices_load_error", None)
        if choices_error or getattr(self, "_training_choice_source", None) != current_source:
            detail = choices_error or "the selected document changed"
            messagebox.showerror(
                "Training record not saved",
                f"Training topics and employees could not be loaded: {detail}",
            )
            return False
        course_ids = [
            self.training_topic_choices[index]["id"]
            for index in self.training_topics_list.curselection()
        ]
        if hasattr(self, "_training_all_employee_choices"):
            selected_employee_ids = self._current_training_employee_ids()
            employee_ids = [
                employee["id"]
                for employee in self._training_all_employee_choices
                if employee["id"] in selected_employee_ids
            ]
        else:
            employee_ids = [
                self.training_employee_choices[index]["id"]
                for index in self.training_attendees_list.curselection()
            ]
        values = {
            "completed_date": self.date_var.get(),
            **{field: variable.get() for field, variable in self.training_record_vars.items()},
        }
        if not approve:
            if not course_ids:
                messagebox.showerror("Training record not saved", "Select at least one training topic.")
                return False
            if not employee_ids:
                messagebox.showerror("Training record not saved", "Select at least one employee who attended.")
                return False
            draft = dict(before)
            draft.update({
                "status": "needs_review",
                "reasons": ["TRAINING_DETAILS_REQUIRED"],
                "unit": None, "subject_id": None, "asset_owner": None, "page_suffix": None,
                "proposed_filename": None, "proposed_destination": None, "tool_database_id": None,
                "match_evidence": [], "matched_unit": None,
                "document_type": "TRAINING",
                "subject_type": "employees",
                "training_course_ids": course_ids,
                "training_employee_ids": employee_ids,
                "controlling_date": self.date_var.get(),
                "training_values": values,
                "manually_corrected": True,
            })
            getattr(self, "_drafts", {}).pop(record_key(before), None)
            self.model.replace(draft)
            if not self._save_state():
                return False
            if hasattr(self, "table"):
                self._edited = False
                self._refresh()
            self.status_var.set(
                f"Training selections saved: {len(course_ids)} topic(s), {len(employee_ids)} attendee(s)."
            )
            return True
        if self._busy():
            self.status_var.set("Wait for the bulk Not DOT action to finish.")
            return False
        if getattr(self, "_approving", False):
            return False
        self._approving = True
        self._set_review_action_state(False)
        prior_order = self._visible_source_order()
        try:
            summary = record_training_document(
                self.database,
                employee_ids=employee_ids,
                course_ids=course_ids,
                values=values,
                source_path=before.get("source_file", ""),
                expected_sha256=before.get("source_sha256"),
                expected_size=before.get("source_size"),
                incoming_folder=self.incoming,
                approved_folder=self.approved,
            )
        except Exception as error:
            self._approving = False
            self._set_review_action_state(True)
            messagebox.showerror("Training record not saved", str(error))
            return False
        approved = dict(before)
        approved.update({
            "status": "approved",
            "reasons": [],
            "document_type": "TRAINING",
            "subject_type": "employees",
            "unit": None, "subject_id": None, "asset_owner": None, "page_suffix": None,
            "training_course_ids": course_ids,
            "training_employee_ids": employee_ids,
            "controlling_date": summary["completed_date"],
            "training_values": values,
            "approved_archived_file": summary["approved_archived_file"],
            "approved_at_utc": datetime.now(timezone.utc).isoformat(),
            "proposed_filename": None,
            "proposed_destination": None,
        })
        post_commit_errors = []
        if hasattr(self, "audit_path") and before.get("source_sha256"):
            try:
                record_training_approval(self.audit_path, approved)
            except OSError as error:
                post_commit_errors.append(f"audit log: {error}")
        try:
            self.model.replace(approved)
        except Exception as error:
            post_commit_errors.append(f"review state: {error}")
        try:
            save_review_session(self.session_path, self.model.results)
        except Exception as error:
            self._session_dirty = True
            post_commit_errors.append(f"review session: {error}")
        try:
            self._refresh_training_employees()
        except Exception as error:
            post_commit_errors.append(f"training dashboard: {error}")
        try:
            self._refresh_and_select_next(prior_order, record_key(approved))
        except Exception as error:
            post_commit_errors.append(f"review queue: {error}")
        finally:
            self._approving = False
            self._set_review_action_state(self._selected_result() is not None)
        if post_commit_errors:
            detail = "; ".join(post_commit_errors)
            self.status_var.set(
                "Training was saved and the PDF was filed, but the review session needs attention."
            )
            messagebox.showwarning(
                "Training saved with a session warning",
                "The training records were saved and the PDF was filed. Do not approve the same PDF again.\n\n"
                f"DocMarshal could not finish updating: {detail}",
            )
        else:
            self.status_var.set(
                f"Training saved for {summary['employee_count']} employee(s) across {summary['course_count']} topic(s)."
            )
        return True

    def _sort_preview_path(self, result: dict) -> tuple[Path, Path]:
        status = result.get("status")
        if status == "approved":
            approved_path = approved_record_path(result)
            if approved_path is None:
                return Path(), self.approved
            archive_declared = bool(result.get("approved_archived_file"))
            return approved_path, self.approved if archive_declared else self.incoming
        if status == "duplicate":
            return Path(result.get("duplicate_archived_file") or ""), self.processed / "Duplicates"
        if status == "not_dot":
            return Path(result.get("not_dot_archived_file") or ""), self.exceptions / "Not DOT"
        return Path(result.get("source_file") or ""), self.incoming

    def _set_sort_page_message(self, message: str) -> None:
        self.sort_page_image = None
        self.sort_page_canvas.delete("all")
        width = max(300, self.sort_page_canvas.winfo_width())
        height = max(300, self.sort_page_canvas.winfo_height())
        center_x = width // 2
        center_y = height // 2
        icon_top = center_y - 58
        self.sort_page_canvas.create_rectangle(
            center_x - 18,
            icon_top,
            center_x + 18,
            icon_top + 42,
            outline=self.theme["muted"],
            width=2,
        )
        self.sort_page_canvas.create_line(
            center_x + 7,
            icon_top,
            center_x + 18,
            icon_top + 11,
            fill=self.theme["muted"],
            width=2,
        )
        lines = message.split("\n\n", 1)
        self.sort_page_canvas.create_text(
            center_x,
            center_y + 8,
            text=lines[0],
            fill=self.theme["secondary"],
            font=("Segoe UI", 11, "bold"),
            justify="center",
            width=max(260, width - 50),
        )
        if len(lines) > 1:
            self.sort_page_canvas.create_text(
                center_x,
                center_y + 34,
                text=lines[1],
                fill=self.theme["muted"],
                font=("Segoe UI", 9),
                justify="center",
                width=max(260, width - 50),
            )
        self.sort_page_canvas.configure(scrollregion=(0, 0, width, height))

    def _preview_resized(self, event):
        if self._resize_timer:
            self.root.after_cancel(self._resize_timer)
        if self._selected_result() and not self._multiple_selected() and self.sort_zoom_factor == 1:
            self._resize_timer = self.root.after(160, self._render_selected_sort_page)
        elif not self._selected_result():
            self._set_sort_page_message(self._queue_hint(self.filter_var.get()))

    def _render_selected_sort_page(self) -> None:
        if self._multiple_selected():
            return
        result = self._selected_result()
        if not result:
            self.sort_page_count = 0
            self.sort_page_status_var.set("No document selected")
            self._set_sort_page_message("Select a document to preview it here.")
            return
        path, expected_folder = self._sort_preview_path(result)
        self.sort_preview_generation += 1
        generation = self.sort_preview_generation
        source = record_key(result)
        rotation = self.sort_page_rotations.get((source, self.sort_page_index), 0)
        width = max(300, self.sort_page_canvas.winfo_width() - 20)
        height = max(300, self.sort_page_canvas.winfo_height() - 20)
        self.sort_page_count = 0
        self.preview_source = None
        self._set_sort_page_message("Loading page…")
        self.sort_page_status_var.set("Loading…")
        self._set_review_action_state(True)
        if self.preview_job:
            self.preview_job.cancel()
        self.preview_job = self.preview_pool.submit(
            self._sort_preview_worker, generation, source, path, expected_folder, self.sort_page_index,
            width, height, self.sort_zoom_factor, rotation,
        )

    def _sort_preview_worker(
        self,
        generation: int,
        source: str,
        path: Path,
        expected_folder: Path,
        page_index: int,
        width: int,
        height: int,
        zoom_factor: float,
        rotation: int,
    ) -> None:
        try:
            rendered = render_pdf_page(
                path,
                expected_folder,
                page_index,
                max_width=width,
                max_height=height,
                zoom_factor=zoom_factor,
                rotation=rotation,
            )
        except Exception as error:
            self.events.put(("sort_preview_error", generation, source, str(error)))
            return
        self.events.put(("sort_preview_done", generation, source, rendered))

    def _display_sort_page(self, source: str, rendered: dict) -> None:
        self.sort_page_image = tk.PhotoImage(data=base64.b64encode(rendered["png"]))
        self.sort_page_count = rendered["page_count"]
        self.sort_page_canvas.delete("all")
        canvas_width = max(1, self.sort_page_canvas.winfo_width())
        canvas_height = max(1, self.sort_page_canvas.winfo_height())
        x = max(10, (canvas_width - rendered["width"]) // 2)
        y = max(10, (canvas_height - rendered["height"]) // 2)
        self.sort_page_canvas.create_image(x, y, image=self.sort_page_image, anchor="nw")
        self.sort_page_canvas.configure(
            scrollregion=(0, 0, max(canvas_width, x + rendered["width"] + 10), max(canvas_height, y + rendered["height"] + 10))
        )
        self.sort_page_canvas.xview_moveto(0)
        self.sort_page_canvas.yview_moveto(0)
        self.sort_page_status_var.set(f"Page {rendered['page_index'] + 1} of {rendered['page_count']}")

    def _turn_sort_page(self, direction: int) -> None:
        if not self._selected_result() or self.sort_page_count < 1:
            return
        target = min(max(self.sort_page_index + direction, 0), self.sort_page_count - 1)
        if target != self.sort_page_index:
            self.sort_page_index = target
            self._render_selected_sort_page()

    def _change_sort_zoom(self, delta: float) -> None:
        self.sort_zoom_factor = min(4.0, max(0.25, self.sort_zoom_factor + delta))
        self.sort_zoom_var.set(f"{round(self.sort_zoom_factor * 100):d}%")
        self._render_selected_sort_page()

    def _fit_sort_page(self) -> None:
        self.sort_zoom_factor = 1.0
        self.sort_zoom_var.set("100%")
        self._render_selected_sort_page()

    def _rotate_sort_page(self, degrees: int) -> None:
        source = self._selected_source()
        if source is None:
            return
        key = (source, self.sort_page_index)
        self.sort_page_rotations[key] = (self.sort_page_rotations.get(key, 0) + degrees) % 360
        self._render_selected_sort_page()

    @staticmethod
    def _empty_queue_message(filter_name: str) -> str:
        return f"No {filter_name} documents remain in the queue."

    def _clear_sort_selection(self) -> None:
        if hasattr(self, "review_state"):
            self._show_single_review()
            self._primary_mode = "file"
            self._target_path = self.preview_source = None
            self.approve_button.configure(text="Approve and file copy")
            self._remember_edits()
            self._edited = False
            self._loaded_result = None
            self.matched_unit_var.set("Choose a document")
            self.review_state.set("")
            self.evidence_var.set("")
            self.training_record_frame.pack_forget()
        for variable in (self.unit_var, self.type_var, self.date_var, self.page_var):
            variable.set("")
        self.reason_var.set("No document selected.")
        filter_name = self.filter_var.get()
        self.destination_var.set(f"Select a {filter_name} document to review.")
        self.source_filename_var.set("—")
        self.proposed_filename_var.set("—")
        self.owner_status_var.set("No document selected")
        self.selection_count_var.set("0 selected")
        self._set_review_action_state(False)
        if hasattr(self, "type_box"):
            for entry in (self.type_box, self.unit_entry, self.date_entry, self.page_box):
                entry.configure(state="disabled")
            self.batch_approve_button.configure(text="File selected")
        self.sort_preview_generation += 1
        self.sort_page_index = 0
        self.sort_page_count = 0
        self.sort_page_status_var.set("No document selected")
        self._set_sort_page_message(self._queue_hint(filter_name))

    def _queue_hint(self, name):
        if name == "Active" and not self.sort_search_var.get():
            return ("Incoming is clear\n\n" + ("Drop PDFs here or choose Import PDFs." if getattr(self, "drag_available", False)
                                               else "Choose Import PDFs or refresh Incoming."))
        return self._empty_queue_message(name)

    def _visible_source_order(self) -> tuple[str, ...]:
        if hasattr(self, "row_sources") and hasattr(self.table, "get_children"):
            return tuple(self.row_sources[i] for i in self.table.get_children() if i in self.row_sources)
        return tuple(
            record_key(item)
            for item in self.model.filtered(self.filter_var.get())
        )

    def _refresh_and_select_next(self, prior_order: tuple[str, ...], completed_source: str) -> None:
        self._edited = False
        getattr(self, "_drafts", {}).pop(completed_source, None)
        self._refresh()
        target = next_active_source(prior_order, completed_source, self._visible_source_order())
        if target is None:
            self._clear_sort_selection()
            return
        self._select_source(target)

    def save_correction(self) -> None:
        if self._busy() or self._multiple_selected():
            return
        before = self._selected_result()
        if not before:
            messagebox.showinfo("Select a document", "Select a document to correct.")
            return
        if before.get("status") in ARCHIVED:
            messagebox.showwarning("Already approved", "Approved records cannot be edited in this session.")
            return
        if self._document_type_code(self.type_var.get()) == "TRAINING":
            self._save_training_record()
            return
        try:
            after = apply_correction(
                before,
                unit=self.unit_var.get(),
                document_type=self._document_type_code(self.type_var.get()),
                controlling_date=self.date_var.get(),
                page_suffix=self.page_var.get(),
                unit_folders_root=self.unit_root,
                farm_asset_folders_root=self.farm_unit_root,
                tool_folders_root=getattr(self, "tool_root", None),
                database_path=self.database,
                audit_path=self.audit_path,
            )
        except (ReviewValidationError, OSError, ValueError) as error:
            messagebox.showerror("Correction not saved", str(error))
            return
        try:
            record_correction(self.audit_path, before, after)
        except OSError as error:
            messagebox.showerror("Correction not saved", str(error))
            return
        self._edited = False
        getattr(self, "_drafts", {}).pop(record_key(before), None)
        self.model.replace(after)
        if not self._save_state():
            return
        self.status_var.set(f"Correction saved for {Path(after['source_file']).name}.")
        self._refresh()
        self._select_source(record_key(after))

    def batch_approve_ready(self) -> None:
        if self._busy():
            return
        ready = self._batch_candidates()
        if not ready:
            messagebox.showinfo("No Ready documents", "Select one or more Ready records in the queue.")
            return
        if getattr(self, "_edited", False) or any(record_key(item) in self._drafts for item in ready):
            messagebox.showwarning("Unsaved changes", "Save your correction before filing a selection.")
            return
        targets = "\n\n".join(f"{Path(i['source_file']).name}\n→ {i['proposed_destination']}" for i in ready)
        excluded = len(self._selected_results()) - len(ready)
        if not self._confirm_batch(ready, excluded, targets):
            return
        self._approving = True
        self._set_review_action_state(False)
        self.progress_text.configure(text=f"0 of {len(ready)}")
        self.progress.configure(maximum=len(ready), value=0)
        self.status_var.set(f"Filing {len(ready)} selected records…")
        threading.Thread(target=self._batch_worker, args=(ready,), daemon=True).start()

    def _confirm_batch(self, ready, excluded, targets):
        return self._review_list("Check filing destinations", f"{len(ready)} Ready selected   ·   {excluded} skipped",
                                 targets, f"File {len(ready)} selected")

    def _review_list(self, title, heading, body, action):
        from tkinter.scrolledtext import ScrolledText
        dialog = tk.Toplevel(self.root)
        dialog.title(title)
        dialog.transient(self.root)
        dialog.configure(bg=self.theme["surface"])
        dialog.geometry("700x460")
        ttk.Label(dialog, text=heading, style="PaneTitle.TLabel").pack(anchor="w", padx=18, pady=12)
        confirmed = tk.BooleanVar(value=False)
        def confirm():
            confirmed.set(True)
            dialog.destroy()
        actions = ttk.Frame(dialog)
        actions.pack(side="bottom", fill="x", padx=16, pady=12)
        ttk.Button(actions, text="Cancel", command=dialog.destroy).pack(side="left")
        ttk.Button(actions, text=action, command=confirm, style="PolishPrimary.TButton").pack(side="right")
        listing = ScrolledText(dialog, wrap="char", bg=self.theme["window"], fg=self.theme["text"],
                               font=("Segoe UI", 10), padx=10, pady=8)
        listing.pack(fill="both", expand=True, padx=16)
        listing.insert("1.0", body)
        listing.configure(state="disabled")
        dialog.bind("<Escape>", lambda e: dialog.destroy())
        dialog.grab_set()
        self.root.wait_window(dialog)
        return confirmed.get()

    def _batch_worker(self, ready):
        errors = []
        try:
            for index, result in enumerate(ready, 1):
                try:
                    approved = approve_document(
                        result, audit_path=self.audit_path, unit_folders_root=self.unit_root,
                        incoming_folder=self.incoming, approved_folder=self.approved,
                        farm_asset_folders_root=self.farm_unit_root, tool_folders_root=self.tool_root,
                        database_path=self.database,
                    )
                    self.events.put(("batch_filed", approved, index, len(ready)))
                except Exception as error:
                    errors.append(f"{Path(result['source_file']).name} — {error}")
        finally:
            self.events.put(("batch_done", len(ready), errors))

    def add_new_asset(self, *, from_database=False) -> None:
        if self._busy() or (not from_database and self._multiple_selected()):
            return
        selected = None if from_database else self._selected_result()
        if not from_database and (not selected or selected.get("status") in ARCHIVED):
            messagebox.showinfo("Select a document", "Select an active document for the new asset.")
            return

        dialog = tk.Toplevel(self.root)
        dialog.title("Add New Asset")
        dialog.configure(background=self.theme["window"])
        dialog.transient(self.root)
        dialog.resizable(False, False)
        dialog.grab_set()

        ttk.Label(
            dialog,
            text=f"Create a fleet record for {Path(selected['source_file']).name}" if selected else "Create a fleet record",
            font=("Segoe UI", 11, "bold"),
        ).grid(row=0, column=0, columnspan=4, sticky="w", padx=14, pady=(14, 10))
        ttk.Label(
            dialog,
            text="The unit number, ownership, and at least a VIN/serial number or plate/tag are required.",
        ).grid(row=1, column=0, columnspan=4, sticky="w", padx=14, pady=(0, 10))

        definitions = (
            ("unit", "Unit Number", self.unit_var.get() if selected else ""),
            ("unit_type", "Unit Type", ""),
            ("year", "Year", ""),
            ("make", "Make", ""),
            ("model", "Model", ""),
            ("vehicle_type", "Vehicle/Equipment Type", ""),
            ("plate", "License Plate / Tag", ""),
            ("vin", "VIN / Serial Number", ""),
            ("fuel_type", "Fuel Type", ""),
        )
        variables = {name: tk.StringVar(value=value) for name, _label, value in definitions}
        owner_var = tk.StringVar(value=owner_labels(self.config)[0])

        ttk.Label(dialog, text="Ownership").grid(row=2, column=0, sticky="w", padx=(14, 6), pady=4)
        ttk.Combobox(
            dialog,
            textvariable=owner_var,
            values=owner_labels(self.config),
            state="readonly",
            width=25,
        ).grid(row=2, column=1, sticky="ew", padx=(0, 14), pady=4)

        for index, (name, label, _value) in enumerate(definitions):
            row = 3 + index // 2
            column = (index % 2) * 2
            ttk.Label(dialog, text=label).grid(row=row, column=column, sticky="w", padx=(14, 6), pady=4)
            ttk.Entry(dialog, textvariable=variables[name], width=28).grid(
                row=row, column=column + 1, sticky="ew", padx=(0, 14), pady=4
            )

        button_row = 3 + (len(definitions) + 1) // 2
        button_frame = ttk.Frame(dialog)
        button_frame.grid(row=button_row, column=0, columnspan=4, sticky="e", padx=14, pady=14)
        if selected:
            ttk.Button(button_frame, text="Open Selected PDF", command=self.open_pdf).pack(side="left", padx=(0, 8))
        ttk.Button(button_frame, text="Cancel", command=dialog.destroy).pack(side="left", padx=(0, 8))

        def save_asset() -> None:
            payload = {name: variable.get() for name, variable in variables.items()}
            payload["asset_owner"] = owner_var.get()
            confirmation = (
                f"Add unit {payload['unit']} as {payload['asset_owner']}?\n\n"
                f"VIN/Serial: {payload['vin'] or '(none)'}\n"
                f"Plate/Tag: {payload['plate'] or '(none)'}\n\n"
                "This creates a persistent fleet record and the standard production folders."
            )
            if not messagebox.askyesno("Confirm new asset", confirmation, parent=dialog, icon="warning"):
                return
            try:
                payload["asset_owner"] = owner_key(self.config, payload["asset_owner"])
                asset = register_manual_asset(
                    database_path=self.database,
                    registry_path=self.manual_assets_registry,
                    audit_path=self.audit_path,
                    unit_folders_root=self.unit_root,
                    farm_asset_folders_root=self.farm_unit_root,
                    **payload,
                )
            except AssetValidationError as error:
                messagebox.showerror("New asset not added", str(error), parent=dialog)
                return
            except Exception as error:
                messagebox.showerror("New asset not added", f"The asset could not be saved: {error}", parent=dialog)
                return

            if not selected:
                dialog.destroy()
                self._refresh_database_table()
                self.database_status_var.set(f"Added unit {asset['unit']}.")
                return
            source = Path(selected["source_file"])
            try:
                refreshed = analyze_pdf(
                    source,
                    self.database,
                    self.unit_root,
                    farm_asset_folders_root=self.farm_unit_root,
                )
                self.model.replace(refreshed)
                self._save_state()
            except Exception as error:
                refreshed = selected
                messagebox.showwarning(
                    "Asset added; document needs review",
                    f"Unit {asset['unit']} was added, but the PDF could not be reanalyzed. Enter the unit manually and save the correction.\n\n{error}",
                    parent=dialog,
                )

            dialog.destroy()
            self._refresh()
            self._select_source(str(source))
            if not refreshed.get("unit"):
                self.unit_var.set(asset["unit"])
            self.status_var.set(f"Added {owner_label(self.config, asset['asset_owner'])} unit {asset['unit']}. Review the document before approval.")

        ttk.Button(button_frame, text="Add Asset", command=save_asset).pack(side="left")
        dialog.protocol("WM_DELETE_WINDOW", dialog.destroy)
        dialog.wait_visibility()
        dialog.focus_set()

    def approve_selected(self) -> None:
        if self._busy() or self._multiple_selected():
            return
        if hasattr(self, "preview_pool") and (
            getattr(self, "preview_source", None) != self._selected_source()
            or self._primary_mode != "file" or not self._target_valid
        ):
            self.status_var.set("Check the PDF and resolve the highlighted fields before filing.")
            return
        selected_type = self._document_type_code(self.type_var.get())
        if selected_type == "TRAINING":
            self._save_training_record(approve=True)
            return
        self._approve_standard_document()

    def _approve_standard_document(self) -> None:
        if self._busy():
            return
        before = self._selected_result()
        if not before:
            messagebox.showinfo("Select a document", "Select a document to approve.")
            return
        if before.get("status") in ARCHIVED:
            messagebox.showwarning("Already approved", "This document has already been approved.")
            return
        self._approving = True
        self._set_review_action_state(False)
        prior_order = self._visible_source_order()
        try:
            corrected = apply_correction(
                before,
                unit=self.unit_var.get(),
                document_type=self._document_type_code(self.type_var.get()),
                controlling_date=self.date_var.get(),
                page_suffix=self.page_var.get(),
                unit_folders_root=self.unit_root,
                farm_asset_folders_root=self.farm_unit_root,
                tool_folders_root=getattr(self, "tool_root", None),
                database_path=self.database,
                audit_path=self.audit_path,
            )
            record_correction(self.audit_path, before, corrected)
            approved = approve_document(
                corrected,
                audit_path=self.audit_path,
                unit_folders_root=self.unit_root,
                incoming_folder=self.incoming,
                approved_folder=self.approved,
                farm_asset_folders_root=self.farm_unit_root,
                tool_folders_root=getattr(self, "tool_root", None),
                database_path=self.database,
            )
            self.model.replace(approved)
            if self._save_state(filed=True):
                self.status_var.set(f"Approved and copied: {approved['proposed_filename']}")
        except Exception as error:
            messagebox.showerror("Approval failed", str(error))
            return
        finally:
            self._approving = False
            self._set_review_action_state(self._selected_result() is not None)
        self._refresh_and_select_next(prior_order, record_key(approved))

    def mark_selected_duplicate(self) -> None:
        if self._busy() or self._multiple_selected():
            return
        result = self._selected_result()
        if not result:
            messagebox.showinfo("Select a document", "Select a document to mark as a duplicate.")
            return
        if result.get("status") in ARCHIVED:
            messagebox.showwarning(
                "Cannot mark duplicate",
                "Approved documents and records already marked duplicate cannot be changed this way.",
            )
            return
        prior_order = self._visible_source_order()
        source_name = Path(result.get("source_file") or "").name
        if not messagebox.askyesno(
            "Confirm duplicate",
            f"Mark {source_name} as a duplicate?\n\n"
            "The existing production document will not be changed. The incoming PDF will be moved to "
            "Processed\\Duplicates and removed from the Active review list.",
            icon="warning",
        ):
            return
        try:
            duplicate = mark_duplicate_document(
                result,
                unit=self.unit_var.get(),
                document_type=self._document_type_code(self.type_var.get()),
                controlling_date=self.date_var.get(),
                audit_path=self.audit_path,
                unit_folders_root=self.unit_root,
                incoming_folder=self.incoming,
                processed_folder=self.processed,
                farm_asset_folders_root=self.farm_unit_root,
                database_path=self.database,
            )
        except (ReviewValidationError, OSError) as error:
            messagebox.showerror("Duplicate not marked", str(error))
            return
        self.model.replace(duplicate)
        self._save_state(filed=True)
        self.status_var.set(f"Marked duplicate and archived: {source_name}")
        self._refresh_and_select_next(prior_order, record_key(duplicate))

    def mark_selected_not_dot(self) -> None:
        if self._busy():
            self.status_var.set("Wait for the document removal action to finish.")
            return
        selected = self._selected_results()
        if not selected:
            messagebox.showinfo("Select a document", "Select a document to remove from the active workflow.")
            return
        ineligible = [
            result
            for result in selected
            if result.get("status") in {"approved", "duplicate", "not_dot"}
        ]
        if ineligible:
            messagebox.showwarning(
                "Cannot remove document",
                "The selection includes Approved, Duplicate, or Not DOT records. Select only active review documents.",
            )
            return
        if len(selected) > 1:
            self._start_bulk_not_dot(selected)
            return
        result = selected[0]
        prior_order = self._visible_source_order()
        source_name = Path(result.get("source_file") or "").name
        classification = self._choose_non_dot_classification(source_name)
        if classification is None:
            return
        try:
            not_dot = mark_not_dot_document(
                result,
                classification=classification,
                audit_path=self.audit_path,
                incoming_folder=self.incoming,
                exceptions_folder=self.exceptions,
            )
        except (ReviewValidationError, OSError) as error:
            messagebox.showerror("Document not removed", str(error))
            return
        self.model.replace(not_dot)
        self._save_state(filed=True)
        self.status_var.set(
            f"Classified as {not_dot['non_dot_classification_label']} and removed from the active workflow: {source_name}"
        )
        self._refresh_and_select_next(prior_order, record_key(not_dot))

    def _start_bulk_not_dot(self, candidates: list[dict]) -> None:
        if self.scanning or self.ocr_running or getattr(self, "bulk_action_running", False):
            self.status_var.set("Wait for the current scan, OCR, or bulk action to finish.")
            return
        classification = self._choose_non_dot_classification(f"{len(candidates)} selected documents")
        if classification is None:
            return
        label = NON_DOT_DOCUMENT_TYPES[classification]
        filter_name = self.filter_var.get()
        if not messagebox.askyesno(
            "Confirm document removal",
            f"Remove and archive {len(candidates)} selected documents from {filter_name} as {label}?\n\n"
            "Each source fingerprint will be verified. Failures will be left in place and the batch will continue.",
            parent=self.root,
            icon="warning",
        ):
            return
        self.bulk_action_running = True
        self.not_dot_button.configure(state="disabled")
        self.select_all_button.configure(state="disabled")
        self.save_correction_button.configure(state="disabled")
        self.approve_button.configure(state="disabled")
        self.duplicate_button.configure(state="disabled")
        self.ocr_button.configure(state="disabled")
        self.bulk_ocr_button.configure(state="disabled")
        self.scan_button.configure(state="disabled")
        self.import_button.configure(state="disabled")
        self.progress.configure(maximum=len(candidates), value=0)
        self.progress_text.configure(text=f"0 of {len(candidates)}")
        self.status_var.set(f"Starting removal for {len(candidates)} documents...")
        snapshot = [dict(item) for item in self.model.results]
        threading.Thread(
            target=self._bulk_not_dot_worker,
            args=([dict(item) for item in candidates], classification, snapshot),
            daemon=True,
        ).start()

    def _bulk_not_dot_worker(
        self,
        candidates: list[dict],
        classification: str,
        results: list[dict],
    ) -> None:
        completed = 0
        save_error = None
        errors = []
        total = len(candidates)
        indexes = {record_key(item): index for index, item in enumerate(results)}
        for index, result in enumerate(candidates, start=1):
            filename = Path(result.get("source_file") or "").name
            try:
                not_dot = mark_not_dot_document(
                    result,
                    classification=classification,
                    audit_path=self.audit_path,
                    incoming_folder=self.incoming,
                    exceptions_folder=self.exceptions,
                )
                result_index = indexes.get(record_key(not_dot))
                if result_index is None:
                    results.append(not_dot)
                    indexes[not_dot.get("source_file")] = len(results) - 1
                else:
                    results[result_index] = not_dot
                try:
                    save_review_session(self.session_path, results)
                    save_error = None
                except Exception as error:
                    save_error = str(error)
                completed += 1
                detail = "archived"
            except Exception as error:
                errors.append({"filename": filename, "error": str(error)})
                detail = "failed"
            self.events.put(("bulk_not_dot_progress", index, total, filename, detail))
        self.events.put(
            (
                "bulk_not_dot_done",
                {
                    "completed": completed,
                    "failed": len(errors),
                    "errors": errors,
                    "total": total,
                    "results": results,
                    "save_error": save_error,
                },
            )
        )

    def _choose_non_dot_classification(self, source_name: str) -> str | None:
        dialog = tk.Toplevel(self.root)
        dialog.title("Remove Document")
        dialog.transient(self.root)
        dialog.resizable(False, False)
        dialog.configure(background=self.theme["surface"])
        selected_label = tk.StringVar()
        choice = {"code": None}

        ttk.Label(
            dialog,
            text=f"Choose the classification for {source_name}:",
            style="Glass.TLabel",
        ).grid(row=0, column=0, columnspan=2, sticky="w", padx=18, pady=(18, 8))
        selector = ttk.Combobox(
            dialog,
            textvariable=selected_label,
            values=tuple(NON_DOT_DOCUMENT_TYPES.values()),
            state="readonly",
            width=32,
        )
        selector.grid(row=1, column=0, columnspan=2, sticky="ew", padx=18, pady=(0, 10))
        ttk.Label(
            dialog,
            text="The PDF will be removed from the active workflow and archived under Exceptions\\Not DOT.\n"
            "This classification will be saved for future classifier training.",
            style="Muted.TLabel",
        ).grid(row=2, column=0, columnspan=2, sticky="w", padx=18, pady=(0, 14))

        def archive() -> None:
            label = selected_label.get()
            code = next((key for key, value in NON_DOT_DOCUMENT_TYPES.items() if value == label), None)
            if code is None:
                messagebox.showwarning(
                    "Choose a classification",
                    "Select a document classification before archiving.",
                    parent=dialog,
                )
                return
            choice["code"] = code
            dialog.destroy()

        ttk.Button(dialog, text="Cancel", command=dialog.destroy).grid(
            row=3, column=0, sticky="e", padx=(18, 6), pady=(0, 18)
        )
        ttk.Button(dialog, text="Remove and Archive", command=archive).grid(
            row=3, column=1, sticky="w", padx=(6, 18), pady=(0, 18)
        )
        dialog.protocol("WM_DELETE_WINDOW", dialog.destroy)
        dialog.grab_set()
        selector.focus_set()
        dialog.wait_window()
        return choice["code"]

    def restore_selected(self) -> None:
        if self._busy() or self._multiple_selected():
            return
        result = self._selected_result()
        if not result:
            messagebox.showinfo("Select a document", "Select a Duplicate or Not DOT document to restore.")
            return
        if result.get("status") not in {"duplicate", "not_dot"}:
            messagebox.showwarning(
                "Cannot restore document",
                "Only records in the Duplicates or Not DOT views can be restored to Active.",
            )
            return
        source_name = Path(result.get("source_file") or "").name
        if not messagebox.askyesno(
            "Confirm restore",
            f"Restore {source_name} to the Active review list?\n\n"
            "The archived PDF will be moved back to Incoming and must be reviewed again.",
            icon="warning",
        ):
            return
        try:
            restored = restore_archived_document(
                result,
                audit_path=self.audit_path,
                incoming_folder=self.incoming,
                processed_folder=self.processed,
                exceptions_folder=self.exceptions,
            )
        except (ReviewValidationError, OSError) as error:
            messagebox.showerror("Document not restored", str(error))
            return
        self.model.replace(restored)
        self._save_state(filed=True)
        self.filter_var.set("Active")
        self.status_var.set(f"Restored to Active review: {source_name}")
        self._refresh()
        self._select_source(record_key(restored))

    def _select_source(self, source: str) -> None:
        for item_id, item_source in self.row_sources.items():
            if item_source == source:
                self.table.selection_set(item_id)
                self.table.focus(item_id)
                self.table.see(item_id)
                self._on_selection()
                break

    def open_pdf(self) -> None:
        if self._multiple_selected():
            return
        result = self._selected_result()
        if not result:
            messagebox.showinfo("Select a document", "Select a document to open.")
            return
        if result.get("status") == "approved":
            path = approved_record_path(result)
            if path is None:
                messagebox.showerror("File unavailable", "The approved PDF archive cannot be found.")
                return
            if result.get("approved_archived_file"):
                expected_parent = self.approved.resolve()
                unsafe_message = "The selected PDF is not directly inside the configured Approved archive."
            else:
                expected_parent = self.incoming.resolve()
                unsafe_message = "The selected PDF is not directly inside the configured Incoming folder."
        elif result.get("status") == "duplicate":
            path = Path(result.get("duplicate_archived_file") or "")
            expected_parent = (self.processed / "Duplicates").resolve()
            unsafe_message = "The selected PDF is not directly inside the configured duplicate archive."
        elif result.get("status") == "not_dot":
            path = Path(result.get("not_dot_archived_file") or "")
            expected_parent = (self.exceptions / "Not DOT").resolve()
            unsafe_message = "The selected PDF is not directly inside the configured Not DOT archive."
        else:
            path = Path(result["source_file"])
            expected_parent = self.incoming.resolve()
            unsafe_message = "The selected source is not a PDF directly inside Incoming."
        if path.suffix.lower() != ".pdf" or path.resolve().parent != expected_parent:
            messagebox.showerror("Unsafe source path", unsafe_message)
            return
        if not path.exists():
            messagebox.showerror("File unavailable", f"Cannot find:\n{path}")
            return
        os.startfile(path)

    def open_destination(self) -> None:
        result = self._selected_result()
        if not result:
            messagebox.showinfo("Select a document", "Select a document first.")
            return
        destination_value = (getattr(self, "_target_path", None) or result.get("approved_destination")
                             or result.get("proposed_destination") or result.get(f"{result.get('status')}_archived_file"))
        if not destination_value:
            messagebox.showinfo("No destination", "Correct the document before opening its destination.")
            return
        folder = Path(destination_value).parent
        if not folder.is_dir():
            messagebox.showerror("Folder unavailable", f"Cannot find:\n{folder}")
            return
        os.startfile(folder)


def launch(config_path: str | Path, *, demo=False, verify=False) -> None:
    from tempfile import TemporaryDirectory
    from contextlib import nullcontext
    from .onboarding import SetupWizard, demo_workspace
    config_path = Path(config_path)
    demo = demo or verify
    root = tk.Tk()
    root.withdraw()
    if not demo and not config_path.exists():
        wizard = SetupWizard(root, config_path)
        root.wait_window(wizard.window)
        if wizard.result is None:
            root.destroy()
            return
        demo = wizard.result == "demo"
    with (TemporaryDirectory(prefix="DocMarshal-Demo-") if demo else nullcontext()) as base:
        if demo:
            config_path = demo_workspace(base)
        _run_window(root, config_path, demo, verify)


def _run_window(root, config_path, demo, verify):
    try:
        config = read_profile(config_path)
        for item in SETTING_DEFINITIONS:
            if item["key"] not in {"tool_folders_root", "manual_assets_registry", "fleet_workbook"} and not config.get(item["key"]):
                raise ValueError(f"Missing {item['label']} ({item['key']})")
        app = DotReviewApp(root, config, config_path=config_path)
        if demo:
            root.title("DocMarshal   •   Practice mode   •   Temporary records")
            app.scan_incoming()
        if verify:
            import time
            errors = []
            root.report_callback_exception = lambda _, error, tb: errors.append(error)
            deadline = time.monotonic() + 30
            while app._busy() and time.monotonic() < deadline:
                root.update()
                time.sleep(.025)
            if app._busy() or errors or len(app.model.results) != 3 or not any(i.get("status") == "ready_for_review" for i in app.model.results):
                raise RuntimeError(f"Demo verification failed {errors}")
            if not app.drag_available:
                raise RuntimeError("Drag-and-drop library missing")
            for tab in app.navigation.tabs():
                app.navigation.select(tab)
                root.update()
            while app._pending_reads and time.monotonic() < deadline:
                root.update()
                time.sleep(.025)
            if not app.dashboard_rows or len(app.dashboard_rows["active"]) != 3:
                raise RuntimeError("Dashboard did not load all sample documents")
            from . import recovery
            snapshot = recovery.backup(config_path, config, app.prefs)
            recovery.restore_copy(snapshot, config_path.parent / "Recovered")
            if errors:
                raise RuntimeError(str(errors))
            app._on_window_close()
            return
    except Exception as error:
        if verify:
            raise
        messagebox.showerror("DocMarshal could not start", f"Check {config_path}\n\n{error}", parent=root)
        root.destroy()
        return
    root.deiconify()
    root.mainloop()
