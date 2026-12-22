#!/bin/sh
WALLPAPER="/usr/share/backgrounds/agbara/agbara-dark.png"
[ -f "$WALLPAPER" ] || exit 0

# espera o xfdesktop e o xrandr ficarem prontos (ate ~20 s)
i=0
while [ "$i" -lt 20 ]; do
    if pgrep -x xfdesktop >/dev/null 2>&1 && xrandr --listmonitors >/dev/null 2>&1; then break; fi
    i=$((i + 1)); sleep 1
done
sleep 1

# 1. Coleta nomes de monitores ativos via xrandr e os ja registrados no xfconf
MONITORS=$(
    {
        xrandr --listmonitors 2>/dev/null | awk 'NR>1 {print $NF}'
        xfconf-query -c xfce4-desktop -l 2>/dev/null \
            | sed -n 's|^/backdrop/screen0/monitor\([^/]*\)/.*|\1|p'
        echo "0"
    } | sort -u
)

CHANGED=0

for mon in $MONITORS; do
    BASE="/backdrop/screen0/monitor${mon}/workspace0"
    VAL=$(xfconf-query -c xfce4-desktop -p "${BASE}/last-image" 2>/dev/null || true)

    # So aplica se estiver vazio ou apontando para arquivo inexistente
    if [ -z "$VAL" ] || [ ! -f "$VAL" ]; then
        xfconf-query -c xfce4-desktop -p "${BASE}/last-image" -n -t string -s "$WALLPAPER"
        xfconf-query -c xfce4-desktop -p "${BASE}/image-style" -n -t int -s 5
        xfconf-query -c xfce4-desktop -p "${BASE}/color-style" -n -t int -s 0
        CHANGED=1
    fi
done

if [ "$CHANGED" -eq 1 ]; then
    xfdesktop --reload 2>/dev/null || true
fi
exit 0
