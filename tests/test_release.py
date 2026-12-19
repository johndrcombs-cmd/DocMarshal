import json
from pathlib import Path
import pytest
from openpyxl import Workbook, load_workbook
from dotdocs import preferences as prefs, database, scanner, assets, settings


def test_groups_and_legacy_routing(tmp_path):
    profile = {"preferences": {"primary_label": "Logistics", "secondary_label": "Rental"}}
    assert prefs.owner_label(profile, "Farm Asset") == "Rental"
    assert prefs.owner_key(profile, "Rental", "Farm Asset") == "Farm Asset"
    assert prefs.owner_key(profile, "Rental") == "Secondary"
    assert assets.asset_folder_root("Secondary", tmp_path, tmp_path / "Alt") == tmp_path / "Alt"
    with pytest.raises(ValueError):
        prefs.preferences({"preferences": {"primary_label": "Secondary"}})
    path = tmp_path / "in.xlsx"
    book = Workbook()
    book.active.append(["Unit #", "Asset Owner"])
    book.active.append(["51", "Rental"])
    book.save(path)
    db = tmp_path / "data.db"
    database.merge_fleet_workbook(path, db, profile=profile)
    assert database.list_unit_records(db)[0]["asset_owner"] == "Secondary"
    out = database.export_fleet_workbook(db, tmp_path / "out.xlsx", profile=profile)
    sheet = load_workbook(out).active
    assert "Rental" in [cell.value for cell in sheet[2]]


def test_preferences_and_scanner(tmp_path):
    config = tmp_path / "config.json"
    config.write_text('{"untouched":42}')
    local = tmp_path / "docmarshal.local.json"
    local.write_text(json.dumps({"training_location":"Branch", "scanner_device":"Custom",
                                 "scanner_dpi":"400", "scanner_driver":"wia", "scanner_source":"glass"}))
    profile = prefs.read_profile(config)
    assert profile["untouched"] == 42 and prefs.training_site(profile, True) == "Branch"
    cmd = scanner.build_scan_command("scan.exe", "out.pdf", profile=profile)
    assert all(k in cmd for k in ("400", "wia", "glass", "Custom"))
    assert config.read_text() == '{"untouched":42}'
    with pytest.raises(ValueError):
        prefs.preferences({"preferences": {"scanner_dpi": "5000"}})
    with pytest.raises(scanner.ScannerError):
        scanner.build_scan_command("scan.exe", "out.pdf", profile={"preferences": {}})

from dotdocs import onboarding, training, tools_database, processor


def test_demo_is_self_contained(tmp_path):
    profile = prefs.read_profile(onboarding.demo_workspace(tmp_path))
    assert profile["mode"] == "demo" and not settings.check_settings_paths(profile)
    db = profile["fleet_database"]
    assert len(database.list_unit_records(db)) == 2
    assert len(training.list_employees(db)) == 2 and len(training.list_training_courses(db)) == 2
    assert tools_database.list_tools(db)[0]["display_tool_id"] == "GA-301"
    assert len(list(Path(profile["scan_incoming"]).glob("*.pdf"))) == 3


def test_wizard_never_overwrites_data(tmp_path):
    profile = tmp_path / "Settings" / "config.json"
    folder = tmp_path / "new"
    defaults = prefs.preferences({}, fresh=True)
    with pytest.raises(Exception):
        onboarding.create_workspace(profile, folder, defaults, {"Fleet": tmp_path/"nonexistent.xlsx"})
    assert not profile.exists() and not folder.exists()
    onboarding.create_workspace(profile, folder, defaults)
    original = profile.read_bytes()
    with pytest.raises(FileExistsError):
        onboarding.create_workspace(profile, tmp_path / "different", defaults)
    with pytest.raises(ValueError):
        onboarding.create_workspace(tmp_path / "other.json", folder, defaults)
    assert original == profile.read_bytes() and not settings.check_settings_paths(prefs.read_profile(profile))

def test_dashboard_uses_most_recent_approval_and_separates_drafts(tmp_path):
    from datetime import date
    from dotdocs.dashboard import workload
    config = prefs.read_profile(onboarding.demo_workspace(tmp_path))
    item = dict(source_file="a.pdf", document_type="INS", unit="91", status="approved",
                controlling_date="2024-04-01", approved_at_utc="2024-01-01")
    results = [item, dict(item, approved_at_utc="2026-03-11", controlling_date="2031-01-01"),
               dict(item, document_type="REG"), dict(item, unit="92", status="needs_review")]
    rows = workload(config["fleet_database"], results, config["preferences"], date(2026, 3, 12))
    assert not rows["INS"] and rows["REG"][0][2] == "Overdue"
    assert len(rows["training"]) == 2 and len(rows["active"]) == 1

def test_backup_restore_retention_and_diagnostic_privacy(tmp_path):
    from dotdocs import recovery, maintenance
    path = onboarding.create_workspace(tmp_path / "config.json", tmp_path/"data", prefs.preferences({}, fresh=True))
    profile = prefs.read_profile(path)
    review = Path(profile["scan_review"])
    recovery.activity(review, "Example", "Private employee")
    assert "Example" in maintenance.history(review)
    recovery.error_record(review, ValueError("Sensitive identifier"))
    report = json.dumps(recovery.diagnostics(review))
    assert "ValueError" in report and "Sensitive" not in report and "Private" not in report
    source = recovery.backup(path, profile, profile["preferences"])
    assert recovery.backup(path, profile, profile["preferences"], daily=True) == source
    restored = recovery.restore_copy(source, tmp_path/"recovered")
    assert not (restored / "config.json").exists()
    assert (restored / "original-config.json").read_bytes() == path.read_bytes()
    assert recovery.check_db(restored/"fleet.db")
    with pytest.raises(FileExistsError):
        recovery.restore_copy(source, tmp_path/"recovered")
    (source / "config.json").write_text("{}")
    with pytest.raises(ValueError, match="verification failed"):
        recovery.restore_copy(source, tmp_path/"bad")
    assert not (tmp_path/"bad").exists()
    assert recovery.check_db(profile["fleet_database"])


def test_template_round_trip(tmp_path):
    paths = onboarding.templates(tmp_path / "Templates", sample=True)
    profile = prefs.read_profile(onboarding.create_workspace(
        tmp_path / "config.json", tmp_path/"Workspace", prefs.preferences({}, fresh=True), paths))
    assert len(training.list_training_courses(profile["fleet_database"])) == 2
    assert set(paths) == {"Fleet","Employees","Courses","Tools"}

def test_updates_use_fixed_endpoint_and_compare_versions(monkeypatch):
    from dotdocs import maintenance
    from io import BytesIO
    def open_metadata(req, timeout):
        assert req.full_url.endswith("/DocMarshal/releases/latest") and not req.data
        return BytesIO(b'{"tag_name": "v1.1.0"}')
    monkeypatch.setattr(maintenance.urllib.request, "urlopen", open_metadata)
    monkeypatch.setattr(maintenance.recovery, "VERSION", "1.1.0b1")
    assert maintenance.newer_release() == "1.1.0"
    monkeypatch.setattr(maintenance.recovery, "VERSION", "1.2.0")
    assert maintenance.newer_release() is None

def test_employee_aliases_stay_in_the_local_profile(tmp_path):
    path = tmp_path / "config.json"
    path.write_text('{"preferences":{"organization":"Example"}}')
    local = tmp_path / "docmarshal.local.json"
    local.write_text('{"employee_aliases":{"RILEYAVREY":"AVERYRILEY","AMBIGUOUS":""}}')
    assert "employee_aliases" not in prefs.read_profile(path)["preferences"]
    assert prefs.local_employee_aliases(path) == {"RILEYAVREY":"AVERYRILEY","AMBIGUOUS":""}
    assert prefs.local_employee_aliases(tmp_path / "other" / "config.json") == {}
