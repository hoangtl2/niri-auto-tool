#!/bin/bash
set -eu
prefix="$HOME/.local"
icons="$prefix/share/icons/hicolor"
id=dev.local.NiriAutoTool
rm -f -- "$prefix/bin/niri-auto-tool" "$prefix/share/applications/$id.desktop" \
    "$icons/scalable/apps/$id.svg" "$icons/256x256/apps/$id.png" "$icons/128x128/apps/$id.png"
rm -rf -- "${HOME:?}/.local/lib/niri-auto-tool"
if command -v update-desktop-database >/dev/null; then
    update-desktop-database "$prefix/share/applications" || true
fi
if command -v gtk-update-icon-cache >/dev/null; then
    gtk-update-icon-cache -ft "$icons" || true
fi
