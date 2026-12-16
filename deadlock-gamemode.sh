#!/usr/bin/env bash
# Optional Hyprland Deadlock Competitive Session Toggle:
#   on  -> disables optional secondary monitor + pauses Hyprland blur/shadows/animations
#          (reclaims ~400-600 MiB VRAM from Hyprland & eliminates compositor shader/CRTC tax)
#   off -> reloads Hyprland config (restoring monitors and visual effects)
#
# Override secondary monitor output name with:
#   DEADLOCK_SECONDARY_MONITOR=HDMI-A-1 ./deadlock-gamemode.sh toggle
set -euo pipefail

SEC_MON="${DEADLOCK_SECONDARY_MONITOR:-HDMI-A-1}"

case "${1:-toggle}" in
    on)
        hyprctl --batch "keyword monitor ${SEC_MON},disable ; keyword animations:enabled 0 ; keyword decoration:shadow:enabled 0 ; keyword decoration:blur:enabled 0"
        echo "Deadlock Gaming Mode ON (${SEC_MON} disabled, Hyprland blur/shadows/animations paused)"
        ;;
    off)
        hyprctl reload
        echo "Deadlock Gaming Mode OFF (Hyprland monitors & visuals restored)"
        ;;
    toggle|"")
        mons="$(hyprctl monitors -j)"
        if grep -q "\"name\": \"${SEC_MON}\"" <<< "$mons"; then
            exec "$0" on
        else
            exec "$0" off
        fi
        ;;
    *)
        echo "Usage: $0 [on|off|toggle]" >&2
        exit 2
        ;;
esac
