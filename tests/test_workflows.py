"""End-to-end cases from the DocMarshal workflow review. All inputs are disposable."""
import json
import sqlite3
import subprocess
import time
from contextlib import closing
from datetime import date
from pathlib import Path
import tkinter as tk

import fitz
import pytest
from openpyxl import Workbook

from dotdocs import analysis, database, gui, processor, review, scanner, training, tools_database as tools
from dotdocs import document_import, settings, runner, binder, evaluation
from dotdocs.gui_model import ReviewModel
from backup_dot_pilot import create_backup, _remove_expired_snapshots


def workbook(path, rows, title="Sheet"):
    book = Workbook()
    book.active.title = title
    for row in rows:
        book.active.append(row)
    book.save(path)
    book.close()
    return path


def pdf(path, *pages):
    with fitz.open() as doc:
        for text in pages:
            doc.new_page().insert_text((36, 50), text)
        doc.save(path)
    return path


@pytest.fixture
def config(tmp_path):
    keys = ("scan_incoming", "scan_processed", "scan_approved", "scan_exceptions",
            "scan_review", "unit_folders_root", "farm_asset_folders_root", "tool_folders_root")
    cfg = {key: str(tmp_path / key) for key in keys}
    for directory in cfg.values():
        Path(directory).mkdir()
    cfg.update(fleet_database=str(tmp_path / "fleet.db"), fleet_workbook=str(tmp_path / "fleet.xlsx"),
               manual_assets_registry=str(tmp_path / "manual.json"))
    workbook(cfg["fleet_workbook"], [["Unit #", "Tag", "Vin", "Year", "Make", "Model"],
                                    ["91", "TAG91", "DEMO00000091", 2021, "Ford", "F-350"],
                                    ["92", "TAG92", "DEMO00000092", 2023, "Ford", "F-250"]])
    database.import_fleet_workbook(cfg["fleet_workbook"], cfg["fleet_database"])
    for unit in ("91", "92"):
        (tmp_path / "unit_folders_root" / f"Unit_{unit}" / "001_Annual_DOT").mkdir(parents=True)
    return cfg


@pytest.fixture(scope="module")
def interpreter():
    root = tk.Tk()
    root.withdraw()
    yield root
    root.destroy()


@pytest.fixture
def window(interpreter, monkeypatch):
    # ttk elements belong to the interpreter, so create the shared style images once.
    install = gui.install_rounded_ttk_elements
    def shared_styles(root, style, theme):
        if not hasattr(interpreter, "_docmarshal_style_images"):
            install(interpreter, style, theme)
    monkeypatch.setattr(gui, "install_rounded_ttk_elements", shared_styles)
    root = tk.Toplevel(interpreter)
    root.withdraw()
    yield root
    if root.winfo_exists():
        root.destroy()


@pytest.fixture
def app(config, tmp_path, monkeypatch, window):
    root = window
    errors = []
    monkeypatch.setattr(root.master, "report_callback_exception", lambda typ, value, tb: errors.append(value))
    for name in ("showerror", "showinfo", "showwarning"):
        monkeypatch.setattr(gui.messagebox, name, lambda *args, **kwargs: None)
    monkeypatch.setattr(gui.messagebox, "askyesno", lambda *a, **kw: True)
    instance = gui.DotReviewApp(root, config, tmp_path / "config.json")
    root.geometry("1280x820+8000+8000")
    root.deiconify()
    root.update()
    yield instance
    if root.winfo_exists():
        instance._on_window_close()
    instance.preview_pool.shutdown(wait=True, cancel_futures=True)
    assert not errors


def test_unreadable_session_is_never_overwritten(config, tmp_path, monkeypatch, window):
    session = Path(config["scan_review"]) / "active_review.json"
    session.write_bytes(b'[{"broken":')
    monkeypatch.setattr(gui.messagebox, "showerror", lambda *a, **k: None)
    root = window
    instance = gui.DotReviewApp(root, config)
    root.update()
    assert instance.session_load_error
    instance._on_window_close()
    assert session.read_bytes() == b'[{"broken":'


def test_standard_path_refuses_training_even_if_ready(config):
    with pytest.raises(review.ReviewValidationError, match="(?i)training"):
        review.apply_correction({"status": "ready_for_review"}, unit="91",
                                document_type="TRAINING", controlling_date="2025-05-05",
                                unit_folders_root=config["unit_folders_root"])


@pytest.mark.parametrize("first", ["rules", "employees"])
def test_new_hire_is_not_evidence_in_either_import_order(first, tmp_path):
    db = tmp_path / "test.db"
    catalog = workbook(tmp_path / "c.xlsx", [["Topic", "Frequency", "Rule"],
                       ["Orientation", "Initially", "All"], ["Safety", "Every year", "All"]], "Internal")
    roster = workbook(tmp_path / "e.xlsx", [["Name", "Hire Date", "Position"],
                      ["Demo", "2025-01-15", "Non-CDL Driver"]])
    tasks = [(training.import_training_catalog, catalog), (training.import_employee_roster, roster)]
    for fn, path in (tasks if first == "rules" else reversed(tasks)):
        fn(path, db)
    report = training.export_training_gap_report(db, tmp_path / "report.xlsx", as_of=date(2025, 2, 1))
    assert report["not_started"] == 2
    assert not training._is_required_for_position("CDL Drivers", "Non-CDL Driver")


def test_multiple_units_and_dates_stay_in_review(config):
    file = pdf(Path(config["scan_incoming"]) / "multi.pdf",
               "Annual vehicle inspection\nUnit No. 91\nInspection Date 01/01/2025",
               "Annual vehicle inspection\nUnit No. 92\nInspection Date 02/01/2025")
    item = processor.analyze_pdf(file, config["fleet_database"], config["unit_folders_root"])
    assert item["status"] == "needs_review"
    assert {"UNIT_AMBIGUOUS", "CONTROLLING_DATE_AMBIGUOUS"} <= set(item["reasons"])
    assert item["unit"] is None and item["controlling_date"] is None


@pytest.mark.parametrize(("kind", "text", "expected"), [
    ("INS", "Effective date Expiration date\n01/01/2025 01/01/2026", date(2026, 1, 1)),
    ("DOT", "Print date 12/03/2025 Inspection Date 11/12/2025", date(2025, 11, 12)),
    ("DOT", "Inspection date 05/01/2025 Inspection date 06/02/2025", None),
    ("DOT", "Print Date 02/01/2025", None),
])
def test_date_evidence(kind, text, expected):
    assert analysis.extract_controlling_date(text, kind) == expected


def test_blank_split_keeps_signed_pages_and_full_original(tmp_path, monkeypatch):
    exe = tmp_path / "fake.exe"
    exe.touch()
    def run(cmd, **kwargs):
        pdf(Path(cmd[-1]), "Signed by Taylor", "", "Initials AB")
        return subprocess.CompletedProcess(cmd, 0)
    monkeypatch.setattr(scanner.subprocess, "run", run)
    outputs = scanner.scan_to_incoming(tmp_path, executable=exe, mode=scanner.SCAN_MODE_BLANK_SEPARATORS)
    assert len(outputs) == 2
    archives = list((tmp_path / "Scan Originals").glob("*.pdf"))
    assert len(archives) == 1
    with fitz.open(archives[0]) as original:
        assert original.page_count == 3


def settle(app, condition=lambda: True, timeout=6):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.root.update()
        if condition():
            return
        time.sleep(.02)
    pytest.fail(f"Desktop did not settle. {app.status_var.get()} / {app.reason_var.get()}")


def inspection(path, unit=91, day=12):
    return pdf(path, f"Annual vehicle inspection\nUnit No. {unit}\nInspection Date 11/{day}/2025")


def scan(app):
    app.scan_incoming()
    settle(app, lambda: not app._busy() and bool(getattr(app, "preview_source", None)))


def controls(widget):
    for child in widget.winfo_children():
        yield child
        yield from controls(child)


def button(widget, text):
    return next(w for w in controls(widget) if isinstance(w, gui.ttk.Button) and w["text"] == text)


def test_clean_install_and_guarded_initializer(config, tmp_path):
    example = json.loads(Path("config.example.json").read_text())
    assert all(example.get(item["key"]) for item in settings.SETTING_DEFINITIONS)
    path = tmp_path / "new" / "fleet.db"
    database.ensure_management_schema(path)
    assert database.list_unit_records(path) == []
    tool = tools.create_tool(path, {"tool_id": "X", "description": "Meter"})
    with pytest.raises(FileExistsError):
        database.import_fleet_workbook(config["fleet_workbook"], path)
    assert tools.get_tool(path, tool["id"])["description"] == "Meter"


def test_merge_checks_new_identifiers_and_retains_field_types(config, tmp_path):
    db = config["fleet_database"]
    for header, conflict in (("Tag", "TAG91"), ("Vin", "DEMO00000091")):
        source = workbook(tmp_path / "dup.xlsx", [["Unit #", header], ["93", conflict]])
        with pytest.raises(ValueError, match="already assigned"):
            database.merge_fleet_workbook(source, db)
        assert len(database.list_unit_records(db)) == 2
    database.add_custom_field(db, "Reading", "number")
    path = database.export_fleet_workbook(db, tmp_path / "fleet-out.xlsx")
    database.merge_fleet_workbook(path, db)
    other = tmp_path / "other.db"
    database.merge_fleet_workbook(path, other)
    assert database.list_custom_fields(other)[0]["field_type"] == "number"


def test_tool_import_omissions_and_order(config, tmp_path):
    db = config["fleet_database"]
    tool = tools.create_tool(db, dict(tool_id="GA-1", description="Meter", serial_number="A5",
                                     calibration_required=False, active=False, notes="preserve"))
    path = workbook(tmp_path / "tools.xlsx", [["Tool ID", "Description"], ["GA-1", "Meter 2"]])
    assert tools.import_tools_workbook(path, db, confirm=lambda *_: False) is None
    assert tools.get_tool(db, tool["id"])["description"] == "Meter"
    tools.import_tools_workbook(path, db)
    after = tools.get_tool(db, tool["id"])
    for field in ("serial_number", "calibration_required", "active", "notes"):
        assert after[field] == tool[field]
    tools.update_tool(db, tool["id"], {"calibration_required": True, "active": True})
    for performed, result in [("2025-12-05", "fail"), ("2024-12-05", "pass"), ("2025-12-05", "pass")]:
        tools.add_tool_certification(db, tool["id"], dict(certificate_type="Calibration", performed_date=performed,
                                                         due_date="2035-11-01", result=result))
    assert binder.list_tool_binders(db, config["tool_folders_root"])[0]["status"].code == "failed"


def test_real_tool_dialog_and_filter(app, monkeypatch):
    tool = tools.create_tool(app.database, {"tool_id": "GA-1", "description": "Meter"})
    app.navigation.select(app.database_tab)
    app._show_database_view("tools")
    app.tools_table.selection_set(f"tool-{tool['id']}")
    settle(app)
    assert app.active_tool_id == tool["id"]
    monkeypatch.setattr(tk.Toplevel, "wait_visibility", lambda self: None)
    monkeypatch.setattr(tk.Toplevel, "grab_set", lambda self: None)
    app._add_tool_certification()
    dialog = next(w for w in app.root.winfo_children() if isinstance(w, tk.Toplevel))
    dialog.withdraw()
    combos = [w for w in controls(dialog) if isinstance(w, gui.ttk.Combobox)]
    combos[1].set("fail")
    button(dialog, "Save Record").invoke()
    settle(app)
    record = tools.list_tool_certifications(app.database, tool["id"])[0]
    assert record["performed_date"] == date.today().isoformat()
    assert record["result"] == "fail"
    assert app._tool_status(tool["id"]).code == "failed"

    app._add_tool_certification()
    dialog = next(w for w in app.root.winfo_children() if isinstance(w, tk.Toplevel))
    dialog.withdraw()
    kinds = [w for w in controls(dialog) if isinstance(w, gui.ttk.Combobox)]
    kinds[0].set("Certification")
    fields = [w for w in controls(dialog) if type(w) is gui.ttk.Entry]
    fields[1].insert(0, "invalid")
    button(dialog, "Save Record").invoke()
    assert dialog.winfo_exists() and len(tools.list_tool_certifications(app.database, tool["id"])) == 1
    fields[1].delete(0, "end")
    fields[1].insert(0, "2035-01-01")
    button(dialog, "Save Record").invoke()
    settle(app)
    assert any(row["certificate_type"] == "Certification" and row["due_date"] == "2035-01-01"
               for row in tools.list_tool_certifications(app.database, tool["id"]))

    app.tool_field_vars["description"].set("Unsaved")
    monkeypatch.setattr(gui.messagebox, "askyesno", lambda *a, **kw: False)
    app.tools_search_var.set("missing")
    app._refresh_tools_table()
    assert app.active_tool_id == tool["id"] and app.tool_field_vars["description"].get() == "Unsaved"
    app._cancel_tool_edit()
    assert app.tool_field_vars["description"].get() == "Meter"
    app._refresh_tools_table()
    assert app.active_tool_id is None and not app.tool_field_vars["tool_id"].get()
    assert "unavailable" not in app.tools_status_var.get()


def test_queue_only_files_visible_selection_and_keeps_reused_paths(app, monkeypatch):
    one = inspection(app.incoming / "one.pdf")
    two = inspection(app.incoming / "two.pdf", 92)
    scan(app)
    assert app.preview_source == str(one)
    assert "2021 Ford F-350" in app.matched_unit_var.get()
    assert app.proposed_filename_var.get() == "91_DOT_11-12-2025.pdf"
    app.sort_search_var.set("one.pdf")
    settle(app, lambda: len(app.row_sources) == 1)
    assert app._visible_source_order() == (str(one),)
    checks = []
    monkeypatch.setattr(app, "_confirm_batch", lambda rows, count, targets: checks.append(targets) or True)
    app.batch_approve_ready()
    settle(app, lambda: not app._busy())
    assert len(checks) == 1 and str(two.name) not in checks[0]
    assert two.exists() and not one.exists()
    assert (app.approved / one.name).is_file()
    assert (app.unit_root / "Unit_91" / "001_Annual_DOT" / "91_DOT_11-12-2025.pdf").is_file()
    inspection(one, 91, 17)
    scan(app)
    assert len(app.model.results) == 3
    assert len(app.model.filtered("Approved")) == 1
    assert len(app.model.filtered("Active")) == 2
    one.unlink()
    two.unlink()
    app.scan_incoming()
    assert len(app.model.results) == 1
    assert len(app.model.filtered("Approved")) == 1


def test_standard_approval_save_failure_is_retryable_without_refiling(app, monkeypatch):
    source = inspection(app.incoming / "sample.pdf")
    scan(app)
    warnings = []
    monkeypatch.setattr(gui.messagebox, "showwarning", lambda title, message: warnings.append(message))
    with monkeypatch.context() as m:
        def unavailable(*a, **kw):
            raise OSError("read only")
        m.setattr(gui, "save_review_session", unavailable)
        app.approve_button.invoke()
        assert not app._busy() and app._session_dirty
        assert not source.exists() and app.model.counts()["approved"] == 1
        assert "Filing succeeded" in warnings[-1]
    assert app._save_state()
    assert review.load_review_session(app.session_path)[0]["status"] == "approved"


def test_binder_clears_print_target_on_mode_or_filter(app, monkeypatch):
    printed = []
    monkeypatch.setattr(gui, "launch_pdf_print_dialog", printed.append)
    pdf(app.unit_root / "Unit_91" / "001_Annual_DOT" / "demo.pdf", "Check")
    app.navigation.select(app.binder_tab)
    settle(app)
    app._step_binder(1)
    app._open_binder_section("001_Annual_DOT")
    assert app.active_binder_pdf
    app.binder_filter_var.set("missing")
    app._refresh_binder_shelf()
    app.print_active_binder_document()
    assert app.active_binder_pdf is None and not printed
    app.binder_filter_var.set("")
    app._refresh_binder_shelf()
    app._step_binder(1)
    app._open_binder_section("001_Annual_DOT")
    app._set_binder_mode("tools")
    app.print_active_binder_document()
    assert app.active_binder_pdf is None and not printed


def test_training_ui_draft_then_approval(app, tmp_path):
    roster = workbook(tmp_path / "roster.xlsx", [["Name", "Hire Date", "Position"], ["A Demo", "2024-01-01", "Tech"]])
    catalog = workbook(tmp_path / "courses.xlsx", [["Topic", "Frequency", "Rule"], ["Safety", "Every year", "All"]], "Internal")
    training.import_employee_roster(roster, app.database)
    training.import_training_catalog(catalog, app.database)
    source = inspection(app.incoming / "attendance.pdf")
    scan(app)
    app.type_box.set("Training Record")
    app._on_review_document_type_changed()
    app.date_var.set("11/12/2025")
    app.training_record_vars["instructor"].set("M. Demo")
    app.training_topics_list._buttons[0].invoke()
    app.training_attendees_list._buttons[0].invoke()
    app.save_correction()
    settle(app, lambda: not app.approve_button.instate(["disabled"]))
    saved = review.load_review_session(app.session_path)[0]
    assert not app._batch_candidates()
    assert saved["unit"] is None and saved["proposed_destination"] is None
    assert saved["status"] == "needs_review"
    app.approve_selected()
    settle(app)
    assert not source.exists()
    assert (app.approved / source.name).exists()
    records = training.get_employee_training(app.database, 1)
    assert records[0]["completed_date"] == "2025-11-12"
    assert "attendance_recorded" in app.audit_path.read_text()
    with pytest.raises(ValueError, match="fingerprint"):
        training.record_training_document(app.database, employee_ids=[1], course_ids=[1], values={},
            source_path=inspection(source), incoming_folder=app.incoming, approved_folder=app.approved)


def test_roster_deactivations_and_rehire_are_previewed_before_commit(config, tmp_path):
    db = config["fleet_database"]
    path = tmp_path / "e.xlsx"
    headers = ["Name", "Hire Date", "Position"]
    training.import_employee_roster(workbook(path, [headers, ["P", "2022-02-01", "Tech"], ["Q", "2022-04-01", "Tech"]]), db)
    preview = []
    workbook(path, [headers, ["P", "2025-02-01", "Tech"]])
    assert training.import_employee_roster(path, db, confirm=lambda counts, changes: preview.extend(changes)) is None
    assert len(preview) == 2 and len(training.list_employees(db)) == 2


def test_approval_preview_drafts_resizing_and_restore(app):
    first = inspection(app.incoming / "a.pdf")
    second = inspection(app.incoming / "b.pdf", 92)
    scan(app)
    app.date_var.set("12/01/2025")
    settle(app, lambda: "12-01" in app.proposed_filename_var.get())
    app._select_source(str(second))
    assert app.preview_source is None and app.approve_button.instate(["disabled"])
    app._select_source(str(first))
    assert app.date_var.get() == "12/01/2025"
    app.page_var.set("PG10")
    app.save_correction()
    settle(app)
    assert app._selected_result()["page_suffix"] == "PG10"
    app._toggle_queue()
    app._toggle_queue()
    assert len(app.sort_workspace.panes()) == 3
    app.mark_selected_duplicate()
    app.filter_var.set("Duplicates")
    app._refresh_table()
    settle(app)
    assert app.approve_button.instate(["!disabled"]) and app.approve_button["text"] == "Restore to Active"
    assert app.save_correction_button.instate(["disabled"])
    app.restore_selected()
    assert first.exists() and not app.model.filtered("Duplicates")
    for size in ("960x640", "1280x820", "1600x900"):
        app.root.geometry(size + "+8000+8000")
        for tab, label in [(app.sort_tab, "Approve and file copy"), (app.database_tab, "Save Asset Updates"),
                           (app.database_tab, "Save Tool"), (app.training_tab, "▸ Record Completion"),
                           (app.settings_tab, "Validate Paths")]:
            app.navigation.select(tab)
            if tab == app.database_tab:
                app._show_database_view("tools" if label == "Save Tool" else "fleet")
            settle(app)
            action = button(tab, label)
            assert action.winfo_ismapped(), (size, label)
            assert action.winfo_rooty() + action.winfo_height() <= app.root.winfo_rooty() + app.root.winfo_height(), (size, label)


def test_import_interruption_and_path_validation(config, tmp_path, monkeypatch):
    incoming = Path(config["scan_incoming"])
    sentinel = incoming / ".docmarshal_write_test"
    sentinel.write_text("owned")
    assert not settings.check_settings_paths(config)
    assert sentinel.read_text() == "owned"
    assert settings.check_settings_paths(dict(config, scan_approved=incoming))
    source = inspection(tmp_path / "outside.pdf")
    def fail(src, out, **kwargs):
        out.write(b"x")
        raise OSError("interrupted")
    monkeypatch.setattr(document_import.shutil, "copyfileobj", fail)
    with pytest.raises(OSError):
        document_import.import_pdf_documents([source], incoming)
    assert list(incoming.iterdir()) == [sentinel]


def test_mixed_ocr_keeps_searchable_cover_and_flags_for_review(config, tmp_path):
    incoming = Path(config["scan_incoming"])
    file = pdf(incoming / "cover.pdf", "Annual vehicle inspection\nUnit No. 91\nInspection Date 01/01/2025", "")
    assert not document_import.pdf_has_searchable_text(file)
    analyzed = processor.analyze_pdf(file, config["fleet_database"], config["unit_folders_root"])
    assert analyzed["status"] == "needs_review" and "PDF_REQUIRES_OCR" in analyzed["reasons"]
    calls = []
    def fake(image, output):
        calls.append(image)
        pdf(output, "Second page")
    document_import.run_pdf_ocr(file, incoming_root=incoming, backup_root=tmp_path / "backups", page_ocr=fake)
    assert len(calls) == 1
    assert processor.extract_pdf_text(file).startswith("Annual vehicle")
    assert "Second page" in processor.extract_pdf_text(file)


def test_cli_isolates_errors_and_evaluates_tool_archive(config, tmp_path):
    incoming = Path(config["scan_incoming"])
    db = config["fleet_database"]
    tools.create_tool(db, {"tool_id": "GA-301", "description": "Meter"})
    (Path(config["tool_folders_root"]) / "Tool_GA-301" / "001_Calibration_Certifications").mkdir(parents=True)
    source = pdf(incoming / "certificate.pdf", "Calibration Certificate\nTool ID GA-301\nDue Date 11/12/2025")
    (incoming / "broken.pdf").write_bytes(b"broken")
    summary = runner.process_inbox(incoming, config["scan_review"], db, config["unit_folders_root"],
                                   tool_folders_root=config["tool_folders_root"])
    assert summary["failed"] == 1 and summary["files_scanned"] == 2
    item = next(
        i for i in json.loads(Path(summary["json_report"]).read_text()) if i.get("document_type") == "CAL")
    assert item["subject_id"] == "GA-301" and "TOOL_FOLDER_NOT_FOUND" not in item["reasons"]
    archive = source.rename(Path(config["scan_approved"]) / source.name)
    item.update(status="approved", approved_archived_file=str(archive))
    assert evaluation._reviewed_pdf(item) == archive
    metrics = evaluation.evaluate_review_results([item], analyzer=lambda _: dict(item, subject_id="GA-999"))
    assert metrics["eligible_documents"] == 1 and metrics["all_fields_correct"] == 0
    assert "subject_id" in metrics["mismatches_by_sha256"][item["source_sha256"]]


def test_retention_never_deletes_unrelated_timestamped_folders(tmp_path):
    from datetime import datetime
    unrelated = tmp_path / "2020-01-01_000000"
    unrelated.mkdir()
    (unrelated / "keep").touch()
    _remove_expired_snapshots(tmp_path, datetime(2026, 1, 1), 10)
    assert (unrelated / "keep").exists()


def test_multi_selection_summary_excludes_training_and_respects_pending_edits(app, monkeypatch):
    first = inspection(app.incoming / "first.pdf")
    second = inspection(app.incoming / "second.pdf", 92)
    training_file = pdf(app.incoming / "training.pdf", "Class/Event Name CPR\nDate/Time 11/04/2025\nInstructor\nPlease Print")
    scan(app)
    app.select_all_visible()
    settle(app)
    listing = app.selection_details.get("1.0", "end")
    assert "Excluded  ·  1" in listing and "Ready to file  ·  2" in listing
    assert "91_DOT_11-12-2025.pdf" in listing
    assert app.preview_source is None
    app._select_source(str(first))
    app.page_var.set("PG3")
    app.select_all_visible()
    settle(app)
    monkeypatch.setattr(app, "_confirm_batch", lambda *args: pytest.fail("Draft must block filing"))
    app.batch_approve_ready()
    app._select_source(str(first))
    assert app.page_var.get() == "PG3"
    app.save_correction()
    app.select_all_visible()
    settle(app)
    monkeypatch.setattr(app, "_confirm_batch", lambda *args: True)
    app.approve_button.invoke()
    settle(app, lambda: not app._busy())
    assert not first.exists() and not second.exists() and training_file.exists()
    assert app.model.counts()["approved"] == 2
    assert app._primary_mode == "file"


def test_recovery_preserves_corrupt_bytes_and_restores_snapshot(config, tmp_path, monkeypatch, window):
    folder = Path(config["scan_review"])
    session = folder / "active_review.json"
    session.write_bytes(b"invalid!")
    backup = folder / "GUI_review_sample.json"
    backup.write_text("[]")
    monkeypatch.setattr(gui.messagebox, "showerror", lambda *a, **kw: None)
    monkeypatch.setattr(gui.messagebox, "askyesno", lambda *a, **kw: True)
    monkeypatch.setattr(gui.filedialog, "askopenfilename", lambda **kw: str(backup))
    root = window
    instance = gui.DotReviewApp(root, config)
    settle(instance)
    instance._recover_session()
    assert not instance.session_load_error
    assert review.load_review_session(session) == []
    assert next(folder.glob("*.damaged")).read_bytes() == b"invalid!"
    instance._on_window_close()


def test_backup_restore_with_separate_pdf_archive(config, tmp_path):
    import shutil
    from datetime import datetime
    archive = pdf(Path(config["scan_approved"]) / "demo.pdf", "Filed")
    session = Path(config["scan_review"]) / "active_review.json"
    review.save_review_session(session, [dict(status="approved", approved_archived_file=str(archive),
                                             source_file=str(Path(config["scan_incoming"]) / archive.name))])
    snap = create_backup(backup_root=tmp_path / "snapshots", json_files={"review.json": session}, jsonl_files={},
                         sqlite_files={"fleet.db": Path(config["fleet_database"])}, now=datetime(2020, 1, 1))
    recovery = tmp_path / "recovery"
    shutil.copytree(snap, recovery)
    shutil.copytree(archive.parent, recovery / "Approved")
    restored = review.load_review_session(recovery / "review.json")[0]
    copy = recovery / "Approved" / Path(restored["approved_archived_file"]).name
    assert processor.source_fingerprint(copy) == processor.source_fingerprint(archive)
    assert len(database.list_unit_records(recovery / "fleet.db")) == 2
    _remove_expired_snapshots(snap.parent, datetime(2026, 1, 1), 30)
    assert not snap.exists() and copy.is_file()


def test_assumed_training_and_prehire_results_do_not_count(config, tmp_path):
    db = config["fleet_database"]
    roster = workbook(tmp_path / "e.xlsx", [["Name", "Hire Date", "Position"], ["P", "2025-01-01", "Tech"]])
    training.import_employee_roster(roster, db)
    catalog = workbook(tmp_path / "c.xlsx", [["Topic", "Frequency", "Rule"], ["First aid", "Initially", "All"]], "Internal")
    training.import_training_catalog(catalog, db)
    with closing(sqlite3.connect(db)) as conn:
        conn.executemany("""INSERT INTO training_completions(employee_id, course_id, completed_date, source_type, created_at)
                            VALUES (1, 1, ?, ?, '2025-01-01')""",
                         [("2025-01-01", "hire_date_default"), ("2023-01-01", "manual")])
        conn.commit()
    result = training.get_employee_training(db, 1)[0]
    assert result["assumed_credit"] and result["status_code"] == "not_started"
    summaries = training.employee_training_summaries(db, training.list_employees(db))
    assert summaries[1] == training.employee_training_summary(db, 1)
    training.add_training_completion(db, 1, 1, {"completed_date": "2025-01-10", "instructor": "A"})
    assert training.employee_training_summaries(db, training.list_employees(db))[1]["current"] == 1


def test_training_as_ready_is_downgraded_on_session_reload():
    old = {"source_file": "attendance.pdf", "status": "ready_for_review", "subject_type": "fleet_unit",
           "document_type": "TRAINING", "unit": "91", "proposed_destination": "old.pdf"}
    model = ReviewModel([old])
    assert not model.filtered("Ready")
    assert not model.filtered("Active")[0]["unit"]


def test_ocr_report_failure_still_finishes(app, monkeypatch):
    monkeypatch.setattr(gui, "find_tesseract", lambda: "stub")
    app.review_folder = app.database
    app._bulk_ocr_worker([])
    event = app.events.get_nowait()
    assert event[0] == "bulk_ocr_done" and event[1]["report_error"]


def test_faint_stamp_and_separator_override_preserve_original(config, tmp_path, monkeypatch):
    exe = tmp_path / "naps.exe"
    exe.touch()
    def scan_command(args, **kw):
        with fitz.open() as doc:
            page = doc.new_page()
            page.draw_rect(fitz.Rect(120, 200, 160, 208), color=(.98, .98, .98), width=2)
            doc.new_page()
            doc.new_page().insert_text((50, 75), "Only initials")
            doc.save(args[-1])
        return subprocess.CompletedProcess(args, 0)
    monkeypatch.setattr(scanner.subprocess, "run", scan_command)
    opts = dict(executable=exe, originals_folder=tmp_path / "originals", mode=scanner.SCAN_MODE_BLANK_SEPARATORS)
    def restore(previews, selected):
        assert len(previews) == 3 and selected == {1}
        return set()
    paths = scanner.scan_to_incoming(config["scan_incoming"], choose_separators=restore, **opts)
    with fitz.open(paths[0]) as doc:
        assert doc.page_count == 3
    with pytest.raises(scanner.ScannerError, match="cancelled"):
        scanner.scan_to_incoming(config["scan_incoming"], choose_separators=lambda *_: None, **opts)
    assert list(Path(config["scan_incoming"]).glob("*.pdf")) == paths
    assert len(list((tmp_path / "originals").glob("*.pdf"))) == 2


def test_staff_id_matches_renames_and_rejects_name_collisions(config, tmp_path):
    db = config["fleet_database"]
    path = tmp_path / "roster.xlsx"
    def load(name, identifier):
        workbook(path, [["Name", "Hire Date", "Position", "Employee ID"], [name, "2024-01-01", "Tech", identifier]])
        return training.import_employee_roster(path, db)
    load("First Name", "E456")
    assert load("Second Name", "E456")["updated"] == 1
    with pytest.raises(ValueError, match="Conflicting employee ID"):
        load("Second Name", "E666")
    person, = training.list_employees(db, include_inactive=True)
    assert person["id"] == 1 and person["display_name"] == "Second Name"


def test_clean_first_launch_and_reopen(config, tmp_path, window):
    config["fleet_database"] = str(tmp_path / "empty" / "new.db")
    config.pop("tool_folders_root")
    application = gui.DotReviewApp(window, config)
    window.geometry("1280x820+8000+8000")
    window.deiconify()
    assert database.merge_fleet_workbook(config["fleet_workbook"], application.database)["inserted"] == 2
    inspection(application.incoming / "first.pdf")
    scan(application)
    assert application.model.counts()["ready"] == 1
    application._on_window_close()
    assert review.load_review_session(application.session_path)[0]["unit"] == "91"
    root = tk.Toplevel(window.master)
    root.withdraw()
    reopened = gui.DotReviewApp(root, config)
    assert reopened._selected_result()["unit"] == "91"
    reopened._on_window_close()


def test_actual_separator_dialog_can_keep_a_page(app):
    app.root.after(80, lambda: toggle_and_confirm())
    def toggle_and_confirm():
        dialog = next(w for w in app.root.winfo_children() if isinstance(w, tk.Toplevel))
        try:
            next(w for w in controls(dialog) if isinstance(w, gui.ttk.Checkbutton)).invoke()
            button(dialog, "Publish PDFs").invoke()
        finally:
            if dialog.winfo_exists():
                dialog.destroy()
    with fitz.open() as doc:
        thumb = doc.new_page().get_pixmap(matrix=fitz.Matrix(.15, .15)).tobytes("png")
    assert app._review_separators([thumb], {0}) == set()


def test_unverified_calibration_cannot_mask_failure_or_count_as_current(config):
    from dotdocs.tool_calibration import history_status
    unknown = {"due_date": "2035-01-01", "result": "unknown"}
    assert history_status([unknown]).code == "review"
    assert history_status([unknown, {"result": "fail", "performed_date": "2025-01-01"}]).code == "failed"
    assert history_status([unknown], required=False).code == "exempt"

def test_desktop_experience(app, tmp_path):
    from types import SimpleNamespace
    from dotdocs.ui import resolve_theme
    from dotdocs.experience import sort_key
    assert resolve_theme({"preferences":{"appearance":"Light"}})["window"] == "#EDF2F7"
    assert sorted(["Unit 20", "Unit 3"], key=sort_key)[0] == "Unit 3"
    file = inspection(tmp_path / "Drop me.pdf")
    assert app._drop_pdfs(SimpleNamespace(data="{" + str(file) + "}")) == "copy"
    settle(app, lambda: not app._busy())
    assert (app.incoming / file.name).exists() and file.is_file()
    app.navigation.select(app.database_tab)
    settle(app)
    table = app.database_table
    for _ in range(2):
        table.tk.call(table.heading("unit","command"))
    assert int(table.set(table.get_children()[0],"unit")) == 92
    app.navigation.select(app.binder_tab)
    inspection(app.unit_root / "Unit_91" / "001_Annual_DOT" / "sample.pdf")
    settle(app)
    app._step_binder(1)
    app._open_binder_section("001_Annual_DOT")
    recent = app.recent_documents[0]
    app._gallery(True)
    dialog = next(w for w in app.root.winfo_children() if isinstance(w, tk.Toplevel))
    button(dialog, "sample.pdf").invoke()
    assert app.active_binder_pdf == recent[-1]
    app.active_binder_pdf.unlink()
    app._open_recent(recent)
    assert app.active_binder_pdf is None

def test_dashboard_opens_exact_queue_and_asset(app):
    source = inspection(app.incoming / "Check.pdf")
    scan(app)
    app.navigation.select(app.dashboard_tab)
    settle(app, lambda: bool(app.dashboard_rows))
    assert len(app.dashboard_rows["dot"]) == 2
    assert app.dashboard_rows["active"][0][0] == source.name
    app._choose_section("dot")
    app.dashboard_table.selection_set("1")
    app._open_work()
    settle(app)
    assert app._selected_database_id() == app.dashboard_rows["dot"][1][-1]
    app.navigation.select(app.dashboard_tab)
    settle(app, lambda: not app._pending_reads)
    app._choose_section("active")
    app.dashboard_table.selection_set("0")
    app._open_work()
    settle(app)
    assert app._selected_result()["source_file"] == str(source)

def test_background_workbook_confirmation_runs_on_main_thread(app, tmp_path, monkeypatch):
    import threading
    path = workbook(tmp_path / "people.xlsx", [["Name","Hire Date","Position"],["T. Demo","2023-01-01","Driver"]])
    calls = []
    monkeypatch.setattr(gui.filedialog, "askopenfilename", lambda **kwargs: str(path))
    monkeypatch.setattr(app, "_confirm_import", lambda *args: calls.append(threading.get_ident()) or len(calls) > 1)
    app._import_employee_roster()
    assert app._busy()
    settle(app, lambda: not app._busy())
    assert not training.list_employees(app.database)
    app._import_employee_roster()
    settle(app, lambda: not app._busy())
    assert len(training.list_employees(app.database)) == 1
    assert calls == [threading.get_ident()] * 2
    assert "Employee roster" in (app.review_folder / "activity.jsonl").read_text()


def test_wizard_creates_new_workspace(window, tmp_path):
    from dotdocs.onboarding import SetupWizard
    wizard = SetupWizard(window, tmp_path / "config.json")
    wizard.folder.set(str(tmp_path / "new"))
    for _ in wizard.steps:
        wizard.advance()
    assert wizard.result.is_file()
    assert not wizard.window.winfo_exists()

def test_first_run_with_daily_backup_and_disabled_tabs(window, tmp_path, monkeypatch):
    from dotdocs.onboarding import create_workspace
    from dotdocs.preferences import preferences, read_profile
    choices = preferences({}, fresh=True)
    choices.update(training_enabled=False, fleet_enabled=False, startup="Dashboard")
    path = create_workspace(tmp_path / "config.json", tmp_path / "records", choices)
    errors = []
    monkeypatch.setattr(gui.messagebox, "showerror", lambda *a, **kw: errors.append(a))
    a = gui.DotReviewApp(window, read_profile(path), path)
    window.geometry("1120x720+8000+8000")
    window.deiconify()
    settle(a, lambda: not a._busy() and not a._pending_reads)
    assert not errors
    assert a._backup_rows() and a.navigation.select() == str(a.dashboard_tab)
    assert str(a.training_tab) not in a.navigation.tabs()
    assert not a.scanner_button.winfo_manager()
    assert a.binder_mode == "tools"
    a._on_window_close()

def test_reopening_tabs_at_fixed_window_size_keeps_controls_visible(app):
    # Reproduce the Windows runner's desktop cap even on a large local screen.
    app.root.maxsize(1024, 768)
    for width, height in ((1280, 820), (1600, 900), (1024, 768)):
        app.root.geometry(f"{width}x{height}+8000+8000")
        for tab, widgets in (
            (app.sort_tab, [app.approve_button, app.type_box]),
            (app.settings_tab, [app.settings_labels["scan_incoming"], app.settings_labels["unit_folders_root"]]),
            (app.training_tab, [app.training_employee_table]),
            (app.database_tab, [app.database_table]),
        ):
            app.navigation.select(tab)
            settle(app)
            for widget in widgets:
                assert widget.winfo_ismapped(), (tab, widget, app.root.winfo_geometry())
                assert 0 < widget.winfo_width() <= app.root.winfo_width()
