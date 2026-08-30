"""Volledige TUI (Terminal User Interface) voor ssdcheck.

Biedt in één scherm:
- Tab 1: Live USB-SSD detectie, SMART-monitoring, testuitvoering, live /sys/block I/O monitor, dmesg -w pane & activiteitenlog
- Tab 2: Geschiedenis van alle eerdere tests met live herprinten en preview
- Tab 3: Diepe Hardware Foutdiagnose, Stroommeting & Live Kernel dmesg Stream met Decoder
- Tab 4: Bluetooth printer scanner, configuratie (.env) en testprint
"""

import contextlib
import curses
import datetime
import os
import subprocess
import threading
import time
from pathlib import Path

from ssdcheck import config
from ssdcheck.disk_guard import UnsafeDeviceError, assert_safe_to_wipe
from ssdcheck.disk_watch import all_usb_devices, usb_disks
from ssdcheck.grade import compute_grade
from ssdcheck.hardware_diag import (
    HardwareDiagReport,
    diagnose_dmesg_lines,
    diagnose_hardware,
    evaluate_usb_current,
    start_selftest,
)
from ssdcheck.label_render import render_label
from ssdcheck.long_test import run_long_test
from ssdcheck.quick_test import run_quick_test
from ssdcheck.report import load_report, save_report
from ssdcheck.smart import collect_identifiers, read_smart
from ssdcheck.types import DiskResult, LongResult


class TUIState:
    def __init__(self):
        self.lock = threading.Lock()
        self.active_tab = 0  # 0: Live, 1: History, 2: Diag, 3: Printer, 4: dmesg
        self.dry_run = False
        self.auto_test = False
        self.running = True

        # Live tab state
        self.current_device = None
        self.current_phase = "Wachten op USB-SSD..."
        self.is_testing = False
        self.current_smart = None
        self.current_grade = None
        self.last_result = None
        self.logs: list[str] = []

        # Hardware Diagnose state
        self.hardware_diag: HardwareDiagReport | None = None
        self.diag_message = ""
        self.input_current_modal: bool = False
        self.input_current_text: str = ""
        self.input_current_choice_idx: int = 0
        self.input_current_manual_mode: bool = False
        self.measured_usb_current_ma: float | None = None

        # Live I/O monitor state (/sys/block/<dev>/stat)
        self.io_read_gb = 0.0
        self.io_write_gb = 0.0
        self.io_read_speed_mbs = 0.0
        self.io_write_speed_mbs = 0.0
        self.io_test_start_write_gb = 0.0
        self.io_test_start_read_gb = 0.0
        self.io_progress_pct = None

        # dmesg state
        self.dmesg_logs: list[str] = []
        self.dmesg_proc: subprocess.Popen | None = None
        self.dmesg_scroll_offset = 0
        self.dmesg_autoscroll = True
        self.show_dmesg_diag_overlay = False

        # History tab state
        self.history_files: list[Path] = []
        self.history_items: list[DiskResult] = []
        self.selected_history_idx = 0
        self.history_message = ""

        # Test management state & abort triggers
        self.test_stop_event = threading.Event()
        self.active_test_proc: subprocess.Popen | None = None
        self.confirm_wipe_device: str | None = None
        self.confirm_wipe_smart = None

        # Printer tab state
        self.printer_address = config.PRINTER_ADDRESS or "Niet ingesteld (auto-scan)"
        self.printers_found: list[tuple[int, str, str]] = []
        self.selected_printer_idx = 0
        self.is_scanning_printers = False
        self.printer_message = ""

    def abort_current_test(self, reason: str = "Schijf lostrokken"):
        """Breekt een actieve test DIRECT af en beëindigt achtergrondprocessen."""
        with self.lock:
            self.test_stop_event.set()
            proc = self.active_test_proc
            if proc and proc.poll() is None:
                with contextlib.suppress(Exception):
                    proc.terminate()
                    proc.kill()
            self.is_testing = False
            self.current_phase = f"Test gestopt: {reason}"
            self.current_device = None
            self.current_smart = None
            self.current_grade = None
            self.io_read_speed_mbs = 0.0
            self.io_write_speed_mbs = 0.0
            self.io_progress_pct = None
        self.log(f"⚠️ {reason}! Test direct beëindigd. Wachten op USB-SSD...")

    def log(self, msg: str):
        stamp = datetime.datetime.now().strftime("%H:%M:%S")
        with self.lock:
            self.logs.append(f"[{stamp}] {msg}")
            if len(self.logs) > 100:
                self.logs.pop(0)

    def add_dmesg(self, line: str):
        with self.lock:
            self.dmesg_logs.append(line)
            if len(self.dmesg_logs) > 1000:
                self.dmesg_logs.pop(0)

    def refresh_history(self):
        with self.lock:
            report_dir = config.REPORT_DIR
            if not report_dir.exists():
                self.history_files = []
                self.history_items = []
                return

            files = sorted(report_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
            self.history_files = files
            items = []
            for f in files:
                with contextlib.suppress(Exception):
                    items.append(load_report(f, recompute=True))
            self.history_items = items
            if self.selected_history_idx >= len(self.history_items):
                self.selected_history_idx = max(0, len(self.history_items) - 1)


def read_block_stat(dev: str) -> tuple[int, int] | None:
    stat_file = Path(f"/sys/block/{dev}/stat")
    if not stat_file.is_file():
        return None
    with contextlib.suppress(Exception):
        parts = stat_file.read_text().split()
        if len(parts) >= 7:
            return int(parts[2]), int(parts[6])
    return None


def io_stat_worker(state: TUIState):
    """Monitort continu /sys/block/<dev>/stat voor live GB en MB/s feedback."""
    last_dev = None
    last_read_sec = 0
    last_write_sec = 0
    last_time = time.time()

    while state.running:
        time.sleep(1.0)
        dev = state.current_device
        if not dev:
            with state.lock:
                state.io_read_speed_mbs = 0.0
                state.io_write_speed_mbs = 0.0
            last_dev = None
            continue

        stat = read_block_stat(dev)
        now = time.time()
        dt = max(0.1, now - last_time)

        if stat is not None:
            r_sec, w_sec = stat
            r_gb = (r_sec * 512) / 1e9
            w_gb = (w_sec * 512) / 1e9

            if last_dev == dev:
                r_diff_bytes = max(0, (r_sec - last_read_sec) * 512)
                w_diff_bytes = max(0, (w_sec - last_write_sec) * 512)
                r_speed = (r_diff_bytes / dt) / 1e6
                w_speed = (w_diff_bytes / dt) / 1e6
            else:
                r_speed = 0.0
                w_speed = 0.0

            progress = None
            if state.is_testing and state.current_smart and state.current_smart.capacity_bytes > 0:
                cap_gb = state.current_smart.capacity_bytes / 1e9
                written_in_test = max(0.0, w_gb - state.io_test_start_write_gb)
                progress = min(100.0, (written_in_test / cap_gb) * 100.0)

            with state.lock:
                state.io_read_gb = r_gb
                state.io_write_gb = w_gb
                state.io_read_speed_mbs = r_speed
                state.io_write_speed_mbs = w_speed
                state.io_progress_pct = progress

            last_read_sec = r_sec
            last_write_sec = w_sec
            last_dev = dev
            last_time = now


def worker_loop(state: TUIState):
    """Achtergrondthread voor SSD detectie en automatische testflow."""
    known_disks: set[str] = set()

    while state.running:
        try:
            current_disks = usb_disks()
            all_usb = all_usb_devices()
        except Exception:
            current_disks = set()
            all_usb = {}

        if not current_disks and all_usb and not state.is_testing:
            zero_b_devs = [name for name, sz in all_usb.items() if sz in ("0B", "0", None)]
            if zero_b_devs:
                dev = zero_b_devs[0]
                with state.lock:
                    state.current_device = dev
                    state.current_phase = f"/dev/{dev} (0B: klik SSD goed in adapter)"
        elif not current_disks and not all_usb and not state.is_testing:
            with state.lock:
                if state.current_device is not None:
                    state.current_device = None
                    state.current_phase = "Wachten op USB-SSD..."

        removed = known_disks - current_disks
        for dev in removed:
            state.log(f"Schijf /dev/{dev} ontkoppeld.")
            with state.lock:
                was_testing_this = state.current_device == dev and state.is_testing

            if was_testing_this:
                state.abort_current_test(reason=f"Schijf /dev/{dev} lostrokken")
            else:
                with state.lock:
                    if state.current_device == dev:
                        state.current_device = None
                        state.current_phase = "Wachten op USB-SSD..."

        inserted = current_disks - known_disks
        for dev in inserted:
            sz = all_usb.get(dev, "")
            state.log(f"USB-SSD gereed voor test: /dev/{dev} ({sz})")
            with state.lock:
                state.current_device = dev

            # Voer direct hardware analyse uit bij detectie
            with contextlib.suppress(Exception):
                sm = read_smart(f"/dev/{dev}")
                diag = diagnose_hardware(
                    f"/dev/{dev}", sm.raw, sm.capacity_bytes, sm.model, sm.serial
                )
                with state.lock:
                    state.current_smart = sm
                    state.hardware_diag = diag

            if state.auto_test and not state.is_testing:
                if state.dry_run:
                    run_test_pipeline(state, dev)
                else:
                    with state.lock:
                        state.confirm_wipe_device = dev
                        state.confirm_wipe_smart = sm
                    state.log(f"⚠️ Schijf /dev/{dev} gedetecteerd: bevestiging vereist vóór wissen.")

        known_disks = current_disks
        time.sleep(1.2)


def dmesg_worker(state: TUIState):
    """Achtergrondthread die continu de kernel logs volgt via dmesg -w."""
    cmd = ["dmesg", "-w", "-T", "--color=never"]
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        state.dmesg_proc = proc
        if proc.stdout:
            for line in iter(proc.stdout.readline, ""):
                if not state.running:
                    break
                line = line.strip()
                if line:
                    state.add_dmesg(line)

        err = proc.stderr.read() if proc.stderr else ""
        if err and "Operation not permitted" in err:
            state.add_dmesg(
                "[dmesg: vereist root/sudo om kernelbuffer te lezen. Start via ./start.sh]"
            )
        elif err:
            state.add_dmesg(f"[dmesg melding: {err.strip()}]")
    except Exception as e:
        state.add_dmesg(f"[dmesg niet beschikbaar: {e}]")


def run_test_pipeline(state: TUIState, dev_name: str):
    """Voert de volledige testflow uit voor een schijf."""
    device = f"/dev/{dev_name}"
    with state.lock:
        state.test_stop_event.clear()
        state.is_testing = True
        state.current_device = dev_name
        state.current_phase = f"Veiligheidscheck op {device}..."

    stat = read_block_stat(dev_name)
    if stat:
        with state.lock:
            state.io_test_start_read_gb = (stat[0] * 512) / 1e9
            state.io_test_start_write_gb = (stat[1] * 512) / 1e9

    state.log(f"Start testprocedure voor {device} (dry_run={state.dry_run})")

    try:
        assert_safe_to_wipe(device, denylist=config.BOOT_DISK_DENYLIST)
    except UnsafeDeviceError as e:
        state.log(f"AFGEWEZEN: {e}")
        with state.lock:
            state.current_phase = f"Fout: {e}"
            state.is_testing = False
        return

    if state.test_stop_event.is_set() or not Path(device).exists():
        state.log(f"Test op {device} geannuleerd: schijf is losgetrokken.")
        with state.lock:
            state.is_testing = False
            state.current_device = None
            state.current_phase = "Schijf lostrokken: test geannuleerd."
        return

    with state.lock:
        state.current_phase = "Identifiers & SMART inlezen..."

    try:
        identifiers = collect_identifiers(device)
        quick, smart_before = run_quick_test(device)
        diag = diagnose_hardware(
            device,
            smart_before.raw,
            smart_before.capacity_bytes,
            smart_before.model,
            smart_before.serial,
        )
    except Exception as e:
        state.log(f"Fout bij uitlezen {device}: {e}")
        with state.lock:
            state.current_phase = f"SMART fout: {e}"
            state.is_testing = False
        return

    with state.lock:
        state.current_smart = smart_before
        state.hardware_diag = diag

    smart_after, long_res, wiped = None, None, False

    if quick.passed:
        if state.dry_run:
            state.log(f"Dry-run: destructieve test overgeslagen voor {device}")
            with state.lock:
                state.current_phase = "Dry-run voltooid (wissen overgeslagen)"
        else:
            try:
                assert_safe_to_wipe(device, denylist=config.BOOT_DISK_DENYLIST)
            except UnsafeDeviceError as e:
                state.log(f"Veiligheidscheck mislukt voor wissen: {e}")
                with state.lock:
                    state.current_phase = f"Wissen afgebroken: {e}"
                    state.is_testing = False
                return

            with state.lock:
                state.current_phase = "Destructieve schrijf+verify test (badblocks)..."
            state.log(f"Destructieve badblocks test gestart op {device}...")
            wiped = True
            try:

                def _on_proc(p):
                    with state.lock:
                        state.active_test_proc = p

                long_res = run_long_test(
                    device,
                    smart_before.capacity_bytes,
                    stop_event=state.test_stop_event,
                    on_process_created=_on_proc,
                )
                if (
                    state.test_stop_event.is_set()
                    or not Path(device).exists()
                    or (long_res and long_res.error and "lostrokken" in long_res.error.lower())
                ):
                    state.log(
                        f"⚠️ Schijf {device} lostrokken tijdens badblocks test! Test direct beëindigd."
                    )
                    with state.lock:
                        state.is_testing = False
                        state.current_device = None
                        state.current_phase = (
                            "Schijf lostrokken: test geannuleerd. Wachten op USB-SSD..."
                        )
                    return

                if not long_res.passed:
                    state.log(
                        f"⚠️ Destructieve test DIRECT AFGEBROKEN wegens schijffout ({long_res.error or f'{long_res.error_count} bad blocks'})."
                    )
                else:
                    state.log("✓ Destructieve badblocks test voltooid (0 fouten).")
            except Exception as e:
                long_res = LongResult(False, 0, 0, False, error=f"Afgebroken: {e}")
                state.log(f"⚠️ Destructieve test fout: {e}")

        if state.test_stop_event.is_set() or not Path(device).exists():
            state.log(f"Test op {device} geannuleerd: schijf is losgetrokken.")
            with state.lock:
                state.is_testing = False
                state.current_device = None
                state.current_phase = "Schijf lostrokken: test geannuleerd. Wachten op USB-SSD..."
            return

        with state.lock:
            state.current_phase = "SMART na-test uitlezen..."
        smart_after = read_smart(device)
    else:
        state.log(f"Snelle screening FAIL: {', '.join(quick.reasons)}")

    with state.lock:
        state.current_phase = "Beoordeling berekenen & rapport opslaan..."

    grade = compute_grade(smart_before, smart_after, quick, long_res)
    timestamp = datetime.datetime.now().isoformat(timespec="seconds")
    result = DiskResult(
        identifiers,
        smart_before,
        smart_after,
        quick,
        long_res,
        grade,
        wiped=wiped,
        timestamp=timestamp,
    )

    img = render_label(result)
    save_report(result, config.REPORT_DIR, img=img)
    state.refresh_history()

    with state.lock:
        state.current_grade = grade
        state.last_result = result
        state.current_phase = "Label printen..."

    if state.dry_run:
        state.log(f"Dry-run: label als PNG bewaard in {config.REPORT_DIR}")
    else:
        from ssdcheck.printer import print_label

        try:
            print_label(img)
            state.log("Label succesvol via Bluetooth geprint!")
        except Exception as e:
            state.log(f"Printen faalde ({e}); afbeelding bewaard in reports/")

    reasons_str = f" ({', '.join(grade.notes)})" if grade.notes else ""
    state.log(
        f"RESULTAAT: Cijfer {grade.score}/10 {grade.verdict} {grade.repairability}{reasons_str}"
    )

    with state.lock:
        state.current_phase = "Klaar! Verwijder de schijf voor de volgende."
        state.is_testing = False


def scan_printers_async(state: TUIState):
    """Scant op BLE-printers in een aparte thread."""

    def _run():
        from ssdcheck.printer import find_printers

        with state.lock:
            state.is_scanning_printers = True
            state.printer_message = "Bezig met zoeken naar BLE-printers (10s)..."
        state.log("BLE-printer scan gestart...")
        try:
            hits = find_printers(timeout=10.0)
            with state.lock:
                state.printers_found = hits
                if hits:
                    state.printer_message = (
                        f"{len(hits)} printer(s) gevonden! Selecteer en druk op [Enter]."
                    )
                else:
                    state.printer_message = "Geen printers gevonden. Staat de printer aan?"
            state.log(f"BLE-scan voltooid: {len(hits)} apparaten gevonden.")
        except Exception as e:
            with state.lock:
                state.printer_message = f"Fout bij scannen: {e}"
            state.log(f"Fout bij BLE-scan: {e}")
        finally:
            with state.lock:
                state.is_scanning_printers = False

    t = threading.Thread(target=_run, daemon=True)
    t.start()


def print_test_label_async(state: TUIState, result: DiskResult | None = None):
    """Print een label in een achtergrondthread."""

    def _run():
        if result is None:
            from ssdcheck.types import (
                DiskIdentifiers,
                LongResult,
                QuickResult,
                SmartInfo,
            )

            ids = DiskIdentifiers(serial="TEST_LABEL_123", wwn=None)
            smart = SmartInfo(
                "123inkt LW650 Test", ids.serial, None, 500000000000, True, 1000, 0, 0, 0, 100
            )
            res = DiskResult(
                ids,
                smart,
                smart,
                QuickResult(True),
                LongResult(True, 0, 0, False),
                compute_grade(smart, smart, QuickResult(True), LongResult(True, 0, 0, False)),
                wiped=False,
                timestamp=datetime.datetime.now().isoformat(timespec="seconds"),
            )
        else:
            res = result

        img = render_label(res)
        state.log(f"Afdrukken label voor {res.identifiers.serial}...")
        from ssdcheck.printer import print_label

        try:
            print_label(img)
            state.log("✓ Label succesvol afgedrukt!")
            with state.lock:
                state.history_message = "✓ Label succesvol afgedrukt!"
        except Exception as e:
            state.log(f"Printen mislukt: {e}")
            with state.lock:
                state.history_message = f"Printen mislukt: {e}"

    t = threading.Thread(target=_run, daemon=True)
    t.start()


# ==============================================================================
# CURSES UI RENDERING
# ==============================================================================


def init_colors():
    """Initialiseer de curses kleurparen voor het dashboard."""
    curses.start_color()
    curses.use_default_colors()
    curses.init_pair(1, curses.COLOR_CYAN, -1)  # Header / Borders
    curses.init_pair(2, curses.COLOR_GREEN, -1)  # Success / PASS
    curses.init_pair(3, curses.COLOR_RED, -1)  # Failure / Error
    curses.init_pair(4, curses.COLOR_YELLOW, -1)  # Warning / POH
    curses.init_pair(5, curses.COLOR_BLACK, curses.COLOR_CYAN)  # Selected row
    curses.init_pair(6, curses.COLOR_WHITE, curses.COLOR_BLUE)  # Tab active
    curses.init_pair(7, curses.COLOR_MAGENTA, -1)  # Special tags


def safe_addstr(stdscr, y: int, x: int, text: str, attr: int = 0):
    """Veilig afdrukken binnen schermgrenzen zonder curses.error exceptions."""
    try:
        max_y, max_x = stdscr.getmaxyx()
        if y < 0 or y >= max_y or x < 0 or x >= max_x:
            return
        avail = max_x - x
        if y == max_y - 1:
            avail = min(avail, max_x - x - 1)
        if avail <= 0:
            return
        chunk = text[:avail]
        if attr:
            stdscr.addstr(y, x, chunk, attr)
        else:
            stdscr.addstr(y, x, chunk)
    except curses.error:
        pass


def draw_header(stdscr, state: TUIState, width: int):
    """Teken de bovenste navigatiebalk met titel, tabs, dry-run indicator en root-status."""
    title = " ⚡ SSDCHECK — AUTOMATISCHE SSD TEST & LABELPRINTER ⚡ "
    mode = " [DRY-RUN] " if state.dry_run else " [LIVE WISSEN] "
    mode_color = curses.color_pair(4) if state.dry_run else curses.color_pair(3)

    is_root = (os.geteuid() == 0) if hasattr(os, "geteuid") else False
    root_str = "[ROOT: JA] " if is_root else "[GEEN ROOT ⚠️] "
    root_color = curses.color_pair(2) if is_root else curses.color_pair(4)

    safe_addstr(stdscr, 0, 0, title.ljust(width)[: width - 1], curses.color_pair(6) | curses.A_BOLD)

    # 4 Tabs totaal (compacte labels bij smalle terminals)
    if width < 90:
        tabs = [
            (" [1] Monitor ", 0),
            (" [2] Historie ", 1),
            (" [3] HW & dmesg ", 2),
            (" [4] Printer ", 3),
        ]
    else:
        tabs = [
            (" [1] ⚡ Live Monitor ", 0),
            (" [2] 📜 Geschiedenis ", 1),
            (" [3] 🔬 Hardware & dmesg ", 2),
            (" [4] 🖨️ Printer Scanner ", 3),
        ]

    x = 1
    y = 1
    right_info_len = len(mode) + len(root_str) + 2
    for tab_label, tab_id in tabs:
        if x + len(tab_label) >= width - right_info_len:
            break
        if state.active_tab == tab_id:
            safe_addstr(stdscr, y, x, tab_label, curses.color_pair(5) | curses.A_BOLD)
        else:
            safe_addstr(stdscr, y, x, tab_label, curses.A_DIM)
        x += len(tab_label) + 1

    mode_x = max(x + 1, width - len(mode) - len(root_str) - 1)
    if mode_x < width - 1:
        safe_addstr(stdscr, y, mode_x, mode, mode_color | curses.A_BOLD)
    root_x = max(mode_x + len(mode), width - len(root_str) - 1)
    if root_x < width - 1:
        safe_addstr(stdscr, y, root_x, root_str, root_color | curses.A_BOLD)

    try:
        stdscr.attron(curses.color_pair(1))
        stdscr.hline(2, 0, curses.ACS_HLINE, max(0, width - 1))
        stdscr.attroff(curses.color_pair(1))
    except curses.error:
        pass


def draw_footer(stdscr, state: TUIState, height: int, width: int):
    y = height - 1
    if state.active_tab == 0:
        help_text = (
            " [1-4/Tab] Tabs | [Space] Test starten | [D] Dry-run | [A] Auto-test | [Q] Afsluiten "
        )
    elif state.active_tab == 1:
        help_text = " [↑/↓] Rapport | [P/Enter] Label herprinten | [R] Herladen | [1-4] Tabs | [Q] Afsluiten "
    elif state.active_tab == 2:
        help_text = " [A] Analyse | [I] Stroom (mA) | [Space] Auto-scroll | [↑/↓] Log | [D] Decoder | [C] Wis | [1-4] Tabs | [Q] Afsluiten "
    else:
        help_text = " [S] Scan | [Enter] Selecteer printer (.env) | [T] Testlabel | [1-4] Tabs | [Q] Afsluiten "

    safe_addstr(stdscr, y, 0, help_text.ljust(width)[: width - 1], curses.color_pair(6))


def render_tab_live(stdscr, state: TUIState, max_y: int, max_x: int):
    left_w = min(54, max(30, max_x // 2)) if max_x >= 75 else max_x - 3
    right_x = left_w + 2
    right_w = max_x - right_x - 2

    # Box 1: Status & Schijf
    if max_y >= 9:
        safe_addstr(
            stdscr,
            3,
            1,
            ("┌── HUIDIGE APPARAATSTATUS " + "─" * left_w)[: left_w - 1] + "┐",
            curses.color_pair(1) | curses.A_BOLD,
        )
        for row in range(4, min(9, max_y - 2)):
            safe_addstr(stdscr, row, 1, "│", curses.color_pair(1) | curses.A_BOLD)
            safe_addstr(stdscr, row, left_w, "│", curses.color_pair(1) | curses.A_BOLD)
        safe_addstr(
            stdscr,
            min(9, max_y - 2),
            1,
            ("└──" + "─" * (left_w - 2))[: left_w - 1] + "┘",
            curses.color_pair(1) | curses.A_BOLD,
        )

        dev_str = (
            f"/dev/{state.current_device}" if state.current_device else "Geen USB-SSD gekoppeld"
        )
        safe_addstr(stdscr, 4, 3, "Apparaat     : ")
        safe_addstr(
            stdscr,
            4,
            18,
            dev_str[: left_w - 20],
            curses.color_pair(2) | curses.A_BOLD if state.current_device else curses.A_DIM,
        )

        safe_addstr(stdscr, 5, 3, "Fase         : ")
        phase_color = curses.color_pair(4) if state.is_testing else curses.color_pair(2)
        safe_addstr(stdscr, 5, 18, state.current_phase[: left_w - 20], phase_color | curses.A_BOLD)

        safe_addstr(stdscr, 6, 3, "Auto-Start   : ")
        safe_addstr(
            stdscr,
            6,
            18,
            "Aan (direct testen)" if state.auto_test else "Uit (handmatig)",
            curses.A_NORMAL,
        )

        safe_addstr(stdscr, 7, 3, "Dry-Run Mode : ")
        safe_addstr(
            stdscr,
            7,
            18,
            "AAN (veilig oefenen)" if state.dry_run else "UIT (DESTRUCTIEF)",
            curses.A_NORMAL,
        )

    # Box 2: SMART & Resultaat
    if max_y >= 19:
        safe_addstr(
            stdscr,
            10,
            1,
            ("┌── SMART STATISTIEKEN & BEOORDELING " + "─" * left_w)[: left_w - 1] + "┐",
            curses.color_pair(1) | curses.A_BOLD,
        )
        for row in range(11, min(19, max_y - 2)):
            safe_addstr(stdscr, row, 1, "│", curses.color_pair(1) | curses.A_BOLD)
            safe_addstr(stdscr, row, left_w, "│", curses.color_pair(1) | curses.A_BOLD)
        safe_addstr(
            stdscr,
            min(19, max_y - 2),
            1,
            ("└──" + "─" * (left_w - 2))[: left_w - 1] + "┘",
            curses.color_pair(1) | curses.A_BOLD,
        )

        if state.current_smart:
            sm = state.current_smart
            cap_gb = f"{round(sm.capacity_bytes / 1e9)} GB"
            wear = f"{sm.percent_life_remaining}%" if sm.percent_life_remaining is not None else "?"
            poh = f"{sm.power_on_hours} u" if sm.power_on_hours is not None else "?"
            realloc = sm.reallocated_sectors if sm.reallocated_sectors is not None else 0
            pending = sm.pending_sectors if sm.pending_sectors is not None else 0

            safe_addstr(stdscr, 11, 3, f"Model / SN   : {sm.model[:16]} (SN:{sm.serial[:10]})")
            safe_addstr(
                stdscr,
                12,
                3,
                f"Capaciteit   : {cap_gb:<8} Health: {'OK' if sm.health_passed else 'FAIL'}",
            )
            safe_addstr(stdscr, 13, 3, f"Wear (Life)  : {wear:<8} Draaiuren: {poh}")
            safe_addstr(stdscr, 14, 3, f"Reallocated  : {realloc:<8} Pending: {pending}")
        else:
            safe_addstr(stdscr, 12, 4, "Sluit een USB-SSD aan om SMART te laden.", curses.A_DIM)

        if state.current_grade:
            g = state.current_grade
            verdict_color = curses.color_pair(2) if g.verdict == "PASS" else curses.color_pair(3)
            safe_addstr(stdscr, 16, 3, "CIJFER       : ")
            safe_addstr(
                stdscr,
                16,
                18,
                f"{g.score}/10   {g.verdict}   ({g.repairability})",
                verdict_color | curses.A_BOLD,
            )
            notes = ", ".join(g.notes) if g.notes else "Geen minpunten"
            safe_addstr(stdscr, 17, 3, f"Aftrek/Info  : {notes[: left_w - 18]}")
        else:
            safe_addstr(stdscr, 16, 3, "CIJFER       : Nog niet beoordeeld", curses.A_DIM)

    # Box 3: Live I/O
    if max_y >= 25:
        box3_end = min(27, max_y - 2)
        safe_addstr(
            stdscr,
            20,
            1,
            ("┌── ⚡ LIVE I/O & SNELHEID " + "─" * left_w)[: left_w - 1] + "┐",
            curses.color_pair(1) | curses.A_BOLD,
        )
        for row in range(21, box3_end):
            safe_addstr(stdscr, row, 1, "│", curses.color_pair(1) | curses.A_BOLD)
            safe_addstr(stdscr, row, left_w, "│", curses.color_pair(1) | curses.A_BOLD)
        safe_addstr(
            stdscr,
            box3_end,
            1,
            ("└──" + "─" * (left_w - 2))[: left_w - 1] + "┘",
            curses.color_pair(1) | curses.A_BOLD,
        )

        read_str = f"{state.io_read_gb:.2f} GB ({state.io_read_speed_mbs:.1f} MB/s)"
        write_str = f"{state.io_write_gb:.2f} GB ({state.io_write_speed_mbs:.1f} MB/s)"
        safe_addstr(stdscr, 21, 3, f"Gelezen      : {read_str}")
        safe_addstr(stdscr, 22, 3, f"Geschreven   : {write_str}")

        if state.io_progress_pct is not None:
            pct = state.io_progress_pct
            bar_len = 16
            filled = round((pct / 100.0) * bar_len)
            bar_str = "█" * filled + "░" * (bar_len - filled)
            safe_addstr(stdscr, 24, 3, "Test Voortg. : ")
            safe_addstr(
                stdscr, 24, 18, f"[{bar_str}] {pct:.1f}%", curses.color_pair(2) | curses.A_BOLD
            )
        else:
            safe_addstr(stdscr, 24, 3, "Test Voortg. : Standby (geen actieve test)", curses.A_DIM)

    # Rechterpaneel
    if right_w >= 20 and max_x >= 75 and max_y >= 10:
        total_right_rows = max_y - 5
        dmesg_h = max(4, total_right_rows // 2)
        dmesg_y_start = 3
        dmesg_y_end = dmesg_y_start + dmesg_h
        safe_addstr(
            stdscr,
            dmesg_y_start,
            right_x,
            ("┌── KERNEL LOG (dmesg -w) " + "─" * right_w)[: right_w - 1] + "┐",
            curses.color_pair(4) | curses.A_BOLD,
        )
        for row in range(dmesg_y_start + 1, min(dmesg_y_end, max_y - 2)):
            safe_addstr(stdscr, row, right_x, "│", curses.color_pair(4) | curses.A_BOLD)
            safe_addstr(stdscr, row, max_x - 2, "│", curses.color_pair(4) | curses.A_BOLD)
        safe_addstr(
            stdscr,
            min(dmesg_y_end, max_y - 2),
            right_x,
            ("└──" + "─" * (right_w - 4))[: right_w - 1] + "┘",
            curses.color_pair(4) | curses.A_BOLD,
        )

        dmesg_lines = state.dmesg_logs[-(dmesg_h - 2) :]
        if not dmesg_lines:
            safe_addstr(
                stdscr,
                dmesg_y_start + 1,
                right_x + 2,
                "Wachten op kernel logberichten...",
                curses.A_DIM,
            )
        else:
            for i, line in enumerate(dmesg_lines):
                safe_addstr(stdscr, dmesg_y_start + 1 + i, right_x + 2, line[: right_w - 4])

        app_y_start = dmesg_y_end + 1
        app_y_end = max_y - 2
        if app_y_end > app_y_start + 1:
            safe_addstr(
                stdscr,
                app_y_start,
                right_x,
                ("┌── APPLICATIE ACTIVITEITENLOG " + "─" * right_w)[: right_w - 1] + "┐",
                curses.color_pair(1) | curses.A_BOLD,
            )
            for row in range(app_y_start + 1, app_y_end):
                safe_addstr(stdscr, row, right_x, "│", curses.color_pair(1) | curses.A_BOLD)
                safe_addstr(stdscr, row, max_x - 2, "│", curses.color_pair(1) | curses.A_BOLD)
            safe_addstr(
                stdscr,
                app_y_end,
                right_x,
                ("└──" + "─" * (right_w - 4))[: right_w - 1] + "┘",
                curses.color_pair(1) | curses.A_BOLD,
            )

            app_lines = state.logs[-(app_y_end - app_y_start - 1) :]
            for i, line in enumerate(app_lines):
                safe_addstr(stdscr, app_y_start + 1 + i, right_x + 2, line[: right_w - 4])


def render_tab_diagnose(stdscr, state: TUIState, max_y: int, max_x: int):
    """Tab 3: Diepe Hardware Foutdiagnose & Live Kernel dmesg Stream."""
    dmesg_faults = diagnose_dmesg_lines(state.dmesg_logs, state.current_device)
    diag = state.hardware_diag

    if not diag:
        all_usb = all_usb_devices()
        dev_name = state.current_device or (next(iter(all_usb.keys())) if all_usb else None)
        if dev_name or dmesg_faults:
            diag = diagnose_hardware(
                device=f"/dev/{dev_name}" if dev_name else "/dev/sda",
                raw_smart={},
                capacity_bytes=0,
                model="USB-SATA Bridge / Onbekend",
                serial="Onbekend",
                dmesg_lines=state.dmesg_logs,
                usb_current_ma=state.measured_usb_current_ma,
            )
            if dmesg_faults:
                diag.dmesg_faults = dmesg_faults

    # Bepaal layout: split view bij max_x >= 80, anders stacked
    is_split = max_x >= 80
    left_w = min(48, max_x // 2 - 1) if is_split else max_x - 3
    right_x = left_w + 2 if is_split else 1
    right_w = (max_x - right_x - 1) if is_split else max_x - 3

    # Linkerpaneel / Bovenpaneel: Hardware Diagnose
    safe_addstr(
        stdscr,
        3,
        1,
        ("┌── 🔬 DIEPE HARDWARE DIAGNOSE " + "─" * left_w)[: left_w - 1] + "┐",
        curses.color_pair(1) | curses.A_BOLD,
    )
    left_h = max_y - 2 if is_split else min(15, max_y // 2 + 1)
    for row in range(4, left_h):
        safe_addstr(stdscr, row, 1, "│", curses.color_pair(1) | curses.A_BOLD)
        safe_addstr(stdscr, row, left_w, "│", curses.color_pair(1) | curses.A_BOLD)
    safe_addstr(
        stdscr,
        left_h,
        1,
        ("└──" + "─" * (left_w - 2))[: left_w - 1] + "┘",
        curses.color_pair(1) | curses.A_BOLD,
    )

    dev_title = (
        diag.device
        if diag
        else (f"/dev/{state.current_device}" if state.current_device else "USB-SATA")
    )
    model_title = diag.model if diag else "Onbekend"
    serial_title = diag.serial if diag else "Onbekend"
    cap_title = (
        f"{round(diag.capacity_bytes / 1e9)} GB"
        if (diag and diag.capacity_bytes > 0)
        else "0B / Onbekend"
    )

    safe_addstr(stdscr, 4, 3, f"Apparaat   : {dev_title}")
    safe_addstr(stdscr, 5, 3, f"Model / SN : {model_title[:14]} ({serial_title[:10]})")
    safe_addstr(stdscr, 6, 3, f"Capaciteit : {cap_title}")

    # 1. Controller status
    safe_addstr(stdscr, 8, 3, "1. CONTROLLER & FIRMWARE:", curses.A_UNDERLINE | curses.A_BOLD)
    if diag and diag.is_safe_mode:
        safe_addstr(
            stdscr,
            9,
            5,
            f"⚠️ ALARM: {(diag.safe_mode_details or '')[: left_w - 8]}",
            curses.color_pair(3) | curses.A_BOLD,
        )
    elif any(df.severity == "KRITIEK" for df in dmesg_faults):
        safe_addstr(
            stdscr, 9, 5, "⚠️ ALARM: Storing in kernel log!", curses.color_pair(3) | curses.A_BOLD
        )
    elif diag and diag.capacity_bytes > 0:
        safe_addstr(
            stdscr, 9, 5, "✓ Normaal: Controller firmware OK.", curses.color_pair(2) | curses.A_BOLD
        )
    else:
        safe_addstr(
            stdscr,
            9,
            5,
            "⚠️ Geen SMART antwoord (voeding/busfout)",
            curses.color_pair(4) | curses.A_BOLD,
        )

    # 2. Voeding & USB Stroomverbruik
    safe_addstr(
        stdscr, 11, 3, "2. VOEDING & STROOMVERBRUIK (5V):", curses.A_UNDERLINE | curses.A_BOLD
    )
    if state.measured_usb_current_ma is not None:
        c_val = state.measured_usb_current_ma
        c_title, c_sev, _c_exp, _ = evaluate_usb_current(c_val)
        c_col = (
            curses.color_pair(3)
            if c_sev == "KRITIEK"
            else (curses.color_pair(4) if c_sev == "WAARSCHUWING" else curses.color_pair(2))
        )
        safe_addstr(
            stdscr, 12, 5, f"⚡ {c_val:.0f} mA ➜ {c_title[: left_w - 14]}", c_col | curses.A_BOLD
        )
    else:
        safe_addstr(stdscr, 12, 5, "⚡ Druk op [I] om stroom in mA te kiezen", curses.A_DIM)

    # 3. NAND Flash & PHY
    if left_h > 17:
        safe_addstr(stdscr, 14, 3, "3. NAND FLASH & SATA PHY:", curses.A_UNDERLINE | curses.A_BOLD)
        if diag and diag.capacity_bytes > 0:
            safe_addstr(
                stdscr,
                15,
                5,
                f"Bad Sectors : {diag.uncorrectable_sectors}/{diag.pending_sectors} (Unc/Pend)",
            )
            safe_addstr(
                stdscr,
                16,
                5,
                f"P/E Fails   : {diag.program_fail_count}/{diag.erase_fail_count} | CRC: {diag.phy_crc_errors}",
            )
        else:
            safe_addstr(stdscr, 15, 5, "NAND/PHY status niet opvraagbaar.", curses.A_DIM)

    # 4. Advies & Actieplan
    adv_y = 18 if left_h > 21 else (14 if left_h <= 17 else 17)
    if adv_y < left_h - 2:
        safe_addstr(stdscr, adv_y, 3, "4. AANBEVOLEN ACTIE:", curses.A_UNDERLINE | curses.A_BOLD)
        action_text = (
            diag.recommended_action
            if (diag and diag.recommended_action != "Geen actie vereist")
            else (dmesg_faults[0].action if dmesg_faults else "Geen actie vereist.")
        )
        safe_addstr(
            stdscr,
            adv_y + 1,
            5,
            f"➜ {action_text[: left_w - 8]}",
            curses.color_pair(4) | curses.A_BOLD,
        )

    if state.diag_message:
        safe_addstr(
            stdscr,
            left_h - 1,
            3,
            state.diag_message.strip().splitlines()[0][: left_w - 6],
            curses.color_pair(4) | curses.A_BOLD,
        )

    # Rechterpaneel / Onderpaneel: Live Kernel dmesg Stream
    dmesg_y_start = 3 if is_split else left_h + 1
    dmesg_y_end = max_y - 2
    if dmesg_y_end > dmesg_y_start + 2:
        status_tag = "[AUTO-SCROLL: AAN]" if state.dmesg_autoscroll else "[PAUZE / SCROLL]"
        diag_tag = (
            f" [⚠️ {len(dmesg_faults)} FOUTEN - [D] DECODER] "
            if dmesg_faults
            else " [DRUK [D] VOOR DECODER] "
        )
        header = f"┌── 🛰️ LIVE KERNEL LOG (dmesg -w) ── {status_tag}{diag_tag}"
        safe_addstr(
            stdscr,
            dmesg_y_start,
            right_x,
            (header + "─" * right_w)[: right_w - 1] + "┐",
            curses.color_pair(4) | curses.A_BOLD,
        )
        for row in range(dmesg_y_start + 1, dmesg_y_end):
            safe_addstr(stdscr, row, right_x, "│", curses.color_pair(4) | curses.A_BOLD)
            safe_addstr(
                stdscr, row, right_x + right_w - 1, "│", curses.color_pair(4) | curses.A_BOLD
            )
        safe_addstr(
            stdscr,
            dmesg_y_end,
            right_x,
            ("└──" + "─" * (right_w - 2))[: right_w - 1] + "┘",
            curses.color_pair(4) | curses.A_BOLD,
        )

        visible_lines = dmesg_y_end - dmesg_y_start - 1
        total_lines = len(state.dmesg_logs)

        if total_lines == 0:
            safe_addstr(
                stdscr,
                dmesg_y_start + 2,
                right_x + 2,
                "Wachten op kernel logberichten... (start via ./start.sh)",
                curses.A_DIM,
            )
        else:
            if state.dmesg_autoscroll:
                start_idx = max(0, total_lines - visible_lines)
            else:
                max_scroll = max(0, total_lines - visible_lines)
                start_idx = max(0, min(max_scroll, state.dmesg_scroll_offset))

            for i in range(visible_lines):
                line_idx = start_idx + i
                if line_idx < total_lines:
                    line_str = state.dmesg_logs[line_idx]
                    is_crit = any(
                        k in line_str
                        for k in (
                            "Medium Error",
                            "Hardware Error",
                            "Buffer I/O",
                            "over-current",
                            "Unsupported sector",
                            "failed to IDENTIFY",
                        )
                    )
                    is_warn = any(
                        k in line_str.lower() for k in ("error", "fail", "reset", "timeout", "slow")
                    )
                    row_y = dmesg_y_start + 1 + i
                    if is_crit:
                        safe_addstr(
                            stdscr,
                            row_y,
                            right_x + 2,
                            line_str[: right_w - 4],
                            curses.color_pair(3) | curses.A_BOLD,
                        )
                    elif is_warn:
                        safe_addstr(
                            stdscr,
                            row_y,
                            right_x + 2,
                            line_str[: right_w - 4],
                            curses.color_pair(4),
                        )
                    else:
                        safe_addstr(stdscr, row_y, right_x + 2, line_str[: right_w - 4])

    # Overlay als gebruiker op [D] heeft gedrukt
    if state.show_dmesg_diag_overlay:
        ov_w = min(84, max_x - 4)
        fault_count = max(1, len(dmesg_faults))
        ov_h = min(fault_count * 3 + 5, max_y - 6)
        ov_x = max(2, (max_x - ov_w) // 2)
        ov_y = max(2, (max_y - ov_h) // 2)
        safe_addstr(
            stdscr,
            ov_y,
            ov_x,
            ("┌── 🔬 KERNEL DMESG FOUTANALYSE & DECODER " + "─" * ov_w)[: ov_w - 1] + "┐",
            curses.color_pair(5) | curses.A_BOLD,
        )
        for r in range(ov_y + 1, ov_y + ov_h - 1):
            safe_addstr(
                stdscr,
                r,
                ov_x,
                ("│" + " " * (ov_w - 2) + "│")[:ov_w],
                curses.color_pair(5) | curses.A_BOLD,
            )
        safe_addstr(
            stdscr,
            ov_y + ov_h - 1,
            ov_x,
            ("└── [Druk op [D] om venster te sluiten] " + "─" * ov_w)[: ov_w - 1] + "┘",
            curses.color_pair(5) | curses.A_BOLD,
        )

        if not dmesg_faults:
            safe_addstr(
                stdscr,
                ov_y + 2,
                ov_x + 3,
                "✓ Geen hardwarefouten of time-outs gedetecteerd in dmesg!",
                curses.color_pair(2) | curses.A_BOLD,
            )
        else:
            cur_r = ov_y + 2
            for f in dmesg_faults:
                if cur_r >= ov_y + ov_h - 2:
                    break
                f_color = curses.color_pair(3) if f.severity == "KRITIEK" else curses.color_pair(4)
                safe_addstr(
                    stdscr, cur_r, ov_x + 3, f"[{f.severity}] {f.title}", f_color | curses.A_BOLD
                )
                safe_addstr(stdscr, cur_r + 1, ov_x + 5, f"➜ {f.explanation[: ov_w - 8]}")
                cur_r += 3


def render_tab_history(stdscr, state: TUIState, max_y: int, max_x: int):
    """Render Tab 1: Geschiedenis en herprinten van eerdere testrapporten."""
    list_w = min(50, max_x // 2) if max_x >= 70 else max_x - 3
    right_x = list_w + 2
    right_w = max_x - right_x - 2

    safe_addstr(
        stdscr,
        3,
        1,
        ("┌── EERDERE TESTRAPPORTEN " + "─" * list_w)[: list_w - 1] + "┐",
        curses.color_pair(1) | curses.A_BOLD,
    )
    for row in range(4, max_y - 2):
        safe_addstr(stdscr, row, 1, "│", curses.color_pair(1) | curses.A_BOLD)
        safe_addstr(stdscr, row, list_w, "│", curses.color_pair(1) | curses.A_BOLD)
    safe_addstr(
        stdscr,
        max_y - 2,
        1,
        ("└──" + "─" * (list_w - 2))[: list_w - 1] + "┘",
        curses.color_pair(1) | curses.A_BOLD,
    )

    if not state.history_items:
        safe_addstr(stdscr, 5, 3, "Geen testrapporten gevonden.", curses.A_DIM)
    else:
        visible_rows = max_y - 7
        start_idx = max(0, state.selected_history_idx - (visible_rows // 2))
        for i, item in enumerate(state.history_items[start_idx : start_idx + visible_rows]):
            idx = start_idx + i
            g = item.grade
            sb = item.smart_before
            cap = f"{round(sb.capacity_bytes / 1e9):>4}GB"
            verdict = g.verdict
            score = f"{g.score:>2}/10"
            date = item.timestamp[:10]
            row_str = f" {date} {cap} {sb.model[:12]:<12} {score} {verdict}"

            if idx == state.selected_history_idx:
                safe_addstr(
                    stdscr,
                    4 + i,
                    2,
                    row_str.ljust(list_w - 3)[: list_w - 3],
                    curses.color_pair(5) | curses.A_BOLD,
                )
            else:
                safe_addstr(stdscr, 4 + i, 2, row_str[: list_w - 3])

    if right_w > 20 and max_x >= 70:
        safe_addstr(
            stdscr,
            3,
            right_x,
            ("┌── RAPPORT DETAILS & HERPRINTEN " + "─" * right_w)[: right_w - 1] + "┐",
            curses.color_pair(1) | curses.A_BOLD,
        )
        for row in range(4, max_y - 2):
            safe_addstr(stdscr, row, right_x, "│", curses.color_pair(1) | curses.A_BOLD)
            safe_addstr(stdscr, row, max_x - 2, "│", curses.color_pair(1) | curses.A_BOLD)
        safe_addstr(
            stdscr,
            max_y - 2,
            right_x,
            ("└──" + "─" * (right_w - 4))[: right_w - 1] + "┘",
            curses.color_pair(1) | curses.A_BOLD,
        )

        if state.history_items and 0 <= state.selected_history_idx < len(state.history_items):
            item = state.history_items[state.selected_history_idx]
            g = item.grade
            sb = item.smart_before
            cap = f"{round(sb.capacity_bytes / 1e9)} GB"
            wear = f"{sb.percent_life_remaining}%" if sb.percent_life_remaining is not None else "?"
            poh = f"{sb.power_on_hours} u" if sb.power_on_hours is not None else "?"

            safe_addstr(stdscr, 4, right_x + 2, f"Serienummer  : {item.identifiers.serial}")
            safe_addstr(stdscr, 5, right_x + 2, f"Model        : {sb.model}")
            safe_addstr(stdscr, 6, right_x + 2, f"Capaciteit   : {cap}   Draaiuren: {poh}")
            safe_addstr(
                stdscr,
                7,
                right_x + 2,
                f"Wear (Life)  : {wear}   Realloc: {sb.reallocated_sectors or 0}",
            )
            safe_addstr(
                stdscr, 8, right_x + 2, f"Datum test   : {item.timestamp}  Gewist: {item.wiped}"
            )

            verdict_color = curses.color_pair(2) if g.verdict == "PASS" else curses.color_pair(3)
            safe_addstr(stdscr, 10, right_x + 2, "CIJFER       : ")
            safe_addstr(
                stdscr,
                10,
                right_x + 17,
                f"{g.score}/10   {g.verdict}   ({g.repairability})",
                verdict_color | curses.A_BOLD,
            )

            reasons = ", ".join(g.notes) if g.notes else "Geen minpunten (volledige score)"
            safe_addstr(stdscr, 11, right_x + 2, f"Redenen/Aftrek: {reasons[: right_w - 18]}")

            safe_addstr(stdscr, 13, right_x + 2, "Acties:", curses.A_UNDERLINE)
            safe_addstr(stdscr, 14, right_x + 4, "[P / Enter] Label opnieuw naar printer sturen")
            safe_addstr(
                stdscr, 15, right_x + 4, "[R]         Herberekenen met nieuwste score-regels"
            )

            if state.history_message:
                safe_addstr(
                    stdscr,
                    17,
                    right_x + 2,
                    state.history_message,
                    curses.color_pair(4) | curses.A_BOLD,
                )


def render_tab_printer(stdscr, state: TUIState, max_y: int, max_x: int):
    """Render Tab 4: Bluetooth printer scanner, configuratie (.env) en testprint."""
    safe_addstr(
        stdscr,
        3,
        1,
        ("┌── BLUETOOTH LABELPRINTER BEHEER " + "─" * max_x)[: max_x - 3] + "┐",
        curses.color_pair(1) | curses.A_BOLD,
    )
    for row in range(4, max_y - 2):
        safe_addstr(stdscr, row, 1, "│", curses.color_pair(1) | curses.A_BOLD)
        safe_addstr(stdscr, row, max_x - 2, "│", curses.color_pair(1) | curses.A_BOLD)
    safe_addstr(
        stdscr,
        max_y - 2,
        1,
        ("└──" + "─" * (max_x - 4))[: max_x - 3] + "┘",
        curses.color_pair(1) | curses.A_BOLD,
    )

    safe_addstr(stdscr, 4, 3, f"Huidig printeradres in .env : {state.printer_address}")
    safe_addstr(
        stdscr,
        5,
        3,
        "Ondersteund model           : 123inkt LW650 / Labelife BLE (203 dpi, 28x89 mm)",
    )

    safe_addstr(stdscr, 7, 3, "Acties:", curses.A_UNDERLINE)
    safe_addstr(stdscr, 8, 5, "[S] Start Bluetooth-scan naar printers in de buurt")
    safe_addstr(stdscr, 9, 5, "[T] Stuur een test-afdruk naar de geconfigureerde printer")
    safe_addstr(stdscr, 10, 5, "[Enter] Koppel geselecteerde printer uit de lijst hieronder")

    if state.printer_message:
        safe_addstr(stdscr, 12, 3, state.printer_message, curses.color_pair(4) | curses.A_BOLD)

    safe_addstr(stdscr, 14, 3, "Gevonden Bluetooth-apparaten:", curses.A_UNDERLINE)
    if not state.printers_found:
        if state.is_scanning_printers:
            safe_addstr(stdscr, 16, 5, "Bezig met scannen...", curses.color_pair(4))
        else:
            safe_addstr(
                stdscr, 16, 5, "Nog geen scan uitgevoerd. Druk op [S] om te zoeken.", curses.A_DIM
            )
    else:
        for i, (score, addr, name) in enumerate(state.printers_found[: max_y - 20]):
            label = f"  [{score:>2} pt]  {addr}  -  {name}"
            if i == state.selected_printer_idx:
                safe_addstr(
                    stdscr,
                    16 + i,
                    3,
                    label.ljust(max_x - 8)[: max_x - 8],
                    curses.color_pair(5) | curses.A_BOLD,
                )
            else:
                safe_addstr(stdscr, 16 + i, 3, label[: max_x - 8])


def render_confirm_wipe_modal(stdscr, state: TUIState, max_y: int, max_x: int):
    """Toont een opvallende waarschuwingsmodal voordat er destructief gewist wordt."""
    dev = state.confirm_wipe_device
    if not dev:
        return

    sm = state.confirm_wipe_smart
    model = sm.model if sm else "USB Opslagapparaat"
    serial = sm.serial if sm else "Onbekend"
    cap_gb = (sm.capacity_bytes / 1e9) if sm and sm.capacity_bytes > 0 else 0

    w = min(74, max_x - 4)
    h = min(17, max_y - 4)
    x = max(2, (max_x - w) // 2)
    y = max(2, (max_y - h) // 2)

    for r in range(y, y + h):
        safe_addstr(stdscr, r, x, " " * (w - 1), curses.color_pair(3))

    safe_addstr(
        stdscr,
        y,
        x,
        ("┌── ⚠️  BEVESTIGING: DESTRUCTIEVE SCHRIJFTEST " + "─" * w)[: w - 1] + "┐",
        curses.color_pair(3) | curses.A_BOLD,
    )
    for r in range(y + 1, y + h - 1):
        safe_addstr(stdscr, r, x, "│", curses.color_pair(3) | curses.A_BOLD)
        safe_addstr(stdscr, r, x + w - 2, "│", curses.color_pair(3) | curses.A_BOLD)
    safe_addstr(
        stdscr,
        y + h - 1,
        x,
        ("└──" + "─" * (w - 5))[: w - 1] + "┘",
        curses.color_pair(3) | curses.A_BOLD,
    )

    safe_addstr(
        stdscr, y + 2, x + 3, f"Apparaat    : /dev/{dev}", curses.color_pair(3) | curses.A_BOLD
    )
    safe_addstr(
        stdscr,
        y + 3,
        x + 3,
        f"Model       : {model[: w - 18]}",
        curses.color_pair(3) | curses.A_BOLD,
    )
    safe_addstr(
        stdscr,
        y + 4,
        x + 3,
        f"Serienummer : {serial[: w - 18]}",
        curses.color_pair(3) | curses.A_BOLD,
    )
    safe_addstr(
        stdscr, y + 5, x + 3, f"Capaciteit  : {cap_gb:.1f} GB", curses.color_pair(3) | curses.A_BOLD
    )

    safe_addstr(
        stdscr,
        y + 7,
        x + 3,
        "🚨 LET OP: Alle partities en data op deze schijf worden"[: w - 6],
        curses.color_pair(3),
    )
    safe_addstr(
        stdscr,
        y + 8,
        x + 3,
        "   PERMANENT GEWIST en overschreven met testpatronen!"[: w - 6],
        curses.color_pair(3),
    )
    safe_addstr(
        stdscr,
        y + 9,
        x + 3,
        "   Dit proces kan NIET ongedaan worden gemaakt."[: w - 6],
        curses.color_pair(3),
    )

    safe_addstr(
        stdscr,
        y + 11,
        x + 3,
        "[Y / Enter]  -->  BEVESTIGEN (Start wissen & testen)",
        curses.color_pair(2) | curses.A_BOLD,
    )
    safe_addstr(
        stdscr,
        y + 12,
        x + 3,
        "[N / Esc]    -->  ANNULEREN  (Veilig terug)",
        curses.color_pair(1) | curses.A_BOLD,
    )
    safe_addstr(
        stdscr,
        y + 13,
        x + 3,
        "[D]          -->  Omschakelen naar veilige Dry-Run modus",
        curses.color_pair(4) | curses.A_BOLD,
    )


CURRENT_PRESETS = [
    (0.0, "0 - 15 mA", "Geen stroom (Zekering / voedingslijn onderbroken)"),
    (45.0, "20 - 70 mA", "Zeer laag verbruik (Buck Converter / PMIC defect)"),
    (140.0, "80 - 180 mA", "Stabiele ROM boot (Controller Safe-Mode / Lock)"),
    (320.0, "200 - 550 mA", "Normaal gezond verbruik (Voeding & Controller OK)"),
    (950.0, "> 800 mA", "Overmatige stroom (Kortsluiting / MLCC condensator)"),
    (None, "[ Typen ]", "Handmatig exacte waarde in mA typen..."),
]


def _apply_current_measurement(state: TUIState, val: float):
    """Past een stroommeting toe op de hardware diagnose."""
    state.measured_usb_current_ma = val
    all_usb = all_usb_devices()
    dev_name = state.current_device or (next(iter(all_usb.keys())) if all_usb else "sda")
    try:
        sm = read_smart(f"/dev/{dev_name}")
        state.hardware_diag = diagnose_hardware(
            f"/dev/{dev_name}",
            sm.raw,
            sm.capacity_bytes,
            sm.model,
            sm.serial,
            dmesg_lines=state.dmesg_logs,
            usb_current_ma=val,
        )
    except Exception:
        state.hardware_diag = diagnose_hardware(
            f"/dev/{dev_name}",
            {},
            0,
            f"Onbekend ({dev_name})",
            "Onbekend",
            dmesg_lines=state.dmesg_logs,
            usb_current_ma=val,
        )
    state.diag_message = f"Stroommeting {val:.0f} mA toegepast op analyse."


def render_current_input_modal(stdscr, state: TUIState, max_y: int, max_x: int):
    """Toont een meerkeuzelijst voor snelle USB-stroommeting selectie of handmatige invoer."""
    w = min(78, max_x - 4)
    h = min(14, max_y - 2) if not state.input_current_manual_mode else min(10, max_y - 2)
    x = max(2, (max_x - w) // 2)
    y = max(2, (max_y - h) // 2)

    for r in range(y, y + h):
        safe_addstr(stdscr, r, x, " " * (w - 1), curses.color_pair(5))

    title = (
        "┌── ⚡ STROOMMETING MEERKEUZE (USB Power Meter) "
        if not state.input_current_manual_mode
        else "┌── ⚡ HANDMATIGE STROOMMETING (mA) "
    )
    safe_addstr(
        stdscr, y, x, (title + "─" * w)[: w - 1] + "┐", curses.color_pair(5) | curses.A_BOLD
    )
    for r in range(y + 1, y + h - 1):
        safe_addstr(stdscr, r, x, "│", curses.color_pair(5) | curses.A_BOLD)
        safe_addstr(stdscr, r, x + w - 2, "│", curses.color_pair(5) | curses.A_BOLD)
    safe_addstr(
        stdscr,
        y + h - 1,
        x,
        ("└──" + "─" * (w - 5))[: w - 1] + "┘",
        curses.color_pair(5) | curses.A_BOLD,
    )

    if not state.input_current_manual_mode:
        safe_addstr(
            stdscr,
            y + 2,
            x + 3,
            "Selecteer het gemeten stroombereik met [1 - 6] of [↑ / ↓]:",
            curses.color_pair(5) | curses.A_BOLD,
        )

        for i, (_, label, desc) in enumerate(CURRENT_PRESETS):
            row_y = y + 4 + i
            if row_y >= y + h - 2:
                break
            is_selected = i == state.input_current_choice_idx
            num_tag = f"[{i + 1}]"
            opt_str = f" {num_tag} {label:<12} : {desc}"
            if is_selected:
                safe_addstr(
                    stdscr,
                    row_y,
                    x + 3,
                    opt_str.ljust(w - 7)[: w - 7],
                    curses.color_pair(6) | curses.A_BOLD,
                )
            else:
                safe_addstr(stdscr, row_y, x + 3, opt_str[: w - 7], curses.color_pair(5))

        safe_addstr(
            stdscr,
            y + h - 2,
            x + 3,
            "[1 - 6 / Enter] Selecteren  |  [Esc / Q] Annuleren",
            curses.color_pair(5),
        )
    else:
        safe_addstr(
            stdscr,
            y + 2,
            x + 3,
            "Voer de exacte stroomwaarde in milliampères (mA) in:",
            curses.color_pair(5) | curses.A_BOLD,
        )

        input_display = state.input_current_text + "_"
        safe_addstr(
            stdscr,
            y + 4,
            x + 5,
            f" Gemeten stroom (5V): [ {input_display:<8} ] mA ",
            curses.color_pair(6) | curses.A_BOLD,
        )
        safe_addstr(
            stdscr,
            y + 6,
            x + 3,
            "[Enter] Bevestigen  |  [Esc] Terug naar meerkeuze",
            curses.color_pair(5),
        )


def main_curses(stdscr):
    curses.curs_set(0)
    stdscr.nodelay(True)
    stdscr.timeout(100)
    init_colors()

    state = TUIState()
    state.refresh_history()

    is_root = (os.geteuid() == 0) if hasattr(os, "geteuid") else False
    if not is_root:
        state.log("⚠️ Let op: Niet als root/sudo gestart! Schijftesten vereisen sudo.")
        state.log("💡 Tip: Start bij voorkeur via ./start.sh voor automatische sudo.")
    else:
        state.log("✓ Gestart met root-rechten (klaar voor tests).")

    worker = threading.Thread(target=worker_loop, args=(state,), daemon=True)
    worker.start()

    io_worker = threading.Thread(target=io_stat_worker, args=(state,), daemon=True)
    io_worker.start()

    dmesg_th = threading.Thread(target=dmesg_worker, args=(state,), daemon=True)
    dmesg_th.start()

    while state.running:
        try:
            max_y, max_x = stdscr.getmaxyx()
            stdscr.erase()

            draw_header(stdscr, state, max_x)

            if state.active_tab == 0:
                render_tab_live(stdscr, state, max_y, max_x)
            elif state.active_tab == 1:
                render_tab_history(stdscr, state, max_y, max_x)
            elif state.active_tab == 2:
                render_tab_diagnose(stdscr, state, max_y, max_x)
            elif state.active_tab == 3:
                render_tab_printer(stdscr, state, max_y, max_x)

            # Altijd de footer als LAATSTE tekenen vóór de modal, zodat er nooit overheen geschreven wordt
            draw_footer(stdscr, state, max_y, max_x)

            # Toon modal popups
            if state.confirm_wipe_device:
                render_confirm_wipe_modal(stdscr, state, max_y, max_x)
            elif state.input_current_modal:
                render_current_input_modal(stdscr, state, max_y, max_x)

            stdscr.refresh()
        except curses.error:
            pass

        try:
            ch = stdscr.getch()
        except curses.error:
            ch = -1

        if ch == -1:
            continue

        # Afhandeling van stroommeting meerkeuze / invoermodal
        if state.input_current_modal:
            if not state.input_current_manual_mode:
                if ord("1") <= ch <= ord("5"):
                    idx = ch - ord("1")
                    val = CURRENT_PRESETS[idx][0]
                    if val is not None:
                        _apply_current_measurement(state, val)
                    state.input_current_modal = False
                elif ch == ord("6"):
                    state.input_current_manual_mode = True
                    state.input_current_text = ""
                elif ch in (curses.KEY_UP, ord("k")):
                    state.input_current_choice_idx = max(0, state.input_current_choice_idx - 1)
                elif ch in (curses.KEY_DOWN, ord("j")):
                    state.input_current_choice_idx = min(
                        len(CURRENT_PRESETS) - 1, state.input_current_choice_idx + 1
                    )
                elif ch in (10, 13):
                    if state.input_current_choice_idx == 5:
                        state.input_current_manual_mode = True
                        state.input_current_text = ""
                    else:
                        val = CURRENT_PRESETS[state.input_current_choice_idx][0]
                        if val is not None:
                            _apply_current_measurement(state, val)
                        state.input_current_modal = False
                elif ch in (27, ord("q"), ord("Q")):
                    state.input_current_modal = False
            else:
                if ch in (10, 13):
                    txt = state.input_current_text.strip()
                    if txt:
                        try:
                            val = float(txt)
                            _apply_current_measurement(state, val)
                        except ValueError:
                            state.diag_message = "Ongeldige stroomwaarde ingevoerd."
                    state.input_current_modal = False
                    state.input_current_manual_mode = False
                elif ch in (27,):
                    state.input_current_manual_mode = False
                elif ch in (ord("q"), ord("Q")):
                    state.input_current_modal = False
                    state.input_current_manual_mode = False
                elif ch in (curses.KEY_BACKSPACE, 127, 8):
                    state.input_current_text = state.input_current_text[:-1]
                elif 0 <= ch <= 255 and chr(ch) in "0123456789.":
                    if len(state.input_current_text) < 6:
                        state.input_current_text += chr(ch)
            continue

        # Afhandeling van de bevestigingsmodal voor destructief wissen
        if state.confirm_wipe_device:
            dev = state.confirm_wipe_device
            if ch in (ord("y"), ord("Y"), 10, 13):
                with state.lock:
                    state.confirm_wipe_device = None
                t = threading.Thread(target=run_test_pipeline, args=(state, dev), daemon=True)
                t.start()
            elif ch in (ord("n"), ord("N"), 27, ord("q"), ord("Q")):
                with state.lock:
                    state.confirm_wipe_device = None
                state.log(f"Destructieve test op /dev/{dev} geannuleerd.")
            elif ch in (ord("d"), ord("D")):
                with state.lock:
                    state.dry_run = True
                    state.confirm_wipe_device = None
                state.log(f"Overgeschakeld naar veilige Dry-Run modus voor /dev/{dev}.")
                t = threading.Thread(target=run_test_pipeline, args=(state, dev), daemon=True)
                t.start()
            continue

        # 1. Globale navigatietoetsen (werken altijd)
        if ch in (ord("q"), ord("Q")):
            state.running = False
            if state.dmesg_proc and state.dmesg_proc.poll() is None:
                with contextlib.suppress(Exception):
                    state.dmesg_proc.terminate()
            break
        elif ch in (ord("1"), ord("2"), ord("3"), ord("4")):
            state.active_tab = ch - ord("1")
        elif ch in (9, ord("\t")):
            state.active_tab = (state.active_tab + 1) % 4

        # 2. Tab 0: Live Monitor
        elif state.active_tab == 0:
            if ch in (ord("d"), ord("D")):
                state.dry_run = not state.dry_run
                state.log(
                    f"Dry-run modus gewijzigd naar: {'AAN (veilig)' if state.dry_run else 'UIT (wissen)'}"
                )
            elif ch in (ord("a"), ord("A")):
                state.auto_test = not state.auto_test
                state.log(
                    f"Auto-test bij insteken gewijzigd naar: {'AAN' if state.auto_test else 'UIT'}"
                )
            elif ch == ord(" ") and not state.is_testing:
                disks = usb_disks()
                all_usb = all_usb_devices()
                if disks:
                    dev = next(iter(disks))
                    if state.dry_run:
                        t = threading.Thread(
                            target=run_test_pipeline, args=(state, dev), daemon=True
                        )
                        t.start()
                    else:
                        try:
                            sm = read_smart(f"/dev/{dev}")
                        except Exception:
                            sm = None
                        with state.lock:
                            state.confirm_wipe_device = dev
                            state.confirm_wipe_smart = sm
                elif state.current_device and all_usb.get(state.current_device) in (
                    "0B",
                    "0",
                    None,
                ):
                    state.log(
                        f"⚠️ Kan test niet starten: /dev/{state.current_device} is 0B (klik SSD goed vast)."
                    )
                else:
                    state.log("⚠️ Geen aangesloten USB-SSD gevonden om te testen.")

        # 3. Tab 1: Geschiedenis
        elif state.active_tab == 1:
            if ch in (curses.KEY_UP, ord("k")):
                state.selected_history_idx = max(0, state.selected_history_idx - 1)
            elif ch in (curses.KEY_DOWN, ord("j")):
                state.selected_history_idx = min(
                    len(state.history_items) - 1, state.selected_history_idx + 1
                )
            elif ch in (ord("r"), ord("R")):
                state.refresh_history()
                state.history_message = "Geschiedenis vernieuwd."
            elif (
                ch in (ord("p"), ord("P"), 10, 13)
                and state.history_items
                and 0 <= state.selected_history_idx < len(state.history_items)
            ):
                selected = state.history_items[state.selected_history_idx]
                print_test_label_async(state, selected)

        # 4. Tab 2: Hardware Diagnose & Kernel dmesg Log
        elif state.active_tab == 2:
            if ch in (ord("d"), ord("D")):
                state.show_dmesg_diag_overlay = not state.show_dmesg_diag_overlay
            elif ch == ord(" "):
                state.dmesg_autoscroll = not state.dmesg_autoscroll
                if state.dmesg_autoscroll:
                    state.dmesg_scroll_offset = max(0, len(state.dmesg_logs) - 20)
            elif ch in (ord("c"), ord("C")):
                with state.lock:
                    state.dmesg_logs.clear()
            elif ch in (curses.KEY_UP, ord("k")):
                state.dmesg_autoscroll = False
                state.dmesg_scroll_offset = max(0, state.dmesg_scroll_offset - 1)
            elif ch in (curses.KEY_DOWN, ord("j")):
                state.dmesg_scroll_offset = min(
                    len(state.dmesg_logs) - 1, state.dmesg_scroll_offset + 1
                )
            elif ch in (curses.KEY_PPAGE,):
                state.dmesg_autoscroll = False
                state.dmesg_scroll_offset = max(0, state.dmesg_scroll_offset - 10)
            elif ch in (curses.KEY_NPAGE,):
                state.dmesg_scroll_offset = min(
                    len(state.dmesg_logs) - 1, state.dmesg_scroll_offset + 10
                )
            elif ch in (ord("a"), ord("A")):
                all_usb = all_usb_devices()
                dev_name = state.current_device or (
                    next(iter(all_usb.keys())) if all_usb else "sda"
                )
                try:
                    sm = read_smart(f"/dev/{dev_name}")
                    state.hardware_diag = diagnose_hardware(
                        f"/dev/{dev_name}",
                        sm.raw,
                        sm.capacity_bytes,
                        sm.model,
                        sm.serial,
                        dmesg_lines=state.dmesg_logs,
                        usb_current_ma=state.measured_usb_current_ma,
                    )
                    state.diag_message = f"Hardware-analyse voor {dev_name} bijgewerkt."
                except Exception as e:
                    state.hardware_diag = diagnose_hardware(
                        f"/dev/{dev_name}",
                        {},
                        0,
                        f"Onbekend ({dev_name})",
                        "Onbekend",
                        dmesg_lines=state.dmesg_logs,
                        usb_current_ma=state.measured_usb_current_ma,
                    )
                    state.diag_message = (
                        f"SMART niet beschikbaar ({e}); analyse gebaseerd op kernel dmesg."
                    )
            elif ch in (ord("i"), ord("I")):
                state.input_current_modal = True
                state.input_current_manual_mode = False
                state.input_current_choice_idx = 0
                state.input_current_text = ""
            elif ch in (ord("s"), ord("S")) and state.current_device:
                _ok, msg = start_selftest(f"/dev/{state.current_device}", "short")
                state.diag_message = msg
            elif ch in (ord("l"), ord("L")) and state.current_device:
                _ok, msg = start_selftest(f"/dev/{state.current_device}", "long")
                state.diag_message = msg

        # 5. Tab 3: Printer Scanner & Beheer
        elif state.active_tab == 3:
            if ch in (ord("s"), ord("S")):
                if not state.is_scanning_printers:
                    scan_printers_async(state)
            elif ch in (ord("t"), ord("T")):
                print_test_label_async(state, None)
            elif ch in (curses.KEY_UP, ord("k")):
                state.selected_printer_idx = max(0, state.selected_printer_idx - 1)
            elif ch in (curses.KEY_DOWN, ord("j")):
                state.selected_printer_idx = min(
                    len(state.printers_found) - 1, state.selected_printer_idx + 1
                )
            elif ch in (10, 13) and state.printers_found:
                chosen = state.printers_found[state.selected_printer_idx][1]
                state.printer_address = chosen
                config.DOTENV_PATH.write_text(f"SSDCHECK_PRINTER_ADDRESS={chosen}\n")
                state.printer_message = f"Printer {chosen} opgeslagen in {config.DOTENV_PATH}!"
                state.log(f"Printeradres {chosen} vastgelegd in .env")


def run_tui():
    """Startpunt voor de TUI applicatie."""
    curses.wrapper(main_curses)


if __name__ == "__main__":
    run_tui()
