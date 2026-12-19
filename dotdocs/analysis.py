from __future__ import annotations

import re
from datetime import date, datetime


CLASSIFICATION_RULES = (
    ("CAL", ("CERTIFICATE OF CALIBRATION", "CALIBRATION CERTIFICATE")),
    ("DOT", ("ANNUAL VEHICLE INSPECTION",)),
    ("INS", ("SECURITY VERIFICATION FORM",)),
    ("CAB", ("APPORTIONED CAB CARD", "CAB CARD")),
    ("REG", ("CERTIFICATE OF REGISTRATION", "REGISTRATION CERTIFICATE")),
    ("TITLE", ("CERTIFICATE OF TITLE", "VEHICLE TITLE")),
    (
        "CERTORIGIN",
        (
            "CERTIFICATE OF ORIGIN",
            "MANUFACTURER'S STATEMENT OF ORIGIN",
            "MANUFACTURERS STATEMENT OF ORIGIN",
        ),
    ),
    ("RP", ("INVOICE", "REPAIR ORDER", "WORK ORDER")),
)

NUMERIC_DATE_VALUE = r"\d{1,2}[/-]\d{1,2}[/-](?:\d{4}|\d{2})"
TEXTUAL_DATE_VALUE = r"\d{1,2}-[A-Z]{3,9}-\d{4}"
DATE_TOKEN = rf"({NUMERIC_DATE_VALUE})\b"
DATE_VALUE_TOKEN = rf"({NUMERIC_DATE_VALUE}|{TEXTUAL_DATE_VALUE})\b"
DATE_LABELS = {
    "DOT": (r"INSPECTION\s+DATE", r"\bDATE\b"),
    "RP": (r"INVOICE\s+DATE", r"SERVICE\s+DATE", r"\bDATE\b"),
    "REG": (r"REG(?:ISTRATION)?\s+EXPIRES", r"EXPIRATION\s+DATE"),
    "CAB": (r"REG(?:ISTRATION)?\s+EXPIRES", r"EXPIRATION\s+DATE", r"EXPIRES"),
    "INS": (r"EXPIRATION\s+DATE", r"POLICY\s+EXPIRES"),
    "TITLE": (r"TITLE\s+DATE", r"ISSUE\s+DATE", r"DATE\s+ISSUED"),
    "CERTORIGIN": (r"DATE\s+ISSUED", r"ISSUE\s+DATE"),
    "CAL": (r"DUE\s+DATE", r"CALIBRATION\s+DUE", r"EXPIRATION\s+DATE", r"EXPIRES"),
    "TRAINING": (r"DATE\s*/\s*TIME", r"CLASS\s+DATE", r"COMPLETED\s+DATE"),
}


def _collapsed(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip().upper()


def classify_document(text: str) -> str | None:
    normalized = _collapsed(text)
    if all(
        keyword in normalized
        for keyword in (
            "ODOMETER DISCLOSURE STATEMENT",
            "TRANSFEROR",
            "TRANSFEREE",
        )
    ):
        return "MISC"
    if (
        re.search(r"\bVEHICLE\s+BUYER\W*S\s+ORDER\b", normalized)
        and "PRICE OF VEHICLE" in normalized
        and "TOTAL DELIVERED PRICE" in normalized
    ):
        return "MISC"
    if (
        "CLASS/EVENT NAME" in normalized
        and "DATE/TIME" in normalized
        and "INSTRUCTOR" in normalized
        and ("PLEASE PRINT" in normalized or "ATTENDEE" in normalized)
    ):
        return "TRAINING"
    if (
        "VEHICLE IDENTIFICATION" in normalized
        and re.search(r"\bTIT?LE\s*NO\b", normalized)
        and re.search(r"\bTYPE\s+OF\s*TITLE\b", normalized)
    ):
        return "TITLE"
    if all(
        keyword in normalized
        for keyword in (
            "UNDERSIGNED AUTHORIZED REPRESENTATIVE",
            "HEREBY CERTIFY",
            "NEW VEHICLE",
        )
    ):
        return "CERTORIGIN"
    for document_type, keywords in CLASSIFICATION_RULES:
        if any(keyword in normalized for keyword in keywords):
            return document_type
    return None


def _parse_date(value: str) -> date | None:
    if re.search(r"[A-Z]", value, flags=re.IGNORECASE):
        for date_format in ("%d-%b-%Y", "%d-%B-%Y"):
            try:
                return datetime.strptime(value, date_format).date()
            except ValueError:
                pass
        return None
    parts = [int(part) for part in re.split(r"[/-]", value)]
    month, day, year = parts
    if year < 100:
        year += 2000
    try:
        return date(year, month, day)
    except ValueError:
        return None


def date_evidence(text: str, document_type: str) -> list[dict]:
    """Prefer explicit field labels. Keep equally strong conflicts for human review."""
    kind = str(document_type or "").upper()
    choices = []

    def add(value, label, priority, page):
        parsed = _parse_date(value)
        if parsed:
            choices.append(dict(value=parsed.isoformat(), label=label.title(), page=page, priority=priority))

    for page, raw in enumerate(text.split("\f"), 1):
        line = _collapsed(raw)
        if kind == "INS":
            # Paired column headings precede both dates, sometimes after a policy number.
            def table(match):
                values = re.findall(DATE_TOKEN, match.group(1))
                if len(values) >= 2:
                    add(values[1], "Expiration Date", 0, page)
                return " "
            line = re.sub(r"EFFECTIVE\s+DATE\s+EXPIRATION\s+DATE((?:(?!EFFECTIVE DATE).){0,160})",
                          table, line)
        for label in DATE_LABELS.get(kind, ()):
            generic = label == r"\bDATE\b"
            for match in re.finditer("(" + label + r")\s*[:#.|-]?\s*" + DATE_VALUE_TOKEN, line):
                if generic and re.search(r"\b(PRINT(?:ED)?|ISSUE|EXPIRATION|DUE|BIRTH|EFFECTIVE|SERVICE|INVOICE|INSPECTION)\s+$",
                                         line[:match.start()]):
                    continue
                add(match.group(2), match.group(1), 1 if generic else 0, page)
        if kind in {"REG", "CAB"}:
            for match in re.finditer(DATE_TOKEN + r"\s+" + DATE_TOKEN, line):
                add(match.group(2), "Vehicle row expiration", 2, page)
        if kind in {"CERTORIGIN", "RP"}:
            for value in re.findall(DATE_TOKEN, line[:250 if kind == "CERTORIGIN" else 500]):
                add(value, "Header date", 2, page)
    best = min((c["priority"] for c in choices), default=0)
    return [c for c in choices if c["priority"] == best]


def extract_controlling_date(text: str, document_type: str) -> date | None:
    values = {item["value"] for item in date_evidence(text, document_type)}
    return date.fromisoformat(values.pop()) if len(values) == 1 else None
