"""Hardware foutdiagnose en diepte-analyse voor SSDs."""

import re
import subprocess
from dataclasses import dataclass, field


@dataclass
class DmesgFault:
    """Gedecodeerde kernel dmesg foutmelding met ernstgraad en actie-advies."""

    title: str
    severity: str  # "KRITIEK", "WAARSCHUWING", "INFO"
    raw_line: str
    explanation: str
    action: str


@dataclass
class HardwareDiagReport:
    """Volledig hardware-diagnoserapport met root-cause analyse van een SSD."""

    device: str
    model: str
    serial: str
    capacity_bytes: int
    is_safe_mode: bool = False
    safe_mode_details: str | None = None
    is_read_only_locked: bool | None = None
    ata_error_count: int = 0
    phy_crc_errors: int = 0
    program_fail_count: int = 0
    erase_fail_count: int = 0
    reallocated_sectors: int = 0
    pending_sectors: int = 0
    uncorrectable_sectors: int = 0
    usb_current_ma: float | None = None
    usb_current_diag: str | None = None
    kernel_sense_errors: list[str] = field(default_factory=list)
    dmesg_faults: list[DmesgFault] = field(default_factory=list)
    selftest_status: str | None = None
    fault_summary: list[str] = field(default_factory=list)
    recommended_action: str = "Geen actie vereist"


DMESG_PATTERNS = [
    (
        r"Sense Key\s*:\s*Medium Error|ASC=0x11",
        "NAND Flash Fysieke Leesfout (Medium Error)",
        "KRITIEK",
        "Een NAND-geheugencel is onleesbaar (bad block/bitflip) die door ECC niet gecorrigeerd kon worden.",
        "Niet meer gebruiken voor data; draai een overschrijftest om herallocatie te testen.",
    ),
    (
        r"Sense Key\s*:\s*Hardware Error",
        "Hardware / Controller Fout",
        "KRITIEK",
        "De interne SSD-controller of interface heeft een hardwarestoring gemeld.",
        "Schijf is defect; controleer interne componenten of controller.",
    ),
    (
        r"Sense Key\s*:\s*Data Protect|Write Protect",
        "Hardware Write-Lock (Read-Only)",
        "KRITIEK",
        "De SSD heeft zichzelf op alleen-lezen gezet omdat de reserve-flashblokken op zijn.",
        "Schijf kan niet meer gewist of beschreven worden (End-of-Life).",
    ),
    (
        r"device descriptor read/\d+,\s*error\s*-\d+|device not accepting address",
        "USB Handshake / Voedingsfout",
        "WAARSCHUWING",
        "De USB-poort kan de bridge niet initialiseren door een spanningsdip of kabelstoring.",
        "Gebruik een kortere USB-kabel of een directe USB-poort op het moederbord.",
    ),
    (
        r"over-current condition|overcurrent",
        "USB Overstroom (Kortsluiting)",
        "KRITIEK",
        "Kortsluiting gedetecteerd op de voedingslijn van de SSD/adapter.",
        "Ontkoppel direct! Controleer PCB op doorgebrande condensatoren of sluiting.",
    ),
    (
        r"reset (SuperSpeed|high-speed|full-speed)?\s*USB device",
        "USB Bridge Link Reset",
        "WAARSCHUWING",
        "De USB-bridge verloor verbinding tijdens belasting en heeft zichzelf gereset.",
        "Sluit extra voeding aan of gebruik een kortere USB 3.0 kabel.",
    ),
    (
        r"hard resetting link|link is slow to respond|COMRESET failed",
        "SATA PHY Link Storing",
        "WAARSCHUWING",
        "De SATA-verbinding viel weg en de link is gereset door contact- of kabelruis.",
        "Reinig de SATA-contacten of vervang de USB-SATA adapter.",
    ),
    (
        r"failed to IDENTIFY|IDENTIFY failed",
        "ATA Identify Mislukt",
        "KRITIEK",
        "Schijf reageert niet op het identificatiecommando (Safe-Mode / FTL panic / geen stroom).",
        "Controleer 3.3V/5V voeding en controleer of controller in Safe-Mode staat.",
    ),
    (
        r"I/O error, dev \w+, sector \d+|Buffer I/O error",
        "Block I/O Lees-/Schrijffout",
        "KRITIEK",
        "Het OS kon een sector op de schijf niet lezen of schrijven.",
        "Fysieke bad sector op het opgegeven sectoradres.",
    ),
    (
        r"NCQ disabled|dropping to \d+\.\d+ Gbps",
        "SATA Link Snelheidsverlaging",
        "WAARSCHUWING",
        "SATA-snelheid automatisch verlaagd wegens te veel communicatiefouten op de bus.",
        "SATA-kabel is instabiel; test met een andere adapter.",
    ),
    (
        r"Unsupported sector size\s*\d+|bad sector size|logical block size\s*\d+\s*is not a power of two",
        "Corrupte Sector Size (Bridge / Controller Crash)",
        "KRITIEK",
        "De schijf of USB-bridge rapporteert een ongeldige sectorgrootte (onzinwaarde). Dit wijst op bitcorruptie op de SATA-bus, een gecrashte SSD-controller (firmware panic/ROM lock) of een slecht fysiek contact.",
        "Druk de SATA-stekker goed aan of reinig de contacten. Blijft dit terugkomen? Dan is de SSD-controller gecrasht.",
    ),
]


def diagnose_dmesg_lines(lines: list[str], target_device: str | None = None) -> list[DmesgFault]:
    """Analyseer dmesg regels en vertaal hardwarefouten naar duidelijke diagnoseberichten."""
    faults: list[DmesgFault] = []
    seen_titles = set()
    dev_name = target_device.rsplit("/", 1)[-1] if target_device else None

    for line in lines:
        if (
            dev_name
            and dev_name not in line
            and not any(k in line for k in ("USB", "over-current", "descriptor"))
        ):
            continue

        for pattern, title, severity, explanation, action in DMESG_PATTERNS:
            if title not in seen_titles and re.search(pattern, line, re.IGNORECASE):
                seen_titles.add(title)
                faults.append(
                    DmesgFault(
                        title=title,
                        severity=severity,
                        raw_line=line.strip(),
                        explanation=explanation,
                        action=action,
                    )
                )
    return faults


SAFE_MODE_PATTERNS = [
    (r"satafirm\s*s11", "Phison PS3111-S11 Controller in Safe-Mode (FTL/ROM panic)"),
    (r"sm225[89]\w*", "Silicon Motion Controller in ROM/Safe-Mode (NAND mapping corrupt)"),
    (r"sm224[68]\w*", "Silicon Motion Controller in ROM/Safe-Mode"),
    (r"ps311[012]\w*", "Phison Controller in Bootrom-modus"),
    (r"realtek\s*rl\w*", "Realtek Controller in Safe-Mode"),
    (r"mas09\w*|mas11\w*", "Maxio Controller in Safe-Mode"),
    (r"jmicron|jmf\w*", "JMicron Controller in ROM-modus"),
    (r"sandforce|200026bb", "SandForce Controller Panic Lock"),
    (r"gUerneS|generic", "Generieke USB Bridge zonder SSD communicatie / ontkoppeld"),
    (r"rom\s*mode|bootrom", "Controller gestart in Firmware ROM-modus"),
]


def check_safe_mode(model: str, capacity_bytes: int) -> tuple[bool, str | None]:
    """Detecteer of de SSD-controller in Safe-Mode / ROM-mode staat."""
    mod_low = model.lower().strip()
    for pattern, desc in SAFE_MODE_PATTERNS:
        if re.search(pattern, mod_low):
            return True, desc

    # Onrealistisch lage capaciteit (< 64 MB) bij onbekend model
    if 0 < capacity_bytes < 64 * 1024 * 1024 and ("ssd" not in mod_low):
        return (
            True,
            f"Verdachte ROM-capaciteit ({capacity_bytes} bytes) - Controller firmware niet geladen",
        )

    return False, None


def _get_attr(table: list[dict], attr_id: int) -> int:
    """Haal de numerieke raw-waarde van een SMART attribuut op uit de tabel."""
    for row in table:
        if row.get("id") == attr_id:
            val = row.get("raw", {}).get("value")
            if val is not None:
                try:
                    return int(val)
                except (ValueError, TypeError):
                    return 0
    return 0


def parse_hardware_attributes(raw_smart: dict) -> dict:
    """Haal hardware-specifieke SMART-foutattributen op."""
    table = raw_smart.get("ata_smart_attributes", {}).get("table", [])

    # Attr 199: UltraDMA CRC Error Count (SATA PHY / kabel storing)
    phy_crc = _get_attr(table, 199)

    # Attr 171/181: Program Fail Count (NAND schrijfblok fouten)
    prog_fail = max(_get_attr(table, 171), _get_attr(table, 181))

    # Attr 172/182: Erase Fail Count (NAND wisblok fouten)
    erase_fail = max(_get_attr(table, 172), _get_attr(table, 182))

    # Attr 5, 197, 198
    realloc = _get_attr(table, 5)
    pending = _get_attr(table, 197)
    uncorrectable = _get_attr(table, 198)

    # ATA Error Log count
    ata_errors = raw_smart.get("ata_smart_error_log", {}).get("summary", {}).get("count", 0)

    return {
        "phy_crc_errors": phy_crc,
        "program_fail_count": prog_fail,
        "erase_fail_count": erase_fail,
        "reallocated_sectors": realloc,
        "pending_sectors": pending,
        "uncorrectable_sectors": uncorrectable,
        "ata_error_count": ata_errors,
    }


def extract_kernel_errors(device_name: str, raw_lines: list[str] | None = None) -> list[str]:
    """Doorzoek dmesg naar specifieke hardware-, I/O-, sector- en Sense-fouten."""
    errors = []
    name = device_name.rsplit("/", 1)[-1] if device_name else "sda"
    if raw_lines is not None:
        lines = raw_lines
    else:
        cmd = ["dmesg", "--color=never"]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=5, check=False)
            lines = r.stdout.splitlines()
        except Exception:
            lines = []

    pattern = re.compile(
        rf"\b{re.escape(name)}\b|Unsupported sector size|Sense Key|Medium Error|Hardware Error|Buffer I/O|link reset|reset (SuperSpeed|high-speed|USB)|over-current|COMRESET|failed to IDENTIFY|dropping to \d+\.\d+ Gbps",
        re.IGNORECASE,
    )
    for line in lines[-200:]:
        if pattern.search(line):
            errors.append(line.strip())
    return errors[-10:]


def evaluate_usb_current(current_ma: float) -> tuple[str, str, str, str]:
    """Analyseert het gemeten USB-stroomverbruik (5V) en bepaalt de fysieke storing.

    Returns:
        (titel, severity, uitleg, actie)
    """
    if current_ma <= 15:
        return (
            "Geen Stroomopname (0 - 15 mA) — Zekering / Voedingslijn Onderbroken",
            "KRITIEK",
            "De SSD neemt vrijwel geen stroom op. De hoofdzekering (fuse/e-fuse/0-ohm weerstand) of spoel op de 5V ingang is doorgebrand.",
            "Inspecteer de PCB met multimeter bij de 5V connector; vervang of overbrug de doorgemeten zekering.",
        )
    elif current_ma < 75:
        return (
            "Zeer Lage Stroom (15 - 75 mA) — Buck Converter / PMIC Defect",
            "KRITIEK",
            "De SSD start de hoofdcontroller niet op. De DC-DC step-down converter levert geen 3.3V, 1.8V of core voltage.",
            "Meet de uitgangsspanningen op de spoelen (L1/L2) op de printplaat; vervang de voedings-IC (PMIC).",
        )
    elif current_ma <= 180:
        return (
            "Stabiele ROM Boot Stroom (75 - 180 mA) — Controller Panic / Firmware Lock",
            "WAARSCHUWING",
            "De controller krijgt stroom en draait zijn ROM-bootloader, maar kan de firmware op de NAND-flash niet inlezen (FTL corruptie of kapotte NAND CE-lijn).",
            "Verbind de Safe-Mode pads (short) en herprogrammeer de FTL/firmware met een Mass Production Tool (MPTool).",
        )
    elif current_ma <= 550:
        return (
            "Normaal Stroomverbruik (180 - 550 mA) — Voedingscircuits & Controller OK",
            "INFO",
            "Het stroomverbruik van de controller en NAND-chips ligt binnen de standaard fabrieksspecificaties.",
            "Voedingslijnen zijn in orde; focus diagnose op SATA-signalen, SMART en flashsectoren.",
        )
    else:
        return (
            f"Overmatige Stroomopname ({current_ma:.0f} mA) — Kortsluiting (MLCC Condensator)",
            "KRITIEK",
            "Er loopt gevaarlijk veel stroom door de SSD. Een ontkoppelcondensator (MLCC) of de hoofdcontroller ligt in kortsluiting (0 ohm naar GND).",
            "Ontkoppel direct! Gebruik alcohol (IPA) of een warmtecamera om de heet wordende condensator op te sporen en te verwijderen.",
        )


def diagnose_hardware(
    device: str,
    raw_smart: dict,
    capacity_bytes: int,
    model: str,
    serial: str,
    dmesg_lines: list[str] | None = None,
    usb_current_ma: float | None = None,
) -> HardwareDiagReport:
    """Voer een volledige automatische diagnose uit en combineer SMART, kernel dmesg en USB-stroommeting."""
    is_safe, safe_desc = check_safe_mode(model, capacity_bytes)
    hw_attrs = parse_hardware_attributes(raw_smart)
    kernel_errs = extract_kernel_errors(device, raw_lines=dmesg_lines)

    faults = []
    action = "SSD is fysiek in orde."
    current_diag = None

    if usb_current_ma is not None:
        c_title, c_sev, c_exp, c_act = evaluate_usb_current(usb_current_ma)
        current_diag = f"[{c_sev}] {c_title}: {c_exp}"
        faults.append(f"STROOMVERBRUIK ({usb_current_ma:.0f} mA): {c_title} — {c_exp}")
        if c_sev == "KRITIEK":
            action = c_act

    if is_safe:
        faults.append(f"CONTROLLER IN SAFE-MODE: {safe_desc}")
        action = "Controller firmware/FTL mapping corrupt. Herstel met Mass Production Tool (MPTool) vereist."

    if capacity_bytes == 0:
        faults.append(
            "0B CAPACITEIT: Schijf meldt geen opslagcapaciteit (SATA/NAND initialisatie mislukt)."
        )
        if action == "SSD is fysiek in orde.":
            action = "Controleer fysiek contact in de SATA-connector of 3.3V voedingslijn."

    if hw_attrs["phy_crc_errors"] > 0:
        faults.append(
            f"SATA PHY/CRC FOUTEN ({hw_attrs['phy_crc_errors']}x): Signaalstoring op de communicatielijn."
        )
        if action == "SSD is fysiek in orde.":
            action = "Vervang of reinig de SATA-datakabel / USB-SATA bridge connector."

    if hw_attrs["program_fail_count"] > 0 or hw_attrs["erase_fail_count"] > 0:
        faults.append(
            f"NAND PROGRAM/ERASE FAILS (P:{hw_attrs['program_fail_count']}, E:{hw_attrs['erase_fail_count']}): Fysieke NAND-cellen weigeren lading vast te houden."
        )
        action = "NAND-flash slijtage/defect. Schijf is onbetrouwbaar voor opslag."

    if hw_attrs["uncorrectable_sectors"] > 0 or hw_attrs["pending_sectors"] > 0:
        faults.append(
            f"BAD SECTORS (Uncorrectable: {hw_attrs['uncorrectable_sectors']}, Pending: {hw_attrs['pending_sectors']}): Onleesbare flashsectoren."
        )
        action = "Niet gebruiken voor data. Voer een volledige overschrijftest uit om eventuele herallocatie te forceren."

    if hw_attrs["ata_error_count"] > 0:
        faults.append(
            f"ATA ERROR LOG ({hw_attrs['ata_error_count']} commando-fouten geregistreerd)."
        )

    dmesg_faults = diagnose_dmesg_lines(kernel_errs if kernel_errs else (dmesg_lines or []), device)
    for df in dmesg_faults:
        faults.append(f"DMESG [{df.severity}]: {df.title} — {df.explanation}")

    if not faults:
        faults.append("Geen hardwarematige storingen of controller-panics gedetecteerd.")

    return HardwareDiagReport(
        device=device,
        model=model,
        serial=serial,
        capacity_bytes=capacity_bytes,
        is_safe_mode=is_safe,
        safe_mode_details=safe_desc,
        ata_error_count=hw_attrs["ata_error_count"],
        phy_crc_errors=hw_attrs["phy_crc_errors"],
        program_fail_count=hw_attrs["program_fail_count"],
        erase_fail_count=hw_attrs["erase_fail_count"],
        reallocated_sectors=hw_attrs["reallocated_sectors"],
        pending_sectors=hw_attrs["pending_sectors"],
        uncorrectable_sectors=hw_attrs["uncorrectable_sectors"],
        usb_current_ma=usb_current_ma,
        usb_current_diag=current_diag,
        kernel_sense_errors=kernel_errs,
        dmesg_faults=dmesg_faults,
        fault_summary=faults,
        recommended_action=action,
    )


def start_selftest(device: str, test_type: str = "short") -> tuple[bool, str]:
    """Start een ATA hardware zelftest via smartctl en geeft een beknopte statusregel terug."""
    cmd = ["smartctl", "-t", test_type, device]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=15, check=False)
        combined = (r.stdout + "\n" + r.stderr).strip()
        if r.returncode == 0 or "Testing has begun" in combined or "successful" in combined.lower():
            m = re.search(r"Please wait\s+(\d+\s+\w+)", combined, re.IGNORECASE)
            wait_str = f" (duurt ~{m.group(1)})" if m else ""
            return True, f"✓ Hardware zelftest ({test_type}) gestart op {device}{wait_str}."

        err_lines = [
            line.strip()
            for line in combined.splitlines()
            if line.strip()
            and not line.startswith("smartctl")
            and not line.startswith("Copyright")
            and not line.startswith("===")
        ]
        err_msg = err_lines[0] if err_lines else "Zelftest geweigerd door schijf/bridge"
        return False, f"⚠️ Zelftest mislukt: {err_msg[:60]}"
    except Exception as e:
        return False, f"⚠️ Fout bij starten zelftest: {str(e)[:60]}"
