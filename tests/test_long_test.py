from ssdcheck.long_test import parse_badblocks


def test_no_bad_blocks():
    r = parse_badblocks(
        stdout="",
        stderr="Pass completed, 0 bad blocks found. (0/0/0 errors)",
        returncode=0,
        capacity=500107862016,
    )
    assert r.passed is True and r.error_count == 0 and r.verify_mismatch is False
    assert r.bytes_tested == 500107862016


def test_bad_blocks_found():
    r = parse_badblocks(
        stdout="12345\n12346\n",
        stderr="Pass completed, 2 bad blocks found. (0/2/0 errors)",
        returncode=0,
        capacity=1000,
    )
    assert r.passed is False and r.error_count == 2


def test_aborted_sets_error():
    r = parse_badblocks(
        stdout="", stderr="badblocks: input/output error during test", returncode=1, capacity=1000
    )
    assert r.passed is False and r.error is not None


def test_run_long_test_passes_max_errors(monkeypatch):
    from ssdcheck.long_test import run_long_test

    called_cmd = []

    class FakePopen:
        def __init__(self, cmd, stdout, stderr, text):
            called_cmd.extend(cmd)
            self.returncode = 0
            self._polled = False

        def poll(self):
            if not self._polled:
                self._polled = True
                return None
            return 0

        def communicate(self):
            return "", "Pass completed, 0 bad blocks found. (0/0/0 errors)"

        def terminate(self):
            pass

        def kill(self):
            pass

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr("subprocess.Popen", FakePopen)
    monkeypatch.setattr("pathlib.Path.exists", lambda self: True)
    res = run_long_test("/dev/sda", 500000, passes=1, max_errors=1)
    assert "-e" in called_cmd
    assert "1" in called_cmd
    assert res.passed is True


def test_run_long_test_aborts_when_device_unplugged(monkeypatch):
    from ssdcheck.long_test import run_long_test

    class FakePopen:
        def __init__(self, cmd, stdout, stderr, text):
            self.returncode = None

        def poll(self):
            return None

        def terminate(self):
            self.returncode = -15

        def kill(self):
            self.returncode = -9

        def wait(self, timeout=None):
            return -15

    monkeypatch.setattr("subprocess.Popen", FakePopen)
    monkeypatch.setattr("pathlib.Path.exists", lambda self: False)  # Disk disappeared!
    res = run_long_test("/dev/sda", 500000, passes=1, max_errors=1)
    assert res.passed is False
    assert res.error is not None
    assert "lostrokken" in res.error.lower() or "verdwenen" in res.error.lower()
