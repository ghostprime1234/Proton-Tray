#!/usr/bin/env bash
set -euo pipefail

SLUG="${1:-proton-tray}"
SRC_SCRIPT="${2:-./src/proton_tray.py}"
DISPLAY_NAME="${3:-ProtonVPN Tray}"
ENV_NAME="${4:-proton-tray}"

# Allow running from repo root even if default ./src/proton_tray.py isn't used yet
if [[ ! -f "$SRC_SCRIPT" && "$SRC_SCRIPT" == "./src/proton_tray.py" && -f "./proton_tray.py" ]]; then
  SRC_SCRIPT="./proton_tray.py"
fi

if [[ ! -f "$SRC_SCRIPT" ]]; then
  echo "Error: source script not found: $SRC_SCRIPT" >&2
  exit 1
fi

DEST_SCRIPT="$(realpath -m "$SRC_SCRIPT")"
SRC_DIR="$(dirname "$DEST_SCRIPT")"
if [[ "$(basename "$SRC_DIR")" == "src" ]]; then
  REPO_DIR="$(dirname "$SRC_DIR")"
else
  REPO_DIR="$SRC_DIR"
fi
chmod +x "$DEST_SCRIPT"

BIN_DIR="$HOME/.local/bin"
LAUNCHER="$BIN_DIR/$SLUG"
APPS_DIR="$HOME/.local/share/applications"
AUTOSTART_DIR="$HOME/.config/autostart"
CFG_DIR="$HOME/.config/$SLUG"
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

# Icon lookup (repo assets/ first, then script dir assets/)
ICON_SRC=""
for candidate in \
  "$REPO_DIR/assets/$SLUG.png" \
  "$SRC_DIR/assets/$SLUG.png"; do
  if [[ -f "$candidate" ]]; then
    ICON_SRC="$candidate"
    break
  fi
done

# Symlink repo's data/connections.json into ~/.config/<slug>/
DATA_CFG="$REPO_DIR/data/connections.json"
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
exec "$ENV_PYTHON" "$DEST_SCRIPT" "\$@"
EOF
chmod +x "$LAUNCHER"

# App menu entry
{
  cat <<EOF
[Desktop Entry]
Type=Application
Name=$DISPLAY_NAME
Exec=$LAUNCHER
TryExec=$LAUNCHER
EOF
  [[ -n "$ICON_SRC" ]] && echo "Icon=$ICON_SRC"
  cat <<EOF
Terminal=false
StartupNotify=false
Categories=Network;Utility;
EOF
} >"$DESKTOP_FILE"
chmod +x "$DESKTOP_FILE"

# Autostart entry
cp "$DESKTOP_FILE" "$AUTOSTART_FILE"
printf "X-KDE-autostart-phase=2\n" >>"$AUTOSTART_FILE"

# Desktop shortcut
if [[ -d "$HOME/Desktop" ]]; then
  cp "$DESKTOP_FILE" "$DESKTOP_SHORTCUT"
  chmod +x "$DESKTOP_SHORTCUT"
fi

command -v kbuildsycoca6 >/dev/null 2>&1 && kbuildsycoca6 --noincremental >/dev/null 2>&1 || true

echo "Script kept at:    $DEST_SCRIPT"
[[ -L "$CFG_DIR/connections.json" ]] && echo "Config symlink:    $CFG_DIR/connections.json -> $DATA_CFG"
[[ -n "$ICON_SRC" ]] && echo "Icon asset:        $ICON_SRC"
echo "Shortcut/launcher: $LAUNCHER"
echo "Menu entry:        $DESKTOP_FILE"
echo "Autostart entry:   $AUTOSTART_FILE"
[[ -f "$DESKTOP_SHORTCUT" ]] && echo "Desktop shortcut:  $DESKTOP_SHORTCUT"
