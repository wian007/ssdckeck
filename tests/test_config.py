from ssdcheck import config


def test_thresholds_present():
    assert config.WEAR_CRITICAL_PCT == 10
    # 700 dots: gemeten bruikbaar is ~710 (theoretisch 711), met speling
    assert config.LABEL_WIDTH_PX == 700 and config.LABEL_HEIGHT_PX == 224


def test_printer_address_from_env(monkeypatch):
    import importlib

    monkeypatch.setenv("SSDCHECK_PRINTER_ADDRESS", "AA:BB:CC:DD:EE:FF")
    importlib.reload(config)
    assert config.PRINTER_ADDRESS == "AA:BB:CC:DD:EE:FF"


def test_load_dotenv_parses_and_ignores_noise(tmp_path):
    f = tmp_path / ".env"
    f.write_text(
        "# commentaar\n"
        "\n"
        'SSDCHECK_PRINTER_ADDRESS="AA:BB:CC:DD:EE:FF"\n'
        "LOSSE_REGEL_ZONDER_ISGELIJK\n"
        "  SPATIES = waarde  \n"
    )
    vals = config.load_dotenv(f)
    assert vals["SSDCHECK_PRINTER_ADDRESS"] == "AA:BB:CC:DD:EE:FF"  # quotes weg
    assert vals["SPATIES"] == "waarde"
    assert "LOSSE_REGEL_ZONDER_ISGELIJK" not in vals


def test_load_dotenv_missing_file_is_empty(tmp_path):
    assert config.load_dotenv(tmp_path / "bestaat-niet") == {}


def test_env_var_wins_over_dotenv(monkeypatch):
    monkeypatch.setattr(config, "_DOTENV", {"X": "uit-dotenv"})
    monkeypatch.setenv("X", "uit-omgeving")
    assert config.setting("X") == "uit-omgeving"


def test_dotenv_used_when_env_absent(monkeypatch):
    """Precies het sudo-geval: omgeving gewist, .env vult aan."""
    monkeypatch.setattr(config, "_DOTENV", {"X": "uit-dotenv"})
    monkeypatch.delenv("X", raising=False)
    assert config.setting("X") == "uit-dotenv"
