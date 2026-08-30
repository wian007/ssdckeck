import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DOTENV_PATH = PROJECT_ROOT / ".env"


def load_dotenv(path: Path) -> dict[str, str]:
    """Lees een simpel KEY=VALUE-bestand. Ontbreekt het, dan lege dict.

    Bestaat omdat sudo de omgeving wist: zo overleeft het printeradres een
    `sudo python -m ssdcheck.main` zonder dat je het elke keer meegeeft.
    """
    values: dict[str, str] = {}
    try:
        text = path.read_text()
    except OSError:
        return values
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def setting(name: str, default: str = "") -> str:
    """Echte omgevingsvariabele wint; anders .env; anders de default."""
    return os.environ.get(name) or _DOTENV.get(name, default)


_DOTENV = load_dotenv(DOTENV_PATH)

# Printer / label — adres NIET hardcoden; uit omgeving of .env
PRINTER_ADDRESS = setting("SSDCHECK_PRINTER_ADDRESS")
LABEL_MM = (89, 28)  # breedte x hoogte in mm (printrichting = lange zijde)
DPI = 203
# Theoretisch is 89 mm @203dpi = 711 dots; op de LW650 gemeten (spikes/spike_ycal.py)
# is ~710 bruikbaar. We houden 700 aan voor wat speling aan het eind.
LABEL_WIDTH_PX = 700
LABEL_HEIGHT_PX = round(28 / 25.4 * DPI)  # ~224

# BLE-printer, gekalibreerd met spikes/ op de LW650:
# - schrijf-characteristic ff02 (service ff00) accepteert TSPL II
# - de printkop is 28 mm breed; het label wordt dus 90 graden gedraaid geprint
# - de eerste 16 dots links vallen buiten de printbare zone -> beeld opschuiven
PRINTER_WRITE_CHAR = "00000000-0000-0000-0000-00000000ff02"
PRINT_X_OFFSET_DOTS = 16
PRINT_CHUNK_BYTES = 180

# Scoring-drempels
WEAR_CRITICAL_PCT = 10  # onder dit % resterende levensduur -> zwaar afstraffen
POH_PENALTY_START = 10000  # power-on hours vanaf hier aftrek
POH_PENALTY_PER = 10000  # elke extra POH_PENALTY_PER uur: -1 punt
REALLOC_PENALTY_PER = 1  # -1 punt per REALLOC_STEP herverdeelde sectoren
REALLOC_STEP = 10
LONG_TEST_PASSES = 1
LONG_TEST_MAX_ERRORS = (
    1  # Stop direct bij de eerste schijffout (bad block) tijdens destructieve test
)

# Paden
REPORT_DIR = Path.home() / "ssd_test" / "reports"

# Bootschijven die NOOIT aangeraakt mogen worden (naast auto-detectie)
BOOT_DISK_DENYLIST = {"nvme0n1"}
