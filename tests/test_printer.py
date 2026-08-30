from ssdcheck.printer import PRINT_SERVICE_UUID, score_candidate


def test_print_service_scores_highest():
    assert score_candidate("iets", [PRINT_SERVICE_UUID]) >= 10


def test_name_hint_scores():
    assert score_candidate("650", []) > 0
    assert score_candidate("LW650", []) > 0


def test_unrelated_device_scores_zero():
    assert score_candidate("Hue Lamp", ["0000180f-0000-1000-8000-00805f9b34fb"]) == 0
    assert score_candidate(None, []) == 0


def test_service_and_name_combined_beats_name_only():
    assert score_candidate("650", [PRINT_SERVICE_UUID]) > score_candidate("650", [])
