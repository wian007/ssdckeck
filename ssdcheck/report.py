"""Opslag en reconstructie van testrapporten (.json, .txt en .png).

Slaat per geteste schijf een gedetailleerd JSON-bestand, een leesbaar tekstrapport
en de label-afbeelding op in de geconfigureerde rapportagemap.
"""

import json
from dataclasses import asdict
from pathlib import Path

from PIL import Image

from ssdcheck.types import (
    DiskIdentifiers,
    DiskResult,
    LongResult,
    QuickResult,
    SmartInfo,
)


def save_report(result: DiskResult, out_dir: Path, img: Image.Image | None = None) -> Path:
    """Sla het testresultaat op als .json, .txt en optioneel .png en geef het JSON-pad terug."""
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = result.timestamp.replace(":", "").replace("-", "")
    safe_serial = "".join(c for c in result.identifiers.serial if c.isalnum()) or "onbekend"
    base = out_dir / f"{safe_serial}_{stamp}"

    # 1. JSON met alle ruwe SMART-data, identifiers en teststatistieken
    base.with_suffix(".json").write_text(json.dumps(asdict(result), indent=2))

    # 2. Uitgebreid leesbaar auditrapport (.txt)
    g = result.grade
    sb = result.smart_before
    sa = result.smart_after
    notes_str = ", ".join(g.notes) if g.notes else "Geen (volledige score)"

    wear_b = (
        f"{sb.percent_life_remaining}%" if sb.percent_life_remaining is not None else "onbekend"
    )
    poh_b = f"{sb.power_on_hours} uur" if sb.power_on_hours is not None else "onbekend"
    cap_gb = (
        f"{round(sb.capacity_bytes / 1e9)} GB ({sb.capacity_bytes} bytes)"
        if sb.capacity_bytes
        else "onbekend"
    )

    txt_lines = [
        "============================================================",
        f"SSD TEST RAPPORT: {result.identifiers.serial}",
        "============================================================",
        f"Datum:             {result.timestamp}",
        f"Model:             {sb.model}",
        f"Serienummer:       {result.identifiers.serial}",
        f"Capaciteit:        {cap_gb}",
        f"WWN:               {result.identifiers.wwn or '-'}",
        f"FS-UUIDs (voor):   {', '.join(result.identifiers.fs_uuids) or '-'}",
        f"PTUUID (voor):     {result.identifiers.ptuuid or '-'}",
        f"Gewist (wiped):    {result.wiped}",
        "",
        "---------------- BEOORDELING ----------------",
        f"Cijfer:            {g.score}/10",
        f"Verdict:           {g.verdict}",
        f"Reparatie-status:  {g.repairability}",
        f"Redenen/Aftrek:    {notes_str}",
        "",
        "---------------- SMART VOORAF ----------------",
        f"Health passed:     {sb.health_passed}",
        f"Resterende wear:   {wear_b}",
        f"Draaiuren (POH):   {poh_b}",
        f"Reallocated:       {sb.reallocated_sectors}",
        f"Pending sectors:   {sb.pending_sectors}",
        f"Uncorrectable:     {sb.uncorrectable}",
    ]

    if sa is not None:
        wear_a = (
            f"{sa.percent_life_remaining}%" if sa.percent_life_remaining is not None else "onbekend"
        )
        poh_a = f"{sa.power_on_hours} uur" if sa.power_on_hours is not None else "onbekend"
        txt_lines.extend(
            [
                "",
                "---------------- SMART NA TEST ----------------",
                f"Health passed:     {sa.health_passed}",
                f"Resterende wear:   {wear_a}",
                f"Draaiuren (POH):   {poh_a}",
                f"Reallocated:       {sa.reallocated_sectors}",
                f"Pending sectors:   {sa.pending_sectors}",
                f"Uncorrectable:     {sa.uncorrectable}",
            ]
        )

    if result.long is not None:
        txt_lines.extend(
            [
                "",
                "---------------- LANGE TEST (BADBLOCKS) ----------------",
                f"Passed:            {result.long.passed}",
                f"Bytes getest:      {result.long.bytes_tested}",
                f"Aantal fouten:     {result.long.error_count}",
                f"Verify mismatch:   {result.long.verify_mismatch}",
                f"Foutmelding:       {result.long.error or 'geen'}",
            ]
        )

    base.with_suffix(".txt").write_text("\n".join(txt_lines) + "\n")

    # 3. Exacte label-afbeelding opslaan voor archief
    if img is not None:
        img.save(base.with_suffix(".png"))

    return base.with_suffix(".json")


def load_report(path: Path, recompute: bool = True) -> DiskResult:
    """Lees een JSON-rapport in en reconstrueer een DiskResult."""
    data = json.loads(path.read_text())
    ids = DiskIdentifiers(
        serial=data["identifiers"]["serial"],
        wwn=data["identifiers"].get("wwn"),
        fs_uuids=data["identifiers"].get("fs_uuids", []),
        ptuuid=data["identifiers"].get("ptuuid"),
    )
    sb = data["smart_before"]
    smart_before = SmartInfo(
        model=sb.get("model", "onbekend"),
        serial=sb.get("serial", ids.serial),
        wwn=sb.get("wwn"),
        capacity_bytes=sb.get("capacity_bytes", 0),
        health_passed=sb.get("health_passed"),
        power_on_hours=sb.get("power_on_hours"),
        reallocated_sectors=sb.get("reallocated_sectors"),
        pending_sectors=sb.get("pending_sectors"),
        uncorrectable=sb.get("uncorrectable"),
        percent_life_remaining=sb.get("percent_life_remaining"),
        raw=sb.get("raw", {}),
    )
    smart_after = None
    if data.get("smart_after"):
        sa = data["smart_after"]
        smart_after = SmartInfo(
            model=sa.get("model", "onbekend"),
            serial=sa.get("serial", ids.serial),
            wwn=sa.get("wwn"),
            capacity_bytes=sa.get("capacity_bytes", 0),
            health_passed=sa.get("health_passed"),
            power_on_hours=sa.get("power_on_hours"),
            reallocated_sectors=sa.get("reallocated_sectors"),
            pending_sectors=sa.get("pending_sectors"),
            uncorrectable=sa.get("uncorrectable"),
            percent_life_remaining=sa.get("percent_life_remaining"),
            raw=sa.get("raw", {}),
        )
    quick = QuickResult(
        passed=data["quick"]["passed"],
        reasons=data["quick"].get("reasons", []),
    )
    long_res = None
    if data.get("long"):
        long_dict = data["long"]
        long_res = LongResult(
            passed=long_dict["passed"],
            bytes_tested=long_dict.get("bytes_tested", 0),
            error_count=long_dict.get("error_count", 0),
            verify_mismatch=long_dict.get("verify_mismatch", False),
            error=long_dict.get("error"),
        )
    if recompute:
        from ssdcheck.grade import compute_grade

        grade = compute_grade(smart_before, smart_after, quick, long_res)
    else:
        g = data["grade"]
        from ssdcheck.types import Grade

        grade = Grade(
            score=g["score"],
            verdict=g["verdict"],
            repairability=g["repairability"],
            notes=g.get("notes", []),
        )
    return DiskResult(
        identifiers=ids,
        smart_before=smart_before,
        smart_after=smart_after,
        quick=quick,
        long=long_res,
        grade=grade,
        wiped=data.get("wiped", False),
        timestamp=data.get("timestamp", ""),
    )
