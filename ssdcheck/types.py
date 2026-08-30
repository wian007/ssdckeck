"""Datatypes en dataclasses voor de ssdcheck testpijplijn.

Definieert de datastructuren voor schijfidentificatie, SMART-metingen,
testresultaten, scoring (cijfer 1-10) en samengestelde eindrapporten.
"""

from dataclasses import dataclass, field


@dataclass
class DiskIdentifiers:
    """Unieke identificatiekenmerken van een aangesloten schijf.

    Attributen:
        serial: Serienummer van de schijf (uit SMART of lsblk).
        wwn: World Wide Name identifier indien beschikbaar.
        fs_uuids: Bestaande filesystem-UUID's, vastgelegd vóór de destructieve wipe.
        ptuuid: Partitietabel-UUID, eveneens vastgelegd vóór het wissen.
    """

    serial: str
    wwn: str | None
    fs_uuids: list[str] = field(default_factory=list)
    ptuuid: str | None = None


@dataclass
class SmartInfo:
    """Gestructureerde SMART-status en levensduurparameters van een schijf.

    Attributen:
        model: Modelnaam van de schijf (bv. "Samsung SSD 860 EVO 500GB").
        serial: Serienummer gerapporteerd door de SMART-firmware.
        wwn: Geformatteerde WWN-string.
        capacity_bytes: Totale opslagcapaciteit in bytes.
        health_passed: Algemene SMART-gezondheid (True, False of None indien onleesbaar).
        power_on_hours: Aantal ingeschakelde uren (Power-On Hours).
        reallocated_sectors: Aantal herverdeelde slechte sectoren (Attr 5).
        pending_sectors: Aantal sectoren in afwachting van herverdeling (Attr 197).
        uncorrectable: Aantal niet-corrigeerbare fouten (Attr 198).
        percent_life_remaining: Resterende levensduurpercentage (0-100%).
        raw: Volledig onbewerkt JSON-dict afkomstig van smartctl.
    """

    model: str
    serial: str
    wwn: str | None
    capacity_bytes: int
    health_passed: bool | None
    power_on_hours: int | None
    reallocated_sectors: int | None
    pending_sectors: int | None
    uncorrectable: int | None
    percent_life_remaining: int | None
    raw: dict = field(default_factory=dict)


@dataclass
class QuickResult:
    """Resultaat van de initiële niet-destructieve screeningstest.

    Attributen:
        passed: Geeft aan of de schijf door de snelle screening is gekomen.
        reasons: Lijst met redenen/notities bij eventuele afkeuring.
    """

    passed: bool
    reasons: list[str] = field(default_factory=list)


@dataclass
class LongResult:
    """Resultaat van de destructieve badblocks schrijf- en leestest.

    Attributen:
        passed: Geeft aan of de volledige badblocks pass foutloos is voltooid.
        bytes_tested: Aantal gecontroleerde bytes.
        error_count: Aantal gedetecteerde beschadigde blokken.
        verify_mismatch: Geeft aan of er data-corruptie/verificatiefouten waren.
        error: Foutmelding indien de test voortijdig is afgebroken.
    """

    passed: bool
    bytes_tested: int
    error_count: int
    verify_mismatch: bool
    error: str | None = None


@dataclass
class Grade:
    """Eindoordeel en cijfertoekenning van de geteste schijf.

    Attributen:
        score: Kwaliteitsscore van 1 tot 10.
        verdict: Eindoordeel ("PASS" of "FAIL").
        repairability: Herstelstatus ("OK", "GEREPAREERD" of "DEFECT").
        notes: Toelichting op puntenaftrek of gedetecteerde afwijkingen.
    """

    score: int
    verdict: str
    repairability: str
    notes: list[str] = field(default_factory=list)


@dataclass
class DiskResult:
    """Volledig geaggregeerd testrapport van een geteste SSD.

    Attributen:
        identifiers: Identificatiegegevens (serienummer, UUID's).
        smart_before: SMART-meting voorafgaand aan de test.
        smart_after: SMART-nameting na de destructieve schrijftest.
        quick: Resultaat van de snelle screening.
        long: Resultaat van de lange badblocks test (None bij quick fail).
        grade: Berekend cijfer en repareerbaarheidsstatus.
        wiped: Geeft aan of de data daadwerkelijk overschreven/gewist is.
        timestamp: ISO-8601 tijdstempel van de testuitvoering.
    """

    identifiers: DiskIdentifiers
    smart_before: SmartInfo
    smart_after: SmartInfo | None
    quick: QuickResult
    long: LongResult | None
    grade: Grade
    wiped: bool
    timestamp: str
