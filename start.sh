#!/usr/bin/env bash
set -e

# Bepaal het absolute pad van het project
PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$PROJECT_DIR"

# Zorg dat /usr/sbin en /sbin in het PATH staan (smartctl en badblocks staan hier)
export PATH="$PATH:/usr/sbin:/sbin"

echo "============================================================"
echo "⚡ SSDCHECK — START & ENVIRONMENT SETUP ⚡"
echo "============================================================"

# 1. Controleer vereiste systeemtools (smartctl en badblocks)
MISSING_TOOLS=()
if ! command -v smartctl &>/dev/null; then
    MISSING_TOOLS+=("smartmontools")
fi
if ! command -v badblocks &>/dev/null; then
    MISSING_TOOLS+=("e2fsprogs")
fi

if [ ${#MISSING_TOOLS[@]} -gt 0 ]; then
    echo "⚠️  Ontbrekende systeempakketten gedetecteerd: ${MISSING_TOOLS[*]}"
    echo "Bezig met installeren via apt..."
    sudo apt update && sudo apt install -y "${MISSING_TOOLS[@]}"
    echo "✓ Systeempakketten succesvol geïnstalleerd."
fi

# 2. Controleer en maak Python virtuele omgeving (.venv) aan
if [ ! -d ".venv" ] || [ ! -f ".venv/bin/python" ]; then
    echo "📦 Virtuele Python-omgeving (.venv) aanmaken..."
    if ! command -v python3 &>/dev/null; then
        echo "FOUT: python3 is niet geïnstalleerd. Installeer met: sudo apt install python3 python3-venv"
        exit 1
    fi
    python3 -m venv .venv
    echo "✓ .venv aangemaakt."
    
    echo "📦 Afhankelijkheden installeren (bleak, pillow, qrcode, pytest)..."
    .venv/bin/pip install --upgrade pip
    .venv/bin/pip install -e ".[dev]"
    echo "✓ Afhankelijkheden geïnstalleerd."
else
    # Snelle check of ssdcheck geïnstalleerd is in venv
    if ! .venv/bin/python -c "import ssdcheck" &>/dev/null; then
        echo "📦 Package installeren in bestaande .venv..."
        .venv/bin/pip install -e ".[dev]"
    fi
fi

# 3. Zorg dat de reports map bestaat
mkdir -p "$PROJECT_DIR/reports"

# 4. Controleer root/sudo rechten (vereist voor schijftesten)
# Als het script niet als root draait, roep dan sudo aan voor de python uitvoering
PYTHON_BIN="$PROJECT_DIR/.venv/bin/python"

echo "🚀 Applicatie starten..."
echo "------------------------------------------------------------"

# Als er argumenten zijn meegegeven (zoals --dry-run of --once), geef die door.
# Zo niet, start standaard direct de interactieve TUI op.
if [ $# -eq 0 ]; then
    if [ "$EUID" -ne 0 ]; then
        exec sudo env PATH="$PATH" "$PYTHON_BIN" -m ssdcheck.main --tui
    else
        exec "$PYTHON_BIN" -m ssdcheck.main --tui
    fi
else
    if [ "$EUID" -ne 0 ]; then
        exec sudo env PATH="$PATH" "$PYTHON_BIN" -m ssdcheck.main "$@"
    else
        exec "$PYTHON_BIN" -m ssdcheck.main "$@"
    fi
fi
