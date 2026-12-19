from __future__ import annotations

from collections import Counter
from contextlib import closing
import calendar
from datetime import date, datetime, timedelta, timezone
import hashlib
from io import BytesIO
import os
from pathlib import Path
import re
import sqlite3
import tempfile
from urllib.parse import urlparse
from zipfile import BadZipFile, ZipFile

from openpyxl import load_workbook, Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils.datetime import from_excel


TRAINING_SCHEMA = """
CREATE TABLE IF NOT EXISTS employees (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    display_name TEXT NOT NULL,
    normalized_name TEXT NOT NULL UNIQUE,
    hire_date TEXT NOT NULL,
    position TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0, 1)),
    employee_source TEXT NOT NULL DEFAULT 'roster',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_employees_active ON employees(active, display_name);

CREATE TABLE IF NOT EXISTS training_courses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    topic TEXT NOT NULL,
    normalized_topic TEXT NOT NULL UNIQUE,
    frequency_months INTEGER,
    frequency_label TEXT NOT NULL,
    applicability TEXT NOT NULL,
    media_type TEXT NOT NULL DEFAULT '',
    duration TEXT NOT NULL DEFAULT '',
    course_url TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0, 1))
);

CREATE TABLE IF NOT EXISTS training_completions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id INTEGER NOT NULL REFERENCES employees(id) ON DELETE RESTRICT,
    course_id INTEGER NOT NULL REFERENCES training_courses(id) ON DELETE RESTRICT,
    completed_date TEXT NOT NULL,
    instructor TEXT NOT NULL DEFAULT '',
    location TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    source_type TEXT NOT NULL DEFAULT 'manual',
    source_ref TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_training_completions_employee_course
    ON training_completions(employee_id, course_id, completed_date DESC, id DESC);

CREATE TABLE IF NOT EXISTS employee_training_requirements (
    employee_id INTEGER NOT NULL REFERENCES employees(id) ON DELETE RESTRICT,
    course_id INTEGER NOT NULL REFERENCES training_courses(id) ON DELETE RESTRICT,
    required INTEGER NOT NULL CHECK(required IN (0, 1)),
    updated_at TEXT NOT NULL,
    PRIMARY KEY (employee_id, course_id)
);
"""

HISTORY_MAX_ROWS = 120
MAX_XLSX_FILE_BYTES = 64 * 1024 * 1024
MAX_XLSX_MEMBERS = 2_000
MAX_XLSX_UNCOMPRESSED_BYTES = 256 * 1024 * 1024
MAX_XLSX_MEMBER_BYTES = 160 * 1024 * 1024
MAX_XLSX_COMPRESSION_RATIO = 100
MAX_XLSX_SHEETS = 500
MAX_ROSTER_ROWS = 5_000
MAX_CATALOG_ROWS = 1_000
MAX_CATALOG_DETAIL_ROWS = 2_000
MAX_ROSTER_COLUMNS = 20
MAX_CATALOG_COLUMNS = 20
MAX_CELL_CHARS = 2_000
MAX_GAP_REPORT_ROWS = 1_048_575
HISTORY_IGNORED_SHEETS = {
    "Instruction", "Template", "Template 2.0", "Sheet1", "Sheet2", "Sheet3", "Sheet5",
}
HISTORICAL_TOPIC_ALIASES = {
    "ACCINCREPORT": "Accident/Incident Reporting",
    "ACCIDENTINCIDENTREPORT": "Accident/Incident Reporting",
    "ACCIDENTANDINCIDENTREPORTING": "Accident/Incident Reporting",
    "ASBESTOSSAFETY": "Asbestos",
    "ASBESTOSSAFETYTRAINING": "Asbestos",
    "BBP": "Bloodborne Pathogens",
    "BBLOODBORNEPATHOGENS": "Bloodborne Pathogens",
    "BLOODBORNPATHOGENS": "Bloodborne Pathogens",
    "DEFENSIVEDRIVING": "Defensive/Distracted Driving",
    "DISCIPLINEPROGRAM": "Discipline Programs",
    "ELECSAFETYGFCI": "Electrical Safety/GFCI",
    "ELECTRICSAFETYGFCI": "Electrical Safety/GFCI",
    "ELECTRICITYSAFETYGFCI": "Electrical Safety/GFCI",
    "EMERACTPLAN": "Emergency Action Plan",
    "EMERGENCYACTPLAN": "Emergency Action Plan",
    "EMERGENCYACTIUONPLAN": "Emergency Action Plan",
    "FIRSTAIDAWARENESS": "First Aid",
    "FIRSTAIDEAWARENESS": "First Aid",
    "FORKLIFT": "Forklift Safety",
    "FORKLIFTAWARENESS": "Forklift Safety",
    "FORLKIFTCERTIFICATION": "Forklift Certification",
    "GHS": "Global Harmonized System",
    "GLOBALHARMONIZATIONSYSTEM": "Global Harmonized System",
    "HAZWOPER": "HAZWOPER (Plant only)",
    "HEATILLNESS": "Heat Illness/ Cold Illness",
    "HEATILLNESSANDCOLDILLNESS": "Heat Illness/ Cold Illness",
    "HEATILLNESSCOLDNESS": "Heat Illness/ Cold Illness",
    "HOTANDCOLDILLNESS": "Heat Illness/ Cold Illness",
    "LOADSECUREMENT": "Load Securement and SAFER",
    "LOCKOUTTAGFOUT": "Lockout Tagout",
    "LOTO": "Lockout Tagout",
    "MANLIFT": "Manlift Safety",
    "MANLIFTAWARENESS": "Manlift Safety",
    "AERIALLIFTCERTIFICATION": "Manlift Certification",
    "PERSONALPERSONALEQUIPMENT": "Personal Protective Equipment",
    "PERSONALPROTECTIONEQUIPMENT": "Personal Protective Equipment",
    "PPE": "Personal Protective Equipment",
    "PSM": "Process Safety Management",
    "RESPIRATORYCRYSTALLINESILICA": "Respirable Crystalline Silica",
    "RESPIRATORYPROTECTION": "Respiratory",
    "SPOTTER": "Spotter Safety",
    "SPOTTERTRAINING": "Spotter Safety",
    "STOPWORKAUTHORITY": "Stop Work Permit",
    "SWP": "Stop Work Permit",
}

SUPPORTED_APPLICABILITY = {
    "all": "All",
    "operators": "Operators",
    "formen and up": "Formen and up",
    "foremen and up": "Formen and up",
    "drivers": "Drivers",
    "cdl drivers": "CDL Drivers",
    "plant only": "Plant Only",
    "based on title": "Based on Title",
    "as needed": "As Needed",
    "philips 66 only": "Philips 66 only",
    "phillips 66 only": "Philips 66 only",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _text(value: object) -> str:
    return str(value or "").strip()


def _bounded_text(value: object, label: str, *, maximum: int = MAX_CELL_CHARS) -> str:
    text = _text(value)
    if len(text) > maximum:
        raise ValueError(f"{label} exceeds the {maximum}-character limit.")
    return text


def _xlsx_safe_text(value: object) -> str:
    text = "" if value is None else str(value)
    if text and (text[0] in "=+-@" or ord(text[0]) < 32 or ord(text[0]) == 127):
        return "'" + text
    return text


def _load_xlsx_snapshot(path: str | Path, *, data_only: bool = True):
    source = Path(path)
    try:
        file_size = source.stat().st_size
    except OSError as error:
        raise ValueError(f"Workbook cannot be read: {source}") from error
    if file_size > MAX_XLSX_FILE_BYTES:
        raise ValueError(
            f"Workbook exceeds the maximum allowed size of {MAX_XLSX_FILE_BYTES // (1024 * 1024)} MB."
        )
    try:
        data = source.read_bytes()
    except OSError as error:
        raise ValueError(f"Workbook cannot be read: {source}") from error
    if len(data) > MAX_XLSX_FILE_BYTES:
        raise ValueError(
            f"Workbook exceeds the maximum allowed size of {MAX_XLSX_FILE_BYTES // (1024 * 1024)} MB."
        )
    try:
        with ZipFile(BytesIO(data)) as archive:
            members = archive.infolist()
            if len(members) > MAX_XLSX_MEMBERS:
                raise ValueError("Workbook archive contains too many files.")
            uncompressed_total = 0
            for member in members:
                if member.flag_bits & 0x1:
                    raise ValueError("Encrypted workbook archives are not supported.")
                if member.file_size > MAX_XLSX_MEMBER_BYTES:
                    raise ValueError("Workbook contains an oversized internal file.")
                if (
                    member.file_size > 1024 * 1024
                    and member.file_size / max(member.compress_size, 1) > MAX_XLSX_COMPRESSION_RATIO
                ):
                    raise ValueError("Workbook contains a suspiciously compressed internal file.")
                uncompressed_total += member.file_size
                if uncompressed_total > MAX_XLSX_UNCOMPRESSED_BYTES:
                    raise ValueError("Workbook expands beyond the safe processing limit.")
    except BadZipFile as error:
        raise ValueError("The selected file is not a valid XLSX workbook.") from error
    buffer = BytesIO(data)
    workbook = load_workbook(buffer, read_only=True, data_only=data_only)
    if len(workbook.sheetnames) > MAX_XLSX_SHEETS:
        workbook.close()
        raise ValueError("Workbook contains too many worksheets.")
    workbook._docmarshal_source_buffer = buffer
    return workbook, hashlib.sha256(data).hexdigest()


def _normalized_name(value: object) -> str:
    return re.sub(r"[^A-Z0-9]+", "", _text(value).upper())


def _normalized_topic(value: object) -> str:
    normalized = re.sub(r"[^A-Z0-9]+", "", _text(value).upper())
    aliases = {
        "ELECRICALSAFETYGFCI": "ELECTRICALSAFETYGFCI",
    }
    return aliases.get(normalized, normalized)


def _connection(database_path: str | Path) -> sqlite3.Connection:
    path = Path(database_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=30)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.executescript(TRAINING_SCHEMA)
    employee_columns = {
        row[1] for row in connection.execute("PRAGMA table_info(employees)")
    }
    if "employee_source" not in employee_columns:
        connection.execute(
            "ALTER TABLE employees ADD COLUMN employee_source TEXT NOT NULL DEFAULT 'roster'"
        )
    if "roster_id" not in employee_columns:
        connection.execute("ALTER TABLE employees ADD COLUMN roster_id TEXT COLLATE NOCASE")
    connection.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_employee_roster_id ON employees(roster_id)")
    completion_columns = {
        row[1] for row in connection.execute("PRAGMA table_info(training_completions)")
    }
    if "source_type" not in completion_columns:
        connection.execute(
            "ALTER TABLE training_completions ADD COLUMN source_type TEXT NOT NULL DEFAULT 'manual'"
        )
    if "source_ref" not in completion_columns:
        connection.execute(
            "ALTER TABLE training_completions ADD COLUMN source_ref TEXT NOT NULL DEFAULT ''"
        )
    return connection


def ensure_training_schema(database_path: str | Path) -> None:
    with closing(_connection(database_path)) as connection:
        connection.commit()


def _iso_date(value: object) -> str:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = _text(value)
    for pattern in ("%m/%d/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, pattern).date().isoformat()
        except ValueError:
            continue
    raise ValueError(f"Invalid date {text!r}; expected MM/DD/YYYY or YYYY-MM-DD.")


def _sheet_with_headers(workbook, required_headers: set[str], *, max_columns: int):
    for sheet in workbook.worksheets:
        first_row = next(
            sheet.iter_rows(min_row=1, max_row=1, max_col=max_columns, values_only=True),
            (),
        )
        headers = {_bounded_text(value, "Workbook header", maximum=100).upper() for value in first_row}
        if required_headers <= headers:
            if sheet.max_column > max_columns:
                raise ValueError(f"Workbook sheet exceeds the {max_columns}-column processing limit.")
            return sheet
    raise ValueError(f"Workbook is missing required columns: {', '.join(sorted(required_headers))}.")


def import_employee_roster(workbook_path: str | Path, database_path: str | Path, *, confirm=None) -> dict[str, int] | None:
    workbook, _workbook_sha256 = _load_xlsx_snapshot(workbook_path)
    try:
        sheet = _sheet_with_headers(
            workbook,
            {"NAME", "HIRE DATE", "POSITION"},
            max_columns=MAX_ROSTER_COLUMNS,
        )
        if sheet.max_row > MAX_ROSTER_ROWS:
            raise ValueError(f"Employee roster exceeds the {MAX_ROSTER_ROWS}-row processing limit.")
        header_values = next(
            sheet.iter_rows(
                min_row=1,
                max_row=1,
                max_col=MAX_ROSTER_COLUMNS,
                values_only=True,
            )
        )
        headers = [_bounded_text(value, "Roster header", maximum=100).upper() for value in header_values]
        parsed = []
        roster_ids = set()
        seen: set[str] = set()
        for values in sheet.iter_rows(
            min_row=2,
            max_row=MAX_ROSTER_ROWS,
            max_col=MAX_ROSTER_COLUMNS,
            values_only=True,
        ):
            record = dict(zip(headers, values))
            name = _bounded_text(record.get("NAME"), "Employee name", maximum=200)
            if not name or name.casefold() == "report totals:":
                continue
            normalized_name = _normalized_name(name)
            if not normalized_name or normalized_name in seen:
                raise ValueError(f"Employee roster contains a duplicate or invalid name: {name!r}.")
            seen.add(normalized_name)
            position = _bounded_text(record.get("POSITION"), "Employee position", maximum=200)
            roster_id = _bounded_text(record.get("EMPLOYEE ID") or record.get("STAFF ID"), "Employee ID", maximum=100) or None
            if roster_id:
                if roster_id.casefold() in roster_ids:
                    raise ValueError(f"Duplicate employee ID {roster_id} in roster.")
                roster_ids.add(roster_id.casefold())
            parsed.append((name, normalized_name, _iso_date(record.get("HIRE DATE")), position, roster_id))
    finally:
        workbook.close()

    if not parsed:
        raise ValueError("Employee roster does not contain any employee records.")
    counts = {"inserted": 0, "updated": 0, "unchanged": 0, "deactivated": 0}
    timestamp = _now()
    with closing(_connection(database_path)) as connection:
        connection.execute("BEGIN IMMEDIATE")
        changes = []
        matched_ids = set()
        for name, normalized_name, hire_date, position, roster_id in parsed:
            matches = connection.execute(
                "SELECT * FROM employees WHERE normalized_name = ? OR roster_id = ?",
                (normalized_name, roster_id),
            ).fetchall()
            if len(matches) > 1:
                raise ValueError(f"Employee ID and name refer to different records for {name}.")
            if not matches:
                connection.execute(
                    """INSERT INTO employees
                       (display_name, normalized_name, hire_date, position, active, employee_source, created_at, updated_at, roster_id)
                       VALUES (?, ?, ?, ?, 1, 'roster', ?, ?, ?)""",
                    (name, normalized_name, hire_date, position, timestamp, timestamp, roster_id),
                )
                counts["inserted"] += 1
                continue
            current = matches[0]
            if current["id"] in matched_ids:
                raise ValueError(f"Two rows match the same employee, {name}.")
            matched_ids.add(current["id"])
            stored_id = current["roster_id"]
            if stored_id and roster_id and stored_id.casefold() != roster_id.casefold():
                raise ValueError(f"Conflicting employee ID for {name}. Check the roster before importing.")
            identifier = stored_id or roster_id
            if (current["display_name"], current["hire_date"], current["position"], current["active"],
                current["employee_source"], stored_id) == (name, hire_date, position, 1, "roster", identifier):
                counts["unchanged"] += 1
                continue
            if current["display_name"] != name:
                changes.append(f"Rename · {current['display_name']} → {name}")
            if current["hire_date"] != hire_date or not current["active"]:
                changes.append(f"{name} · hire date {current['hire_date']} → {hire_date}")
            connection.execute(
                """UPDATE employees SET display_name = ?, normalized_name = ?, hire_date = ?, position = ?,
                   active = 1, employee_source = 'roster', updated_at = ?, roster_id = ? WHERE id = ?""",
                (name, normalized_name, hire_date, position, timestamp, identifier, current["id"]),
            )
            counts["updated"] += 1
        placeholders = ", ".join("?" for _ in seen)
        if confirm:
            removed = connection.execute(
                f"SELECT display_name FROM employees WHERE active=1 AND employee_source='roster' AND normalized_name NOT IN ({placeholders})",
                tuple(sorted(seen)),
            )
            changes.extend(f"Deactivate · {row[0]}" for row in removed)
        cursor = connection.execute(
            f"""UPDATE employees SET active = 0, updated_at = ?
                WHERE active = 1 AND employee_source = 'roster'
                AND normalized_name NOT IN ({placeholders})""",
            (timestamp, *sorted(seen)),
        )
        counts["deactivated"] = cursor.rowcount
        if confirm and not confirm(counts, changes):
            connection.rollback()
            return None
        connection.commit()
    return counts


def _frequency_months(label: object) -> int | None:
    text = _text(label).casefold()
    if "every year" in text:
        return 12
    match = re.search(r"every\s+(\d+)\s+yr", text)
    if match:
        return int(match.group(1)) * 12
    if text == "initially":
        return None
    raise ValueError(f"Unsupported training frequency: {_text(label)!r}.")


def _validated_applicability(value: object) -> str:
    text = _text(value)
    canonical = SUPPORTED_APPLICABILITY.get(text.casefold())
    if canonical is None:
        raise ValueError(f"Unsupported training applicability: {text or '(blank)'!r}.")
    return canonical


def validate_course_url(value: object) -> str:
    text = _text(value)
    if not text:
        return ""
    if any(ord(character) < 32 or ord(character) == 127 for character in text):
        raise ValueError("Training course links cannot contain control characters.")
    parsed = urlparse(text)
    if parsed.scheme.casefold() not in {"http", "https"} or not parsed.hostname:
        raise ValueError("Training course links must use a complete http or https URL.")
    if parsed.username or parsed.password:
        raise ValueError("Training course links cannot contain embedded credentials.")
    return text


def _course_details(sheet, *, topic_column: int, media_column: int, duration_column: int, url_column: int | None = None) -> dict[str, dict[str, str]]:
    if sheet.max_row > MAX_CATALOG_DETAIL_ROWS:
        raise ValueError(f"Training detail sheet exceeds the {MAX_CATALOG_DETAIL_ROWS}-row processing limit.")
    if sheet.max_column > MAX_CATALOG_COLUMNS:
        raise ValueError(f"Training detail sheet exceeds the {MAX_CATALOG_COLUMNS}-column processing limit.")
    details: dict[str, dict[str, str]] = {}
    for row in sheet.iter_rows(
        max_row=MAX_CATALOG_DETAIL_ROWS,
        max_col=MAX_CATALOG_COLUMNS,
        values_only=True,
    ):
        topic = _bounded_text(row[topic_column] if len(row) > topic_column else None, "Training topic", maximum=300)
        key = _normalized_topic(topic)
        if not key or topic.casefold() == "topic":
            continue
        item = {
            "media_type": _bounded_text(row[media_column] if len(row) > media_column else None, "Training media", maximum=100),
            "duration": _bounded_text(row[duration_column] if len(row) > duration_column else None, "Training duration", maximum=100),
            "course_url": _bounded_text(
                row[url_column] if url_column is not None and len(row) > url_column else None,
                "Training course URL",
                maximum=2_000,
            ),
        }
        details[key] = item
    return details


def import_training_catalog(workbook_path: str | Path, database_path: str | Path, *, confirm=None) -> dict[str, int] | None:
    workbook, _workbook_sha256 = _load_xlsx_snapshot(workbook_path)
    try:
        if "Internal" not in workbook.sheetnames:
            raise ValueError("Training workbook is missing the Internal sheet.")
        internal = workbook["Internal"]
        if internal.max_row > MAX_CATALOG_ROWS:
            raise ValueError(f"Training catalog exceeds the {MAX_CATALOG_ROWS}-row processing limit.")
        if internal.max_column > MAX_CATALOG_COLUMNS:
            raise ValueError(f"Training catalog exceeds the {MAX_CATALOG_COLUMNS}-column processing limit.")
        tracker_details = _course_details(workbook["Tracker"], topic_column=1, media_column=7, duration_column=8) if "Tracker" in workbook.sheetnames else {}
        link_details = _course_details(workbook["Video Links"], topic_column=0, media_column=2, duration_column=3, url_column=4) if "Video Links" in workbook.sheetnames else {}
        parsed = []
        seen: set[str] = set()
        for row in internal.iter_rows(
            min_row=2,
            max_row=MAX_CATALOG_ROWS,
            max_col=MAX_CATALOG_COLUMNS,
            values_only=True,
        ):
            topic = _bounded_text(row[0] if row else None, "Training topic", maximum=300)
            if not topic:
                continue
            key = _normalized_topic(topic)
            if not key or key in seen:
                raise ValueError(f"Training catalog contains a duplicate or invalid topic: {topic!r}.")
            seen.add(key)
            frequency_label = _text(row[1] if len(row) > 1 else None)
            applicability = _validated_applicability(row[2] if len(row) > 2 else None)
            media = {**tracker_details.get(key, {}), **{k: v for k, v in link_details.get(key, {}).items() if v}}
            parsed.append({
                "topic": topic,
                "normalized_topic": key,
                "frequency_months": _frequency_months(frequency_label),
                "frequency_label": frequency_label,
                "applicability": applicability,
                "media_type": media.get("media_type", ""),
                "duration": media.get("duration", ""),
                "course_url": validate_course_url(media.get("course_url", "")),
                "active": 1,
            })
    finally:
        workbook.close()

    if not parsed:
        raise ValueError("Training workbook Internal sheet does not contain any course records.")
    counts = {"inserted": 0, "updated": 0, "unchanged": 0, "deactivated": 0}
    fields = ("topic", "frequency_months", "frequency_label", "applicability", "media_type", "duration", "course_url", "active")
    with closing(_connection(database_path)) as connection:
        connection.execute("BEGIN IMMEDIATE")
        for course in parsed:
            current = connection.execute(
                "SELECT * FROM training_courses WHERE normalized_topic = ?",
                (course["normalized_topic"],),
            ).fetchone()
            if current is None:
                columns = tuple(course)
                connection.execute(
                    f"INSERT INTO training_courses ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})",
                    tuple(course[column] for column in columns),
                )
                counts["inserted"] += 1
            elif all(current[field] == course[field] for field in fields):
                counts["unchanged"] += 1
            else:
                connection.execute(
                    f"UPDATE training_courses SET {', '.join(f'{field} = ?' for field in fields)} WHERE normalized_topic = ?",
                    (*[course[field] for field in fields], course["normalized_topic"]),
                )
                counts["updated"] += 1
        placeholders = ", ".join("?" for _ in seen)
        changes = []
        if confirm:
            removed = connection.execute(
                f"SELECT topic FROM training_courses WHERE active=1 AND normalized_topic NOT IN ({placeholders})",
                tuple(sorted(seen)),
            )
            changes.extend(f"Deactivate · {row[0]}" for row in removed)
        cursor = connection.execute(
            f"UPDATE training_courses SET active = 0 WHERE active = 1 AND normalized_topic NOT IN ({placeholders})",
            tuple(sorted(seen)),
        )
        counts["deactivated"] = cursor.rowcount
        if confirm and not confirm(counts, changes):
            connection.rollback()
            return None
        connection.commit()
    return counts


def _employee_record(row: sqlite3.Row) -> dict:
    record = dict(row)
    record["active"] = bool(record["active"])
    return record


def _get_employee(connection: sqlite3.Connection, employee_id: int) -> dict:
    row = connection.execute("SELECT * FROM employees WHERE id = ?", (employee_id,)).fetchone()
    if row is None:
        raise ValueError("The selected employee no longer exists.")
    return _employee_record(row)


def create_employee(database_path: str | Path, values: dict) -> dict:
    name = _bounded_text(values.get("name", values.get("display_name")), "Employee name", maximum=200)
    normalized_name = _normalized_name(name)
    if not normalized_name:
        raise ValueError("Employee name must contain letters or numbers.")
    hire_date = _iso_date(values.get("hire_date"))
    position = _bounded_text(values.get("position"), "Employee position", maximum=200)
    if not position:
        raise ValueError("Employee position is required.")
    timestamp = _now()
    with closing(_connection(database_path)) as connection:
        connection.execute("BEGIN IMMEDIATE")
        if connection.execute(
            "SELECT 1 FROM employees WHERE normalized_name = ?",
            (normalized_name,),
        ).fetchone():
            raise ValueError("That employee already exists; restore the archived record if necessary.")
        cursor = connection.execute(
            """INSERT INTO employees
               (display_name, normalized_name, hire_date, position, active, employee_source, created_at, updated_at)
               VALUES (?, ?, ?, ?, 1, 'manual', ?, ?)""",
            (name, normalized_name, hire_date, position, timestamp, timestamp),
        )
        employee_id = cursor.lastrowid
        connection.commit()
        return _get_employee(connection, employee_id)


def archive_employee(database_path: str | Path, employee_id: int) -> dict:
    with closing(_connection(database_path)) as connection:
        connection.execute("BEGIN IMMEDIATE")
        current = _get_employee(connection, employee_id)
        if not current["active"]:
            raise ValueError("The selected employee is already archived.")
        connection.execute(
            "UPDATE employees SET active = 0, updated_at = ? WHERE id = ?",
            (_now(), employee_id),
        )
        connection.commit()
        return _get_employee(connection, employee_id)


def reactivate_employee(database_path: str | Path, employee_id: int) -> dict:
    with closing(_connection(database_path)) as connection:
        connection.execute("BEGIN IMMEDIATE")
        current = _get_employee(connection, employee_id)
        if current["active"]:
            raise ValueError("The selected employee is already active.")
        connection.execute(
            "UPDATE employees SET active = 1, updated_at = ? WHERE id = ?",
            (_now(), employee_id),
        )
        connection.commit()
        return _get_employee(connection, employee_id)


def list_employees(
    database_path: str | Path,
    search: object = "",
    *,
    include_inactive: bool = False,
) -> list[dict]:
    query = _text(search).casefold()
    with closing(_connection(database_path)) as connection:
        sql = "SELECT * FROM employees" if include_inactive else "SELECT * FROM employees WHERE active = 1"
        rows = connection.execute(sql).fetchall()
    records = [_employee_record(row) for row in rows]
    if query:
        records = [record for record in records if query in f"{record['display_name']} {record['position']}".casefold()]
    return sorted(records, key=lambda record: record["display_name"].casefold())


def list_training_courses(database_path: str | Path) -> list[dict]:
    with closing(_connection(database_path)) as connection:
        rows = connection.execute("SELECT * FROM training_courses WHERE active = 1 ORDER BY topic COLLATE NOCASE").fetchall()
    records = [dict(row) for row in rows]
    for record in records:
        record["active"] = bool(record["active"])
    return records


def _is_required_for_position(applicability: object, position: object) -> bool:
    rule = _text(applicability).casefold()
    job = _text(position).casefold()
    if rule == "all":
        return True
    if rule == "drivers":
        return "driver" in job
    if rule == "cdl drivers":
        return bool(re.search(r"\bcdl\b", job) and "driver" in job and not re.search(r"\bnon[\s-]*cdl\b", job))
    if rule == "operators":
        return "operator" in job
    if rule == "plant only":
        return "plant" in job
    if rule in {"formen and up", "foremen and up"}:
        return any(
            title in job
            for title in ("foreman", "superintendent", "supervisor", "manager", "president", "vice president", "boss")
        )
    return False


def _requirement_source(applicability: object, automatic: bool, override: int | None) -> str:
    if override is not None:
        return "manual"
    if automatic:
        return "position_rule"
    if _text(applicability).casefold() in {"based on title", "as needed", "philips 66 only", "phillips 66 only"}:
        return "manual_only"
    return "not_applicable"


def _add_months(value: date, months: int) -> date:
    month_index = value.month - 1 + months
    year = value.year + month_index // 12
    month = month_index % 12 + 1
    day = min(value.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def _status(completed_date: str | None, frequency_months: int | None, as_of: date) -> dict[str, str | None]:
    if not completed_date:
        return {"status_code": "not_started", "status_label": "Not Started", "due_date": None}
    completed = date.fromisoformat(completed_date)
    if frequency_months is None:
        return {"status_code": "current", "status_label": "Current", "due_date": None}
    due = _add_months(completed, frequency_months)
    if due < as_of:
        code, label = "expired", "Expired"
    elif due <= as_of + timedelta(days=30):
        code, label = "due_soon", "Due Soon"
    else:
        code, label = "current", "Current"
    return {"status_code": code, "status_label": label, "due_date": due.isoformat()}


def _completion_values(values: dict, *, as_of: date | None = None) -> dict[str, str]:
    completed_date = _iso_date(values.get("completed_date"))
    today = as_of or date.today()
    if date.fromisoformat(completed_date) > today:
        raise ValueError("Training completion date cannot be in the future.")
    instructor = _bounded_text(values.get("instructor"), "Instructor", maximum=200)
    if not instructor:
        raise ValueError("Instructor is required.")
    return {
        "completed_date": completed_date,
        "instructor": instructor,
        "location": _bounded_text(values.get("location"), "Training location", maximum=200),
        "notes": _bounded_text(values.get("notes"), "Training notes", maximum=2_000),
    }


def add_training_completion(
    database_path: str | Path,
    employee_id: int,
    course_id: int,
    values: dict,
    *,
    as_of: date | None = None,
) -> dict:
    completion = _completion_values(values, as_of=as_of)
    completed = date.fromisoformat(completion["completed_date"])
    with closing(_connection(database_path)) as connection:
        connection.execute("BEGIN IMMEDIATE")
        employee = connection.execute(
            "SELECT hire_date FROM employees WHERE id = ? AND active = 1",
            (employee_id,),
        ).fetchone()
        if employee is None:
            raise ValueError("The selected employee no longer exists.")
        if completed < date.fromisoformat(employee["hire_date"]):
            raise ValueError("Training completion date cannot be before the employee's hire date.")
        if connection.execute("SELECT 1 FROM training_courses WHERE id = ? AND active = 1", (course_id,)).fetchone() is None:
            raise ValueError("The selected training course no longer exists.")
        cursor = connection.execute(
            """INSERT INTO training_completions
               (employee_id, course_id, completed_date, instructor, location, notes, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                employee_id,
                course_id,
                completion["completed_date"],
                completion["instructor"],
                completion["location"],
                completion["notes"],
                _now(),
            ),
        )
        connection.commit()
        completion_id = cursor.lastrowid
    return {"id": completion_id, "employee_id": employee_id, "course_id": course_id, **completion}


def _source_fingerprint(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def record_training_document(
    database_path: str | Path,
    *,
    employee_ids: list[int] | tuple[int, ...],
    course_ids: list[int] | tuple[int, ...],
    values: dict,
    source_path: str | Path,
    expected_sha256: str | None = None,
    expected_size: int | None = None,
    incoming_folder: str | Path | None = None,
    approved_folder: str | Path | None = None,
    as_of: date | None = None,
) -> dict:
    employees = tuple(dict.fromkeys(int(value) for value in employee_ids))
    courses = tuple(dict.fromkeys(int(value) for value in course_ids))
    if not courses:
        raise ValueError("Select at least one training topic.")
    if not employees:
        raise ValueError("Select at least one employee who attended.")

    source = Path(source_path)
    if not source.is_file() or source.suffix.casefold() != ".pdf":
        raise ValueError("The selected training source PDF is unavailable.")
    if incoming_folder is not None and source.resolve().parent != Path(incoming_folder).resolve():
        raise ValueError("The training source PDF is not directly inside the configured Incoming folder.")
    if not expected_sha256 or expected_size is None:
        raise ValueError("Training approval requires a verified review fingerprint. Refresh Incoming first.")
    if approved_folder is not None:
        if incoming_folder is None:
            raise ValueError("Training approval requires the Incoming folder.")
        if Path(approved_folder).resolve() == Path(incoming_folder).resolve():
            raise ValueError("Incoming and Approved must be different folders.")
    actual_sha256, actual_size = _source_fingerprint(source)
    if (
        (expected_sha256 is not None and actual_sha256 != expected_sha256)
        or (expected_size is not None and actual_size != expected_size)
    ):
        raise ValueError("The training document fingerprint changed since review; scan it again.")

    completion = _completion_values(values, as_of=as_of)
    completed = date.fromisoformat(completion["completed_date"])
    archive: Path | None = None
    if approved_folder is not None:
        approved_root = Path(approved_folder)
        approved_root.mkdir(parents=True, exist_ok=True)
        archive = approved_root / source.name
        sequence = 2
        while archive.exists():
            archive = approved_root / f"{source.stem}_{sequence}{source.suffix}"
            sequence += 1
    source_ref_path = archive.resolve() if archive is not None else source.resolve()
    source_ref = f"{source_ref_path}|sha256:{actual_sha256}"
    timestamp = _now()
    source_moved = False
    with closing(_connection(database_path)) as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            employee_rows = connection.execute(
                f"""SELECT id, display_name, hire_date
                    FROM employees
                    WHERE active = 1 AND id IN ({', '.join('?' for _ in employees)})
                    ORDER BY display_name COLLATE NOCASE""",
                employees,
            ).fetchall()
            if len(employee_rows) != len(employees):
                raise ValueError("A selected employee no longer exists or is archived.")
            invalid_attendees = [
                row for row in employee_rows
                if completed < date.fromisoformat(row["hire_date"])
            ]
            if invalid_attendees:
                plural = len(invalid_attendees) != 1
                heading = (
                    "these attendees' hire dates"
                    if plural else "this attendee's hire date"
                )
                attendee_lines = "\n".join(
                    f"• {row['display_name']} — hired "
                    f"{date.fromisoformat(row['hire_date']).strftime('%m/%d/%Y')}"
                    for row in invalid_attendees
                )
                action = (
                    "Uncheck these attendees"
                    if plural else "Uncheck this attendee"
                )
                raise ValueError(
                    f"Training completion date {completed.strftime('%m/%d/%Y')} is before {heading}:\n"
                    f"{attendee_lines}\n\n"
                    f"{action} or correct the training completion date."
                )
            course_count = connection.execute(
                f"SELECT COUNT(*) FROM training_courses WHERE active = 1 AND id IN ({', '.join('?' for _ in courses)})",
                courses,
            ).fetchone()[0]
            if course_count != len(courses):
                raise ValueError("A selected training topic no longer exists or is inactive.")
            if connection.execute(
                "SELECT 1 FROM training_completions WHERE source_type = 'training_document' "
                "AND source_ref LIKE ? LIMIT 1", ("%|sha256:" + actual_sha256,),
            ).fetchone():
                raise ValueError("This attendance PDF was already recorded. Check training history.")
            for employee_id in employees:
                for course_id in courses:
                    connection.execute(
                        """INSERT INTO training_completions
                           (employee_id, course_id, completed_date, instructor, location, notes,
                            source_type, source_ref, created_at)
                           VALUES (?, ?, ?, ?, ?, ?, 'training_document', ?, ?)""",
                        (
                            employee_id,
                            course_id,
                            completion["completed_date"],
                            completion["instructor"],
                            completion["location"],
                            completion["notes"],
                            source_ref,
                            timestamp,
                        ),
                    )
            if archive is not None:
                source.rename(archive)
                source_moved = True
                if _source_fingerprint(archive) != (actual_sha256, actual_size):
                    raise ValueError("The approved training document archive failed fingerprint verification.")
            connection.commit()
        except Exception:
            connection.rollback()
            if source_moved and archive is not None and archive.exists() and not source.exists():
                archive.rename(source)
            raise
    return {
        "employee_count": len(employees),
        "course_count": len(courses),
        "completions_added": len(employees) * len(courses),
        "source_ref": source_ref,
        "approved_archived_file": str(archive) if archive is not None else None,
        **completion,
    }


def get_employee_training(
    database_path: str | Path,
    employee_id: int,
    *,
    as_of: date | None = None,
    include_optional: bool = False,
) -> list[dict]:
    effective_date = as_of or date.today()
    with closing(_connection(database_path)) as connection:
        employee = connection.execute(
            "SELECT id, display_name, position, active, hire_date FROM employees WHERE id = ?",
            (employee_id,),
        ).fetchone()
        if employee is None:
            raise ValueError("The selected employee no longer exists.")
        rows = connection.execute(
            """SELECT c.*,
                      latest.completed_date, latest.source_type AS completion_source,
                      EXISTS (SELECT 1 FROM training_completions old
                              WHERE old.employee_id = ? AND old.course_id = c.id
                                AND old.source_type = 'hire_date_default') AS assumed_credit,
                      (SELECT required FROM employee_training_requirements er
                       WHERE er.employee_id = ? AND er.course_id = c.id) AS required_override
               FROM training_courses c LEFT JOIN training_completions latest
               ON latest.id = (SELECT tc.id FROM training_completions tc
                   WHERE tc.employee_id = ? AND tc.course_id = c.id
                     AND tc.source_type <> 'hire_date_default' AND tc.completed_date BETWEEN ? AND ?
                   ORDER BY tc.completed_date DESC, tc.id DESC LIMIT 1)
               WHERE c.active = 1 ORDER BY c.topic COLLATE NOCASE""",
            (employee_id, employee_id, employee_id, employee["hire_date"], effective_date.isoformat()),
        ).fetchall()
    records = []
    for row in rows:
        automatic = _is_required_for_position(row["applicability"], employee["position"])
        override = row["required_override"]
        required = bool(override) if override is not None else automatic
        if not required and not include_optional:
            continue
        record = dict(row)
        record.pop("required_override", None)
        if required:
            record.update(_status(record["completed_date"], record["frequency_months"], effective_date))
        else:
            record.update({"status_code": "not_required", "status_label": "Not Required", "due_date": None})
        record["required"] = required
        record["requirement_source"] = _requirement_source(record["applicability"], automatic, override)
        records.append(record)
    return records


def set_employee_training_requirement(
    database_path: str | Path,
    employee_id: int,
    course_id: int,
    required: bool,
) -> None:
    with closing(_connection(database_path)) as connection:
        connection.execute("BEGIN IMMEDIATE")
        if connection.execute("SELECT 1 FROM employees WHERE id = ? AND active = 1", (employee_id,)).fetchone() is None:
            raise ValueError("The selected employee no longer exists.")
        if connection.execute("SELECT 1 FROM training_courses WHERE id = ? AND active = 1", (course_id,)).fetchone() is None:
            raise ValueError("The selected training course no longer exists.")
        connection.execute(
            """INSERT INTO employee_training_requirements(employee_id, course_id, required, updated_at)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(employee_id, course_id) DO UPDATE SET
                   required = excluded.required, updated_at = excluded.updated_at""",
            (employee_id, course_id, int(bool(required)), _now()),
        )
        connection.commit()


def employee_training_summaries(database_path, employees, *, as_of=None):
    """Load the dashboard in three queries and reuse the individual course rules."""
    today = as_of or date.today()
    with closing(_connection(database_path)) as connection:
        courses = connection.execute(
            "SELECT id, applicability, frequency_months FROM training_courses WHERE active=1"
        ).fetchall()
        overrides = {(e, c): bool(required) for e, c, required in connection.execute(
            "SELECT employee_id, course_id, required FROM employee_training_requirements"
        )}
        completed = {(e, c): when for e, c, when in connection.execute(
            """SELECT t.employee_id, t.course_id, MAX(t.completed_date)
               FROM training_completions t JOIN employees e ON t.employee_id=e.id
               WHERE t.source_type <> 'hire_date_default' AND t.completed_date BETWEEN e.hire_date AND ?
               GROUP BY t.employee_id, t.course_id""", (today.isoformat(),)
        )}
    summaries = {}
    rules = {}
    for employee in employees:
        summary = dict(required=0, current=0, due_soon=0, expired=0, not_started=0)
        for course_id, applicability, months in courses:
            key = (employee["id"], course_id)
            rule = (applicability, employee["position"])
            if rule not in rules:
                rules[rule] = _is_required_for_position(*rule)
            if overrides.get(key, rules[rule]):
                summary["required"] += 1
                summary[_status(completed.get(key), months, today)["status_code"]] += 1
        summaries[employee["id"]] = summary
    return summaries


def employee_training_summary(
    database_path: str | Path,
    employee_id: int,
    *,
    as_of: date | None = None,
) -> dict[str, int]:
    records = get_employee_training(database_path, employee_id, as_of=as_of)
    summary = {"required": len(records), "current": 0, "due_soon": 0, "expired": 0, "not_started": 0}
    for record in records:
        summary[record["status_code"]] += 1
    return summary


GAP_REPORT_HEADERS = (
    "Employee",
    "Position",
    "Hire Date",
    "Training Topic",
    "Status",
    "Last Completed",
    "Due Date",
    "Frequency",
    "Applies To",
    "Media",
    "Duration",
    "Course Link",
)


def _style_gap_report_sheet(worksheet, rows: list[dict]) -> None:
    header_fill = PatternFill("solid", fgColor="17324D")
    header_font = Font(color="FFFFFF", bold=True)
    status_fills = {
        "Expired": PatternFill("solid", fgColor="F4CCCC"),
        "Due Soon": PatternFill("solid", fgColor="FFF2CC"),
        "Not Started": PatternFill("solid", fgColor="D9E2F3"),
    }
    worksheet.append(GAP_REPORT_HEADERS)
    for cell in worksheet[1]:
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center")
    for item in rows:
        worksheet.append((
            _xlsx_safe_text(item["employee"]),
            _xlsx_safe_text(item["position"]),
            _xlsx_safe_text(item["hire_date"]),
            _xlsx_safe_text(item["topic"]),
            _xlsx_safe_text(item["status_label"]),
            _xlsx_safe_text(item["completed_date"]),
            _xlsx_safe_text(item["due_date"]),
            _xlsx_safe_text(item["frequency_label"]),
            _xlsx_safe_text(item["applicability"]),
            _xlsx_safe_text(item["media_type"]),
            _xlsx_safe_text(item["duration"]),
            _xlsx_safe_text(item["course_url"]),
        ))
        row_number = worksheet.max_row
        for cell in worksheet[row_number]:
            cell.fill = status_fills[item["status_label"]]
        if item["course_url"]:
            link_cell = worksheet.cell(row=row_number, column=12)
            link_cell.hyperlink = item["course_url"]
            link_cell.style = "Hyperlink"
    worksheet.freeze_panes = "A2"
    worksheet.auto_filter.ref = f"A1:L{max(1, worksheet.max_row)}"
    widths = (24, 28, 13, 34, 14, 15, 13, 24, 18, 12, 12, 48)
    for index, width in enumerate(widths, start=1):
        worksheet.column_dimensions[chr(64 + index)].width = width


def export_training_gap_report(
    database_path: str | Path,
    output_path: str | Path,
    *,
    as_of: date | None = None,
) -> dict:
    effective_date = as_of or date.today()
    employees = list_employees(database_path)
    active_courses = list_training_courses(database_path)
    if len(employees) * len(active_courses) > MAX_GAP_REPORT_ROWS:
        raise ValueError("Training gap report can exceed the Excel worksheet row limit; narrow the active data first.")
    rows: list[dict] = []
    for employee in employees:
        for training in get_employee_training(database_path, employee["id"], as_of=effective_date):
            if training["status_code"] not in {"expired", "due_soon", "not_started"}:
                continue
            rows.append({
                "employee": employee["display_name"],
                "position": employee["position"],
                "hire_date": employee["hire_date"],
                **training,
                "course_url": validate_course_url(training["course_url"]),
            })
    if len(rows) > MAX_GAP_REPORT_ROWS:
        raise ValueError("Training gap report exceeds the Excel worksheet row limit.")
    priority = {"expired": 0, "due_soon": 1, "not_started": 2}
    rows.sort(key=lambda item: (
        priority[item["status_code"]],
        item["due_date"] or "9999-12-31",
        item["employee"].casefold(),
        item["topic"].casefold(),
    ))
    grouped = {
        code: [item for item in rows if item["status_code"] == code]
        for code in ("expired", "due_soon", "not_started")
    }

    workbook = Workbook()
    summary_sheet = workbook.active
    summary_sheet.title = "Summary"
    summary_sheet.merge_cells("A1:B1")
    summary_sheet["A1"] = "DocMarshal Training Gap Report"
    summary_sheet["A1"].font = Font(color="FFFFFF", bold=True, size=16)
    summary_sheet["A1"].fill = PatternFill("solid", fgColor="0D2238")
    summary_sheet["A1"].alignment = Alignment(horizontal="center")
    summary_sheet.append([])
    summary_sheet.append(("As Of", effective_date.isoformat()))
    summary_sheet.append(("Active Employees", len(employees)))
    summary_sheet.append(("Expired", len(grouped["expired"])))
    summary_sheet.append(("Due Soon", len(grouped["due_soon"])))
    summary_sheet.append(("Not Started", len(grouped["not_started"])))
    summary_sheet.append(("Total Gaps", len(rows)))
    summary_sheet.column_dimensions["A"].width = 24
    summary_sheet.column_dimensions["B"].width = 20
    for cell in summary_sheet["A"]:
        cell.font = Font(bold=True)

    for title, code in (("Expired", "expired"), ("Due Soon", "due_soon"), ("Not Started", "not_started")):
        _style_gap_report_sheet(workbook.create_sheet(title), grouped[code])
    _style_gap_report_sheet(workbook.create_sheet("All Gaps"), rows)

    destination = Path(output_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=destination.parent,
            prefix=destination.stem + ".",
            suffix=".xlsx",
            delete=False,
        ) as temporary:
            temporary_path = Path(temporary.name)
        workbook.save(temporary_path)
        os.replace(temporary_path, destination)
    finally:
        workbook.close()
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
    return {
        "output": str(destination),
        "active_employees": len(employees),
        "expired": len(grouped["expired"]),
        "due_soon": len(grouped["due_soon"]),
        "not_started": len(grouped["not_started"]),
        "total_gaps": len(rows),
    }


def _name_tokens(value: object) -> list[str]:
    return [token for token in re.findall(r"[A-Z0-9]+", _text(value).upper()) if len(token) > 1]


def _roster_name_parts(value: object) -> tuple[str, set[str]]:
    text = _text(value)
    if "," in text:
        last, remaining = text.split(",", 1)
        first_tokens = _name_tokens(remaining)
        return (first_tokens[0] if first_tokens else "", set(_name_tokens(last)))
    tokens = _name_tokens(text)
    return (tokens[0] if tokens else "", {tokens[-1]} if len(tokens) > 1 else set())


def _source_name_parts(value: object) -> tuple[str, str]:
    tokens = _name_tokens(value)
    return (tokens[0], tokens[-1]) if len(tokens) > 1 else ("", "")


def _historical_employee(
    sheet_title: str,
    source_name: object,
    employees: list[sqlite3.Row],
    employee_aliases: dict[str, str],
) -> sqlite3.Row | None:
    by_normalized = {row["normalized_name"]: row for row in employees}
    sheet_key = _normalized_name(sheet_title)
    if sheet_key in employee_aliases:
        target = employee_aliases[sheet_key]
        return by_normalized.get(target) if target else None

    candidates: dict[int, sqlite3.Row] = {}
    for candidate_name in (source_name, sheet_title):
        source_first, source_last = _source_name_parts(candidate_name)
        if not source_first or not source_last:
            continue
        for employee in employees:
            roster_first, roster_lasts = _roster_name_parts(employee["display_name"])
            if source_first == roster_first and source_last in roster_lasts:
                candidates[employee["id"]] = employee
    return next(iter(candidates.values())) if len(candidates) == 1 else None


def _historical_course(
    topic: object,
    courses_by_key: dict[str, sqlite3.Row],
    *,
    competent_section: bool,
) -> sqlite3.Row | None:
    raw_key = re.sub(r"[^A-Z0-9]+", "", _text(topic).upper())
    if not raw_key:
        return None

    if raw_key == "FIRSTAID" and competent_section:
        target = _normalized_topic("First Aid Certification")
    elif raw_key in {"EXCAVATION", "EXCAVATIONCOMPETENT"}:
        target = _normalized_topic(
            "CP Excavation and Trenching" if competent_section or raw_key.endswith("COMPETENT") else "Excavation/Trenching"
        )
    else:
        exact_key = _normalized_topic(topic)
        if exact_key in courses_by_key:
            return courses_by_key[exact_key]
        alias = HISTORICAL_TOPIC_ALIASES.get(raw_key)
        if alias:
            target = _normalized_topic(alias)
        elif raw_key.startswith("H2S"):
            target = _normalized_topic("H2S")
        elif raw_key.startswith("OQ"):
            target = _normalized_topic("OQ's")
        elif raw_key.startswith("CPR"):
            target = _normalized_topic("CPR")
        elif raw_key.startswith("AOC"):
            gas = "GAS" in raw_key or raw_key.startswith("AOCG")
            liquid = "LIQ" in raw_key or raw_key.startswith("AOCL")
            if gas == liquid:
                return None
            target = _normalized_topic("AOC G" if gas else "AOC L")
        elif "P66" in raw_key and "LOCK" in raw_key and "TAG" in raw_key:
            target = _normalized_topic("Lock Tag Try P66")
        else:
            return None
    return courses_by_key.get(target)


def _historical_date(value: object, epoch) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool) and 1 <= value <= 100000:
        converted = from_excel(value, epoch)
        return converted.date() if isinstance(converted, datetime) else converted
    text = _text(value)
    for pattern in ("%m/%d/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, pattern).date()
        except ValueError:
            continue
    return None


def preview_training_history(
    workbook_path: str | Path,
    database_path: str | Path,
    *,
    as_of: date | None = None,
    employee_aliases: dict[str, str] | None = None,
) -> dict:
    source = Path(workbook_path)
    effective_date = as_of or date.today()
    with closing(_connection(database_path)) as connection:
        employees = connection.execute(
            "SELECT id, display_name, normalized_name, hire_date FROM employees WHERE active = 1"
        ).fetchall()
        courses = connection.execute(
            "SELECT id, topic, normalized_topic FROM training_courses WHERE active = 1"
        ).fetchall()
    courses_by_key = {row["normalized_topic"]: row for row in courses}

    workbook, workbook_sha256 = _load_xlsx_snapshot(source)
    matched_sheets = 0
    unmatched_sheets: list[str] = []
    unmatched_topics: Counter[str] = Counter()
    future_rows = 0
    before_hire_rows = 0
    invalid_date_rows = 0
    duplicate_source_rows = 0
    records_by_key: dict[tuple[int, int, str], dict] = {}
    try:
        for worksheet in workbook.worksheets:
            if worksheet.title in HISTORY_IGNORED_SHEETS:
                continue
            rows = list(
                worksheet.iter_rows(
                    min_row=1,
                    max_row=HISTORY_MAX_ROWS,
                    max_col=4,
                    values_only=True,
                )
            )
            source_name = _bounded_text(rows[0][0] if rows else worksheet.title, "Historical employee name", maximum=200)
            employee = _historical_employee(worksheet.title, source_name, employees, employee_aliases or {})
            has_dated_training = any(
                _bounded_text(row[0], "Historical training topic", maximum=300)
                and _historical_date(row[1], workbook.epoch) is not None
                for row in rows
            )
            if employee is None:
                if has_dated_training:
                    unmatched_sheets.append(worksheet.title)
                continue
            matched_sheets += 1
            competent_section = False
            for source_row, row in enumerate(rows, start=1):
                topic = _bounded_text(row[0], "Historical training topic", maximum=300)
                raw_date = row[1]
                topic_key = re.sub(r"[^A-Z0-9]+", "", topic.upper())
                if topic_key.startswith("COMPETENTPERSONTRAINING"):
                    competent_section = True
                    continue
                if topic_key == "REFRESHERTRAINING":
                    competent_section = False
                    continue
                if not topic or raw_date in (None, ""):
                    continue
                completed = _historical_date(raw_date, workbook.epoch)
                if completed is None:
                    if _historical_course(topic, courses_by_key, competent_section=competent_section):
                        invalid_date_rows += 1
                    continue
                if completed > effective_date:
                    future_rows += 1
                    continue
                if completed < date.fromisoformat(employee["hire_date"]):
                    before_hire_rows += 1
                    continue
                course = _historical_course(topic, courses_by_key, competent_section=competent_section)
                if course is None:
                    unmatched_topics[topic] += 1
                    continue
                key = (employee["id"], course["id"], completed.isoformat())
                if key in records_by_key:
                    duplicate_source_rows += 1
                    continue
                records_by_key[key] = {
                    "employee_id": employee["id"],
                    "employee_name": employee["display_name"],
                    "course_id": course["id"],
                    "topic": course["topic"],
                    "completed_date": completed.isoformat(),
                    "source_sheet": worksheet.title,
                    "source_row": source_row,
                }
    finally:
        workbook.close()

    records = sorted(
        records_by_key.values(),
        key=lambda item: (item["employee_name"].casefold(), item["topic"].casefold(), item["completed_date"]),
    )
    return {
        "workbook": str(source),
        "workbook_sha256": workbook_sha256,
        "matched_employee_sheets": matched_sheets,
        "unmatched_employee_sheets": len(unmatched_sheets),
        "unmatched_employee_sheet_names": sorted(unmatched_sheets, key=str.casefold),
        "candidate_completions": len(records),
        "unmatched_topic_counts": dict(sorted(unmatched_topics.items(), key=lambda item: item[0].casefold())),
        "future_date_rows": future_rows,
        "before_hire_date_rows": before_hire_rows,
        "invalid_date_rows": invalid_date_rows,
        "duplicate_source_rows": duplicate_source_rows,
        "records": records,
    }


def import_training_history(
    workbook_path: str | Path,
    database_path: str | Path,
    *,
    preview: dict | None = None,
    employee_aliases: dict[str, str] | None = None,
    as_of: date | None = None,
) -> dict:
    plan = preview or preview_training_history(workbook_path, database_path, as_of=as_of, employee_aliases=employee_aliases)
    if preview is not None:
        expected_path = Path(plan.get("workbook", ""))
        if expected_path.resolve() != Path(workbook_path).resolve():
            raise ValueError("The selected workbook does not match the confirmed preview.")
        current_workbook, current_sha256 = _load_xlsx_snapshot(workbook_path)
        current_workbook.close()
        if current_sha256 != plan.get("workbook_sha256"):
            raise ValueError("The historical workbook changed since the preview; inspect it again before importing.")
    source_name = Path(workbook_path).name
    source_digest = plan["workbook_sha256"]
    added = 0
    already_present = 0
    with closing(_connection(database_path)) as connection:
        connection.execute("BEGIN IMMEDIATE")
        employee_hire_dates: dict[int, date] = {}
        for employee_id in sorted({record["employee_id"] for record in plan["records"]}):
            employee = connection.execute(
                "SELECT hire_date FROM employees WHERE id = ? AND active = 1",
                (employee_id,),
            ).fetchone()
            if employee is None:
                raise ValueError("The training database changed since the preview; inspect the workbook again.")
            employee_hire_dates[employee_id] = date.fromisoformat(employee["hire_date"])
        for course_id in sorted({record["course_id"] for record in plan["records"]}):
            if connection.execute(
                "SELECT 1 FROM training_courses WHERE id = ? AND active = 1",
                (course_id,),
            ).fetchone() is None:
                raise ValueError("The training database changed since the preview; inspect the workbook again.")
        for record in plan["records"]:
            if date.fromisoformat(record["completed_date"]) < employee_hire_dates[record["employee_id"]]:
                raise ValueError("The training database changed since the preview; inspect the workbook again.")
        for record in plan["records"]:
            existing = connection.execute(
                """SELECT 1 FROM training_completions
                   WHERE employee_id = ? AND course_id = ? AND completed_date = ? AND source_type <> 'hire_date_default' LIMIT 1""",
                (record["employee_id"], record["course_id"], record["completed_date"]),
            ).fetchone()
            if existing:
                already_present += 1
                continue
            source_ref = f"{source_name}|sha256:{source_digest}|{record['source_sheet']}|row {record['source_row']}"
            connection.execute(
                """INSERT INTO training_completions
                   (employee_id, course_id, completed_date, instructor, location, notes,
                    source_type, source_ref, created_at)
                   VALUES (?, ?, ?, ?, '', '', 'historical_workbook', ?, ?)""",
                (
                    record["employee_id"],
                    record["course_id"],
                    record["completed_date"],
                    "Historical workbook",
                    source_ref,
                    _now(),
                ),
            )
            added += 1
        connection.commit()
    result = {key: value for key, value in plan.items() if key != "records"}
    result.update({"added": added, "already_present": already_present})
    return result
