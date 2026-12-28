# ProtonVPN Tray (Fedora KDE)

A lightweight PyQt6 system-tray wrapper, settings UI, and location browser around the official `protonvpn` CLI and `nmcli`. Built as a stable, scriptable replacement for `proton-vpn-gtk-app` on Fedora KDE Plasma.

## Why This Exists
The official Proton VPN GTK app can be unstable on Fedora KDE (crashes, keyring/KWallet conflicts, stale cache/FREE-tier fallbacks). This tool bypasses the GTK frontend entirely, driving the official `protonvpn` CLI via `QProcess` and polling `nmcli` for the live WireGuard tunnel status.

## Repository Layout
- `proton_tray/` — Flat Python package:
  - `__init__.py` — Package exports and version metadata.
  - `__main__.py` — Module entry point (`python -m proton_tray`).
  - `main.py` — `QApplication` bootstrap, single-instance guard, and tray startup.
  - `tray.py` — PyQt6 system-tray controller (`ProtonTrayApp`), dynamic `Connect` submenu, and `nmcli` tunnel status poller.
  - `dialogs.py` — `SettingsDialog` for `protonvpn config` toggles, Country → City connection browser, saved-connection CRUD, and **Connect Selected**.
  - `controllers.py` — `ProtonConfigController`, `profile_to_cli_args()`, and Country → City catalog helpers.
  - `connections_store.py` — XDG `connections.json` reader/writer with schema normalization, bundled seed fallback, and symlink-preserving atomic writes.
  - `config_cli.py` — Parsers and validators for `protonvpn config list`, `nmcli`, and custom DNS lists.
  - `single_instance.py` — Per-user `flock` lock and `QLocalServer` single-instance guard.
  - `icons.py` — Bundled icon loader via `importlib.resources` with theme fallback.
  - `data/connections.json` — Default/repo-tracked connection presets.
  - `assets/proton-tray.png` — Application icon bundled with the package and installed into the `hicolor` icon theme.
- `tests/` — Pytest suite (`conftest.py`, `test_connections.py`, `test_smoke.py`).
- `pyproject.toml` — PEP 517 build metadata, `proton-tray` console entry point, and package data.
- `environment.yml` / `requirements.txt` — Conda and pip dependencies (`PyQt6`).
- `install.sh` — Deployment script for the launcher, `hicolor` icon, config symlink, KDE `.desktop` entries, and cache refreshes.

---

## Setup (Laptop & Desktop Migration)

### 1. Prerequisites
- Fedora KDE Plasma
- `proton-vpn-cli` installed and authenticated (`protonvpn info` to verify your paid tier)
- Conda (`miniconda3`, `miniforge3`, or `anaconda3`)

### 2. Create the Conda Environment & Editable Install
From this repository directory:
```bash
conda env create -f environment.yml
/home/michael/miniconda3/envs/proton-tray/bin/pip install --no-build-isolation -e .
```

### 3. Install Desktop Entries, Icon & Config Symlink
Run the installer from the repository root:
```bash
./install.sh
```
This script:
- Installs `proton_tray/assets/proton-tray.png` to `${XDG_DATA_HOME:-~/.local/share}/icons/hicolor/512x512/apps/proton-tray.png`.
- Symlinks `~/.config/proton-tray/connections.json` → `<repo>/proton_tray/data/connections.json` (backing up any existing non-symlink file to `.bak`). Saving connections in Settings writes atomically through the symlink target so changes stay repo-tracked.
- Creates `~/.local/bin/proton-tray` launching `python -m proton_tray`.
- Writes `~/.local/share/applications/proton-tray.desktop` (with `Icon=proton-tray`), copies it to `~/.config/autostart/proton-tray.desktop` (`X-KDE-autostart-phase=2`) and `~/Desktop/proton-tray.desktop` (if `~/Desktop` exists).
- Runs `desktop-file-validate`, `gtk-update-icon-cache`, and `kbuildsycoca6 --noincremental` when available.

### 4. Run Tests
```bash
/home/michael/miniconda3/envs/proton-tray/bin/python -m pytest -vv
```

---

## Saved Connections & Settings
- Open **Settings...** from the tray menu (or click the tray icon) to configure `protonvpn config` options and manage saved connections.
- Use the **Country → City** browser (including **Fastest (Global)** and per-country **Fastest / Any**) and **Add Connection** to save profiles directly, or edit custom labels/CLI args manually with **Add / Update**, **Remove**, and **Connect Selected**.
- Connections are stored in `${XDG_CONFIG_HOME:-~/.config}/proton-tray/connections.json` using the primary schema `{"connections": [{"label": "...", "args": [...]}]}` while remaining backward-compatible with legacy `"profiles"` / `"name"` entries.

---

## Troubleshooting
- **App appears not to launch (single-instance lock):** A second launch forwards a raise signal to the active tray process and exits cleanly. Check for an existing process (`pgrep -af proton_tray`) or inspect the per-user lock file at `/run/user/$UID/proton-tray-$UID.lock`.
- **Menu icon or `.desktop` changes not appearing in KDE Plasma:** Refresh the icon and KDE service caches manually:
  ```bash
  gtk-update-icon-cache -f -t "${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor"
  kbuildsycoca6 --noincremental
  ```
