#!/usr/bin/env bash
# Richtet den wöchentlichen Daten-Lauf (werkzeuge/woche.sh) als LaunchAgent ein – oder entfernt ihn wieder.
# Der Agent stößt woche.sh stündlich an; woche.sh läuft nur, wenn der letzte Lauf 7 Tage her ist, tagsüber (8–21 Uhr),
# am Netzteil, ohne Prüflauf oder Upload der App und ohne Volllast – sonst endet es sofort. Keine GitHub Actions.
#
#   werkzeuge/woche-einrichten.sh            einrichten (und gleich laden)
#   werkzeuge/woche-einrichten.sh --entfernen
set -euo pipefail
NAME=de.feinschmeckerr.kartendaten-woche
PLIST="$HOME/Library/LaunchAgents/$NAME.plist"
SKRIPT="$(cd "$(dirname "$0")" && pwd)/woche.sh"
AUSGABE=${CYBERDECK_AUSGABE:-$HOME/Cyberdeck-Daten-Lauf}

if [ "${1:-}" = --entfernen ]; then
  launchctl bootout "gui/$(id -u)/$NAME" 2> /dev/null || true
  rm -f "$PLIST"
  echo "Entfernt: $NAME"
  exit 0
fi
mkdir -p "$HOME/Library/LaunchAgents" "$AUSGABE"
cat > "$PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$NAME</string>
  <key>ProgramArguments</key><array><string>/bin/bash</string><string>$SKRIPT</string></array>
  <key>StartInterval</key><integer>3600</integer>
  <key>ProcessType</key><string>Background</string>
  <key>LowPriorityIO</key><true/>
  <key>Nice</key><integer>10</integer>
  <key>StandardOutPath</key><string>$AUSGABE/woche-launchd.log</string>
  <key>StandardErrorPath</key><string>$AUSGABE/woche-launchd.log</string>
</dict>
</plist>
PLIST
plutil -lint "$PLIST" > /dev/null
launchctl bootout "gui/$(id -u)/$NAME" 2> /dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "Eingerichtet: $NAME (stündlich geprüft, Lauf höchstens einmal je Woche) – Protokoll: $AUSGABE/woche.log"
