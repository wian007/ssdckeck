"""Destructieve lange test met badblocks en realtime veiligheidsmonitoring.

Voert een volledige schrijf- en verificatieronde uit (badblocks -w), controleert
op corrupte sectoren en stopt per direct als de schijf wordt losgekoppeld.
"""

import contextlib
import re
import subprocess
import threading
import time
from pathlib import Path

from ssdcheck import config
from ssdcheck.types import LongResult


def parse_badblocks(*, stdout: str, stderr: str, returncode: int, capacity: int) -> LongResult:
    """Parse de standaarduitvoer en foutuitvoer van badblocks naar een LongResult object."""
    if returncode != 0 and "bad blocks found" not in stderr:
        return LongResult(
            False,
            0,
            0,
            False,
            error=stderr.strip() or f"badblocks afgebroken (exitcode {returncode})",
        )
    m = re.search(r"(\d+)\s+bad blocks found", stderr)
    count = int(m.group(1)) if m else 0
    # "(read/write/corruption errors)" -> corruption = verify-mismatch
    mism = re.search(r"\((\d+)/(\d+)/(\d+)\s+errors\)", stderr)
    verify_mismatch = bool(mism and int(mism.group(3)) > 0)
    passed = returncode == 0 and count == 0 and not verify_mismatch
    err_msg = None if passed else (stderr.strip() or f"Test afgebroken wegens {count} bad blocks")
    return LongResult(
        passed=passed,
        bytes_tested=capacity,
        error_count=count,
        verify_mismatch=verify_mismatch,
        error=err_msg,
    )


def run_long_test(
    device: str,
    capacity: int,
    passes: int = config.LONG_TEST_PASSES,
    max_errors: int = config.LONG_TEST_MAX_ERRORS,
    stop_event: threading.Event | None = None,
    on_process_created=None,
) -> LongResult:
    """Voert badblocks uit en stopt DIRECT als de schijf wordt lostrokken of geannuleerd."""
    # -w destructieve schrijf+verify, -s voortgang, -t random patroon, -e max_errors (stop direct bij eerste fout).
    cmd = [
        "badblocks",
        "-w",
        "-s",
        "-t",
        "random",
        "-p",
        str(passes - 1),
        "-e",
        str(max_errors),
        device,
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if on_process_created:
        on_process_created(proc)

    dev_path = Path(device)
    try:
        while proc.poll() is None:
            if stop_event and stop_event.is_set():
                proc.terminate()
                try:
                    proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                return LongResult(
                    False, 0, 0, False, error="Schijf ontkoppeld tijdens test (geannuleerd)"
                )

            if not dev_path.exists():
                proc.terminate()
                try:
                    proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                return LongResult(
                    False, 0, 0, False, error="Schijf lostrokken (apparaat verdwenen)"
                )

            time.sleep(0.2)

        stdout, stderr = proc.communicate()
        return parse_badblocks(
            stdout=stdout, stderr=stderr, returncode=proc.returncode, capacity=capacity
        )
    except Exception as e:
        with contextlib.suppress(Exception):
            proc.kill()
        return LongResult(False, 0, 0, False, error=f"Fout tijdens test: {e}")
