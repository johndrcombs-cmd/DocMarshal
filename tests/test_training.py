from datetime import date
from pathlib import Path
import sqlite3

from openpyxl import load_workbook, Workbook
import pytest

from dotdocs import training as training_module
from dotdocs.training import (
    add_training_completion,
    archive_employee,
    create_employee,
    employee_training_summary,
    export_training_gap_report,
    get_employee_training,
    import_employee_roster,
    import_training_history,
    import_training_catalog,
    list_employees,
    list_training_courses,
    preview_training_history,
    reactivate_employee,
    record_training_document,
    set_employee_training_requirement,
)


def _save_roster(path):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Employee Roster"
    sheet.append(["NAME", "HIRE DATE", "Position"])
    sheet.append(["Reed, Jordan", "04/08/2024", "Office Administrator"])
    sheet.append(["Lane, Morgan E.", date(2016, 8, 1), "CDL Driver"])
    sheet.append(["Report Totals:", None, None])
    workbook.save(path)


def _save_training_catalog(path):
    workbook = Workbook()
    tracker = workbook.active
    tracker.title = "Tracker"
    tracker.append(["[X]", "Topic", None, None, "Additional Info", None, "[X]", "Media", "Duration"])
    tracker.append(["[   ]", "Global Harmonized System", None, None, None, None, None, "Video", "27min"])
    tracker.append(["[   ]", "Electrical Safety/GFCI", None, None, None, None, None, "Video", "11min"])

    internal = workbook.create_sheet("Internal")
    internal.append(["Topic", "Training Frequency", "Job Title Req"])
    internal.append(["Global Harmonized System", "Initially & Every 3 yrs", "All"])
    internal.append(["Electrical Safety/GFCI", "Initially & Every year", "All"])
    internal.append(["Drive Test", "Initially", "Drivers"])

    links = workbook.create_sheet("Video Links")
    links.append([
        "Global Harmonized System",
        None,
        "Video",
        "27min",
        "https://training.example/ghs",
    ])
    workbook.save(path)


def test_imports_roster_and_authoritative_training_catalog(tmp_path):
    roster_path = tmp_path / "roster.xlsx"
    catalog_path = tmp_path / "training.xlsx"
    database_path = tmp_path / "docmarshal.db"
    _save_roster(roster_path)
    _save_training_catalog(catalog_path)

    roster_summary = import_employee_roster(roster_path, database_path)
    catalog_summary = import_training_catalog(catalog_path, database_path)

    assert roster_summary == {"inserted": 2, "updated": 0, "unchanged": 0, "deactivated": 0}
    assert catalog_summary == {"inserted": 3, "updated": 0, "unchanged": 0, "deactivated": 0}
    assert [employee["display_name"] for employee in list_employees(database_path)] == [
        "Lane, Morgan E.",
        "Reed, Jordan",
    ]
    assert list_employees(database_path)[0]["hire_date"] == "2016-08-01"

    courses = {course["topic"]: course for course in list_training_courses(database_path)}
    assert courses["Global Harmonized System"] == {
        "id": courses["Global Harmonized System"]["id"],
        "topic": "Global Harmonized System",
        "normalized_topic": "GLOBALHARMONIZEDSYSTEM",
        "frequency_months": 36,
        "frequency_label": "Initially & Every 3 yrs",
        "applicability": "All",
        "media_type": "Video",
        "duration": "27min",
        "course_url": "https://training.example/ghs",
        "active": True,
    }
    assert courses["Drive Test"]["frequency_months"] is None
    assert courses["Drive Test"]["applicability"] == "Drivers"


def test_roster_assigns_requirements_without_fabricating_completions(tmp_path):
    roster_path = tmp_path / "roster.xlsx"
    catalog_path = tmp_path / "training.xlsx"
    database_path = tmp_path / "docmarshal.db"
    _save_roster(roster_path)
    _save_training_catalog(catalog_path)
    import_training_catalog(catalog_path, database_path)

    summary = import_employee_roster(roster_path, database_path)

    assert summary["inserted"] == 2
    employees = {employee["display_name"]: employee for employee in list_employees(database_path)}
    safety_training = {
        item["topic"]: item
        for item in get_employee_training(
            database_path,
            employees["Reed, Jordan"]["id"],
            as_of=date(2024, 4, 8),
            include_optional=True,
        )
    }
    assert safety_training["Global Harmonized System"]["status_code"] == "not_started"
    assert safety_training["Electrical Safety/GFCI"]["status_code"] == "not_started"
    assert safety_training["Drive Test"]["completed_date"] is None

    driver_training = {
        item["topic"]: item
        for item in get_employee_training(
            database_path,
            employees["Lane, Morgan E."]["id"],
            as_of=date(2016, 8, 1),
            include_optional=True,
        )
    }
    assert {item["completed_date"] for item in driver_training.values()} == {None}


def test_records_one_training_document_for_multiple_topics_and_employees_atomically(tmp_path):
    roster_path = tmp_path / "roster.xlsx"
    catalog_path = tmp_path / "training.xlsx"
    database_path = tmp_path / "docmarshal.db"
    source = tmp_path / "fall-protection.pdf"
    source.write_bytes(b"%PDF-training-record")
    _save_roster(roster_path)
    _save_training_catalog(catalog_path)
    import_employee_roster(roster_path, database_path)
    import_training_catalog(catalog_path, database_path)
    employees = list_employees(database_path)
    courses = list_training_courses(database_path)

    result = record_training_document(
        database_path,
        employee_ids=[employee["id"] for employee in employees],
        course_ids=[course["id"] for course in courses[:2]],
        values={
            "completed_date": "2026-08-19",
            "instructor": "Casey Sample",
            "location": "Example Workshop",
            "notes": "Combined class",
        },
        source_path=source,
        expected_sha256=training_module._source_fingerprint(source)[0],
        expected_size=source.stat().st_size,
        as_of=date(2026, 8, 19),
    )

    assert result["completions_added"] == 4
    assert result["employee_count"] == 2
    assert result["course_count"] == 2
    with sqlite3.connect(database_path) as connection:
        rows = connection.execute(
            """SELECT employee_id, course_id, completed_date, instructor, location,
                      notes, source_type, source_ref
               FROM training_completions ORDER BY employee_id, course_id"""
        ).fetchall()
    assert len(rows) == 4
    assert {(row[0], row[1]) for row in rows} == {
        (employee["id"], course["id"])
        for employee in employees for course in courses[:2]
    }
    assert all(row[2:7] == (
        "2026-08-19", "Casey Sample", "Example Workshop",
        "Combined class", "training_document",
    ) for row in rows)
    assert all(str(source.resolve()) in row[7] and "sha256:" in row[7] for row in rows)


def test_training_document_approval_archives_source_and_links_all_completions(tmp_path):
    roster_path = tmp_path / "roster.xlsx"
    catalog_path = tmp_path / "training.xlsx"
    database_path = tmp_path / "docmarshal.db"
    source = tmp_path / "Incoming" / "fall-protection.pdf"
    source.parent.mkdir()
    source.write_bytes(b"%PDF-training-record")
    _save_roster(roster_path)
    _save_training_catalog(catalog_path)
    import_employee_roster(roster_path, database_path)
    import_training_catalog(catalog_path, database_path)
    employee = list_employees(database_path)[0]
    course = list_training_courses(database_path)[0]

    result = record_training_document(
        database_path,
        employee_ids=[employee["id"]],
        course_ids=[course["id"]],
        values={"completed_date": "2026-08-19", "instructor": "Safety"},
        source_path=source,
        expected_sha256=training_module._source_fingerprint(source)[0],
        expected_size=source.stat().st_size,
        incoming_folder=source.parent,
        approved_folder=tmp_path / "Approved",
        as_of=date(2026, 8, 19),
    )

    archive = Path(result["approved_archived_file"])
    assert archive.read_bytes() == b"%PDF-training-record"
    assert not source.exists()
    with sqlite3.connect(database_path) as connection:
        source_ref = connection.execute(
            "SELECT source_ref FROM training_completions"
        ).fetchone()[0]
    assert str(archive.resolve()) in source_ref


def test_training_document_rejects_invalid_attendees_without_partial_updates(tmp_path):
    roster_path = tmp_path / "roster.xlsx"
    catalog_path = tmp_path / "training.xlsx"
    database_path = tmp_path / "docmarshal.db"
    source = tmp_path / "training.pdf"
    source.write_bytes(b"%PDF-training-record")
    _save_roster(roster_path)
    _save_training_catalog(catalog_path)
    import_employee_roster(roster_path, database_path)
    import_training_catalog(catalog_path, database_path)
    employee = list_employees(database_path)[0]
    course = list_training_courses(database_path)[0]

    with pytest.raises(ValueError, match="selected employee"):
        record_training_document(
            database_path,
            employee_ids=[employee["id"], 999999],
            course_ids=[course["id"]],
            values={"completed_date": "2026-08-19", "instructor": "Safety"},
            source_path=source,
            expected_sha256=training_module._source_fingerprint(source)[0],
            expected_size=source.stat().st_size,
            as_of=date(2026, 8, 19),
        )

    with sqlite3.connect(database_path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM training_completions").fetchone()[0] == 0


def test_training_document_names_attendees_hired_after_completion_date(tmp_path):
    roster_path = tmp_path / "roster.xlsx"
    catalog_path = tmp_path / "training.xlsx"
    database_path = tmp_path / "docmarshal.db"
    source = tmp_path / "training.pdf"
    source.write_bytes(b"%PDF-training-record")
    _save_roster(roster_path)
    _save_training_catalog(catalog_path)
    import_employee_roster(roster_path, database_path)
    import_training_catalog(catalog_path, database_path)
    employees = list_employees(database_path)
    course = list_training_courses(database_path)[0]

    with pytest.raises(ValueError) as error:
        record_training_document(
            database_path,
            employee_ids=[employee["id"] for employee in employees],
            course_ids=[course["id"]],
            values={"completed_date": "2010-01-01", "instructor": "Safety"},
            source_path=source,
            expected_sha256=training_module._source_fingerprint(source)[0],
            expected_size=source.stat().st_size,
            as_of=date(2026, 8, 19),
        )

    assert str(error.value) == (
        "Training completion date 01/01/2010 is before these attendees' hire dates:\n"
        "• Lane, Morgan E. — hired 08/01/2016\n"
        "• Reed, Jordan — hired 04/08/2024\n\n"
        "Uncheck these attendees or correct the training completion date."
    )


def test_training_document_requires_topics_attendees_and_unchanged_source(tmp_path):
    roster_path = tmp_path / "roster.xlsx"
    catalog_path = tmp_path / "training.xlsx"
    database_path = tmp_path / "docmarshal.db"
    source = tmp_path / "training.pdf"
    source.write_bytes(b"%PDF-training-record")
    _save_roster(roster_path)
    _save_training_catalog(catalog_path)
    import_employee_roster(roster_path, database_path)
    import_training_catalog(catalog_path, database_path)
    employee = list_employees(database_path)[0]
    course = list_training_courses(database_path)[0]

    with pytest.raises(ValueError, match="training topic"):
        record_training_document(
            database_path, employee_ids=[employee["id"]], course_ids=[],
            values={"completed_date": "2026-08-19", "instructor": "Safety"},
            source_path=source, as_of=date(2026, 8, 19),
        )
    with pytest.raises(ValueError, match="employee"):
        record_training_document(
            database_path, employee_ids=[], course_ids=[course["id"]],
            values={"completed_date": "2026-08-19", "instructor": "Safety"},
            source_path=source, as_of=date(2026, 8, 19),
        )
    with pytest.raises(ValueError, match="fingerprint"):
        record_training_document(
            database_path, employee_ids=[employee["id"]], course_ids=[course["id"]],
            values={"completed_date": "2026-08-19", "instructor": "Safety"},
            source_path=source, expected_sha256="0" * 64,
            expected_size=source.stat().st_size, as_of=date(2026, 8, 19),
        )

    with sqlite3.connect(database_path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM training_completions").fetchone()[0] == 0


def test_tracks_required_training_completion_and_due_status(tmp_path):
    roster_path = tmp_path / "roster.xlsx"
    catalog_path = tmp_path / "training.xlsx"
    database_path = tmp_path / "docmarshal.db"
    _save_roster(roster_path)
    _save_training_catalog(catalog_path)
    import_employee_roster(roster_path, database_path)
    import_training_catalog(catalog_path, database_path)
    employees = {item["display_name"]: item for item in list_employees(database_path)}
    courses = {item["topic"]: item for item in list_training_courses(database_path)}
    driver = employees["Lane, Morgan E."]

    initial = get_employee_training(database_path, driver["id"], as_of=date(2026, 8, 19))

    assert [item["topic"] for item in initial] == [
        "Drive Test",
        "Electrical Safety/GFCI",
        "Global Harmonized System",
    ]
    assert {item["status_code"] for item in initial} == {"not_started"}

    add_training_completion(
        database_path,
        driver["id"],
        courses["Global Harmonized System"]["id"],
        {"completed_date": "2024-08-15", "instructor": "Jordan Reed", "location": "Demo site", "notes": "New hire"},
        as_of=date(2026, 8, 19),
    )
    add_training_completion(
        database_path,
        driver["id"],
        courses["Electrical Safety/GFCI"]["id"],
        {"completed_date": "2025-09-01", "instructor": "Jordan Reed"},
        as_of=date(2026, 8, 19),
    )
    add_training_completion(
        database_path,
        driver["id"],
        courses["Drive Test"]["id"],
        {"completed_date": "2016-08-01", "instructor": "Safety"},
        as_of=date(2026, 8, 19),
    )

    tracked = {item["topic"]: item for item in get_employee_training(database_path, driver["id"], as_of=date(2026, 8, 19))}
    assert tracked["Global Harmonized System"]["status_code"] == "current"
    assert tracked["Global Harmonized System"]["due_date"] == "2027-08-15"
    assert tracked["Electrical Safety/GFCI"]["status_code"] == "due_soon"
    assert tracked["Electrical Safety/GFCI"]["due_date"] == "2026-09-01"
    assert tracked["Drive Test"]["status_code"] == "current"
    assert tracked["Drive Test"]["due_date"] is None
    assert employee_training_summary(database_path, driver["id"], as_of=date(2026, 8, 19)) == {
        "required": 3,
        "current": 2,
        "due_soon": 1,
        "expired": 0,
        "not_started": 0,
    }

    office_employee = employees["Reed, Jordan"]
    assert [item["topic"] for item in get_employee_training(database_path, office_employee["id"], as_of=date(2026, 8, 19))] == [
        "Electrical Safety/GFCI",
        "Global Harmonized System",
    ]


def test_exports_scheduling_workbook_for_expired_due_soon_and_not_started_training(tmp_path):
    roster_path = tmp_path / "roster.xlsx"
    catalog_path = tmp_path / "training.xlsx"
    database_path = tmp_path / "docmarshal.db"
    _save_roster(roster_path)
    _save_training_catalog(catalog_path)
    import_employee_roster(roster_path, database_path)
    import_training_catalog(catalog_path, database_path)
    employees = {item["display_name"]: item for item in list_employees(database_path)}
    courses = {item["topic"]: item for item in list_training_courses(database_path)}
    jordan = employees["Reed, Jordan"]
    add_training_completion(
        database_path,
        jordan["id"],
        courses["Electrical Safety/GFCI"]["id"],
        {"completed_date": "2025-01-01", "instructor": "Safety"},
        as_of=date(2027, 4, 1),
    )
    add_training_completion(
        database_path,
        jordan["id"],
        courses["Global Harmonized System"]["id"],
        {"completed_date": "2024-04-08", "instructor": "Safety"},
        as_of=date(2027, 4, 1),
    )

    output = tmp_path / "training-gaps.xlsx"
    summary = export_training_gap_report(database_path, output, as_of=date(2027, 4, 1))

    assert summary == {
        "output": str(output),
        "active_employees": 2,
        "expired": 1,
        "due_soon": 1,
        "not_started": 3,
        "total_gaps": 5,
    }
    workbook = load_workbook(output, read_only=True, data_only=True)
    assert workbook.sheetnames == ["Summary", "Expired", "Due Soon", "Not Started", "All Gaps"]
    expired_rows = list(workbook["Expired"].iter_rows(values_only=True))
    due_rows = list(workbook["Due Soon"].iter_rows(values_only=True))
    not_started_rows = list(workbook["Not Started"].iter_rows(values_only=True))
    assert expired_rows[1][0:7] == (
        "Reed, Jordan", "Office Administrator", "2024-04-08",
        "Electrical Safety/GFCI", "Expired", "2025-01-01", "2026-01-01",
    )
    assert due_rows[1][3:7] == (
        "Global Harmonized System", "Due Soon", "2024-04-08", "2027-04-08",
    )
    assert {row[3] for row in not_started_rows[1:]} == {
        "Drive Test", "Electrical Safety/GFCI", "Global Harmonized System",
    }
    workbook.close()


def test_gap_report_escapes_formula_text_and_revalidates_persisted_links(tmp_path):
    roster_path = tmp_path / "roster.xlsx"
    catalog_path = tmp_path / "catalog.xlsx"
    database_path = tmp_path / "docmarshal.db"
    _save_roster(roster_path)
    _save_training_catalog(catalog_path)
    import_employee_roster(roster_path, database_path)
    import_training_catalog(catalog_path, database_path)
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            "UPDATE employees SET display_name = ?, position = ? WHERE normalized_name = 'REEDJORDAN'",
            ('=HYPERLINK("https://evil.example","Click")', "@SUM(1+1)"),
        )
        connection.execute(
            "UPDATE training_courses SET topic = ? WHERE normalized_topic = 'GLOBALHARMONIZEDSYSTEM'",
            ("=2+2",),
        )
    safe_output = tmp_path / "safe-report.xlsx"
    export_training_gap_report(database_path, safe_output, as_of=date(2026, 8, 19))

    exported = load_workbook(safe_output, read_only=False, data_only=False)
    row = next(
        row for row in exported["Not Started"].iter_rows(min_row=2)
        if str(row[0].value).startswith("'=") and row[3].value == "'=2+2"
    )
    assert row[0].data_type == "s"
    assert row[1].data_type == "s" and row[1].value.startswith("'@")
    assert row[3].data_type == "s"
    exported.close()

    with sqlite3.connect(database_path) as connection:
        connection.execute("UPDATE training_courses SET course_url = 'file://server/share/payload.xlsx'")
    unsafe_output = tmp_path / "unsafe-report.xlsx"
    with pytest.raises(ValueError, match="http or https"):
        export_training_gap_report(database_path, unsafe_output, as_of=date(2026, 8, 19))
    assert not unsafe_output.exists()


def test_training_status_as_of_date_ignores_later_completions(tmp_path):
    roster_path = tmp_path / "roster.xlsx"
    catalog_path = tmp_path / "training.xlsx"
    database_path = tmp_path / "docmarshal.db"
    _save_roster(roster_path)
    _save_training_catalog(catalog_path)
    import_employee_roster(roster_path, database_path)
    import_training_catalog(catalog_path, database_path)
    employee = {item["display_name"]: item for item in list_employees(database_path)}["Lane, Morgan E."]
    course = {item["topic"]: item for item in list_training_courses(database_path)}["Electrical Safety/GFCI"]
    for completed_date in ("2024-01-01", "2026-01-01"):
        add_training_completion(
            database_path,
            employee["id"],
            course["id"],
            {"completed_date": completed_date, "instructor": "Safety"},
            as_of=date(2026, 8, 19),
        )

    status = {
        item["topic"]: item
        for item in get_employee_training(database_path, employee["id"], as_of=date(2025, 6, 1))
    }["Electrical Safety/GFCI"]

    assert status["completed_date"] == "2024-01-01"
    assert status["due_date"] == "2025-01-01"
    assert status["status_code"] == "expired"


def test_gap_report_rejects_output_that_can_exceed_excel_row_limit(monkeypatch, tmp_path):
    roster_path = tmp_path / "roster.xlsx"
    catalog_path = tmp_path / "training.xlsx"
    database_path = tmp_path / "docmarshal.db"
    _save_roster(roster_path)
    _save_training_catalog(catalog_path)
    import_employee_roster(roster_path, database_path)
    import_training_catalog(catalog_path, database_path)
    monkeypatch.setattr(training_module, "MAX_GAP_REPORT_ROWS", 1)

    with pytest.raises(ValueError, match="Excel worksheet row limit"):
        export_training_gap_report(database_path, tmp_path / "too-large.xlsx", as_of=date(2026, 8, 19))


def test_manual_completion_rejects_dates_before_employee_hire(tmp_path):
    roster_path = tmp_path / "roster.xlsx"
    catalog_path = tmp_path / "training.xlsx"
    database_path = tmp_path / "docmarshal.db"
    _save_roster(roster_path)
    _save_training_catalog(catalog_path)
    import_employee_roster(roster_path, database_path)
    import_training_catalog(catalog_path, database_path)
    employee = {item["display_name"]: item for item in list_employees(database_path)}["Reed, Jordan"]
    course = {item["topic"]: item for item in list_training_courses(database_path)}["Global Harmonized System"]

    with pytest.raises(ValueError, match="before the employee's hire date"):
        add_training_completion(
            database_path,
            employee["id"],
            course["id"],
            {"completed_date": "2024-04-07", "instructor": "Safety"},
            as_of=date(2026, 8, 19),
        )
    with sqlite3.connect(database_path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM training_completions").fetchone()[0] == 0


def test_authoritative_reimports_deactivate_omitted_employees_and_courses(tmp_path):
    roster_path = tmp_path / "roster.xlsx"
    catalog_path = tmp_path / "training.xlsx"
    database_path = tmp_path / "docmarshal.db"
    _save_roster(roster_path)
    _save_training_catalog(catalog_path)
    import_employee_roster(roster_path, database_path)
    import_training_catalog(catalog_path, database_path)
    initial_employees = {item["display_name"]: item for item in list_employees(database_path)}
    initial_courses = {item["topic"]: item for item in list_training_courses(database_path)}
    add_training_completion(
        database_path,
        initial_employees["Lane, Morgan E."]["id"],
        initial_courses["Drive Test"]["id"],
        {"completed_date": "2016-08-01", "instructor": "Safety"},
        as_of=date(2026, 8, 19),
    )
    set_employee_training_requirement(
        database_path,
        initial_employees["Lane, Morgan E."]["id"],
        initial_courses["Global Harmonized System"]["id"],
        False,
    )

    roster = Workbook()
    roster_sheet = roster.active
    roster_sheet.append(["NAME", "HIRE DATE", "Position"])
    roster_sheet.append(["Reed, Jordan", "04/08/2024", "Office Administrator"])
    roster.save(roster_path)

    catalog = Workbook()
    catalog.active.title = "Tracker"
    internal = catalog.create_sheet("Internal")
    internal.append(["Topic", "Training Frequency", "Job Title Req"])
    internal.append(["Global Harmonized System", "Initially & Every 3 yrs", "All"])
    catalog.save(catalog_path)

    roster_summary = import_employee_roster(roster_path, database_path)
    catalog_summary = import_training_catalog(catalog_path, database_path)

    assert roster_summary == {"inserted": 0, "updated": 0, "unchanged": 1, "deactivated": 1}
    assert catalog_summary == {"inserted": 0, "updated": 1, "unchanged": 0, "deactivated": 2}
    assert [employee["display_name"] for employee in list_employees(database_path)] == ["Reed, Jordan"]
    assert [course["topic"] for course in list_training_courses(database_path)] == ["Global Harmonized System"]

    _save_roster(roster_path)
    _save_training_catalog(catalog_path)
    import_employee_roster(roster_path, database_path)
    import_training_catalog(catalog_path, database_path)
    reactivated_employee = {item["display_name"]: item for item in list_employees(database_path)}["Lane, Morgan E."]
    reactivated = {
        item["topic"]: item
        for item in get_employee_training(
            database_path,
            reactivated_employee["id"],
            as_of=date(2026, 8, 19),
            include_optional=True,
        )
    }
    assert reactivated["Drive Test"]["completed_date"] == "2016-08-01"
    assert reactivated["Global Harmonized System"]["required"] is False
    assert reactivated["Global Harmonized System"]["requirement_source"] == "manual"


def test_manual_employee_archive_and_restore_preserve_training_history(tmp_path):
    database_path = tmp_path / "docmarshal.db"
    catalog_path = tmp_path / "training.xlsx"
    roster_path = tmp_path / "roster.xlsx"
    _save_training_catalog(catalog_path)
    import_training_catalog(catalog_path, database_path)
    created = create_employee(database_path, {
        "name": "Doe, Jane",
        "hire_date": "2026-01-15",
        "position": "Labor Hand",
    })

    assert created["display_name"] == "Doe, Jane"
    assert created["normalized_name"] == "DOEJANE"
    assert created["employee_source"] == "manual"
    assert created["active"] is True

    _save_roster(roster_path)
    import_employee_roster(roster_path, database_path)
    assert "Doe, Jane" in {item["display_name"] for item in list_employees(database_path)}
    course = {item["topic"]: item for item in list_training_courses(database_path)}["Global Harmonized System"]
    add_training_completion(
        database_path,
        created["id"],
        course["id"],
        {"completed_date": "2026-01-15", "instructor": "Safety"},
        as_of=date(2026, 8, 19),
    )
    set_employee_training_requirement(database_path, created["id"], course["id"], False)

    archived = archive_employee(database_path, created["id"])

    assert archived["active"] is False
    assert "Doe, Jane" not in {item["display_name"] for item in list_employees(database_path)}
    archived_records = list_employees(database_path, include_inactive=True)
    assert {item["display_name"] for item in archived_records} >= {"Doe, Jane", "Reed, Jordan"}
    assert next(item for item in archived_records if item["display_name"] == "Doe, Jane")["active"] is False

    restored = reactivate_employee(database_path, created["id"])
    training = {
        item["topic"]: item
        for item in get_employee_training(database_path, restored["id"], as_of=date(2026, 8, 19), include_optional=True)
    }
    assert restored["active"] is True
    assert training["Global Harmonized System"]["completed_date"] == "2026-01-15"
    assert training["Global Harmonized System"]["required"] is False
    assert training["Global Harmonized System"]["requirement_source"] == "manual"

    with pytest.raises(ValueError, match="already exists"):
        create_employee(database_path, {
            "name": "Doe Jane",
            "hire_date": "2026-01-15",
            "position": "Labor Hand",
        })


def test_manual_employee_starts_without_unverified_completions(tmp_path):
    database_path = tmp_path / "docmarshal.db"
    catalog_path = tmp_path / "training.xlsx"
    _save_training_catalog(catalog_path)
    import_training_catalog(catalog_path, database_path)

    created = create_employee(database_path, {
        "name": "Newhire, Nora",
        "hire_date": "2020-02-03",
        "position": "Labor Hand",
    })

    training = {
        item["topic"]: item
        for item in get_employee_training(
            database_path,
            created["id"],
            as_of=date(2020, 2, 3),
            include_optional=True,
        )
    }
    assert training["Global Harmonized System"]["required"] is True
    assert training["Global Harmonized System"]["status_code"] == "not_started"
    assert training["Electrical Safety/GFCI"]["required"] is True
    assert training["Electrical Safety/GFCI"]["status_code"] == "not_started"
    assert training["Drive Test"]["required"] is False
    assert training["Drive Test"]["completed_date"] is None

    with sqlite3.connect(database_path) as connection:
        defaults = connection.execute(
            """SELECT c.topic, tc.completed_date, tc.source_type, tc.notes
               FROM training_completions tc
               JOIN training_courses c ON c.id = tc.course_id
               WHERE tc.employee_id = ?
               ORDER BY c.topic""",
            (created["id"],),
        ).fetchall()
    assert defaults == []


def test_rejects_unknown_applicability_without_changing_catalog(tmp_path):
    database_path = tmp_path / "docmarshal.db"
    good_catalog = tmp_path / "good.xlsx"
    _save_training_catalog(good_catalog)
    import_training_catalog(good_catalog, database_path)

    invalid = Workbook()
    invalid.active.title = "Tracker"
    internal = invalid.create_sheet("Internal")
    internal.append(["Topic", "Training Frequency", "Job Title Req"])
    internal.append(["Global Harmonized System", "Initially & Every 3 yrs", "Everyone-ish"])
    invalid_path = tmp_path / "invalid-applicability.xlsx"
    invalid.save(invalid_path)

    with pytest.raises(ValueError, match="Unsupported training applicability"):
        import_training_catalog(invalid_path, database_path)
    assert len(list_training_courses(database_path)) == 3


def test_rejects_non_http_course_links_without_changing_catalog(tmp_path):
    database_path = tmp_path / "docmarshal.db"
    good_catalog = tmp_path / "good.xlsx"
    _save_training_catalog(good_catalog)
    import_training_catalog(good_catalog, database_path)

    invalid = Workbook()
    invalid.active.title = "Tracker"
    internal = invalid.create_sheet("Internal")
    internal.append(["Topic", "Training Frequency", "Job Title Req"])
    internal.append(["Global Harmonized System", "Initially & Every 3 yrs", "All"])
    links = invalid.create_sheet("Video Links")
    links.append(["Global Harmonized System", None, "Video", "27min", "file://server/share/course.html"])
    invalid_path = tmp_path / "unsafe-link.xlsx"
    invalid.save(invalid_path)

    with pytest.raises(ValueError, match="http or https"):
        import_training_catalog(invalid_path, database_path)
    assert len(list_training_courses(database_path)) == 3


def test_rejects_credential_bearing_http_course_links(tmp_path):
    database_path = tmp_path / "docmarshal.db"
    invalid = Workbook()
    invalid.active.title = "Tracker"
    internal = invalid.create_sheet("Internal")
    internal.append(["Topic", "Training Frequency", "Job Title Req"])
    internal.append(["Global Harmonized System", "Initially & Every 3 yrs", "All"])
    links = invalid.create_sheet("Video Links")
    links.append(["Global Harmonized System", None, "Video", "27min", "https://user:password@example.com/course"])
    invalid_path = tmp_path / "credential-link.xlsx"
    invalid.save(invalid_path)

    with pytest.raises(ValueError, match="embedded credentials"):
        import_training_catalog(invalid_path, database_path)
    assert list_training_courses(database_path) == []


def test_rejects_xlsx_files_over_the_configured_resource_limit(monkeypatch, tmp_path):
    roster_path = tmp_path / "roster.xlsx"
    database_path = tmp_path / "docmarshal.db"
    _save_roster(roster_path)
    monkeypatch.setattr(training_module, "MAX_XLSX_FILE_BYTES", 1)

    with pytest.raises(ValueError, match="maximum allowed size"):
        import_employee_roster(roster_path, database_path)


def test_rejects_roster_worksheets_over_the_column_limit(monkeypatch, tmp_path):
    roster_path = tmp_path / "wide-roster.xlsx"
    roster = Workbook()
    roster.active.append(["NAME", "HIRE DATE", "Position"])
    roster.active.append(["Reed, Jordan", "04/08/2024", "Safety"])
    roster.active.cell(row=2, column=50, value="unexpected wide data")
    roster.save(roster_path)
    monkeypatch.setattr(training_module, "MAX_ROSTER_COLUMNS", 20)

    with pytest.raises(ValueError, match="column processing limit"):
        import_employee_roster(roster_path, tmp_path / "docmarshal.db")


def test_requirement_override_acquires_write_transaction_before_validation(monkeypatch, tmp_path):
    calls = []

    class Result:
        @staticmethod
        def fetchone():
            return (1,)

    class Connection:
        def execute(self, query, _parameters=()):
            calls.append(" ".join(query.split()))
            return Result()

        def close(self):
            pass

        def commit(self):
            pass

    monkeypatch.setattr(training_module, "_connection", lambda _path: Connection())

    set_employee_training_requirement(tmp_path / "docmarshal.db", 1, 2, True)

    assert calls[0] == "BEGIN IMMEDIATE"


def test_applies_safe_position_rules_and_keeps_ambiguous_rules_manual(tmp_path):
    roster = Workbook()
    roster_sheet = roster.active
    roster_sheet.append(["NAME", "HIRE DATE", "Position"])
    roster_sheet.append(["Operator, Olivia", "01/02/2024", "Plant Operator"])
    roster_sheet.append(["Foreman, Frank", "01/02/2024", "Foreman"])
    roster_sheet.append(["Driver, Dana", "01/02/2024", "CDL Driver"])
    roster_path = tmp_path / "roster.xlsx"
    roster.save(roster_path)

    catalog = Workbook()
    catalog.active.title = "Tracker"
    internal = catalog.create_sheet("Internal")
    internal.append(["Topic", "Training Frequency", "Job Title Req"])
    for topic, rule in (
        ("All Hands", "All"),
        ("Operator Course", "Operators"),
        ("Plant Course", "Plant Only"),
        ("Driver Course", "Drivers"),
        ("CDL Course", "CDL Drivers"),
        ("Supervisor First Aid", "Formen and up"),
        ("OQ Course", "Based on Title"),
        ("Authorized LOTO", "As Needed"),
        ("P66 Course", "Philips 66 only"),
    ):
        internal.append([topic, "Initially", rule])
    catalog_path = tmp_path / "catalog.xlsx"
    catalog.save(catalog_path)

    database_path = tmp_path / "docmarshal.db"
    import_employee_roster(roster_path, database_path)
    import_training_catalog(catalog_path, database_path)
    employees = {item["display_name"]: item for item in list_employees(database_path)}
    courses = {item["topic"]: item for item in list_training_courses(database_path)}

    operator = employees["Operator, Olivia"]
    foreman = employees["Foreman, Frank"]
    driver = employees["Driver, Dana"]
    assert {item["topic"] for item in get_employee_training(database_path, operator["id"])} == {
        "All Hands", "Operator Course", "Plant Course",
    }
    assert {item["topic"] for item in get_employee_training(database_path, foreman["id"])} == {
        "All Hands", "Supervisor First Aid",
    }
    assert {item["topic"] for item in get_employee_training(database_path, driver["id"])} == {
        "All Hands", "CDL Course", "Driver Course",
    }

    optional = {item["topic"]: item for item in get_employee_training(database_path, operator["id"], include_optional=True)}
    assert optional["OQ Course"]["required"] is False
    assert optional["OQ Course"]["requirement_source"] == "manual_only"
    set_employee_training_requirement(database_path, operator["id"], courses["OQ Course"]["id"], True)
    set_employee_training_requirement(database_path, operator["id"], courses["All Hands"]["id"], False)

    required = {item["topic"]: item for item in get_employee_training(database_path, operator["id"])}
    assert set(required) == {"OQ Course", "Operator Course", "Plant Course"}
    assert required["OQ Course"]["requirement_source"] == "manual"


def test_previews_and_idempotently_imports_bounded_historical_completions(tmp_path):
    roster = Workbook()
    roster_sheet = roster.active
    roster_sheet.append(["NAME", "HIRE DATE", "Position"])
    roster_sheet.append(["Reed, Jordan", "04/08/2024", "Office Administrator"])
    roster_sheet.append(["Avery, Riley", "05/12/2025", "Labor Hand"])
    roster_path = tmp_path / "roster.xlsx"
    roster.save(roster_path)

    catalog_path = tmp_path / "catalog.xlsx"
    _save_training_catalog(catalog_path)
    database_path = tmp_path / "docmarshal.db"
    import_employee_roster(roster_path, database_path)
    import_training_catalog(catalog_path, database_path)

    historical = Workbook()
    jordan = historical.active
    jordan.title = "Jordan Reed"
    jordan.append(["Jordan Reed", "ISN#", "Phone Number", "Position"])
    jordan.append(["Hire Date: 4/8/2024", "ISN-1", "202-555-0100", "Safety"])
    jordan.append([])
    jordan.append([None, "Date last completed", "Todays Date", "Due Date"])
    jordan.append(["Global Harmonized System", date(2025, 6, 1)])
    jordan.append(["Elecrical Safety/GFCI", 45789])
    jordan.append(["AOC", date(2025, 4, 1)])
    jordan.append(["Global Harmonized System", date(2027, 1, 1)])
    jordan.cell(row=150, column=1, value="Global Harmonized System")
    jordan.cell(row=150, column=2, value=date(2026, 1, 1))

    riley = historical.create_sheet("Riley Avrey")
    riley.append(["Riley Avrey", "ISN#", "Phone Number", "Position"])
    riley.append(["Hire Date: 5/12/2025", "ISN-2", "202-555-0101", "Labor"])
    riley.append([])
    riley.append([None, "Date last completed", "Todays Date", "Due Date"])
    riley.append(["Electrical Safety/GFCI", date(2024, 5, 12)])
    riley.append(["Global Harmonized System", date(2025, 5, 12)])

    inactive = historical.create_sheet("Former Employee")
    inactive.append(["Former Employee"])
    inactive.append([])
    inactive.append([])
    inactive.append([None, "Date last completed"])
    inactive.append(["Global Harmonized System", date(2025, 5, 12)])
    history_path = tmp_path / "history.xlsx"
    historical.save(history_path)

    aliases = {"RILEYAVREY": "AVERYRILEY"}
    assert preview_training_history(history_path, database_path, as_of=date(2026, 8, 19))["matched_employee_sheets"] == 1
    preview = preview_training_history(history_path, database_path, as_of=date(2026, 8, 19), employee_aliases=aliases)

    assert preview["matched_employee_sheets"] == 2
    assert preview["unmatched_employee_sheets"] == 1
    assert preview["candidate_completions"] == 3
    assert preview["future_date_rows"] == 1
    assert preview["before_hire_date_rows"] == 1
    assert preview["unmatched_topic_counts"] == {"AOC": 1}
    assert all(record["source_row"] < 120 for record in preview["records"])

    original_workbook = history_path.read_bytes()
    changed = load_workbook(history_path)
    changed["Jordan Reed"]["B5"] = date(2026, 6, 1)
    changed.save(history_path)
    changed.close()
    with pytest.raises(ValueError, match="changed since the preview"):
        import_training_history(history_path, database_path, preview=preview, as_of=date(2026, 8, 19))
    history_path.write_bytes(original_workbook)

    with sqlite3.connect(database_path) as connection:
        connection.execute("UPDATE employees SET active = 0 WHERE display_name = 'Reed, Jordan'")
    with pytest.raises(ValueError, match="database changed since the preview"):
        import_training_history(history_path, database_path, preview=preview, as_of=date(2026, 8, 19))
    with sqlite3.connect(database_path) as connection:
        connection.execute("UPDATE employees SET active = 1 WHERE display_name = 'Reed, Jordan'")

    first = import_training_history(history_path, database_path, as_of=date(2026, 8, 19), employee_aliases=aliases)
    second = import_training_history(history_path, database_path, as_of=date(2026, 8, 19), employee_aliases=aliases)

    assert first["added"] == 3
    assert first["already_present"] == 0
    assert second["added"] == 0
    assert second["already_present"] == 3
    with sqlite3.connect(database_path) as connection:
        rows = connection.execute(
            """SELECT e.display_name, c.topic, tc.completed_date, tc.source_type
               FROM training_completions tc
               JOIN employees e ON e.id = tc.employee_id
               JOIN training_courses c ON c.id = tc.course_id
               ORDER BY e.display_name, c.topic"""
        ).fetchall()
    assert rows == [
        ("Avery, Riley", "Global Harmonized System", "2025-05-12", "historical_workbook"),
        ("Reed, Jordan", "Electrical Safety/GFCI", "2025-05-12", "historical_workbook"),
        ("Reed, Jordan", "Global Harmonized System", "2025-06-01", "historical_workbook"),
    ]


def test_historical_competent_person_context_ends_at_refresher_section(tmp_path):
    roster = Workbook()
    roster.active.append(["NAME", "HIRE DATE", "Position"])
    roster.active.append(["Reed, Jordan", "04/08/2024", "Safety"])
    roster_path = tmp_path / "roster.xlsx"
    roster.save(roster_path)

    catalog = Workbook()
    catalog.active.title = "Tracker"
    internal = catalog.create_sheet("Internal")
    internal.append(["Topic", "Training Frequency", "Job Title Req"])
    internal.append(["First Aid", "Initially & Every year", "All"])
    internal.append(["First Aid Certification", "Initially & Every 2 yrs", "All"])
    catalog_path = tmp_path / "catalog.xlsx"
    catalog.save(catalog_path)

    history = Workbook()
    sheet = history.active
    sheet.title = "Jordan Reed"
    sheet.append(["Jordan Reed"])
    sheet.append([])
    sheet.append([])
    sheet.append([None, "Date last completed"])
    sheet.append(["Competent Person Training"])
    sheet.append(["First Aid", date(2025, 1, 1)])
    sheet.append(["Refresher Training"])
    sheet.append(["First Aid", date(2025, 2, 1)])
    history_path = tmp_path / "history.xlsx"
    history.save(history_path)

    database_path = tmp_path / "docmarshal.db"
    import_employee_roster(roster_path, database_path)
    import_training_catalog(catalog_path, database_path)
    preview = preview_training_history(history_path, database_path, as_of=date(2026, 8, 19))

    assert [(record["topic"], record["completed_date"]) for record in preview["records"]] == [
        ("First Aid", "2025-02-01"),
        ("First Aid Certification", "2025-01-01"),
    ]
