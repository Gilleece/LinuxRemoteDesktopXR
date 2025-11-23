#!/bin/bash
# restore_display.sh
# Restores the primary display (eDP-1) and turns off virtual outputs.

# Detect connected primary display
# 1. Check for state file
if [ -f ".lrdxr_last_primary" ]; then
    PRIMARY=$(cat ".lrdxr_last_primary")
    echo "Found saved primary display: $PRIMARY"
    rm ".lrdxr_last_primary"
else
    # 2. Heuristic: Look for eDP (Embedded DisplayPort) or LVDS (Laptop Internal)
    PRIMARY=$(xrandr | grep " connected" | grep -E "eDP|LVDS" | head -n 1 | awk '{print $1}')
    
    # 3. Fallback: First connected that is NOT HDMI (assuming HDMI is virtual/external)
    if [ -z "$PRIMARY" ]; then
        PRIMARY=$(xrandr | grep " connected" | grep -v "HDMI" | head -n 1 | awk '{print $1}')
    fi

    # 4. Last Resort: Just the first connected one
    if [ -z "$PRIMARY" ]; then
        PRIMARY=$(xrandr | grep " connected" | head -n 1 | awk '{print $1}')
    fi
fi

if [ -z "$PRIMARY" ]; then
    echo "Error: Could not detect primary display."
    # Emergency: Try to turn on eDP-1 anyway
    xrandr --output eDP-1 --auto --primary
    exit 1
fi

echo "Restoring primary display: $PRIMARY"

# Turn on primary, auto mode
xrandr --output "$PRIMARY" --auto --primary

# Turn off common virtual/disconnected outputs that might have been used
VIRTUALS=("HDMI-1" "HDMI-2" "DP-1" "DP-2" "VIRTUAL1")

for V in "${VIRTUALS[@]}"; do
    if [ "$V" != "$PRIMARY" ]; then
        xrandr --output "$V" --off
    fi
done

echo "Display restored."
