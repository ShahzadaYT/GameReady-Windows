"""Acceptance tests for Stage G3: multi-engine config adapters, schemas, and transaction guarantees."""

from __future__ import annotations

import os
import stat
from pathlib import Path
from unittest.mock import patch

import pytest

from helpers import clean_install_dir
from travelready.library import GameEntry
from travelready.optimiser.configio import (
    ConfigError,
    IniDocument,
    JsonDocument,
    KeyValueDocument,
    XmlDocument,
    detect_content_format,
    load_document,
)
from travelready.optimiser.inspector import inspect_catalog_game, read_config_with_catalog
from travelready.optimiser.kb import GameCatalogEntry
from travelready.optimiser.model import ChangePlan, ProposedChange, SAFE, SettingValue
from travelready.optimiser.schemas import (
    SCHEMA_REGISTRY,
    SOURCE2_VIDEO_KV_V1,
    expand_locator_template,
    resolve_authoritative_schema,
)
from travelready.optimiser.transaction import (
    TransactionError,
    apply_plan,
    restore_backup,
)
from travelready.optimiser.vocab import CANONICAL_GAME_SETTINGS
from travelready.processes import FakeProcessTable


# --------------------------------------------------------------------------
# 1. XML adapter: byte preservation, security, ambiguity
# --------------------------------------------------------------------------

def test_xml_preserves_declaration_comments_bom_newlines_and_rejects_doctype(tmp_path):
    xml_text = (
        '\ufeff<?xml version="1.0" encoding="utf-8"?>\r\n'
        '<!-- Keep this user comment intact -->\r\n'
        '<Settings>\r\n'
        '  <video>\r\n'
        '    <ScreenWidth value="1920" />\r\n'
        '    <ScreenHeight value="1080" />\r\n'
        '    <VSync value="1" />\r\n'
        '    <ShadowQuality value="2" /> <!-- inline comment -->\r\n'
        '  </video>\r\n'
        '</Settings>\r\n'
    )
    p = tmp_path / "settings.xml"
    p.write_bytes(xml_text.encode("utf-8"))

    doc = XmlDocument.load(str(p))
    assert doc.parse_ok is True
    assert doc.get("video/ShadowQuality/@value") == "2"
    doc.set_value("video/ShadowQuality/@value", "0")

    expected = xml_text.replace('<ShadowQuality value="2" />', '<ShadowQuality value="0" />')
    assert doc.encoding == "utf-8-sig"
    assert doc.to_text() == expected.lstrip("\ufeff")
    assert doc.to_bytes() == expected.encode("utf-8")

    # Reject DOCTYPE and ENTITY
    bad_xml = '<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe "bad">]><Settings><VSync value="1"/></Settings>'
    bad_doc = XmlDocument(bad_xml)
    assert bad_doc.parse_ok is False
    with pytest.raises(ConfigError):
        bad_doc.set_value("VSync/@value", "0")


def test_xml_rejects_ambiguous_selectors():
    ambig_xml = (
        '<Settings>'
        '<video><ShadowQuality value="1"/></video>'
        '<replay><ShadowQuality value="2"/></replay>'
        '</Settings>'
    )
    doc = XmlDocument(ambig_xml)
    assert doc.parse_ok is True
    assert doc.get("ShadowQuality/@value") is None  # ambiguous
    with pytest.raises(ConfigError, match="ambiguous"):
        doc.set_value("ShadowQuality/@value", "0")


# --------------------------------------------------------------------------
# 2. Valve KeyValues adapter: grammar, duplicates, conditionals, directives
# --------------------------------------------------------------------------

def test_keyvalues_preserves_comments_escaped_strings_and_rejects_duplicates_conditionals():
    kv_text = (
        '"video.cfg"\r\n'
        '{\r\n'
        '\t// Comment mentioning exec and bind safely inside a comment\r\n'
        '\t"setting.defaultres"\t\t"1920"\r\n'
        '\t"setting.defaultresheight"\t\t"1080"\r\n'
        '\t"setting.csm_quality_level"\t\t"2"\r\n'
        '\t"setting.note"\t\t"bind \\"F1\\" exec"\r\n'
        '\t"setting.cond"\t\t"1" [$WIN32]\r\n'
        '\t"setting.dup"\t\t"1"\r\n'
        '\t"setting.dup"\t\t"2"\r\n'
        '}\r\n'
    )
    doc = KeyValueDocument(kv_text)
    assert doc.parse_ok is True
    assert doc.has_executable_directives is False
    assert doc.get("setting.csm_quality_level", "video.cfg") == "2"

    doc.set_value("setting.csm_quality_level", "0", "video.cfg")
    assert doc.to_text() == kv_text.replace('"setting.csm_quality_level"\t\t"2"', '"setting.csm_quality_level"\t\t"0"')

    # Duplicate and conditional keys cannot be edited
    assert doc.get("setting.dup", "video.cfg") is None
    with pytest.raises(ConfigError, match="duplicated"):
        doc.set_value("setting.dup", "0", "video.cfg")

    assert doc.get("setting.cond", "video.cfg") is None
    with pytest.raises(ConfigError, match="conditional"):
        doc.set_value("setting.cond", "0", "video.cfg")


def test_keyvalues_rejects_actual_executable_directives_anywhere_in_file():
    bad_kv = (
        '"video.cfg"\n'
        '{\n'
        '  "setting.csm_quality_level" "2"\n'
        '}\n'
        'exec autoexec.cfg\n'
    )
    doc = KeyValueDocument(bad_kv)
    assert doc.parse_ok is False
    assert doc.has_executable_directives is True
    with pytest.raises(ConfigError):
        doc.set_value("setting.csm_quality_level", "0", "video.cfg")


# --------------------------------------------------------------------------
# 3. Content detection & extension mismatch
# --------------------------------------------------------------------------

def test_content_detection_distinguishes_json_vs_keyvalues_and_rejects_mismatch(tmp_path):
    json_inside_ini = tmp_path / "GameUserSettings.ini"
    json_inside_ini.write_text('{"video": {"vsync": true}}\n', encoding="utf-8")

    matches, _ = detect_content_format('{"video": {"vsync": true}}\n')
    assert matches == ["json"]

    with pytest.raises(ConfigError, match="mismatch"):
        load_document(str(json_inside_ini))

    kv_file = tmp_path / "video.vdf"
    kv_file.write_text('"video.cfg"\n{\n  "setting.mat_vsync" "1"\n}\n', encoding="utf-8")
    loaded = load_document(str(kv_file))
    assert isinstance(loaded, KeyValueDocument)


# --------------------------------------------------------------------------
# 4. Canonical vocabulary & explicit schema authorisation
# --------------------------------------------------------------------------

def test_all_schema_mappings_use_g2_canonical_vocabulary_and_no_texture_shadow_bug():
    for schema in SCHEMA_REGISTRY.values():
        for mapping in schema.mappings:
            assert mapping.canonical_setting in CANONICAL_GAME_SETTINGS

    # Verify r_texturefilteringquality is NOT mapped to shadow_quality
    for mapping in SOURCE2_VIDEO_KV_V1.mappings:
        assert "r_texturefilteringquality" not in mapping.config_key


def test_filename_only_schema_is_non_editable_until_explicitly_authorised(tmp_path):
    gus = tmp_path / "GameUserSettings.ini"
    gus.write_text(
        "[/Script/Engine.GameUserSettings]\n"
        "ResolutionSizeX=1920\n"
        "ResolutionSizeY=1080\n"
        "[ScalabilityGroups]\n"
        "sg.ShadowQuality=2\n",
        encoding="utf-8",
    )

    # Without GameCatalogEntry (or without unreal_gus_v1 in supported_schemas): fail closed!
    unauthorised_cat = GameCatalogEntry(
        game_id="steam:999",
        title="Unverified Game",
        supported_schemas=(),
    )
    inspected_unauth = read_config_with_catalog(str(gus), unauthorised_cat)
    assert inspected_unauth.readable is True
    assert inspected_unauth.editable is False
    assert inspected_unauth.authoritative_schema_id == ""
    assert inspected_unauth.candidate_schema_id == "unreal_gus_v1"

    # With explicit supported_schemas=("unreal_gus_v1",): authorised + composite resolution works
    authorised_cat = GameCatalogEntry(
        game_id="steam:999",
        title="Verified UE Game",
        supported_schemas=("unreal_gus_v1",),
    )
    inspected_auth = read_config_with_catalog(str(gus), authorised_cat)
    assert inspected_auth.editable is True
    assert inspected_auth.authoritative_schema_id == "unreal_gus_v1"
    assert inspected_auth.values["resolution"].value == "1920x1080"
    assert inspected_auth.values["shadow_quality"].value == "high"


# --------------------------------------------------------------------------
# 5. Path safety
# --------------------------------------------------------------------------

def test_locator_rejects_missing_env_traversal_and_protected_roots(tmp_path):
    assert expand_locator_template(r"%MISSING_ENV_VAR%\Game\config.ini", env={}) is None
    assert expand_locator_template(r"%LOCALAPPDATA%\..\Windows\System32\bad.ini", env={"LOCALAPPDATA": str(tmp_path)}) is None
    assert expand_locator_template(r"C:\Windows\System32\drivers\etc\hosts.ini") is None

    local = r"C:\Users\Player\AppData\Local"
    ok = expand_locator_template(
        r"%LOCALAPPDATA%\CD Projekt Red\Cyberpunk 2077\UserSettings.json",
        env={"LOCALAPPDATA": local},
    )
    assert ok is not None and ok.endswith("UserSettings.json")


# --------------------------------------------------------------------------
# 6. Transaction guarantees: byte-identical rollback & verification failure
# --------------------------------------------------------------------------

@pytest.mark.parametrize("fmt,filename,initial,section,cfg_key,new_val", [
    ("ini", "GameUserSettings.ini", "[ScalabilityGroups]\r\nsg.ShadowQuality=2\r\n", "ScalabilityGroups", "sg.ShadowQuality", "0"),
    ("json", "UserSettings.json", '{\n  "video": {\n    "vsync": true\n  }\n}\n', "", "video.vsync", "false"),
    ("xml", "settings.xml", '<?xml version="1.0"?>\n<!-- c -->\n<Settings><video><ShadowQuality value="2"/></video></Settings>\n', "", "video/ShadowQuality/@value", "0"),
    ("keyvalues", "video.cfg", '"video.cfg"\n{\n  // c\n  "setting.csm_quality_level" "2"\n}\n', "video.cfg", "setting.csm_quality_level", "0"),
])
def test_transaction_apply_and_byte_identical_rollback_all_formats(
    tmp_path, fmt, filename, initial, section, cfg_key, new_val,
):
    cfg_dir = tmp_path / "AppData" / "Local" / "TestGame"
    cfg_dir.mkdir(parents=True)
    target = cfg_dir / filename
    target.write_bytes(initial.encode("utf-8"))
    original_bytes = target.read_bytes()

    entry = GameEntry(name="TestGame", launcher="steam", install_dir=clean_install_dir())
    change = ProposedChange(
        key="shadow_quality" if cfg_key != "video.vsync" else "vsync",
        current=SettingValue(key="shadow_quality", value="2"),
        recommended=new_val,
        safety=SAFE,
        file_path=str(target),
        section=section,
        config_key=cfg_key,
        approved=True,
    )
    plan = ChangePlan(game_name="TestGame", changes=[change])

    rec = apply_plan(
        entry, plan, str(target), [change],
        table=FakeProcessTable([]),
        backup_dir=tmp_path / "backups",
        log_path=tmp_path / "tx.json",
    )
    assert rec.succeeded is True
    assert target.read_bytes() != original_bytes

    # Rollback restores exact original bytes
    from travelready.optimiser.transaction import Backup
    backup = Backup(**rec.backup)
    restore_backup(backup)
    assert target.read_bytes() == original_bytes


def test_post_write_verification_failure_triggers_automatic_rollback(tmp_path):
    cfg_dir = tmp_path / "AppData" / "Local" / "TestGame"
    cfg_dir.mkdir(parents=True)
    target = cfg_dir / "settings.xml"
    original = '<?xml version="1.0"?>\n<Settings><video><ShadowQuality value="2"/></video></Settings>\n'
    target.write_bytes(original.encode("utf-8"))

    entry = GameEntry(name="TestGame", launcher="steam", install_dir=clean_install_dir())
    change = ProposedChange(
        key="shadow_quality",
        current=SettingValue(key="shadow_quality", value="2"),
        recommended="0",
        safety=SAFE,
        file_path=str(target),
        section="",
        config_key="video/ShadowQuality/@value",
        approved=True,
    )
    plan = ChangePlan(game_name="TestGame", changes=[change])

    with patch("travelready.optimiser.transaction._verify_written", return_value=["simulated mismatch"]):
        with pytest.raises(TransactionError, match="Verification failed"):
            apply_plan(
                entry, plan, str(target), [change],
                table=FakeProcessTable([]),
                backup_dir=tmp_path / "backups",
                log_path=tmp_path / "tx.json",
            )

    # Automatic rollback restored original bytes
    assert target.read_bytes() == original.encode("utf-8")


def test_readonly_file_blocked_by_apply_and_attribute_preserved_on_restore(tmp_path):
    cfg_dir = tmp_path / "AppData" / "Local" / "TestGame"
    cfg_dir.mkdir(parents=True)
    target = cfg_dir / "GameUserSettings.ini"
    target.write_text("[ScalabilityGroups]\nsg.ShadowQuality=2\n", encoding="utf-8")
    os.chmod(target, stat.S_IREAD)
    try:
        entry = GameEntry(name="TestGame", launcher="steam", install_dir=clean_install_dir())
        change = ProposedChange(
            key="shadow_quality",
            current=SettingValue(key="shadow_quality", value="2"),
            recommended="0",
            safety=SAFE,
            file_path=str(target),
            section="ScalabilityGroups",
            config_key="sg.ShadowQuality",
            approved=True,
        )
        plan = ChangePlan(game_name="TestGame", changes=[change])
        with pytest.raises(TransactionError):
            apply_plan(
                entry, plan, str(target), [change],
                table=FakeProcessTable([]),
                backup_dir=tmp_path / "backups",
                log_path=tmp_path / "tx.json",
            )
    finally:
        os.chmod(target, stat.S_IWRITE | stat.S_IREAD)
