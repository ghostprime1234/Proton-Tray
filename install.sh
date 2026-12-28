#!/usr/bin/env bash
set -euo pipefail

SLUG="${1:-proton-tray}"
DISPLAY_NAME="${2:-ProtonVPN Tray}"
ENV_NAME="${3:-proton-tray}"

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

XDG_DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
XDG_CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"

BIN_DIR="$HOME/.local/bin"
LAUNCHER="$BIN_DIR/$SLUG"
APPS_DIR="$XDG_DATA_HOME/applications"
ICON_THEME_DIR="$XDG_DATA_HOME/icons/hicolor"
ICON_DEST="$ICON_THEME_DIR/512x512/apps/$SLUG.png"
AUTOSTART_DIR="$XDG_CONFIG_HOME/autostart"
CFG_DIR="$XDG_CONFIG_HOME/$SLUG"
DESKTOP_FILE="$APPS_DIR/$SLUG.desktop"
AUTOSTART_FILE="$AUTOSTART_DIR/$SLUG.desktop"
DESKTOP_SHORTCUT="$HOME/Desktop/$SLUG.desktop"

# Resolve Conda python for the target env
CONDA_BASE=""
if command -v conda >/dev/null 2>&1; then
  CONDA_BASE="$(conda info --base)"
elif [[ -d "$HOME/miniconda3" ]]; then
  CONDA_BASE="$HOME/miniconda3"
elif [[ -d "$HOME/miniforge3" ]]; then
  CONDA_BASE="$HOME/miniforge3"
elif [[ -d "$HOME/anaconda3" ]]; then
  CONDA_BASE="$HOME/anaconda3"
fi

ENV_PYTHON="$CONDA_BASE/envs/$ENV_NAME/bin/python"
if [[ ! -x "$ENV_PYTHON" ]]; then
  echo "Error: missing python at $ENV_PYTHON" >&2
  exit 1
fi

mkdir -p "$BIN_DIR" "$APPS_DIR" "$AUTOSTART_DIR" "$CFG_DIR"

# Install application icon into the user hicolor icon theme
ICON_SRC="$REPO_DIR/proton_tray/assets/$SLUG.png"
if [[ -f "$ICON_SRC" ]]; then
  install -Dm644 "$ICON_SRC" "$ICON_DEST"
fi

# Symlink repo's proton_tray/data/connections.json into ~/.config/<slug>/
DATA_CFG="$REPO_DIR/proton_tray/data/connections.json"
if [[ -f "$DATA_CFG" ]]; then
  if [[ -f "$CFG_DIR/connections.json" && ! -L "$CFG_DIR/connections.json" ]]; then
    mv "$CFG_DIR/connections.json" "$CFG_DIR/connections.json.bak"
  fi
  ln -sfn "$DATA_CFG" "$CFG_DIR/connections.json"
fi

# Launcher wrapper in ~/.local/bin
cat >"$LAUNCHER" <<EOF
#!/usr/bin/env bash
set -euo pipefail
exec "$ENV_PYTHON" -m proton_tray "\$@"
EOF
chmod +x "$LAUNCHER"

# App menu entry
cat >"$DESKTOP_FILE" <<EOF
[Desktop Entry]
Type=Application
Name=$DISPLAY_NAME
Exec=$LAUNCHER
TryExec=$LAUNCHER
Icon=$SLUG
Terminal=false
StartupNotify=false
Categories=Network;
EOF
chmod +x "$DESKTOP_FILE"

# Autostart entry
cp "$DESKTOP_FILE" "$AUTOSTART_FILE"
printf "X-KDE-autostart-phase=2\n" >>"$AUTOSTART_FILE"

# Desktop shortcut
if [[ -d "$HOME/Desktop" ]]; then
  cp "$DESKTOP_FILE" "$DESKTOP_SHORTCUT"
  chmod +x "$DESKTOP_SHORTCUT"
fi

if command -v desktop-file-validate >/dev/null 2>&1; then
  desktop-file-validate "$DESKTOP_FILE"
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1 && [[ -d "$ICON_THEME_DIR" ]]; then
  gtk-update-icon-cache -f -t "$ICON_THEME_DIR" >/dev/null 2>&1 || true
fi
if command -v kbuildsycoca6 >/dev/null 2>&1; then
  kbuildsycoca6 --noincremental >/dev/null 2>&1 || true
fi

echo "Repo directory:    $REPO_DIR"
echo "Python executable: $ENV_PYTHON"
[[ -L "$CFG_DIR/connections.json" ]] && echo "Config symlink:    $CFG_DIR/connections.json -> $DATA_CFG"
[[ -f "$ICON_DEST" ]] && echo "Icon installed:    $ICON_DEST"
echo "Shortcut/launcher: $LAUNCHER"
echo "Menu entry:        $DESKTOP_FILE"
echo "Autostart entry:   $AUTOSTART_FILE"
[[ -f "$DESKTOP_SHORTCUT" ]] && echo "Desktop shortcut:  $DESKTOP_SHORTCUT"
