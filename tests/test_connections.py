from __future__ import annotations

import json
from pathlib import Path

from PyQt6.QtWidgets import QApplication
import pytest

from proton_tray.connections_store import (
    connections_config_path,
    load_connections,
    save_connections,
)
from proton_tray.controllers import (
    FASTEST_CITY_OPTION,
    GLOBAL_FASTEST_COUNTRY,
    ProtonConfigController,
    build_location_catalog,
    build_location_profile,
    profile_to_cli_args,
)
from proton_tray.dialogs import SettingsDialog, parse_profile_target_args
from proton_tray.tray import ProtonTrayApp


def test_load_and_save_connections_primary_schema(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    cfg_path = connections_config_path()
    assert cfg_path == tmp_path / "proton-tray" / "connections.json"

    payload = {
        "connections": [
            {"label": "Sydney (AU)", "args": ["connect", "--city", "Sydney"]},
            {"label": "Fastest", "args": ["connect"]},
        ]
    }
    saved = save_connections(payload)
    assert saved == cfg_path
    assert cfg_path.is_file()

    loaded = load_connections()
    assert loaded == payload
    assert "profiles" not in loaded


def test_load_connections_normalizes_legacy_profiles_and_deduplicates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    cfg_path = connections_config_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(
        json.dumps(
            {
                "connections": [
                    {"label": "Sydney (AU)", "args": ["connect", "--city", "Sydney"]},
                ],
                "profiles": [
                    {"name": "Sydney (AU)", "city": "OldSydney"},
                    {"name": "Tokyo", "city": "Tokyo"},
                ],
            }
        ),
        encoding="utf-8",
    )

    loaded = load_connections()
    assert "profiles" not in loaded
    assert loaded["connections"] == [
        {"label": "Sydney (AU)", "args": ["connect", "--city", "Sydney"]},
        {"label": "Tokyo", "city": "Tokyo"},
    ]


def test_load_connections_bundled_seed_and_broken_symlink_recovery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    cfg_path = connections_config_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    target_path = tmp_path / "missing-target.json"
    cfg_path.symlink_to(target_path)

    # Broken symlink should fall back to bundled seed connections.json
    loaded = load_connections()
    labels = [entry["label"] for entry in loaded["connections"]]
    assert "Sydney (AU)" in labels
    assert "Fastest" in labels
    assert len(labels) >= 5

    # Saving should preserve the symlink and write through to its target
    saved_path = save_connections(
        {"connections": [{"label": "Zurich", "args": ["connect", "--city", "Zurich"]}]}
    )
    assert cfg_path.is_symlink()
    assert cfg_path.resolve() == target_path.resolve()
    assert saved_path == target_path.resolve()
    assert target_path.is_file()
    assert load_connections() == {
        "connections": [{"label": "Zurich", "args": ["connect", "--city", "Zurich"]}]
    }


def test_save_connections_preserves_symlink_and_updates_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    xdg_dir = tmp_path / "xdg"
    repo_target = tmp_path / "repo" / "proton_tray" / "data" / "connections.json"
    repo_target.parent.mkdir(parents=True, exist_ok=True)
    repo_target.write_text(
        json.dumps(
            {
                "connections": [
                    {"label": "Sydney (AU)", "args": ["connect", "--city", "Sydney"]},
                ]
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg_dir))
    cfg_path = connections_config_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.symlink_to(repo_target)

    updated = {
        "connections": [
            {"label": "Sydney (AU)", "args": ["connect", "--city", "Sydney"]},
            {"label": "Melbourne (AU)", "args": ["connect", "--city", "Melbourne"]},
        ]
    }
    saved_path = save_connections(updated)

    assert saved_path == repo_target.resolve()
    assert cfg_path.is_symlink()
    assert cfg_path.resolve() == repo_target.resolve()
    assert json.loads(repo_target.read_text(encoding="utf-8")) == updated
    assert load_connections() == updated


def test_controller_upsert_and_remove_profile_across_label_and_name(
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    cfg_path = connections_config_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(
        json.dumps(
            {
                "profiles": [
                    {"name": "Sydney", "city": "Sydney"},
                    {"name": "UK", "country": "UK"},
                ]
            }
        ),
        encoding="utf-8",
    )

    emitted: list[dict] = []
    controller = ProtonConfigController(proton_bin="true")
    controller.connections_changed.connect(emitted.append)

    assert controller.connections_data() == {
        "connections": [
            {"label": "Sydney", "city": "Sydney"},
            {"label": "UK", "country": "UK"},
        ]
    }

    # Updating legacy "Sydney" entry using "label" deduplicates in place
    assert controller.upsert_profile({"label": "Sydney", "args": ["connect", "--city", "Sydney"]})
    # Adding a new entry via legacy "name" normalizes to "label"
    assert controller.upsert_profile({"name": "New York", "args": ["connect", "--city", "New York"]})
    # Reject empty label
    assert controller.upsert_profile({"label": "   ", "args": ["connect"]}) is False

    on_disk = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert "profiles" not in on_disk
    assert on_disk["connections"] == [
        {"label": "Sydney", "args": ["connect", "--city", "Sydney"]},
        {"label": "UK", "country": "UK"},
        {"label": "New York", "args": ["connect", "--city", "New York"]},
    ]

    # Remove existing entry and ignore missing/empty names
    assert controller.remove_profile("UK") is True
    assert controller.remove_profile("Nonexistent") is False
    assert controller.remove_profile("   ") is False

    on_disk_after = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert [e["label"] for e in on_disk_after["connections"]] == ["Sydney", "New York"]
    assert len(emitted) == 3


@pytest.mark.parametrize(
    ("profile", "expected"),
    [
        ({"label": "LA", "args": ["connect", "--city", "Los Angeles"]}, ["connect", "--city", "Los Angeles"]),
        ({"label": "LA", "args": ["connect", "--p2p"], "city": "Ignored"}, ["connect", "--p2p"]),
        ({"label": "Sydney", "city": "Sydney"}, ["connect", "--city", "Sydney"]),
        ({"name": "UK", "country": "UK"}, ["connect", "--country", "UK"]),
        ({"label": "Specific", "server": "AU#258"}, ["connect", "AU#258"]),
        ({"label": "Fastest"}, ["connect"]),
        ({"label": "EmptyArgs", "args": [], "city": None, "country": "CH"}, ["connect", "--country", "CH"]),
    ],
)
def test_profile_to_cli_args(profile: dict, expected: list[str]) -> None:
    assert profile_to_cli_args(profile) == expected


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        ("", ["connect"]),
        ("connect", ["connect"]),
        ("connect --city 'Los Angeles'", ["connect", "--city", "Los Angeles"]),
        ("--city Sydney", ["connect", "--city", "Sydney"]),
        ("--country UK --p2p", ["connect", "--country", "UK", "--p2p"]),
        ("AU#258", ["connect", "AU#258"]),
        ("uk", ["connect", "--country", "UK"]),
        ("Los Angeles", ["connect", "--city", "Los Angeles"]),
    ],
)
def test_parse_profile_target_args(target: str, expected: list[str]) -> None:
    assert parse_profile_target_args(target) == expected


def test_settings_dialog_profile_crud_and_teardown(
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    save_connections(
        {
            "connections": [
                {"label": "Sydney (AU)", "args": ["connect", "--city", "Sydney"]},
                {"label": "Fastest", "args": ["connect"]},
            ]
        }
    )

    controller = ProtonConfigController(proton_bin="true")
    dialog = SettingsDialog(controller=controller)
    try:
        assert dialog.profiles_list.minimumHeight() >= 140
        assert dialog.profiles_list.count() == 2
        first_item = dialog.profiles_list.item(0)
        assert first_item is not None
        assert first_item.text() == "Sydney (AU) — connect --city Sydney"
        assert "Sydney (AU)" in first_item.toolTip()
        assert "connect --city Sydney" in first_item.toolTip()

        # Selecting an item populates the inputs and enables Connect Selected
        dialog.profiles_list.setCurrentRow(0)
        assert dialog.profile_name_input.text() == "Sydney (AU)"
        assert dialog.profile_target_input.text() == "connect --city Sydney"
        assert dialog.connect_selected_btn.isEnabled()

        requested: list[list[str]] = []
        dialog.connect_requested.connect(requested.append)
        dialog.connect_selected_btn.click()
        assert requested == [["connect", "--city", "Sydney"]]

        # Add a new profile via manual custom inputs
        dialog.profile_name_input.setText("Tokyo (JP)")
        dialog.profile_target_input.setText("--city Tokyo")
        dialog.add_profile_btn.click()

        assert dialog.profiles_list.count() == 3
        saved = load_connections()
        assert saved["connections"][-1] == {
            "label": "Tokyo (JP)",
            "args": ["connect", "--city", "Tokyo"],
        }

        # Remove the selected profile via UI button
        dialog.remove_profile_btn.click()
        assert dialog.profiles_list.count() == 2
        assert [e["label"] for e in load_connections()["connections"]] == [
            "Sydney (AU)",
            "Fastest",
        ]
    finally:
        dialog.close()
        assert dialog._icon_loaded is False


def test_location_catalog_and_profile_builders() -> None:
    catalog = build_location_catalog(
        {
            "connections": [
                {"label": "Hobart (AU)", "args": ["connect", "--city", "Hobart"]},
                {"label": "Iceland (IS)", "args": ["connect", "--country", "IS"]},
                {"label": "Sydney (AU)", "args": ["connect", "--city", "Sydney"]},
            ]
        }
    )

    assert GLOBAL_FASTEST_COUNTRY in catalog
    assert "Sydney" in catalog["Australia"]["cities"]
    assert "Hobart" in catalog["Australia"]["cities"]
    # Duplicate Sydney should not appear twice
    assert catalog["Australia"]["cities"].count("Sydney") == 1
    assert "Los Angeles" in catalog["United States"]["cities"]
    assert "New York" in catalog["United States"]["cities"]
    assert "London" in catalog["United Kingdom"]["cities"]
    assert catalog["Iceland"]["code"] == "IS"

    assert build_location_profile(GLOBAL_FASTEST_COUNTRY, FASTEST_CITY_OPTION) == {
        "label": "Fastest",
        "args": ["connect"],
    }
    assert build_location_profile("United Kingdom", FASTEST_CITY_OPTION, country_code="UK") == {
        "label": "United Kingdom (UK)",
        "args": ["connect", "--country", "UK"],
    }
    assert build_location_profile("Australia", "Sydney", country_code="AU") == {
        "label": "Sydney (AU)",
        "args": ["connect", "--city", "Sydney"],
    }
    assert build_location_profile("CustomLand", "CustomCity") == {
        "label": "CustomCity",
        "args": ["connect", "--city", "CustomCity"],
    }


def test_settings_dialog_country_city_browser_adds_connections_and_updates_tray(
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    save_connections(
        {
            "connections": [
                {"label": "Sydney (AU)", "args": ["connect", "--city", "Sydney"]},
            ]
        }
    )

    tray_app = ProtonTrayApp(app=qapp, proton_bin="true", poll_interval_ms=60_000)
    dialog = SettingsDialog(controller=tray_app.config_controller)
    try:
        # Global fastest disables city selector
        dialog.country_combo.setCurrentText(GLOBAL_FASTEST_COUNTRY)
        assert not dialog.city_combo.isEnabled()
        assert dialog.city_combo.currentText() == FASTEST_CITY_OPTION
        dialog.add_location_btn.click()

        # Selecting a country updates dependent city selector
        dialog.country_combo.setCurrentText("Australia")
        assert dialog.city_combo.isEnabled()
        au_cities = [dialog.city_combo.itemText(i) for i in range(dialog.city_combo.count())]
        assert au_cities[0] == FASTEST_CITY_OPTION
        assert "Sydney" in au_cities
        assert "Melbourne" in au_cities

        # Add a specific city connection
        dialog.city_combo.setCurrentText("Melbourne")
        dialog.add_location_btn.click()

        # Add a country-level "Fastest / Any" connection
        dialog.country_combo.setCurrentText("Switzerland")
        assert dialog.city_combo.currentText() == FASTEST_CITY_OPTION
        dialog.add_location_btn.click()

        # Verify persisted connections, Settings list, and live tray Connect submenu
        saved = load_connections()["connections"]
        assert saved == [
            {"label": "Sydney (AU)", "args": ["connect", "--city", "Sydney"]},
            {"label": "Fastest", "args": ["connect"]},
            {"label": "Melbourne (AU)", "args": ["connect", "--city", "Melbourne"]},
            {"label": "Switzerland (CH)", "args": ["connect", "--country", "CH"]},
        ]

        list_texts = [
            dialog.profiles_list.item(i).text() for i in range(dialog.profiles_list.count())
        ]
        assert list_texts == [
            "Sydney (AU) — connect --city Sydney",
            "Fastest — connect",
            "Melbourne (AU) — connect --city Melbourne",
            "Switzerland (CH) — connect --country CH",
        ]

        tray_labels = [a.text() for a in tray_app._connect_menu.actions()]
        assert tray_labels == [
            "Sydney (AU)",
            "Fastest",
            "Melbourne (AU)",
            "Switzerland (CH)",
        ]
    finally:
        dialog.close()
        tray_app.close()


def test_tray_connect_submenu_rebuilds_and_close_is_idempotent(
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    tray_app = ProtonTrayApp(app=qapp, proton_bin="true", poll_interval_ms=60_000)
    try:
        # Seed connections loaded into Connect submenu
        labels = [action.text() for action in tray_app._connect_menu.actions()]
        assert "Sydney (AU)" in labels
        assert "United Kingdom (UK)" in labels
        assert tray_app._connect_menu.minimumWidth() >= 200

        # Busy toggle affects all profile actions, disconnect, and refresh
        tray_app.set_busy(True)
        assert all(not action.isEnabled() for action in tray_app._profile_actions)
        assert not tray_app.disconnect_action.isEnabled()
        assert not tray_app.refresh_action.isEnabled()

        tray_app.set_busy(False)
        assert all(action.isEnabled() for action in tray_app._profile_actions)
        assert tray_app.refresh_action.isEnabled()

        # Dynamic rebuild from connections_changed with both label and legacy name
        tray_app.config_controller.connections_changed.emit(
            {
                "connections": [
                    {"label": "Zurich (CH)", "args": ["connect", "--city", "Zurich"]},
                    {"name": "Legacy Tokyo", "city": "Tokyo"},
                ]
            }
        )
        assert [a.text() for a in tray_app._connect_menu.actions()] == [
            "Zurich (CH)",
            "Legacy Tokyo",
        ]
    finally:
        # Calling close() repeatedly should be safe and non-recursive
        tray_app.close()
        tray_app.close()
        assert tray_app._closing is True
