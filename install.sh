#!/bin/bash
set -eu
cd -- "$(dirname -- "$0")"
prefix="$HOME/.local"
app="$prefix/lib/niri-auto-tool"
id=dev.local.NiriAutoTool
icons="$prefix/share/icons/hicolor"
install -d "$prefix/bin" "$app" "$prefix/share/applications" \
    "$icons/scalable/apps" "$icons/256x256/apps" "$icons/128x128/apps"
for dir in core ui niri_auto_tool scripts; do
    install -d "$app/$dir"
done
rm -f "$app"/core/*.py "$app"/ui/*.py "$app"/niri_auto_tool/*.py "$app"/ui/web/*
for file in main.py core/*.py ui/*.py niri_auto_tool/*.py ui/*.css; do
    install -m644 "$file" "$app/$file"
done
install -d "$app/ui/web"
install -m644 ui/web/* "$app/ui/web/"
install -m755 scripts/*.sh "$app/scripts/"
cat > "$prefix/bin/niri-auto-tool" <<'WRAPPER'
#!/bin/sh
exec /usr/bin/python3 "$HOME/.local/lib/niri-auto-tool/main.py" "$@"
WRAPPER
chmod 755 "$prefix/bin/niri-auto-tool"
install -m644 "assets/$id.svg" "$icons/scalable/apps/"
install -m644 "assets/$id.png" "$icons/256x256/apps/$id.png"
if /usr/bin/python3 -c "from PIL import Image" 2>/dev/null; then
    /usr/bin/python3 - "assets/$id.png" "$icons/128x128/apps/$id.png" <<'PY'
import sys
from PIL import Image
with Image.open(sys.argv[1]) as img:
    img.resize((128, 128), Image.Resampling.LANCZOS).save(sys.argv[2], "PNG", optimize=True)
PY
else
    install -m644 "assets/$id.png" "$icons/128x128/apps/$id.png"
fi
desktop="$prefix/share/applications/$id.desktop"
while IFS= read -r line; do
    if [[ $line == Exec=* ]]; then
        printf 'Exec="%s/bin/niri-auto-tool"\n' "$prefix"
    elif [[ $line == Icon=* ]]; then
        printf 'Icon=%s/256x256/apps/%s.png\n' "$icons" "$id"
    else
        printf '%s\n' "$line"
    fi
done < "assets/$id.desktop" > "$desktop"
if command -v update-desktop-database >/dev/null; then
    update-desktop-database "$prefix/share/applications" || true
fi
if command -v gtk-update-icon-cache >/dev/null; then
    gtk-update-icon-cache -ft "$icons" || true
fi
cat <<KDL
# ~/.config/niri/config.kdl
binds {
    Mod+Shift+F8 { spawn "$prefix/bin/niri-auto-tool" "--toggle-chat"; }
    Mod+Shift+F9 { spawn "$prefix/bin/niri-auto-tool" "--toggle-click"; }
    Mod+Shift+F10 { spawn "$prefix/bin/niri-auto-tool" "--stop-all"; }
}
KDL
