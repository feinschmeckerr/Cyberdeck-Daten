#!/usr/bin/env bash
# Wöchentlicher Daten-Lauf vom Mac (W49/P22 der App Navoq, Nutzerin 07.12.2026: OSM-Änderungen sollen zeitnah in den
# Daten der App sein – vom Mac, wöchentlich, nicht nachts, keine GitHub Actions). Die App holt ein neues Release selbst.
#
# Gedacht für einen LaunchAgent, der stündlich anstößt (werkzeuge/woche-einrichten.sh): Das Skript entscheidet selbst,
# ob es läuft, und endet sonst sofort – so holt es einen verpassten Termin beim nächsten Aufklappen nach.
# Es läuft nur, wenn alles gilt:
#   - der letzte erfolgreiche Lauf ist mindestens 7 Tage her (Stand in <ausgabe>/woche.json)
#   - zwischen 8 und 21 Uhr (nicht nachts), am Netzteil
#   - kein Prüflauf und kein TestFlight-Upload der App läuft, die Last des Macs liegt unter 2 je Kern
# Dann:
#   1. werkzeuge/daten-lauf.sh für die Länder der Woche: immer die aus „jede Woche“ in woche.txt, dazu reihum die
#      nächsten aus „reihum“ (so wenige, dass der Platz reicht – der Mac hat wenig frei)
#   2. Prüfstellen der App (Navoq skripte/pruefstellen.sh: gemeldete Stellen auf dem neuen Straßennetz Berlin) –
#      war eine Stelle schon behoben und ist jetzt wieder falsch, wird NICHT veröffentlicht
#   3. werkzeuge/release.sh --ja (prüft Größen und Prüfsummen, nimmt die übrigen Länder aus dem bisherigen Release mit)
#   4. Mitteilung auf dem Mac, Protokoll in <ausgabe>/woche.log
#
#   werkzeuge/woche.sh [--jetzt] [--land <land,land>] [--trocken] [--ausgabe <ordner>] [--navoq <pfad>]
#
#   --jetzt     Termin-, Uhrzeit- und Netzteil-Prüfung überspringen (von Hand, z. B. nach einer gemeldeten Stelle)
#   --land      nur diese Länder statt der Länder der Woche (mit --jetzt; zählt nicht als Wochenlauf)
#   --trocken   nur zeigen, was liefe (daten-lauf.sh und release.sh mit --trocken)
#   --ausgabe   Ausgabeordner (sonst $CYBERDECK_AUSGABE, sonst ~/Cyberdeck-Daten-Lauf)
#   --navoq     App-Repo Navoq (sonst $NAVOQ_REPO, sonst ~/Entwicklung/Navoq) – für die Prüfstellen
#
# Exit 0 auch, wenn nichts zu tun war (für launchd); 1 bei einem Fehler im Lauf, 4 bei einer Rückkehr eines Fehlers an
# einer Prüfstelle (nichts veröffentlicht).

# Läuft mit der bash von macOS (3.2). Wortaufteilung von Länderlisten ist gewollt.
# shellcheck disable=SC2086
set -euo pipefail

REPO_DATEN=$(cd "$(dirname "$0")/.." && pwd)
WERKZEUGE="$REPO_DATEN/werkzeuge"
AUSGABE=${CYBERDECK_AUSGABE:-$HOME/Cyberdeck-Daten-Lauf}
NAVOQ=${NAVOQ_REPO:-$HOME/Entwicklung/Navoq}
JETZT=0; TROCKEN=0; NUR_LAND=""
PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"   # launchd startet mit kurzem PATH (gh, osmium, swift)
export PATH
# Python mit pyosmium aus der Einrichtung von daten-lauf.sh, App-Repo mit den Erzeugern (Zweig aus auftrag.txt)
if [ -z "${PYTHON:-}" ] && [ -x "$HOME/.venv/cyberdeck-daten/bin/python3" ]; then
  export PYTHON="$HOME/.venv/cyberdeck-daten/bin/python3"
fi
export CYBERDECK_APP="${CYBERDECK_APP:-$HOME/Entwicklung/Cyberdeck}"

hilfe() { sed -n '2,/^$/p' "$0" | sed 's/^# \{0,1\}//'; exit "${1:-0}"; }
while [ $# -gt 0 ]; do
  case "$1" in
    --jetzt) JETZT=1 ;;
    --land) NUR_LAND=$(echo "${2:?}" | tr ',' ' '); JETZT=1; shift ;;
    --trocken) TROCKEN=1 ;;
    --ausgabe) AUSGABE=${2:?}; shift ;;
    --navoq) NAVOQ=${2:?}; shift ;;
    -h|--hilfe|--help) hilfe 0 ;;
    *) echo "Unbekannte Option: $1" >&2; hilfe 2 ;;
  esac
  shift
done

mkdir -p "$AUSGABE"
STAND="$AUSGABE/woche.json"
LOG="$AUSGABE/woche.log"
sag() { printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M')" "$*" | tee -a "$LOG"; }
melden() {  # Mitteilung auf dem Mac (nur Text des Laufs, keine Daten)
  osascript -e "display notification \"$1\" with title \"Kartendaten\"" > /dev/null 2>&1 || true
}
stand() {  # stand <schluessel> – Wert aus woche.json (leer, wenn nicht da)
  python3 -I -c 'import json, sys
try: print(json.load(open(sys.argv[1])).get(sys.argv[2], ""))
except (OSError, ValueError): print("")' "$STAND" "$1"
}

# ---------- 0. Darf er jetzt laufen? ----------

if [ "$JETZT" = 0 ]; then
  letzter=$(stand letzter_erfolg)
  if [ -n "$letzter" ] && [ $(( $(date +%s) - letzter )) -lt $(( 7 * 86400 )) ]; then exit 0; fi
  stunde=$((10#$(date +%H)))
  if [ "$stunde" -lt 8 ] || [ "$stunde" -ge 21 ]; then exit 0; fi
  pmset -g batt | head -1 | grep -q "AC Power" || exit 0
fi
# eine Sperre: der LaunchAgent stößt stündlich an, ein Lauf dauert länger
SPERRE="${TMPDIR:-/tmp}/cyberdeck-woche.sperre"
if ! mkdir "$SPERRE" 2> /dev/null; then
  if [ -n "$(find "$SPERRE" -maxdepth 0 -mmin +720 2> /dev/null)" ]; then rmdir "$SPERRE"; mkdir "$SPERRE"; else exit 0; fi
fi
trap 'rmdir "$SPERRE" 2> /dev/null || true' EXIT
# nicht neben einem Prüflauf oder TestFlight-Upload der App (sie brauchen den Mac, F35) und nicht unter Volllast
if ps -A -o command= | grep -Eq '^([^ ]*/)?bash [^ ]*skripte/(szenen|dauerlauf|bewegung|testflight)\.sh( |$)'; then
  [ "$JETZT" = 1 ] && echo "Ein Prüflauf oder Upload der App läuft – später noch einmal."
  exit 0
fi
last=$(sysctl -n vm.loadavg | awk '{ print int($2) }')
if [ "$last" -ge $(( $(sysctl -n hw.ncpu) * 2 )) ]; then
  [ "$JETZT" = 1 ] && echo "Der Mac ist ausgelastet (Last $last) – später noch einmal."
  exit 0
fi

# ---------- 1. Länder der Woche ----------

liste() {  # liste <abschnitt> – Kennungen nach „# <abschnitt>“ in woche.txt bis zur nächsten Überschrift
  awk -v a="# $1" '$0 == a { an = 1; next } /^#/ { an = 0 } an && NF { print $1 }' "$REPO_DATEN/woche.txt"
}
IMMER=$(liste "jede Woche" | tr '\n' ' ')
REIHUM=$(liste "reihum" | tr '\n' ' ')
JE_WOCHE=$(liste "reihum je Woche" | head -1); JE_WOCHE=${JE_WOCHE:-1}
set -- $REIHUM
ANZAHL=$#
POS=$(stand reihum_pos); POS=${POS:-0}
DAZU=""
i=0
while [ "$i" -lt "$JE_WOCHE" ] && [ "$ANZAHL" -gt 0 ]; do
  n=$(( (POS + i) % ANZAHL + 1 ))
  eval "DAZU=\"\$DAZU \${$n}\""
  i=$((i + 1))
done
LAENDER=$(echo $IMMER $DAZU)
[ -z "$NUR_LAND" ] || LAENDER=$(echo $NUR_LAND)
[ -n "$LAENDER" ] || { sag "woche.txt nennt keine Länder"; exit 1; }

sag "==== Wöchentlicher Lauf: $LAENDER"
TROCKEN_ARG=""; [ "$TROCKEN" = 1 ] && TROCKEN_ARG=--trocken
# Pakete früherer Läufe nicht noch einmal hochladen (release.sh nimmt alles aus pakete/); Platz ist knapp
[ "$TROCKEN" = 1 ] || rm -rf "$AUSGABE/pakete" "$AUSGABE/arbeit" "$AUSGABE/quellen"

bauen() {  # bauen <länder mit Leerzeichen> [--behalten]
  local laender="$1"; shift
  if ! "$WERKZEUGE/daten-lauf.sh" --land "$(echo $laender | tr ' ' ',')" --ausgabe "$AUSGABE" "$@" $TROCKEN_ARG \
       >> "$LOG" 2>&1; then
    sag "Daten-Lauf ($laender) gescheitert – nichts veröffentlicht (Protokoll: $AUSGABE/protokoll.txt)"
    melden "Wöchentlicher Lauf gescheitert – nichts veröffentlicht"
    rm -rf "$AUSGABE/arbeit" "$AUSGABE/quellen"
    exit 1
  fi
}

# ---------- 2. Berlin zuerst, mit den Prüfstellen der App (Liste lokal im App-Repo, nicht in Git) ----------
# Berlin behält sein Straßennetz bis nach den Prüfstellen; die übrigen Länder räumen je Land gleich auf (Platz)

BEHOBEN=""
REST=$LAENDER
case " $LAENDER " in
  *" berlin "*)
    REST=$(echo " $LAENDER " | sed 's/ berlin / /'); REST=$(echo $REST)
    bauen berlin --behalten
    PRUEF="$NAVOQ/pruefstellen-lokal.tsv"
    NETZ="$AUSGABE/arbeit/berlin/ergebnis"
    if [ "$TROCKEN" = 0 ] && [ -f "$PRUEF" ] && [ -d "$NETZ/strassennetz" ]; then
      ergebnis=$(NAVOQ_NETZ_SCAN="$NETZ" bash "$NAVOQ/skripte/pruefstellen.sh" "$PRUEF" | grep -E "^(behoben|NOCH FALSCH)" || true)
      printf '%s\n' "$ergebnis" >> "$LOG"
      # Rückfall: eine Stelle war in einem früheren Lauf behoben und ist jetzt wieder falsch
      rueckfall=$(ERGEBNIS="$ergebnis" python3 -I - "$STAND" <<'EOF2'
import json, os, sys
try: alt = json.load(open(sys.argv[1])).get("behoben", [])
except (OSError, ValueError): alt = []
falsch = [z.split("\t")[1] for z in os.environ["ERGEBNIS"].splitlines() if z.startswith("NOCH FALSCH") and "\t" in z]
print("\n".join(n for n in falsch if n in alt))
EOF2
)
      if [ -n "$rueckfall" ]; then
        sag "Prüfstelle wieder falsch – nichts veröffentlicht: $(echo $rueckfall)"
        melden "Prüfstelle wieder falsch – Kartendaten nicht veröffentlicht"
        rm -rf "$AUSGABE/arbeit" "$AUSGABE/quellen"
        exit 4
      fi
      BEHOBEN=$(printf '%s\n' "$ergebnis" | awk -F'\t' '$1 == "behoben" { print $2 }')
    fi
    [ "$TROCKEN" = 1 ] || rm -rf "$AUSGABE/arbeit"
    ;;
esac
[ -z "$REST" ] || bauen "$REST"
[ "$TROCKEN" = 1 ] || rm -rf "$AUSGABE/arbeit" "$AUSGABE/quellen"
if [ "$TROCKEN" = 1 ]; then
  sag "trocken – danach liefe: release.sh --ausgabe $AUSGABE --ja"
  exit 0
fi

# ---------- 3. Veröffentlichen ----------

if ! "$WERKZEUGE/release.sh" --ausgabe "$AUSGABE" --ja >> "$LOG" 2>&1; then
  sag "Release gescheitert (gh angemeldet? Protokoll: $LOG)"
  melden "Kartendaten gebaut, aber nicht veröffentlicht"
  exit 1
fi

# ---------- 4. Stand ----------

NEU_POS=$(( (POS + JE_WOCHE) % (ANZAHL > 0 ? ANZAHL : 1) ))
if [ -n "$NUR_LAND" ]; then NEU_POS=$POS; fi   # von Hand gewählte Länder: Reihe und Termin bleiben
NUR_LAND="$NUR_LAND" BEHOBEN="$BEHOBEN" python3 -I - "$STAND" "$NEU_POS" "$LAENDER" <<'EOF'
import json, os, sys, time
pfad, pos, laender = sys.argv[1], int(sys.argv[2]), sys.argv[3].split()
try: s = json.load(open(pfad))
except (OSError, ValueError): s = {}
if os.environ.get("NUR_LAND"): s.update({"von_hand": int(time.time()), "von_hand_laender": laender})
else: s.update({"letzter_erfolg": int(time.time()), "reihum_pos": pos, "laender": laender})
s.update({
          "behoben": sorted(set(s.get("behoben", [])) | {n for n in os.environ["BEHOBEN"].splitlines() if n})})
json.dump(s, open(pfad, "w"), ensure_ascii=False, indent=1)
EOF
sag "Veröffentlicht: $LAENDER"
melden "Neue Kartendaten veröffentlicht: $LAENDER"
