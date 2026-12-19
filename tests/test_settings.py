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
    (paths.presets_dir() / "english.toml").write_text("[roles]\nteacher = true\n[voices]\nreader = \"kokoro:bf_emma@1.1\"\n")
    values, sources = sm.resolve("english", {"verbosity.reader": 3})
    assert values["roles"] == {"you": True, "teacher": True}
    assert values["voices"]["reader"] == "kokoro:bf_emma@1.1" and values["voices"]["you"] == "kokoro:am_michael@0.9"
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
    bad.write_text("[read]\nverbosity = 2\n")  # the reader's is [verbosity] reader
    with pytest.raises(sm.SettingsError, match="unknown setting 'read.verbosity'"):
        sm.resolve(str(bad))
    bad.write_text("[read]\ncolour = \"red\"\n")
    with pytest.raises(sm.SettingsError, match="unknown setting 'read.colour'"):
        sm.resolve(str(bad))
    bad.write_text("[roles]\nyou = \"yes\"\n")
    with pytest.raises(sm.SettingsError, match="roles.you is a bool"):
        sm.resolve(str(bad))
    bad.write_text("[player]\nspeed = 1\n")
    assert sm.resolve(str(bad))[0]["player"]["speed"] == 1.0  # an int where a float goes is fine


def test_set_writes_one_value_and_keeps_the_rest():
    p = sm.ensure_global()
    assert sm.set_value("verbosity.teacher", "0") == 0
    assert sm.set_value("roles.you", "on") is True
    assert sm.set_value("player.speed", "1.2") == 1.2
    assert sm.set_value("read.model", "sonnet") == "sonnet"
    text = p.read_text()
    assert "teacher = 0" in text and "# the Teacher's words" in text  # the comment stays
    assert "[voices]" in text and "# engine:voice@speed" in text
    values, sources = sm.resolve()
    assert values["verbosity"]["teacher"] == 0 and values["roles"]["you"] is True and values["player"]["speed"] == 1.2
    assert values["read"]["model"] == "sonnet" and sources["verbosity.teacher"] == str(p)


def test_set_adds_a_missing_section():
    p = sm.ensure_global()
    p.write_text('[read]\nmodel = "haiku"\n')
    assert sm.set_value("verbosity.reader", "1") == 1
    assert p.read_text() == '[read]\nmodel = "haiku"\n\n[verbosity]\nreader = 1\n'
    assert sm.resolve()[0]["verbosity"]["reader"] == 1


@pytest.mark.parametrize("key, value, why", [
    ("verbosity.read", "0", "unknown setting 'verbosity.read'"),
    ("read.verbosity", "1", "unknown setting 'read.verbosity'"),
    ("verbosity.reader", "4", "goes from 0 to 3"),
    ("verbosity.teacher", "brief", "verbosity.teacher is a number"),
    ("roles.teacher", "maybe", "roles.teacher is on or off"),
    ("engines.kokoro.device", "tpu", "engines.kokoro.device is auto, cpu or cuda"),
    ("engine.device", "cpu", "unknown setting 'engine.device'"),
    ("voices.teacher", "af_bella", "voices.teacher: a voice is engine:voice[@speed]"),
    ("voices.teacher", "piper:amy", "no engine 'piper'"),
])
def test_set_refuses_what_it_cant_write(key, value, why):
    p = sm.ensure_global()
    before = p.read_text()
    with pytest.raises(sm.SettingsError) as e:
        sm.set_value(key, value)
    assert why in str(e.value) and p.read_text() == before


def test_an_engine_has_its_own_section():
    """[engines.kokoro]: three-part names, read, shown and written like any other; the old [engine] is unknown."""
    p = sm.ensure_global()
    assert "[engines.kokoro]" in p.read_text()
    assert sm.set_value("engines.kokoro.port", "31700") == 31700
    text = p.read_text()
    assert "port = 31700" in text and "# its port" in text
    values, sources = sm.resolve()
    assert values["engines"]["kokoro"]["port"] == 31700 and sm.get(values, "engines.kokoro.port") == 31700
    assert sources["engines.kokoro.port"] == str(p)
    assert sm.set_value("voices.teacher", "kokoro:af_bella") == "kokoro:af_bella"
    p.write_text("[engine]\nport = 31632\n")
    with pytest.raises(sm.SettingsError, match="unknown setting 'engine.port'"):
        sm.resolve()
    p.write_text("[engines]\nkokoro = 1\n")
    with pytest.raises(sm.SettingsError, match="unknown setting 'engines.kokoro'"):
        sm.resolve()
    p.write_text("[voices]\nreader = \"af_heart\"\n")
    with pytest.raises(sm.SettingsError, match="voices.reader: a voice is engine:voice"):
        sm.resolve()


def test_set_writes_a_new_engine_section():
    p = sm.ensure_global()
    p.write_text("[read]\nmodel = \"haiku\"\n")
    sm.set_value("engines.kokoro.device", "cpu")
    assert p.read_text() == "[read]\nmodel = \"haiku\"\n\n[engines.kokoro]\ndevice = \"cpu\"\n"
    assert sm.resolve()[0]["engines"]["kokoro"] == {"port": sm.DEFAULTS["engines"]["kokoro"]["port"], "device": "cpu",
                                                   "models": ""}
