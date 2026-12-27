# ProtonVPN Tray (Fedora KDE)

A lightweight PyQt6 system-tray wrapper and location browser around the official `protonvpn` CLI and `nmcli`. Built as a stable, scriptable replacement for the official `proton-vpn-gtk-app` on Fedora KDE Plasma.

## Why This Exists
The official Proton VPN GTK app can be unstable on Fedora KDE (crashes, keyring/KWallet conflicts, stale cache/FREE-tier fallbacks). This tool bypasses the GTK frontend entirely, driving the official `protonvpn` CLI via `QProcess` and polling `nmcli` for the live WireGuard tunnel status.

## Repository Layout
- `src/proton_tray.py` — PyQt6 system-tray application, `nmcli` status poller, and two-tab country/city Location Browser dialog.
- `data/connections.json` — JSON-backed connection presets (auto-seeded from `DEFAULT_CONNECTIONS` if missing, empty, or invalid).
- `assets/proton-tray.png` — Application icon used for KDE `.desktop` entries and the Location Browser window.
- `environment.yml` — Conda environment definition (`python=3.12`, `pip`, and `requirements.txt`).
- `requirements.txt` — Pip dependencies (`PyQt6`).
- `install.sh` — Deployment script that creates the launcher, config symlink, KDE menu entry, autostart entry, and Desktop shortcut pointing back to this repo.

---

## Setup (Laptop & Desktop Migration)

### 1. Prerequisites
- Fedora KDE Plasma
- `proton-vpn-cli` installed and authenticated (`protonvpn info` to verify your paid tier)
- Conda (`miniconda3`, `miniforge3`, or `anaconda3`)

### 2. Create the Conda Environment
From this repository directory:
```bash
conda env create -f environment.yml
conda run -n proton-tray python -c "import PyQt6; print(PyQt6.__file__)"