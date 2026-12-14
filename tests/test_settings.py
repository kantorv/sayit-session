import pytest

from sayit_session import paths, settings as sm


def test_defaults_without_files():
    values, sources = sm.resolve()
    assert values["read"] == {"model": "haiku"} and values["verbosity"] == {"reader": 2, "teacher": 2}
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
    paths.settings_file().write_text("[verbosity]\nreader = 1\n[roles]\nyou = true\n")
    paths.presets_dir().mkdir(parents=True)
    (paths.presets_dir() / "english.toml").write_text("[roles]\nteacher = true\n[voices]\nreader = \"bf_emma@1.1\"\n")
    values, sources = sm.resolve("english", {"verbosity.reader": 3})
    assert values["roles"] == {"you": True, "teacher": True}
    assert values["voices"]["reader"] == "bf_emma@1.1" and values["voices"]["you"] == "am_michael@0.9"
    assert values["verbosity"]["reader"] == 3 and sources["verbosity.reader"] == "flag"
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
    bad.write_text("[verbosity]\nteacher = 4\n")
    with pytest.raises(sm.SettingsError, match="verbosity.teacher goes from 0 to 3"):
        sm.resolve(str(bad))
    bad.write_text("[read]\nverbosity = 9\n")
    with pytest.raises(sm.SettingsError, match=r"\[read\] verbosity \(the old scale, 1 to 5\)"):
        sm.resolve(str(bad))
    bad.write_text("[read]\ncolour = \"red\"\n")
    with pytest.raises(sm.SettingsError, match="unknown setting 'read.colour'"):
        sm.resolve(str(bad))
    bad.write_text("[roles]\nyou = \"yes\"\n")
    with pytest.raises(sm.SettingsError, match="roles.you is a bool"):
        sm.resolve(str(bad))
    bad.write_text("[player]\nspeed = 1\n")
    assert sm.resolve(str(bad))[0]["player"]["speed"] == 1.0  # an int where a float goes is fine


def test_an_old_read_verbosity_is_the_readers_on_the_new_scale(tmp_path):
    """[read] verbosity, 1 to 5 before SES-28, is still read: the reader's, 0 to 3; the new key wins beside it."""
    old = tmp_path / "old.toml"
    for was, now in ((1, 0), (2, 1), (3, 2), (4, 3), (5, 3)):
        old.write_text(f"[read]\nverbosity = {was}\n")
        values, sources = sm.resolve(str(old))
        assert values["verbosity"] == {"reader": now, "teacher": 2} and sources["verbosity.reader"] == str(old)
    old.write_text("[read]\nverbosity = 5\n[verbosity]\nreader = 1\n")
    assert sm.resolve(str(old))[0]["verbosity"]["reader"] == 1


def test_set_writes_one_value_and_keeps_the_rest():
    p = sm.ensure_global()
    assert sm.set_value("verbosity.teacher", "0") == 0
    assert sm.set_value("roles.you", "on") is True
    assert sm.set_value("player.speed", "1.2") == 1.2
    assert sm.set_value("read.model", "sonnet") == "sonnet"
    text = p.read_text()
    assert "teacher = 0" in text and "# the Teacher's words" in text  # the comment stays
    assert "[voices]" in text and "# Kokoro voices" in text
    values, sources = sm.resolve()
    assert values["verbosity"]["teacher"] == 0 and values["roles"]["you"] is True and values["player"]["speed"] == 1.2
    assert values["read"]["model"] == "sonnet" and sources["verbosity.teacher"] == str(p)


def test_set_drops_an_old_read_verbosity_and_adds_a_missing_section():
    p = sm.ensure_global()
    p.write_text('[read]\nmodel = "haiku"\nverbosity = 4            # 1 headline … 5 taught\n')
    assert sm.set_value("verbosity.reader", "1") == 1
    assert p.read_text() == '[read]\nmodel = "haiku"\n\n[verbosity]\nreader = 1\n'
    assert sm.resolve()[0]["verbosity"]["reader"] == 1


@pytest.mark.parametrize("key, value, why", [
    ("verbosity.read", "0", "unknown setting 'verbosity.read' (the reader's is verbosity.reader"),
    ("read.verbosity", "1", "the reader's is verbosity.reader, 0 to 3"),
    ("verbosity.reader", "4", "goes from 0 to 3"),
    ("verbosity.teacher", "brief", "verbosity.teacher is a number"),
    ("roles.teacher", "maybe", "roles.teacher is on or off"),
    ("engine.device", "tpu", "engine.device is auto, cpu or cuda"),
])
def test_set_refuses_what_it_cant_write(key, value, why):
    p = sm.ensure_global()
    before = p.read_text()
    with pytest.raises(sm.SettingsError) as e:
        sm.set_value(key, value)
    assert why in str(e.value) and p.read_text() == before
