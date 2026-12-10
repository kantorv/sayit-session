import pytest

from sayit_session import paths, settings as sm


def test_defaults_without_files():
    values, sources = sm.resolve()
    assert values["read"] == {"model": "haiku", "verbosity": 3}
    assert values["roles"] == {"you": False, "teacher": False}
    assert sources["read.model"] == "default"


def test_global_file_is_written_once_with_the_defaults():
    p = sm.ensure_global()
    assert p == paths.settings_file() and "[voices]" in p.read_text()
    values, sources = sm.resolve()
    assert values == sm.DEFAULTS  # the written file says what the defaults say
    p.write_text("[read]\nverbosity = 2\n")
    sm.ensure_global()
    assert p.read_text() == "[read]\nverbosity = 2\n"  # never overwritten


def test_preset_lays_over_the_global_file_then_flags():
    sm.ensure_global()
    paths.settings_file().write_text("[read]\nverbosity = 2\n[roles]\nyou = true\n")
    paths.presets_dir().mkdir(parents=True)
    (paths.presets_dir() / "english.toml").write_text("[roles]\nteacher = true\n[voices]\nreader = \"bf_emma@1.1\"\n")
    values, sources = sm.resolve("english", {"read.verbosity": 4})
    assert values["roles"] == {"you": True, "teacher": True}
    assert values["voices"]["reader"] == "bf_emma@1.1" and values["voices"]["you"] == "am_michael@0.9"
    assert values["read"]["verbosity"] == 4 and sources["read.verbosity"] == "flag"
    assert sources["roles.teacher"].endswith("english.toml")
    assert sources["roles.you"].endswith("settings.toml")


def test_preset_by_path(tmp_path):
    p = tmp_path / "work.toml"
    p.write_text("[read]\nmodel = \"none\"\n")
    assert sm.resolve(str(p))[0]["read"]["model"] == "none"


def test_bad_values_and_missing_presets_say_why(tmp_path):
    with pytest.raises(sm.SettingsError, match="no preset 'nope'"):
        sm.resolve("nope")
    bad = tmp_path / "bad.toml"
    bad.write_text("[read]\nverbosity = 9\n")
    with pytest.raises(sm.SettingsError, match="from 1 to 5"):
        sm.resolve(str(bad))
    bad.write_text("[read]\ncolour = \"red\"\n")
    with pytest.raises(sm.SettingsError, match="unknown setting 'read.colour'"):
        sm.resolve(str(bad))
    bad.write_text("[roles]\nyou = \"yes\"\n")
    with pytest.raises(sm.SettingsError, match="roles.you is a bool"):
        sm.resolve(str(bad))
    bad.write_text("[player]\nspeed = 1\n")
    assert sm.resolve(str(bad))[0]["player"]["speed"] == 1.0  # an int where a float goes is fine
