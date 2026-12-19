from pathlib import Path
import queue
import tkinter as tk
from tkinter import ttk

import pytest

from dotdocs import gui, ui_layout
from dotdocs.ui_layout import RoundedButton, StatusCard


@pytest.fixture(scope="module")
def shared_tk_root():
    root = tk.Tk()
    root.withdraw()
    yield root
    root.destroy()


@pytest.fixture
def tk_window(shared_tk_root):
    window = tk.Toplevel(shared_tk_root)
    window.withdraw()
    yield window
    if window.winfo_exists():
        window.destroy()


def _gui_sources() -> str:
    gui_path = Path(gui.__file__)
    return "".join((gui_path.parent / name).read_text(encoding="utf-8") for name in ("gui.py", "ui_layout.py", "sort_workspace.py"))


def _contrast_ratio(foreground: str, background: str) -> float:
    def luminance(color: str) -> float:
        channels = [int(color[index:index + 2], 16) / 255 for index in (1, 3, 5)]
        linear = [value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4 for value in channels]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

    lighter, darker = sorted((luminance(foreground), luminance(background)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


def test_rounded_button_preserves_native_ttk_configuration_and_disabled_semantics(tk_window):
    root = tk_window
    try:
        calls = []
        button = RoundedButton(
            root,
            text="Approve",
            command=lambda: calls.append("called"),
            theme=gui._DEFAULT_THEME,
            role="primary",
        )

        assert isinstance(button, ttk.Button)
        assert isinstance(button.configure(), dict)
        assert str(button.configure("state")[-1]) == "normal"
        assert button.cget("text") == "Approve"
        button.configure(text="File Copy", state="disabled")
        assert button.cget("text") == "File Copy"
        assert str(button.cget("state")) == "disabled"
        assert button.instate(("disabled",))
        button.invoke()
        assert calls == []
        button.configure(state="normal")
        button.invoke()
        assert calls == ["called"]
    finally:
        root.destroy()


def test_status_card_uses_value_api_without_overriding_canvas_configuration(tk_window):
    root = tk_window
    try:
        card = StatusCard(root, title="Ready", color=gui._DEFAULT_THEME["teal"], theme=gui._DEFAULT_THEME)
        assert isinstance(card.configure(), dict)
        assert int(card.configure("width")[-1]) == 160
        card.set_value(12)
        assert card.value == "12"
    finally:
        root.destroy()


def test_muted_text_meets_normal_text_contrast_on_every_used_surface():
    for surface_name in ("surface", "raised", "input"):
        assert _contrast_ratio(gui._DEFAULT_THEME["muted"], gui._DEFAULT_THEME[surface_name]) >= 4.5, surface_name


class _Value:
    def __init__(self, value=None):
        self.value = value

    def set(self, value):
        self.value = value

    def get(self):
        return self.value

    def configure(self, **_kwargs):
        pass


class _Model:
    def __init__(self):
        self.results = []
        self.replaced = None

    def replace(self, result):
        self.replaced = result
        source = result.get("source_file")
        for index, existing in enumerate(self.results):
            if existing.get("source_file") == source:
                self.results[index] = result
                return
        self.results.append(result)

    def filtered(self, filter_name):
        if filter_name == "Active":
            return [
                item
                for item in self.results
                if item.get("status") in {"ready_for_review", "needs_review", "failed"}
            ]
        return list(self.results)


class _Widget:
    def __init__(self, children=()):
        self.bindings = {}
        self.children = tuple(children)

    def bind(self, sequence, callback):
        self.bindings[sequence] = callback

    def winfo_children(self):
        return self.children


class _ScrollableWidget(_Widget):
    def __init__(self):
        super().__init__()
        self.scrolls = []

    def yview_scroll(self, amount, unit):
        self.scrolls.append((amount, unit))


class _SelectionTable:
    def __init__(self, children, selected=()):
        self.children = tuple(children)
        self.selected = tuple(selected)

    def get_children(self):
        return self.children

    def selection(self):
        return self.selected

    def selection_set(self, items):
        self.selected = tuple(items)


class _BinderCanvas:
    def __init__(self, tags=()):
        self.tags = tuple(tags)
        self.deleted = []

    def gettags(self, _item):
        return self.tags

    def delete(self, item):
        self.deleted.append(item)


def _binder_record(tmp_path, unit):
    return {
        "unit": unit,
        "owner": "Company",
        "folder": tmp_path / f"Unit_{unit}",
        "available": False,
    }


def test_binder_refresh_recomputes_selected_index_from_stable_identity(monkeypatch, tmp_path):
    records = [_binder_record(tmp_path, "101"), _binder_record(tmp_path, "204")]
    refreshed_records = [dict(record) for record in records]
    refreshed_records[1]["owner"] = "Updated owner"
    app = gui.DotReviewApp.__new__(gui.DotReviewApp)
    app.database = tmp_path / "fleet.db"
    app.unit_root = tmp_path
    app.farm_unit_root = tmp_path
    app.binder_shelf = _BinderCanvas()
    app.binder_filter_var = _Value("204")
    app.binder_page_status_var = _Value()
    app.binder_records = records
    app.active_binder = records[1]
    app._binder_selected_identity = ("204", str(records[1]["folder"]))
    app._binder_selected_index = 1
    app._binder_hover_index = None
    drawn = []
    app._draw_binder_shelf = lambda: drawn.append(tuple(record["unit"] for record in app.binder_records))
    monkeypatch.setattr(gui, "list_binders", lambda *_args: refreshed_records)

    app._refresh_binder_shelf()

    assert [record["unit"] for record in app.binder_records] == ["204"]
    assert app._binder_selected_index == 0
    assert app.active_binder is app.binder_records[0]
    assert app.active_binder["owner"] == "Updated owner"
    assert drawn == [("204",)]


def test_binder_refresh_failure_clears_records_selection_and_stale_canvas(monkeypatch, tmp_path):
    app = gui.DotReviewApp.__new__(gui.DotReviewApp)
    app.database = tmp_path / "fleet.db"
    app.unit_root = tmp_path
    app.farm_unit_root = tmp_path
    app.binder_shelf = _BinderCanvas(("binder-0",))
    app.binder_filter_var = _Value("")
    app.binder_page_status_var = _Value()
    app.binder_records = [_binder_record(tmp_path, "101")]
    app.active_binder = app.binder_records[0]
    app._binder_selected_identity = ("101", str(app.active_binder["folder"]))
    app._binder_selected_index = 0
    app._binder_hover_index = 0
    app._draw_binder_shelf = lambda: app.binder_shelf.delete("all")
    monkeypatch.setattr(gui, "list_binders", lambda *_args: (_ for _ in ()).throw(RuntimeError("offline")))

    app._refresh_binder_shelf()
    app._select_binder_from_shelf()

    assert app.binder_records == []
    assert app.active_binder is None
    assert app._binder_selected_identity is None
    assert app._binder_selected_index is None
    assert app._binder_hover_index is None
    assert app.binder_shelf.deleted == ["all"]
    assert app.binder_page_status_var.get() == "Binder shelf unavailable: offline"


def test_document_type_choices_include_distinct_registration_and_training_documents():
    assert gui.DOCUMENT_TYPE_CHOICES == (
        "DOT",
        "RP",
        "REG",
        "TITLE",
        "CERTORIGIN",
        "CAB",
        "INS",
        "MISC",
        "CAL",
        "TRAINING",
    )
    assert gui.DOCUMENT_TYPE_LABELS["MISC"] == "Misc"
    assert gui.DOCUMENT_TYPE_LABELS["CAB"] == "CAB Card"
    assert gui.DOCUMENT_TYPE_LABELS["CAL"] == "Calibration / Certification"
    assert gui.DOCUMENT_TYPE_LABELS["TRAINING"] == "Training Record"
    assert set(gui.DOCUMENT_TYPE_CHOICES) <= set(gui.DOCUMENT_TYPE_LABELS)


@pytest.mark.parametrize(
    ("document_type", "subject_label", "date_label"),
    (
        ("DOT", "Unit", "Inspection Date"),
        ("RP", "Unit", "Service / Invoice Date"),
        ("REG", "Unit", "Expiration Date"),
        ("CAB", "Unit", "Expiration Date"),
        ("INS", "Unit", "Expiration Date"),
        ("TITLE", "Unit", "Issue Date"),
        ("CERTORIGIN", "Unit", "Issue Date"),
        ("MISC", "Unit", "Document Date"),
        ("CAL", "Tool ID", "Due / Expiration Date"),
        ("TRAINING", "Attendees", "Completed Date"),
    ),
)
def test_review_fields_align_with_selected_document_type(document_type, subject_label, date_label):
    assert gui.DotReviewApp._review_field_labels(document_type) == (subject_label, date_label)


def test_review_inspector_updates_labels_from_display_document_type():
    app = gui.DotReviewApp.__new__(gui.DotReviewApp)
    app.type_var = _Value("Calibration / Certification")
    app.subject_field_label_var = _Value("Unit")
    app.date_field_label_var = _Value("Controlling Date")

    app._sync_review_field_labels()

    assert app.subject_field_label_var.get() == "Tool ID"
    assert app.date_field_label_var.get() == "Due / Expiration Date"


def test_changing_document_domain_clears_stale_identifier_and_date():
    app = gui.DotReviewApp.__new__(gui.DotReviewApp)
    app.type_var = _Value("Calibration / Certification")
    app.unit_var = _Value("091")
    app.date_var = _Value("07/07/2026")
    app.subject_field_label_var = _Value("Unit")
    app.date_field_label_var = _Value("Inspection Date")

    app._on_review_document_type_changed()

    assert app.unit_var.get() == ""
    assert app.date_var.get() == ""
    assert app.subject_field_label_var.get() == "Tool ID"


def test_fixed_dark_theme_declares_professional_command_center_palette():
    assert gui._DEFAULT_THEME == {
        "window": "#090E17",
        "navigation": "#0D1420",
        "surface": "#111B29",
        "raised": "#172334",
        "input": "#1B293B",
        "surface_hover": "#22334A",
        "selected": "#203B50",
        "border": "#223247",
        "border_quiet": "#182536",
        "border_focus": "#27C2D1",
        "accent": "#F5A814",
        "accent_hover": "#FFB92E",
        "amber_soft": "#D7A247",
        "cyan": "#27C2D1",
        "teal": "#27D3A2",
        "indigo": "#8B7CF6",
        "magenta": "#D65AD1",
        "text": "#F2F6FA",
        "secondary": "#A5B3C4",
        "muted": "#7F91A9",
        "success": "#28C890",
        "warning": "#F2B84B",
        "danger": "#F06464",
    }


def test_visual_polish_tokens_define_layered_surfaces_spacing_and_rounding():
    assert gui._DEFAULT_THEME["window"] == "#090E17"
    assert gui._DEFAULT_THEME["navigation"] == "#0D1420"
    assert gui._DEFAULT_THEME["surface"] == "#111B29"
    assert gui._DEFAULT_THEME["raised"] == "#172334"
    assert gui._DEFAULT_THEME["input"] == "#1B293B"
    assert gui._DEFAULT_THEME["surface_hover"] == "#22334A"
    assert gui._DEFAULT_THEME["selected"] == "#203B50"
    assert gui.UI_TOKENS["radius"]["panel"] == 11
    assert gui.UI_TOKENS["radius"]["button"] == 8
    assert gui.UI_TOKENS["radius"]["input"] == 8
    assert gui.UI_TOKENS["spacing"]["outer"] == 8
    assert gui.UI_TOKENS["spacing"]["pane_gap"] == 8


def test_component_polish_declares_elevation_motion_and_soft_amber_tokens():
    assert gui.UI_TOKENS["radius"] == {
        "panel": 11,
        "card": 10,
        "button": 8,
        "input": 8,
        "pill": 18,
        "dialog": 13,
    }
    assert gui.UI_TOKENS["elevation"]["panel"] >= 2
    assert gui.UI_TOKENS["elevation"]["toolbar"] >= 1
    assert 120 <= gui.UI_TOKENS["motion_ms"]["hover"] <= 180
    assert gui._DEFAULT_THEME["amber_soft"] != gui._DEFAULT_THEME["accent"]


def test_action_button_roles_have_visible_normal_state_affordance():
    from dotdocs.ui_layout import button_role_visuals

    visuals = button_role_visuals(gui._DEFAULT_THEME)
    for role in ("secondary", "warning", "danger"):
        normal_fill, _hover_fill, _pressed_fill, border = visuals[role]
        assert normal_fill != gui._DEFAULT_THEME["raised"], role
        assert border != normal_fill, role

    assert visuals["warning"][3] == gui._DEFAULT_THEME["warning"]
    assert visuals["danger"][3] == gui._DEFAULT_THEME["danger"]


def test_component_polish_uses_native_rounded_styles_and_segmented_navigation():
    source = _gui_sources()

    assert "install_rounded_ttk_elements" in source
    assert 'style="Rounded.TEntry"' in source
    assert 'style="Rounded.TCombobox"' in source
    assert 'style="Thin.Vertical.TScrollbar"' in source
    assert 'style="Modern.Treeview"' in source
    assert "SegmentedNavigation" in source
    assert 'style="Segment.TButton"' in source
    assert 'style="Selected.Segment.TButton"' in source


def test_all_workspaces_use_rounded_panel_toolbar_table_and_footer_hosts():
    source = _gui_sources()

    for name in (
        "database_toolbar_surface",
        "database_table_surface",
        "settings_heading_surface",
        "settings_processing_surface",
        "settings_binder_surface",
        "settings_footer_surface",
        "binder_shelf_surface",
        "binder_viewer_surface",
        "binder_toolbar_surface",
        "sort_action_footer",
    ):
        assert name in source


def test_database_workspace_exposes_first_class_tools_and_calibration_view():
    source = Path(gui.__file__).read_text(encoding="utf-8")

    assert "Tools & Calibration" in source
    assert "self.tools_table" in source
    assert "self.tool_field_vars" in source
    assert "self.tool_history_table" in source
    assert "def _save_tool_record" in source
    assert "def _add_tool_certification" in source
    assert "def _import_tools_database" in source
    assert "def _export_tools_database" in source
    assert "Due Soon" in source
    assert "Expired" in source


def test_add_tool_button_saves_populated_new_tool_instead_of_clearing_editor():
    app = gui.DotReviewApp.__new__(gui.DotReviewApp)
    app.active_tool_id = None
    app.tool_field_vars = {
        "tool_id": _Value("CAL-001"),
        "description": _Value("Pressure gauge"),
        "serial_number": _Value("SN-441"),
    }
    actions = []
    app._save_tool_record = lambda: actions.append("save")
    app._new_tool_record = lambda: actions.append("clear")

    app._add_tool_record()

    assert actions == ["save"]


def test_add_tool_button_starts_blank_editor_when_no_new_details_exist():
    app = gui.DotReviewApp.__new__(gui.DotReviewApp)
    app.active_tool_id = None
    app.tool_field_vars = {"tool_id": _Value(""), "description": _Value("")}
    actions = []
    app._save_tool_record = lambda: actions.append("save")
    app._new_tool_record = lambda: actions.append("clear")

    app._add_tool_record()

    assert actions == ["clear"]


def test_binder_shelf_uses_rounded_hoverable_selected_entries():
    source = Path(gui.__file__).read_text(encoding="utf-8")

    assert "_draw_binder_shelf" in source
    assert "_binder_hover_index" in source
    assert "_binder_selected_index" in source
    assert "create_rectangle(12, y, 210" not in source


def test_sort_layout_exposes_review_queue_and_inspector():
    source = _gui_sources()
    for name in ("Review queue", "Review details", "Approve and file copy", "Reset Layout",
                 "app.inspector_canvas", "app.sort_workspace", "app.training_record_frame"):
        assert name in source


def test_docmarshal_branding_declares_product_name_and_icon():
    assert gui.APP_NAME == "DocMarshal"
    assert gui.APP_ICON_PATH.name == "docmarshal.ico"
    assert gui.APP_ICON_PATH.is_file()


def test_windows_window_icon_sets_both_native_taskbar_icon_sizes():
    source = Path(gui.__file__).read_text(encoding="utf-8")

    assert "LoadImageW" in source
    assert "WM_SETICON" in source
    assert "ICON_SMALL" in source
    assert "ICON_BIG" in source
    assert "self.native_icon_handles" in source
    assert "user32.GetParent.argtypes = (wintypes.HWND,)" in source
    assert "user32.GetParent.restype = wintypes.HWND" in source
    assert "user32.SendMessageW.argtypes" in source
    assert "user32.SendMessageW.restype = ctypes.c_ssize_t" in source
    assert "user32.GetSystemMetrics.argtypes = (ctypes.c_int,)" in source


def test_windows_launcher_sets_docmarshal_taskbar_identity_before_tk_import():
    launcher = Path(gui.__file__).resolve().parents[1] / "launch_gui.pyw"
    source = launcher.read_text(encoding="utf-8")

    identity_call = source.index("identity_result = shell32.SetCurrentProcessExplicitAppUserModelID")
    tkinter_import = source.index("from tkinter import messagebox")
    gui_import = source.index("from dotdocs.gui import launch")

    assert 'APP_USER_MODEL_ID = "LittleBs.DocMarshal.Desktop"' in source
    assert identity_call < tkinter_import
    assert identity_call < gui_import


def test_main_window_declares_five_primary_navigation_tabs():
    source = _gui_sources()

    assert "ttk.Notebook" in source
    assert '"Sort"' in source
    assert '"Database"' in source
    assert '"Training"' in source
    assert '"Settings"' in source
    assert '"Virtual Binder"' in source
    assert "_build_database_tab" in source
    assert "_build_training_tab" in source
    assert "_build_settings_tab" in source
    assert "_build_binder_tab" in source


def test_training_record_review_exposes_checkbox_workflow_and_routes_approval_to_it(monkeypatch, tmp_path):
    source = _gui_sources()
    ui_source = Path(ui_layout.__file__).read_text(encoding="utf-8")
    assert "training_topics_list" in source
    assert "training_attendees_list" in source
    assert "app.training_topics_list = CheckboxList(" in source
    assert "app.training_attendees_list = CheckboxList(" in source
    assert "app.training_employee_search_var = tk.StringVar()" in source
    assert "app.training_position_filter_box = ttk.Combobox(" in source
    assert 'text="Eligible by Date", command=app._select_eligible_training_attendees' in source
    assert 'text="Select Shown", command=app._select_visible_training_attendees' in source
    assert 'text="Clear Shown", command=app._clear_visible_training_attendees' in source
    assert 'text="Clear All", command=app._clear_all_training_attendees' in source
    assert (
        ui_source.index("app.training_topics_list = CheckboxList(")
        < ui_source.index("app.training_employee_search_var = tk.StringVar()")
        < ui_source.index("app.training_attendees_list = CheckboxList(")
    )
    assert "def _save_training_record" in source
    assert "training_selection_summary_var" in source

    app = gui.DotReviewApp.__new__(gui.DotReviewApp)
    app.type_var = _Value("Training Record")
    actions = []
    app._save_training_record = lambda approve=False: actions.append(approve)
    app._approve_standard_document = lambda: actions.append("standard")

    app.approve_selected()

    assert actions == [True]


def test_training_approval_advances_to_the_next_active_document(monkeypatch, tmp_path):
    first = {
        "source_file": "first-training.pdf",
        "status": "needs_review",
        "document_type": "TRAINING",
    }
    second = {
        "source_file": "second-training.pdf",
        "status": "needs_review",
        "document_type": "TRAINING",
    }
    app = gui.DotReviewApp.__new__(gui.DotReviewApp)
    app.model = _Model()
    app.model.results = [first, second]
    app._selected_result = lambda: first
    app._visible_source_order = lambda: ("first-training.pdf", "second-training.pdf")
    app.training_topic_choices = [{"id": 7}]
    app.training_employee_choices = [{"id": 11}]
    app._training_choice_source = "first-training.pdf"
    app._training_choices_load_error = None
    app.training_topics_list = type("Selection", (), {"curselection": lambda self: (0,)})()
    app.training_attendees_list = type("Selection", (), {"curselection": lambda self: (0,)})()
    app.training_record_vars = {
        "instructor": _Value("Safety"),
        "location": _Value("Example Workshop"),
        "notes": _Value(""),
    }
    app.date_var = _Value("09/01/2026")
    app.database = tmp_path / "fleet.db"
    app.incoming = tmp_path / "Incoming"
    app.approved = tmp_path / "Approved"
    app.session_path = tmp_path / "active_review.json"
    app.status_var = _Value()
    app._refresh_training_employees = lambda: None
    app._set_review_action_state = lambda _enabled: None
    app._approving = False
    advances = []
    app._refresh_and_select_next = lambda prior, source: advances.append((prior, source))
    monkeypatch.setattr(gui, "save_review_session", lambda *_args: None)
    monkeypatch.setattr(gui, "record_training_document", lambda *_args, **_kwargs: {
        "employee_count": 1,
        "course_count": 1,
        "completed_date": "2026-09-01",
        "approved_archived_file": str(app.approved / "first-training.pdf"),
    })

    assert app._save_training_record(approve=True) is True

    assert advances == [
        (("first-training.pdf", "second-training.pdf"), "first-training.pdf")
    ]
    assert app._approving is False


def test_training_approval_recovers_after_post_commit_session_save_failure(monkeypatch, tmp_path):
    first = {
        "source_file": "first-training.pdf",
        "status": "needs_review",
        "document_type": "TRAINING",
    }
    second = {
        "source_file": "second-training.pdf",
        "status": "needs_review",
        "document_type": "TRAINING",
    }
    app = gui.DotReviewApp.__new__(gui.DotReviewApp)
    app.model = _Model()
    app.model.results = [first, second]
    app._selected_result = lambda: first
    app._visible_source_order = lambda: ("first-training.pdf", "second-training.pdf")
    app.training_topic_choices = [{"id": 7}]
    app.training_employee_choices = [{"id": 11}]
    app._training_choice_source = "first-training.pdf"
    app._training_choices_load_error = None
    app.training_topics_list = type("Selection", (), {"curselection": lambda self: (0,)})()
    app.training_attendees_list = type("Selection", (), {"curselection": lambda self: (0,)})()
    app.training_record_vars = {
        "instructor": _Value("Safety"),
        "location": _Value("Example Workshop"),
        "notes": _Value(""),
    }
    app.date_var = _Value("09/01/2026")
    app.database = tmp_path / "fleet.db"
    app.incoming = tmp_path / "Incoming"
    app.approved = tmp_path / "Approved"
    app.session_path = tmp_path / "active_review.json"
    app.status_var = _Value()
    app._refresh_training_employees = lambda: None
    action_states = []
    app._set_review_action_state = lambda enabled: action_states.append(enabled)
    app._approving = False
    advances = []
    app._refresh_and_select_next = lambda prior, source: advances.append((prior, source))
    warnings = []
    monkeypatch.setattr(
        gui,
        "save_review_session",
        lambda *_args: (_ for _ in ()).throw(OSError("disk full")),
    )
    monkeypatch.setattr(gui, "record_training_document", lambda *_args, **_kwargs: {
        "employee_count": 1,
        "course_count": 1,
        "completed_date": "2026-09-01",
        "approved_archived_file": str(app.approved / "first-training.pdf"),
    })
    monkeypatch.setattr(
        gui.messagebox,
        "showwarning",
        lambda title, message: warnings.append((title, message)),
    )

    assert app._save_training_record(approve=True) is True

    assert app.model.replaced["status"] == "approved"
    assert advances == [
        (("first-training.pdf", "second-training.pdf"), "first-training.pdf")
    ]
    assert app._approving is False
    assert action_states == [False, True]
    assert warnings and warnings[0][0] == "Training saved with a session warning"
    assert "disk full" in warnings[0][1]


def test_loading_a_different_training_document_replaces_previous_checks(
    monkeypatch, tmp_path, tk_window,
):
    app = gui.DotReviewApp.__new__(gui.DotReviewApp)
    app.database = tmp_path / "fleet.db"
    app.status_var = _Value()
    app.training_topics_heading_var = _Value()
    app.training_attendees_heading_var = _Value()
    app.training_selection_summary_var = _Value()
    app.training_topic_choices = [{"id": 7}]
    app.training_employee_choices = [{"id": 11}]
    app.training_topics_list = ui_layout.CheckboxList(
        tk_window, theme=gui._DEFAULT_THEME, height=2,
    )
    app.training_attendees_list = ui_layout.CheckboxList(
        tk_window, theme=gui._DEFAULT_THEME, height=2,
    )
    app.training_topics_list.insert("end", "Old Topic")
    app.training_topics_list.selection_set(0)
    app.training_attendees_list.insert("end", "Old Employee")
    app.training_attendees_list.selection_set(0)
    app._training_choice_source = "first-training.pdf"
    app._selected_source = lambda: "second-training.pdf"
    app._selected_result = lambda: {
        "source_file": "second-training.pdf",
        "document_type": "TRAINING",
    }
    monkeypatch.setattr(gui, "list_training_courses", lambda _database: [
        {"id": 7, "topic": "Fall Protection"},
        {"id": 8, "topic": "First Aid"},
    ])
    monkeypatch.setattr(gui, "list_employees", lambda _database: [
        {"id": 11, "display_name": "First, Employee"},
        {"id": 12, "display_name": "Second, Employee"},
    ])

    app._load_training_record_choices()

    assert app.training_topics_list.curselection() == ()
    assert app.training_attendees_list.curselection() == ()
    assert app._training_choice_source == "second-training.pdf"


def test_loading_training_document_initializes_attendee_filters_and_saved_checks(
    monkeypatch, tmp_path, tk_window,
):
    class PositionFilter:
        def __init__(self):
            self.options = {}

        def configure(self, **options):
            self.options.update(options)

    app = gui.DotReviewApp.__new__(gui.DotReviewApp)
    app.database = tmp_path / "fleet.db"
    app.status_var = _Value()
    app.training_topics_heading_var = _Value()
    app.training_attendees_heading_var = _Value()
    app.training_selection_summary_var = _Value()
    app.training_employee_search_var = _Value("")
    app.training_position_filter_var = _Value("All Positions")
    app.training_position_filter_box = PositionFilter()
    app.training_topics_list = ui_layout.CheckboxList(
        tk_window, theme=gui._DEFAULT_THEME, height=2,
    )
    app.training_attendees_list = ui_layout.CheckboxList(
        tk_window, theme=gui._DEFAULT_THEME, height=2,
    )
    app._training_choice_source = "first-training.pdf"
    app._selected_result = lambda: {
        "source_file": "second-training.pdf",
        "document_type": "TRAINING",
        "training_employee_ids": [12],
    }
    monkeypatch.setattr(gui, "list_training_courses", lambda _database: [
        {"id": 7, "topic": "Fall Protection"},
    ])
    monkeypatch.setattr(gui, "list_employees", lambda _database: [
        {"id": 11, "display_name": "First, Employee", "position": "Labourer", "hire_date": "2020-01-01"},
        {"id": 12, "display_name": "Second, Employee", "position": "CDL Driver", "hire_date": "2019-01-01"},
    ])

    app._load_training_record_choices()

    assert [employee["id"] for employee in app._training_all_employee_choices] == [11, 12]
    assert app._training_selected_employee_ids == {12}
    assert [employee["id"] for employee in app.training_employee_choices] == [12, 11]
    assert app.training_attendees_list.curselection() == (0,)
    assert app.training_position_filter_box.options["values"] == (
        "All Positions", "CDL Driver", "Labourer",
    )


def test_reloading_same_training_document_keeps_a_saved_attendee_unchecked(
    monkeypatch, tmp_path, tk_window,
):
    app = gui.DotReviewApp.__new__(gui.DotReviewApp)
    app.database = tmp_path / "fleet.db"
    app.status_var = _Value()
    app.training_topics_heading_var = _Value()
    app.training_attendees_heading_var = _Value()
    app.training_selection_summary_var = _Value()
    app.training_employee_search_var = _Value("")
    app.training_position_filter_var = _Value("All Positions")
    app.training_position_filter_box = type(
        "PositionFilter", (), {"configure": lambda self, **_options: None}
    )()
    app.training_topics_list = ui_layout.CheckboxList(
        tk_window, theme=gui._DEFAULT_THEME, height=2,
    )
    app.training_attendees_list = ui_layout.CheckboxList(
        tk_window, theme=gui._DEFAULT_THEME, height=2,
    )
    employee = {
        "id": 11,
        "display_name": "Saved, Employee",
        "position": "Labourer",
        "hire_date": "2020-01-01",
    }
    app._training_choice_source = "training.pdf"
    app._training_all_employee_choices = [employee]
    app._training_selected_employee_ids = {11}
    app.training_employee_choices = [employee]
    app.training_attendees_list.insert("end", employee["display_name"])
    app._selected_result = lambda: {
        "source_file": "training.pdf",
        "document_type": "TRAINING",
        "training_employee_ids": [11],
    }
    monkeypatch.setattr(gui, "list_training_courses", lambda _database: [])
    monkeypatch.setattr(gui, "list_employees", lambda _database: [employee])

    app._load_training_record_choices()

    assert app._training_selected_employee_ids == set()
    assert app.training_attendees_list.curselection() == ()


def test_reloading_same_training_document_keeps_a_saved_topic_unchecked(
    monkeypatch, tmp_path, tk_window,
):
    app = gui.DotReviewApp.__new__(gui.DotReviewApp)
    app.database = tmp_path / "fleet.db"
    app.status_var = _Value()
    app.training_topics_heading_var = _Value()
    app.training_attendees_heading_var = _Value()
    app.training_selection_summary_var = _Value()
    app.training_employee_search_var = _Value("")
    app.training_position_filter_var = _Value("All Positions")
    app.training_position_filter_box = type(
        "PositionFilter", (), {"configure": lambda self, **_options: None}
    )()
    app.training_topics_list = ui_layout.CheckboxList(
        tk_window, theme=gui._DEFAULT_THEME, height=2,
    )
    app.training_attendees_list = ui_layout.CheckboxList(
        tk_window, theme=gui._DEFAULT_THEME, height=2,
    )
    app._training_choice_source = "training.pdf"
    app.training_topic_choices = [{"id": 7, "topic": "Saved Topic"}]
    app.training_topics_list.insert("end", "Saved Topic")
    app._training_all_employee_choices = []
    app._training_selected_employee_ids = set()
    app.training_employee_choices = []
    app._selected_result = lambda: {
        "source_file": "training.pdf",
        "document_type": "TRAINING",
        "training_course_ids": [7],
    }
    monkeypatch.setattr(
        gui,
        "list_training_courses",
        lambda _database: [{"id": 7, "topic": "Saved Topic"}],
    )
    monkeypatch.setattr(gui, "list_employees", lambda _database: [])

    app._load_training_record_choices()

    assert app.training_topics_list.curselection() == ()


def test_training_choice_load_failure_clears_previous_document_selections(
    monkeypatch, tmp_path, tk_window,
):
    app = gui.DotReviewApp.__new__(gui.DotReviewApp)
    app.database = tmp_path / "fleet.db"
    app.status_var = _Value()
    app.training_topics_heading_var = _Value()
    app.training_attendees_heading_var = _Value()
    app.training_selection_summary_var = _Value()
    app.training_employee_search_var = _Value("")
    app.training_position_filter_var = _Value("All Positions")
    app.training_position_filter_box = type(
        "PositionFilter", (), {"configure": lambda self, **_options: None}
    )()
    app.training_topics_list = ui_layout.CheckboxList(
        tk_window, theme=gui._DEFAULT_THEME, height=2,
    )
    app.training_attendees_list = ui_layout.CheckboxList(
        tk_window, theme=gui._DEFAULT_THEME, height=2,
    )
    app.training_topic_choices = [{"id": 7, "topic": "Old Topic"}]
    app.training_employee_choices = [{"id": 11, "display_name": "Old Employee"}]
    app._training_all_employee_choices = list(app.training_employee_choices)
    app._training_selected_employee_ids = {11}
    app.training_topics_list.insert("end", "Old Topic")
    app.training_topics_list.selection_set(0)
    app.training_attendees_list.insert("end", "Old Employee")
    app.training_attendees_list.selection_set(0)
    app._training_choice_source = "old-training.pdf"
    app._selected_result = lambda: {
        "source_file": "new-training.pdf",
        "document_type": "TRAINING",
    }
    monkeypatch.setattr(
        gui,
        "list_training_courses",
        lambda _database: (_ for _ in ()).throw(OSError("database unavailable")),
    )

    app._load_training_record_choices()

    assert app.training_topic_choices == []
    assert app.training_employee_choices == []
    assert app._training_all_employee_choices == []
    assert app._training_selected_employee_ids == set()
    assert app.training_topics_list.curselection() == ()
    assert app.training_attendees_list.curselection() == ()
    assert app._training_choice_source == "new-training.pdf"
    assert app._training_choices_load_error == "database unavailable"

    record_calls = []
    errors = []
    app.training_record_vars = {}
    app.date_var = _Value("09/02/2026")
    app.incoming = tmp_path / "Incoming"
    app.approved = tmp_path / "Approved"
    app.bulk_action_running = False
    app._approving = False
    app._visible_source_order = lambda: ("new-training.pdf",)
    app._set_review_action_state = lambda _enabled: None
    monkeypatch.setattr(
        gui,
        "record_training_document",
        lambda *_args, **_kwargs: record_calls.append(True),
    )
    monkeypatch.setattr(
        gui.messagebox,
        "showerror",
        lambda title, message: errors.append((title, message)),
    )

    assert app._save_training_record(approve=True) is False
    assert record_calls == []
    assert errors == [
        (
            "Training record not saved",
            "Training topics and employees could not be loaded: database unavailable",
        )
    ]


def test_training_attendee_filters_preserve_hidden_checks_and_sort_checked_first():
    class Checklist:
        def __init__(self):
            self.rows = []
            self.selected = set()

        def delete(self, _first, _last):
            self.rows.clear()
            self.selected.clear()

        def insert(self, _index, label):
            self.rows.append(label)

        def selection_set(self, index):
            self.selected.add(index)

        def curselection(self):
            return tuple(sorted(self.selected))

    app = gui.DotReviewApp.__new__(gui.DotReviewApp)
    app.training_topics_list = type("Topics", (), {"curselection": lambda self: ()})()
    app.training_attendees_list = Checklist()
    app.training_topics_heading_var = _Value()
    app.training_attendees_heading_var = _Value()
    app.training_selection_summary_var = _Value()
    app.training_employee_search_var = _Value("")
    app.training_position_filter_var = _Value("Labourer")
    app._training_all_employee_choices = [
        {"id": 1, "display_name": "Able, Alice", "position": "Labourer", "hire_date": "2020-01-01"},
        {"id": 2, "display_name": "Baker, Bob", "position": "CDL Driver", "hire_date": "2019-01-01"},
        {"id": 3, "display_name": "Clark, Cara", "position": "Labourer", "hire_date": "2021-01-01"},
    ]
    app._training_selected_employee_ids = {3}
    app.training_employee_choices = []

    app._render_training_attendees(sync_current=False)

    assert [employee["id"] for employee in app.training_employee_choices] == [3, 1]
    assert app.training_attendees_list.rows == ["Clark, Cara", "Able, Alice"]
    assert app.training_attendees_list.curselection() == (0,)
    assert app.training_attendees_heading_var.get() == "Employees Attending  •  1 selected  •  2 shown"

    app.training_employee_search_var.set("alice")
    app._render_training_attendees()

    assert [employee["id"] for employee in app.training_employee_choices] == [1]
    assert app._training_selected_employee_ids == {3}
    assert app.training_attendees_list.curselection() == ()
    assert app.training_attendees_heading_var.get() == "Employees Attending  •  1 selected  •  1 shown"


def test_training_attendee_bulk_actions_select_eligible_and_only_change_visible_rows():
    class Checklist:
        def __init__(self):
            self.rows = []
            self.selected = set()

        def delete(self, _first, _last):
            self.rows.clear()
            self.selected.clear()

        def insert(self, _index, label):
            self.rows.append(label)

        def selection_set(self, index):
            self.selected.add(index)

        def curselection(self):
            return tuple(sorted(self.selected))

    app = gui.DotReviewApp.__new__(gui.DotReviewApp)
    app.training_topics_list = type("Topics", (), {"curselection": lambda self: ()})()
    app.training_attendees_list = Checklist()
    app.training_topics_heading_var = _Value()
    app.training_attendees_heading_var = _Value()
    app.training_selection_summary_var = _Value()
    app.training_employee_search_var = _Value("")
    app.training_position_filter_var = _Value("All Positions")
    app.date_var = _Value("09/02/2026")
    app._training_all_employee_choices = [
        {"id": 1, "display_name": "Able, Alice", "position": "Labourer", "hire_date": "2020-01-01"},
        {"id": 2, "display_name": "Baker, Bob", "position": "CDL Driver", "hire_date": "2026-09-02"},
        {"id": 3, "display_name": "Clark, Cara", "position": "Labourer", "hire_date": "2026-09-03"},
    ]
    app._training_selected_employee_ids = set()
    app.training_employee_choices = []

    app._select_eligible_training_attendees()

    assert app._training_selected_employee_ids == {1, 2}
    assert app.training_attendees_list.curselection() == (0, 1)

    app.training_employee_search_var.set("cara")
    app._render_training_attendees()
    app._select_visible_training_attendees()
    assert app._training_selected_employee_ids == {1, 2, 3}

    app._clear_visible_training_attendees()
    assert app._training_selected_employee_ids == {1, 2}

    app._clear_all_training_attendees()
    assert app._training_selected_employee_ids == set()
    assert app.training_attendees_list.curselection() == ()


def test_saving_training_draft_keeps_checked_attendees_hidden_by_filters(monkeypatch, tmp_path):
    source_record = {
        "source_file": "training.pdf",
        "status": "needs_review",
        "document_type": "TRAINING",
    }
    app = gui.DotReviewApp.__new__(gui.DotReviewApp)
    app.model = _Model()
    app.model.results = [source_record]
    app._selected_result = lambda: source_record
    app.training_topic_choices = [{"id": 7}]
    app._training_choice_source = "training.pdf"
    app._training_choices_load_error = None
    app.training_topics_list = type("Selection", (), {"curselection": lambda self: (0,)})()
    app._training_all_employee_choices = [
        {"id": 11, "display_name": "Visible, Employee"},
        {"id": 12, "display_name": "Hidden, Employee"},
    ]
    app.training_employee_choices = [app._training_all_employee_choices[0]]
    app._training_selected_employee_ids = {11, 12}
    app.training_attendees_list = type("Selection", (), {"curselection": lambda self: (0,)})()
    app.training_record_vars = {
        "instructor": _Value("Safety"),
        "location": _Value("Example Workshop"),
        "notes": _Value(""),
    }
    app.date_var = _Value("09/01/2026")
    app.session_path = tmp_path / "active_review.json"
    app.status_var = _Value()
    monkeypatch.setattr(gui, "save_review_session", lambda *_args: None)

    assert app._save_training_record() is True

    assert app.model.replaced["training_employee_ids"] == [11, 12]


def test_checkbox_list_toggles_multiple_rows_without_modifier_keys(tk_window):
    root = tk_window
    try:
        selections = []
        checklist = ui_layout.CheckboxList(
            root,
            theme=gui._DEFAULT_THEME,
            height=3,
            command=lambda: selections.append(checklist.curselection()),
        )
        checklist.insert("end", "Fall Protection")
        checklist.insert("end", "First Aid")
        checklist.insert("end", "Hazard Communication")

        checklist._buttons[0].invoke()
        checklist._buttons[2].invoke()

        assert checklist.curselection() == (0, 2)
        assert selections == [(0,), (0, 2)]
        checklist._buttons[0].invoke()
        assert checklist.curselection() == (2,)
    finally:
        root.destroy()


def test_checkbox_list_preserves_programmatic_selection_and_clears_with_rows(tk_window):
    root = tk_window
    try:
        checklist = ui_layout.CheckboxList(root, theme=gui._DEFAULT_THEME, height=3)
        for label in ("Fall Protection", "First Aid", "Hazard Communication"):
            checklist.insert("end", label)

        checklist.selection_set(1)
        checklist.selection_set(2)

        assert checklist.curselection() == (1, 2)
        checklist.delete(0, "end")
        assert checklist.curselection() == ()
    finally:
        root.destroy()


def test_checkbox_list_mouse_wheel_scrolls_while_pointer_is_over_a_checkbox(tk_window):
    root = tk_window
    root.deiconify()
    root.geometry("320x200+5000+5000")
    try:
        checklist = ui_layout.CheckboxList(root, theme=gui._DEFAULT_THEME, height=4)
        checklist.pack(fill="both", expand=True)
        for index in range(40):
            checklist.insert("end", f"Employee {index}")
        root.update()

        before = checklist.yview()
        checklist._buttons[0].event_generate("<MouseWheel>", delta=-120)
        root.update()

        assert checklist.yview()[0] > before[0]
        assert checklist._scrollbar.cget("style") == "Thin.Vertical.TScrollbar"
        assert checklist._scrollbar.winfo_ismapped()
        assert checklist._scrollbar.winfo_width() > 0
    finally:
        root.destroy()


def test_training_record_selection_counts_make_multiselect_state_explicit():
    class ListSelection:
        def __init__(self, selected):
            self.selected = selected

        def curselection(self):
            return self.selected

    app = gui.DotReviewApp.__new__(gui.DotReviewApp)
    app.training_topics_list = ListSelection((0, 2, 4))
    app.training_attendees_list = ListSelection((1, 3))
    app.training_topics_heading_var = _Value()
    app.training_attendees_heading_var = _Value()
    app.training_selection_summary_var = _Value()

    app._update_training_selection_summary()

    assert app.training_topics_heading_var.get() == "Training Topics  •  3 selected"
    assert app.training_attendees_heading_var.get() == "Employees Attending  •  2 selected"
    assert app.training_selection_summary_var.get() == "3 topics × 2 employees = 6 training records"


def test_training_workspace_exposes_employee_requirements_and_completion_actions():
    source = _gui_sources()

    assert "self.training_employee_table" in source
    assert "self.employee_training_table" in source
    assert "def _import_employee_roster" in source
    assert "def _import_training_catalog" in source
    assert "def _import_training_history" in source
    assert "def _export_training_gap_report" in source
    assert "def _add_training_employee" in source
    assert "def _toggle_training_employee_archive" in source
    assert "def _record_training_completion" in source
    assert "def _toggle_training_requirement" in source
    assert "def _open_training_course" in source
    assert '"Mark Complete"' in source
    assert '"Assign / Remove Requirement"' in source
    assert '"Open Course"' in source
    assert '"Import History"' in source
    assert '"Export Gap Report"' in source
    assert 'initialdir=str(DEFAULT_DOWNLOADS_DIR)' in source
    assert '"Training gap report failed:' in source
    assert '"Add Employee"' in source
    assert '"Archive / Restore"' in source
    assert '"Show archived"' in source


def test_training_refresh_clears_hidden_employee_selection(monkeypatch, tmp_path):
    class Control:
        def __init__(self):
            self.options = {}

        def configure(self, **options):
            self.options.update(options)

    class Table:
        def __init__(self, items=()):
            self.items = {item: () for item in items}
            self.selected = ()

        def get_children(self):
            return tuple(self.items)

        def delete(self, *items):
            for item in items:
                self.items.pop(item, None)

        def insert(self, _parent, _index, *, iid, values, **_kwargs):
            self.items[iid] = values

        def exists(self, item):
            return item in self.items

        def selection_set(self, item):
            self.selected = (item,)

        def see(self, _item):
            pass

    app = gui.DotReviewApp.__new__(gui.DotReviewApp)
    app.database = tmp_path / "fleet.db"
    app.active_training_employee_id = 99
    app.training_employee_table = Table(("employee-99",))
    app.employee_training_table = Table(("training-course-1",))
    app.training_employee_rows = {"employee-99": 99}
    app.training_employee_records = {"employee-99": {"id": 99, "active": True}}
    app.training_course_rows = {"training-course-1": {"id": 1}}
    app.training_employee_heading_var = _Value("Hidden Employee • Driver")
    app.training_search_var = _Value("different employee")
    app.training_show_archived_var = _Value(False)
    app.training_status_var = _Value()
    app.training_archive_button = Control()
    app.training_complete_button = Control()
    app.training_requirement_button = Control()
    app.training_summary_vars = {
        code: _Value() for code in ("current", "due_soon", "expired", "not_started")
    }
    monkeypatch.setattr(gui, "ensure_training_schema", lambda _path: None)
    monkeypatch.setattr(gui, "list_employees", lambda *_args, **_kwargs: [{
        "id": 7,
        "display_name": "Visible, Employee",
        "position": "Labor Hand",
        "hire_date": "2026-01-01",
        "active": True,
    }])
    monkeypatch.setattr(gui, "employee_training_summaries", lambda *_args: {7: {
        "required": 1, "current": 0, "due_soon": 0, "expired": 0, "not_started": 1,
    }})

    app._refresh_training_employees()

    assert app.active_training_employee_id is None
    assert app.training_employee_heading_var.get() == "Select an employee"
    assert app.training_course_rows == {}
    assert app.employee_training_table.get_children() == ()


def test_header_exposes_integrated_scan_and_separate_incoming_refresh_actions():
    source = _gui_sources()

    assert "app.scan_mode_var" in source
    assert "SCAN_MODES" in source
    assert "command=app.scan_documents" in source
    assert "command=app.scan_incoming" in source


def test_virtual_binder_viewer_exposes_print_current_document_action():
    source = _gui_sources()

    assert 'text="Print"' in source
    assert "command=self.print_active_binder_document" in source


def test_print_active_binder_document_launches_exact_current_pdf(monkeypatch, tmp_path):
    current = tmp_path / "current.pdf"
    current.write_bytes(b"%PDF-1.4\n")
    launched = []
    app = gui.DotReviewApp.__new__(gui.DotReviewApp)
    app.active_binder_pdf = current
    app.binder_page_status_var = _Value()
    monkeypatch.setattr(gui, "launch_pdf_print_dialog", lambda path: launched.append(Path(path)))

    app.print_active_binder_document()

    assert launched == [current]
    assert app.binder_page_status_var.get() == f"Print dialog opened for {current.name}."


def test_print_active_binder_document_rejects_missing_current_pdf(monkeypatch, tmp_path):
    missing = tmp_path / "missing.pdf"
    errors = []
    app = gui.DotReviewApp.__new__(gui.DotReviewApp)
    app.active_binder_pdf = missing
    app.binder_page_status_var = _Value()
    monkeypatch.setattr(gui.messagebox, "showerror", lambda title, message: errors.append((title, message)))
    monkeypatch.setattr(gui, "launch_pdf_print_dialog", lambda _path: pytest.fail("print must not launch"))

    app.print_active_binder_document()

    assert errors == [("PDF unavailable", f"Cannot find the current Binder PDF:\n{missing}")]


def test_scan_worker_reports_completed_pdf_for_queue_refresh(monkeypatch, tmp_path):
    scanned = tmp_path / "Incoming" / "DocMarshal_Scan_20260813_160000.pdf"
    calls = []
    monkeypatch.setattr(
        gui,
        "scan_to_incoming",
        lambda incoming, *, mode: calls.append((incoming, mode)) or [scanned],
    )
    app = gui.DotReviewApp.__new__(gui.DotReviewApp)
    app.incoming = scanned.parent
    app.events = queue.Queue()

    app._scanner_worker("Each page separate")

    assert calls == [(scanned.parent, "Each page separate")]
    assert app.events.get_nowait() == ("scanner_done", [scanned])


def test_completed_scanner_batch_refreshes_only_newly_published_pdfs():
    source = Path(gui.__file__).read_text(encoding="utf-8")

    assert "self.scan_incoming(scanned)" in source
    assert "def scan_incoming(self, target_files" in source


def test_sort_actions_use_general_remove_document_language():
    layout_source = (Path(gui.__file__).parent / "ui_layout.py").read_text(encoding="utf-8")
    gui_source = Path(gui.__file__).read_text(encoding="utf-8")

    assert 'text="Remove"' in layout_source
    assert 'dialog.title("Remove Document")' in gui_source
    assert 'text="Remove and Archive"' in gui_source
    assert 'text="Not a DOT Document"' not in layout_source


def test_approved_record_retention_requires_a_real_archive_or_legacy_source(tmp_path):
    archived = tmp_path / "Approved" / "scan.pdf"
    archived.parent.mkdir()
    archived.write_bytes(b"pdf")
    legacy = tmp_path / "Incoming" / "legacy.pdf"
    legacy.parent.mkdir()
    legacy.write_bytes(b"pdf")

    assert gui.approved_record_file_exists({"approved_archived_file": str(archived)})
    assert gui.approved_record_file_exists({"source_file": str(legacy)})
    assert not gui.approved_record_file_exists({"source_file": str(tmp_path / "missing.pdf")})
    assert not gui.approved_record_file_exists({})


def test_new_approved_record_never_falls_back_when_declared_archive_is_missing(tmp_path):
    replacement = tmp_path / "Incoming" / "scan.pdf"
    replacement.parent.mkdir()
    replacement.write_bytes(b"different-pdf")
    record = {
        "approved_archived_file": str(tmp_path / "Approved" / "missing.pdf"),
        "source_file": str(replacement),
    }

    assert gui.approved_record_path(record) is None
    assert not gui.approved_record_file_exists(record)


def test_scan_does_not_reuse_approved_record_when_scanner_reuses_filename(monkeypatch, tmp_path):
    source = tmp_path / "Incoming" / "doc.pdf"
    source.parent.mkdir()
    source.write_bytes(b"new-pdf-content")
    old_record = {
        "source_file": str(source),
        "source_sha256": "0" * 64,
        "source_size": 999,
        "status": "approved",
    }
    analyzed = dict(old_record, status="needs_review", source_size=source.stat().st_size)
    calls = []
    monkeypatch.setattr(gui, "analyze_pdf", lambda path, *_args, **_kwargs: calls.append(path) or analyzed)

    app = gui.DotReviewApp.__new__(gui.DotReviewApp)
    app.model = gui.ReviewModel([old_record])
    app.events = queue.Queue()
    app.database = tmp_path / "fleet.db"
    app.unit_root = tmp_path / "Fleet"
    app.farm_unit_root = tmp_path / "Farm"
    app.tool_root = tmp_path / "Tools"

    app._scan_worker([source])

    assert calls == [source]
    assert app.events.get_nowait()[1]["status"] == "needs_review"


def test_scan_reuses_approved_record_only_when_fingerprint_still_matches(monkeypatch, tmp_path):
    import hashlib

    source = tmp_path / "Incoming" / "doc.pdf"
    source.parent.mkdir()
    source.write_bytes(b"same-pdf-content")
    approved = {
        "source_file": str(source),
        "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
        "source_size": source.stat().st_size,
        "status": "approved",
    }
    monkeypatch.setattr(gui, "analyze_pdf", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("must not reanalyze")))

    app = gui.DotReviewApp.__new__(gui.DotReviewApp)
    app.model = gui.ReviewModel([approved])
    app.events = queue.Queue()
    app.database = tmp_path / "fleet.db"
    app.unit_root = tmp_path / "Fleet"
    app.farm_unit_root = tmp_path / "Farm"
    app.tool_root = tmp_path / "Tools"

    app._scan_worker([source])

    progress = app.events.get_nowait()
    assert progress[:2] == ("scan_progress", 1)
    assert app.events.get_nowait() == ("scan_done",)


def test_scan_reanalyzes_unchanged_source_when_analysis_version_is_stale(monkeypatch, tmp_path):
    import hashlib
    from dotdocs.intake_index import source_snapshot

    source = tmp_path / "Incoming" / "training.pdf"
    source.parent.mkdir()
    source.write_bytes(b"stable searchable PDF content")
    existing = {
        "source_file": str(source),
        "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
        "status": "needs_review",
        "analysis_version": gui.ANALYSIS_VERSION - 1,
        **source_snapshot(source),
    }
    analyzed = {**existing, "document_type": "TRAINING", "analysis_version": gui.ANALYSIS_VERSION}
    calls = []
    monkeypatch.setattr(gui, "analyze_pdf", lambda path, *_args, **_kwargs: calls.append(path) or analyzed)
    app = gui.DotReviewApp.__new__(gui.DotReviewApp)
    app.model = gui.ReviewModel([existing])
    app.events = queue.Queue()
    app.database = tmp_path / "fleet.db"
    app.unit_root = tmp_path / "Fleet"
    app.farm_unit_root = tmp_path / "Farm"
    app.tool_root = tmp_path / "Tools"

    app._scan_worker([source])

    assert calls == [source]
    assert app.events.get_nowait()[1]["document_type"] == "TRAINING"


def test_scan_reuses_unchanged_needs_review_analysis_without_reopening_pdf(monkeypatch, tmp_path):
    import hashlib
    from dotdocs.intake_index import source_snapshot

    source = tmp_path / "Incoming" / "doc.pdf"
    source.parent.mkdir()
    source.write_bytes(b"stable searchable PDF content")
    existing = {
        "source_file": str(source),
        "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
        "status": "needs_review",
        "analysis_version": gui.ANALYSIS_VERSION,
        **source_snapshot(source),
    }
    monkeypatch.setattr(
        gui,
        "analyze_pdf",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("must not reanalyze")),
    )
    app = gui.DotReviewApp.__new__(gui.DotReviewApp)
    app.model = gui.ReviewModel([existing])
    app.events = queue.Queue()
    app.database = tmp_path / "fleet.db"
    app.unit_root = tmp_path / "Fleet"
    app.farm_unit_root = tmp_path / "Farm"
    app.tool_root = tmp_path / "Tools"

    app._scan_worker([source])

    progress = app.events.get_nowait()
    assert progress[:2] == ("scan_progress", 1)
    assert app.events.get_nowait() == ("scan_done",)


def test_scan_reanalyzes_same_size_same_mtime_file_when_full_fingerprint_changes(monkeypatch, tmp_path):
    import hashlib
    import os
    from dotdocs.intake_index import source_snapshot

    source = tmp_path / "Incoming" / "doc.pdf"
    source.parent.mkdir()
    original = b"A" * 80_000 + b"OLD" + b"Z" * 80_000
    changed = b"A" * 80_000 + b"NEW" + b"Z" * 80_000
    source.write_bytes(original)
    existing = {
        "source_file": str(source),
        "source_sha256": hashlib.sha256(original).hexdigest(),
        "status": "needs_review",
        **source_snapshot(source),
    }
    original_mtime = source.stat().st_mtime_ns
    source.write_bytes(changed)
    os.utime(source, ns=(original_mtime, original_mtime))
    analyzed = dict(existing, source_sha256=hashlib.sha256(changed).hexdigest())
    calls = []
    monkeypatch.setattr(gui, "analyze_pdf", lambda path, *_args, **_kwargs: calls.append(path) or analyzed)
    app = gui.DotReviewApp.__new__(gui.DotReviewApp)
    app.model = gui.ReviewModel([existing])
    app.events = queue.Queue()
    app.database = tmp_path / "fleet.db"
    app.unit_root = tmp_path / "Fleet"
    app.farm_unit_root = tmp_path / "Farm"
    app.tool_root = tmp_path / "Tools"

    app._scan_worker([source])

    assert calls == [source]
    assert app.events.get_nowait()[0] == "result"


def test_open_pdf_uses_archived_or_legacy_approved_path_without_unsafe_fallback(monkeypatch, tmp_path):
    incoming = tmp_path / "Incoming"
    approved = tmp_path / "Approved"
    incoming.mkdir()
    approved.mkdir()
    archived = approved / "archived.pdf"
    archived.write_bytes(b"pdf")
    legacy = incoming / "legacy.pdf"
    legacy.write_bytes(b"pdf")
    replacement = incoming / "missing.pdf"
    replacement.write_bytes(b"different-pdf")

    app = gui.DotReviewApp.__new__(gui.DotReviewApp)
    app.incoming = incoming
    app.approved = approved
    app.processed = tmp_path / "Processed"
    app.exceptions = tmp_path / "Exceptions"
    opened = []
    errors = []
    monkeypatch.setattr(gui.os, "startfile", lambda path: opened.append(Path(path)))
    monkeypatch.setattr(gui.messagebox, "showerror", lambda title, message: errors.append((title, message)))

    app._selected_result = lambda: {
        "status": "approved",
        "source_file": str(incoming / "archived.pdf"),
        "approved_archived_file": str(archived),
    }
    app.open_pdf()
    app._selected_result = lambda: {"status": "approved", "source_file": str(legacy)}
    app.open_pdf()
    app._selected_result = lambda: {
        "status": "approved",
        "source_file": str(replacement),
        "approved_archived_file": str(approved / "missing.pdf"),
    }
    app.open_pdf()

    assert opened == [archived, legacy]
    assert errors == [("File unavailable", "The approved PDF archive cannot be found.")]


def test_sort_and_virtual_binder_expose_import_ocr_zoom_and_sequence_controls():
    source = _gui_sources()

    assert "Import PDFs" in source
    assert 'text="Run OCR"' in source
    assert "OCR All Needing OCR" not in source
    assert "NON_DOT_DOCUMENT_TYPES" in source
    assert 'text="Remove and Archive"' in source
    assert "classification=classification" in source
    assert "non_dot_classification_label" in source
    assert 'text="Zoom Out"' in source
    assert 'text="Fit Page"' in source
    assert 'text="Zoom In"' in source
    assert "binder_page_canvas" in source
    assert "advance_binder_position" in source
    assert "sort_page_canvas" in source
    assert "_render_selected_sort_page" in source
    assert 'text="‹ Previous"' in source
    assert 'text="Next ›"' in source
    assert "_rotate_sort_page(-90)" in source
    assert "_rotate_sort_page(90)" in source
    assert 'text="Select shown"' in source
    assert 'selectmode="extended"' in source


def test_canvas_mouse_wheel_bindings_scroll_vertically_and_stop_propagation():
    app = gui.DotReviewApp.__new__(gui.DotReviewApp)
    canvas = _ScrollableWidget()

    app._bind_canvas_mouse_wheel(canvas)

    assert set(canvas.bindings) == {"<MouseWheel>", "<Button-4>", "<Button-5>"}
    assert canvas.bindings["<MouseWheel>"](type("Event", (), {"delta": 120})()) == "break"
    assert canvas.bindings["<MouseWheel>"](type("Event", (), {"delta": -120})()) == "break"
    assert canvas.bindings["<Button-4>"](type("Event", (), {"num": 4})()) == "break"
    assert canvas.bindings["<Button-5>"](type("Event", (), {"num": 5})()) == "break"
    assert canvas.scrolls == [(-1, "units"), (1, "units"), (-1, "units"), (1, "units")]


def test_listbox_mouse_wheel_bindings_scroll_list_and_stop_inspector_propagation():
    app = gui.DotReviewApp.__new__(gui.DotReviewApp)
    topics = _ScrollableWidget()
    employees = _ScrollableWidget()

    app._bind_listbox_mouse_wheel(topics)
    app._bind_listbox_mouse_wheel(employees)

    for widget in (topics, employees):
        assert set(widget.bindings) == {"<MouseWheel>", "<Button-4>", "<Button-5>"}
        assert widget.bindings["<MouseWheel>"](type("Event", (), {"delta": 120})()) == "break"
        assert widget.bindings["<MouseWheel>"](type("Event", (), {"delta": -120})()) == "break"
        assert widget.bindings["<Button-4>"](type("Event", (), {"num": 4})()) == "break"
        assert widget.bindings["<Button-5>"](type("Event", (), {"num": 5})()) == "break"
        assert widget.scrolls == [(-1, "units"), (1, "units"), (-1, "units"), (1, "units")]


def test_inspector_wheel_binding_does_not_overwrite_listbox_wheel_binding(tk_window):
    root = tk_window
    try:
        app = gui.DotReviewApp.__new__(gui.DotReviewApp)
        inspector = ttk.Frame(root)
        listbox = tk.Listbox(inspector, height=3)
        listbox.pack()
        for index in range(30):
            listbox.insert("end", f"Item {index}")
        canvas = tk.Canvas(root)

        app._bind_listbox_mouse_wheel(listbox)
        listbox_binding = listbox.bind("<MouseWheel>")
        app._bind_mouse_wheel_to_widget_tree(canvas, inspector)

        assert listbox.bind("<MouseWheel>") == listbox_binding
    finally:
        root.destroy()


def test_inspector_wheel_binding_does_not_overwrite_checkbox_list_wheel_binding(tk_window):
    root = tk_window
    try:
        app = gui.DotReviewApp.__new__(gui.DotReviewApp)
        inspector = ttk.Frame(root)
        checklist = ui_layout.CheckboxList(inspector, theme=gui._DEFAULT_THEME, height=3)
        checklist.pack()
        checklist.insert("end", "Fall Protection")
        checkbox_binding = checklist._buttons[0].bind("<MouseWheel>")
        canvas = tk.Canvas(root)

        app._bind_mouse_wheel_to_widget_tree(canvas, inspector)

        assert checklist._buttons[0].bind("<MouseWheel>") == checkbox_binding
    finally:
        root.destroy()


def test_embedded_widget_tree_routes_mouse_wheel_to_its_canvas():
    app = gui.DotReviewApp.__new__(gui.DotReviewApp)
    canvas = _ScrollableWidget()
    entry = _Widget()
    label = _Widget()
    nested_frame = _Widget((entry, label))
    inspector = _Widget((nested_frame,))

    app._bind_mouse_wheel_to_widget_tree(canvas, inspector)

    for widget in (inspector, nested_frame, entry, label):
        assert set(widget.bindings) == {"<MouseWheel>", "<Button-4>", "<Button-5>"}
    assert entry.bindings["<MouseWheel>"](type("Event", (), {"delta": -120})()) == "break"
    assert canvas.scrolls == [(1, "units")]


def test_all_scrollable_document_surfaces_receive_mouse_wheel_bindings():
    source = _gui_sources()

    assert "app._bind_canvas_mouse_wheel(app.sort_page_canvas)" in source
    assert "self._bind_canvas_mouse_wheel(self.binder_shelf)" in source
    assert "self._bind_canvas_mouse_wheel(self.binder_page_canvas)" in source


def test_select_all_visible_selects_every_displayed_queue_row():
    app = gui.DotReviewApp.__new__(gui.DotReviewApp)
    app.table = _SelectionTable(("row-0", "row-1", "row-2"))

    app.select_all_visible()

    assert app.table.selection() == ("row-0", "row-1", "row-2")


def test_selected_results_follow_visible_row_order():
    app = gui.DotReviewApp.__new__(gui.DotReviewApp)
    app.table = _SelectionTable(("row-0", "row-1", "row-2"), ("row-2", "row-0"))
    app.row_sources = {"row-0": "a.pdf", "row-1": "b.pdf", "row-2": "c.pdf"}
    app.model = gui.ReviewModel([
        {"source_file": "a.pdf", "status": "needs_review"},
        {"source_file": "b.pdf", "status": "needs_review"},
        {"source_file": "c.pdf", "status": "needs_review"},
    ])

    assert [item["source_file"] for item in app._selected_results()] == ["a.pdf", "c.pdf"]


def test_bulk_not_dot_worker_continues_after_failure_and_saves_each_success(monkeypatch, tmp_path):
    candidates = [
        {"source_file": "a.pdf", "status": "needs_review"},
        {"source_file": "b.pdf", "status": "needs_review"},
        {"source_file": "c.pdf", "status": "needs_review"},
    ]
    archived = []
    saved = []

    def mark(result, **kwargs):
        if result["source_file"] == "b.pdf":
            raise gui.ReviewValidationError("fingerprint mismatch")
        updated = dict(result, status="not_dot", non_dot_classification_label="Other / Unclassified")
        archived.append((result["source_file"], kwargs["classification"]))
        return updated

    monkeypatch.setattr(gui, "mark_not_dot_document", mark)
    monkeypatch.setattr(
        gui,
        "save_review_session",
        lambda path, results: saved.append((path, [dict(item) for item in results])),
    )

    app = gui.DotReviewApp.__new__(gui.DotReviewApp)
    app.events = queue.Queue()
    app.audit_path = tmp_path / "audit.jsonl"
    app.incoming = tmp_path / "Incoming"
    app.exceptions = tmp_path / "Exceptions"
    app.session_path = tmp_path / "active_review.json"

    app._bulk_not_dot_worker(candidates, "OTHER", [dict(item) for item in candidates])

    events = [app.events.get_nowait() for _ in range(4)]
    assert archived == [("a.pdf", "OTHER"), ("c.pdf", "OTHER")]
    assert len(saved) == 2
    assert [event[0] for event in events] == [
        "bulk_not_dot_progress",
        "bulk_not_dot_progress",
        "bulk_not_dot_progress",
        "bulk_not_dot_done",
    ]
    assert events[-1][1]["completed"] == 2
    assert events[-1][1]["failed"] == 1
    assert events[-1][1]["errors"] == [{"filename": "b.pdf", "error": "fingerprint mismatch"}]


def test_rotate_sort_page_remembers_quarter_turn_for_selected_page():
    app = gui.DotReviewApp.__new__(gui.DotReviewApp)
    app.sort_page_rotations = {}
    app.sort_page_index = 2
    app._selected_source = lambda: "scan.pdf"
    calls = []
    app._render_selected_sort_page = lambda: calls.append("render")

    app._rotate_sort_page(90)
    app._rotate_sort_page(90)
    app._rotate_sort_page(-90)

    assert app.sort_page_rotations[("scan.pdf", 2)] == 90
    assert calls == ["render", "render", "render"]


def test_next_active_source_follows_prior_queue_order_and_wraps():
    choose = gui.next_active_source

    assert choose(("a.pdf", "b.pdf", "c.pdf"), "b.pdf", ("a.pdf", "c.pdf")) == "c.pdf"
    assert choose(("a.pdf", "b.pdf", "c.pdf"), "c.pdf", ("a.pdf", "b.pdf")) == "a.pdf"
    assert choose(("a.pdf",), "a.pdf", ()) is None
    assert choose(("a.pdf", "b.pdf"), "missing.pdf", ("a.pdf", "b.pdf")) == "a.pdf"


def test_refresh_and_select_next_preserves_ready_filter_and_selects_next_ready_source():
    app = gui.DotReviewApp.__new__(gui.DotReviewApp)
    app.filter_var = _Value("Ready")
    app.model = gui.ReviewModel([
        {"source_file": "a.pdf", "status": "approved"},
        {"source_file": "b.pdf", "status": "ready_for_review"},
        {"source_file": "c.pdf", "status": "needs_review"},
    ])
    calls = []
    app._refresh = lambda: calls.append("refresh")
    app._select_source = lambda source: calls.append(("select", source))
    app._clear_sort_selection = lambda: calls.append("clear")

    app._refresh_and_select_next(("a.pdf", "b.pdf"), "a.pdf")

    assert app.filter_var.value == "Ready"
    assert calls == ["refresh", ("select", "b.pdf")]

    app.model.results[1]["status"] = "approved"
    calls.clear()
    app._refresh_and_select_next(("b.pdf",), "b.pdf")

    assert app.filter_var.value == "Ready"
    assert calls == ["refresh", "clear"]


def test_empty_queue_message_names_the_preserved_filter():
    assert gui.DotReviewApp._empty_queue_message("Ready") == "No Ready documents remain in the queue."
    assert gui.DotReviewApp._empty_queue_message("Active") == "No Active documents remain in the queue."


def test_humanizes_internal_codes_for_user_facing_text():
    humanize = gui.DotReviewApp._humanize_user_text

    assert humanize("UNIT_PATH") == "Unit Path"
    assert humanize("CONTROLLING_DATE_UNKNOWN") == "Controlling Date Unknown"
    assert humanize("NO_SEARCHABLE_TEXT") == "No Searchable Text"
    assert humanize("REMOVED_FROM_DOT_WORKFLOW") == "Removed From DOT Workflow"
    assert humanize("PDF_REQUIRES_OCR") == "PDF Requires OCR"
    assert humanize(None) == ""


def test_enter_validates_and_advances_without_filing():
    app = gui.DotReviewApp.__new__(gui.DotReviewApp)
    events = []
    app._update_target = lambda: events.append("validate")
    app.approve_selected = lambda: events.append("approved")
    from types import SimpleNamespace
    next_widget = SimpleNamespace(focus_set=lambda: events.append("next"))
    event = SimpleNamespace(widget=SimpleNamespace(tk_focusNext=lambda: next_widget))
    assert app._advance_field(event) == "break"
    assert events == ["validate", "next"]


def test_approval_applies_current_fields_and_files_in_one_click_without_popups(
    monkeypatch, tmp_path
):
    source = tmp_path / "Incoming" / "scan.pdf"
    source.parent.mkdir()
    source.write_bytes(b"pdf")
    result = {
        "source_file": str(source),
        "status": "needs_review",
        "proposed_destination": None,
        "proposed_filename": None,
    }
    corrected_destination = str(
        tmp_path / "Unit_91" / "004_Maintenance_Records" / "91_RP_07-07-2026_PG2.pdf"
    )
    corrected = dict(
        result,
        status="ready_for_review",
        proposed_destination=corrected_destination,
        proposed_filename="91_RP_07-07-2026_PG2.pdf",
        page_suffix="PG2",
    )
    approved = dict(corrected, status="approved", approved_destination=corrected_destination)
    confirmations = []
    success_popups = []
    correction_calls = []
    approval_inputs = []
    correction_audits = []
    monkeypatch.setattr(
        gui.messagebox,
        "askyesno",
        lambda *args, **kwargs: confirmations.append((args, kwargs)) or True,
    )
    monkeypatch.setattr(
        gui.messagebox,
        "showinfo",
        lambda *args, **kwargs: success_popups.append((args, kwargs)),
    )
    monkeypatch.setattr(
        gui,
        "apply_correction",
        lambda *args, **kwargs: correction_calls.append((args, kwargs)) or corrected,
    )
    monkeypatch.setattr(
        gui,
        "record_correction",
        lambda *args, **kwargs: correction_audits.append((args, kwargs)),
    )
    monkeypatch.setattr(
        gui,
        "approve_document",
        lambda candidate, **kwargs: approval_inputs.append((candidate, kwargs)) or approved,
    )
    monkeypatch.setattr(gui, "save_review_session", lambda *args, **kwargs: None)

    app = gui.DotReviewApp.__new__(gui.DotReviewApp)
    app._selected_result = lambda: result
    app.unit_var = _Value("091")
    app.type_var = _Value("RP")
    app.date_var = _Value("07/07/2026")
    app.page_var = _Value("pg2")
    app.audit_path = tmp_path / "audit.jsonl"
    app.unit_root = tmp_path
    app.farm_unit_root = tmp_path / "Farm Assets"
    app.database = tmp_path / "fleet.db"
    app.incoming = source.parent
    app.approved = tmp_path / "Approved"
    app.session_path = tmp_path / "active_review.json"
    app.model = _Model()
    app.model.results = [result]
    app.status_var = _Value()
    app.filter_var = _Value("All")
    # Stub widget attributes for _set_review_action_state
    app.open_pdf_button = _Value()
    app.open_destination_button = _Value()
    app.ocr_button = _Value()
    app.save_correction_button = _Value()
    app.batch_approve_button = _Value()
    app.duplicate_button = _Value()
    app.not_dot_button = _Value()
    app.approve_button = _Value()
    app.restore_button = _Value()
    advanced = []
    app._refresh_and_select_next = lambda prior, source_file: (
        app.filter_var.set("Active"), advanced.append((prior, source_file))
    )

    app.approve_selected()

    assert confirmations == []
    assert success_popups == []
    assert correction_calls[0][1]["page_suffix"] == "pg2"
    assert approval_inputs[0][0] == corrected
    assert approval_inputs[0][1]["approved_folder"] == app.approved
    assert correction_audits
    assert app.model.replaced == approved
    assert app.status_var.value == "Approved and copied: 91_RP_07-07-2026_PG2.pdf"
    assert advanced == [((str(source),), str(source))]


def test_mark_duplicate_archives_and_hides_selected_document_from_active_view(monkeypatch, tmp_path):
    source = tmp_path / "Incoming" / "duplicate.pdf"
    source.parent.mkdir()
    source.write_bytes(b"pdf")
    result = {"source_file": str(source), "status": "needs_review"}
    marked = dict(result, status="duplicate", duplicate_archived_file=str(tmp_path / "Processed" / "Duplicates" / source.name))
    confirmations = []
    saved = []
    monkeypatch.setattr(
        gui.messagebox,
        "askyesno",
        lambda *args, **kwargs: confirmations.append((args, kwargs)) or True,
    )
    monkeypatch.setattr(gui, "mark_duplicate_document", lambda *args, **kwargs: marked)
    monkeypatch.setattr(gui, "save_review_session", lambda *args, **kwargs: saved.append((args, kwargs)))

    app = gui.DotReviewApp.__new__(gui.DotReviewApp)
    app._selected_result = lambda: result
    app.unit_var = _Value("211")
    app.type_var = _Value("REG")
    app.date_var = _Value("08/31/2027")
    app.audit_path = tmp_path / "Review" / "audit.jsonl"
    app.unit_root = tmp_path / "DOT Binders"
    app.farm_unit_root = tmp_path / "Farm Assets"
    app.database = tmp_path / "fleet.db"
    app.incoming = source.parent
    app.processed = tmp_path / "Processed"
    app.session_path = tmp_path / "Review" / "active_review.json"
    app.model = _Model()
    app.model.results = [result]
    app.status_var = _Value()
    app.filter_var = _Value("All")
    advanced = []
    app._refresh_and_select_next = lambda prior, source_file: (
        app.filter_var.set("Active"), advanced.append((prior, source_file))
    )

    app.mark_selected_duplicate()

    assert len(confirmations) == 1
    assert app.model.replaced == marked
    assert saved
    assert app.filter_var.value == "Active"
    assert app.status_var.value == "Marked duplicate and archived: duplicate.pdf"
    assert advanced == [((str(source),), str(source))]


def test_mark_not_dot_archives_and_hides_selected_document_from_active_view(monkeypatch, tmp_path):
    source = tmp_path / "Incoming" / "unrelated.pdf"
    source.parent.mkdir()
    source.write_bytes(b"pdf")
    result = {"source_file": str(source), "status": "needs_review"}
    archived_path = tmp_path / "Exceptions" / "Not DOT" / source.name
    marked = dict(
        result,
        status="not_dot",
        not_dot_archived_file=str(archived_path),
        non_dot_classification="MVR_AUTH",
        non_dot_classification_label="MVR Auth",
    )
    calls = []
    saved = []
    monkeypatch.setattr(
        gui,
        "mark_not_dot_document",
        lambda *args, **kwargs: calls.append((args, kwargs)) or marked,
    )
    monkeypatch.setattr(
        gui,
        "save_review_session",
        lambda *args, **kwargs: saved.append((args, kwargs)),
    )

    app = gui.DotReviewApp.__new__(gui.DotReviewApp)
    app._selected_result = lambda: result
    app._selected_results = lambda: [result]
    app._choose_non_dot_classification = lambda _source_name: "MVR_AUTH"
    app.audit_path = tmp_path / "Review" / "audit.jsonl"
    app.incoming = source.parent
    app.exceptions = tmp_path / "Exceptions"
    app.session_path = tmp_path / "Review" / "active_review.json"
    app.model = _Model()
    app.model.results = [result]
    app.status_var = _Value()
    app.filter_var = _Value("All")
    advanced = []
    app._refresh_and_select_next = lambda prior, source_file: advanced.append((prior, source_file))

    app.mark_selected_not_dot()

    assert calls[0][1]["classification"] == "MVR_AUTH"
    assert calls[0][1]["exceptions_folder"] == app.exceptions
    assert app.model.replaced == marked
    assert saved
    assert app.filter_var.value == "All"
    assert app.status_var.value == "Classified as MVR Auth and removed from the active workflow: unrelated.pdf"
    assert advanced == [((str(source),), str(source))]


def test_open_pdf_opens_archived_not_dot_document(monkeypatch, tmp_path):
    archive = tmp_path / "Exceptions" / "Not DOT" / "unrelated.pdf"
    archive.parent.mkdir(parents=True)
    archive.write_bytes(b"pdf")
    opened = []
    monkeypatch.setattr(gui.os, "startfile", lambda path: opened.append(Path(path)))

    app = gui.DotReviewApp.__new__(gui.DotReviewApp)
    app._selected_result = lambda: {
        "source_file": str(tmp_path / "Incoming" / "unrelated.pdf"),
        "status": "not_dot",
        "not_dot_archived_file": str(archive),
    }
    app.incoming = tmp_path / "Incoming"
    app.exceptions = tmp_path / "Exceptions"

    app.open_pdf()

    assert opened == [archive]


def test_open_pdf_opens_archived_duplicate_document(monkeypatch, tmp_path):
    archive = tmp_path / "Processed" / "Duplicates" / "duplicate.pdf"
    archive.parent.mkdir(parents=True)
    archive.write_bytes(b"pdf")
    opened = []
    errors = []
    monkeypatch.setattr(gui.os, "startfile", lambda path: opened.append(Path(path)))
    monkeypatch.setattr(
        gui.messagebox,
        "showerror",
        lambda *args, **kwargs: errors.append((args, kwargs)),
    )

    app = gui.DotReviewApp.__new__(gui.DotReviewApp)
    app._selected_result = lambda: {
        "source_file": str(tmp_path / "Incoming" / "duplicate.pdf"),
        "status": "duplicate",
        "duplicate_archived_file": str(archive),
    }
    app.incoming = tmp_path / "Incoming"
    app.processed = tmp_path / "Processed"
    app.exceptions = tmp_path / "Exceptions"

    app.open_pdf()

    assert errors == []
    assert opened == [archive]


def test_restore_selected_returns_archived_document_to_active_view(monkeypatch, tmp_path):
    source = tmp_path / "Incoming" / "duplicate.pdf"
    archived_path = tmp_path / "Processed" / "Duplicates" / source.name
    result = {
        "source_file": str(source),
        "status": "duplicate",
        "duplicate_archived_file": str(archived_path),
    }
    restored = dict(
        result,
        status="needs_review",
        reasons=["RESTORED_TO_ACTIVE_REVIEW"],
        duplicate_archived_file=None,
    )
    confirmations = []
    calls = []
    saved = []
    monkeypatch.setattr(
        gui.messagebox,
        "askyesno",
        lambda *args, **kwargs: confirmations.append((args, kwargs)) or True,
    )
    monkeypatch.setattr(
        gui,
        "restore_archived_document",
        lambda *args, **kwargs: calls.append((args, kwargs)) or restored,
    )
    monkeypatch.setattr(gui, "save_review_session", lambda *args, **kwargs: saved.append((args, kwargs)))

    app = gui.DotReviewApp.__new__(gui.DotReviewApp)
    app._selected_result = lambda: result
    app.audit_path = tmp_path / "Review" / "audit.jsonl"
    app.incoming = source.parent
    app.processed = tmp_path / "Processed"
    app.exceptions = tmp_path / "Exceptions"
    app.session_path = tmp_path / "Review" / "active_review.json"
    app.model = _Model()
    app.model.results = [result]
    app.status_var = _Value()
    app.filter_var = _Value("Duplicates")
    app._refresh = lambda: None
    app._select_source = lambda source_file: None

    app.restore_selected()

    assert len(confirmations) == 1
    assert calls[0][1]["processed_folder"] == app.processed
    assert calls[0][1]["exceptions_folder"] == app.exceptions
    assert app.model.replaced == restored
    assert saved
    assert app.filter_var.value == "Active"
    assert app.status_var.value == "Restored to Active review: duplicate.pdf"
