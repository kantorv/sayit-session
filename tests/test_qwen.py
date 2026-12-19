"""The Qwen engine (SES-33): its kind, its setup's state, its settings, voices from two engines in one session, and
its service's own checks and stretching (the service is loaded by path: it imports nothing of ours)."""
import copy
import importlib.util
import math

import pytest

from conftest import FakeKokoro
from sayit_session import paths, settings as sm, setup, tts


def service():
    spec = importlib.util.spec_from_file_location("qwen_service", paths.PACKAGE / "qwen" / "qwen_service.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def fake_setup(model=True, variant="gpu"):
    python = paths.runtime_python("qwen")
    python.parent.mkdir(parents=True)
    python.write_text("")
    (paths.runtime_dir("qwen") / "variant.txt").write_text(variant + "\n")
    if model:
        tts.qwen_model().mkdir(parents=True)
        (tts.qwen_model() / "config.json").write_text("{}")


def test_qwen_not_set_up_says_how():
    q = tts.Qwen({"port": setup.free_port()})
    assert not q.start() and q.reason == "Qwen isn't set up: run sayit-session setup qwen"
    assert setup.status("qwen")["ready"] is False


def test_qwen_without_its_model_says_so():
    fake_setup(model=False)
    q = tts.Qwen({"port": setup.free_port()})
    assert not q.start() and q.reason.startswith("no Qwen model in ") and "setup qwen" in q.reason


def test_qwen_launches_its_service_with_the_model_on_the_gpu_setup_found():
    fake_setup()
    q = tts.Qwen({"port": 31699, "device": "auto", "model": ""})
    argv = q.launch()
    assert argv[0] == str(paths.runtime_python("qwen")) and argv[1].endswith("qwen/qwen_service.py")
    assert argv[2:] == ["--model", str(tts.qwen_model()), "--port", "31699", "--device", "cuda"]
    assert tts.Qwen({"port": 1, "device": "cpu"}).device == "cpu"
    assert setup.status("qwen")["ready"] and setup.status("qwen")["variant"] == "gpu"
    (tts.qwen_model() / ".incomplete").write_text("")  # a download that stopped isn't a model
    assert not setup.status("qwen")["ready"]


def test_qwen_setup_refuses_kokoros_models_folder(tmp_path):
    with pytest.raises(setup.SetupError, match="--models is Kokoro's"):
        setup.setup("qwen", tmp_path)


def test_qwen_has_its_own_settings():
    values, _ = sm.resolve()
    assert values["engines"]["qwen"] == {"port": sm.DEFAULTS["engines"]["qwen"]["port"], "device": "auto", "model": ""}
    sm.ensure_global()
    assert "[engines.qwen]" in paths.settings_file().read_text()
    assert sm.set_value("voices.teacher", "qwen:Aiden@1.1") == "qwen:Aiden@1.1"
    assert sm.set_value("engines.qwen.device", "cpu") == "cpu"
    assert sm.resolve()[0]["engines"]["qwen"]["device"] == "cpu"


def test_voices_from_two_engines_go_each_to_its_own():
    kokoro, qwen = FakeKokoro(), FakeKokoro(voices=("Ryan", "Aiden"))
    try:
        v = copy.deepcopy(sm.DEFAULTS)
        v["engines"]["kokoro"]["port"], v["engines"]["qwen"]["port"] = kokoro.port, qwen.port
        v["voices"]["you"], v["voices"]["teacher"] = "kokoro:bf_emma", "qwen:Aiden@1.2"
        engines = tts.Engines.for_voices(v)
        engines.start()
        assert [n for n, _ in engines] == ["kokoro", "qwen"] and not engines.failed()
        engines.synthesize("Hi.", tts.parse_spec(v["voices"]["reader"]))
        engines.synthesize("One thing.", tts.parse_spec(v["voices"]["teacher"]))
        assert [r["voice"] for r in kokoro.requests] == ["af_heart"]
        assert qwen.requests == [{"text": "One thing.", "voice": "Aiden", "speed": 1.2}]
        v["voices"]["teacher"] = "qwen:af_heart"  # a Kokoro voice isn't Qwen's
        engines = tts.Engines.for_voices(v)
        engines.start()
        assert [e.name for e in engines.failed()] == ["qwen"]
        assert "Qwen has no voice af_heart (the teacher's)" in engines.failed()[0].reason
    finally:
        kokoro.close()
        qwen.close()


def test_the_service_checks_a_request():
    s = service()
    voices = list(s.SPEAKERS)
    assert s.check({"text": " Hi. ", "voice": "Aiden", "speed": 1.3}, voices, "English") == (
        {"text": "Hi.", "voice": "Aiden", "speed": 1.3, "lang": "English"}, "")
    assert s.check({"text": "Hi."}, voices, "English")[0]["voice"] == "Ryan"
    assert s.check({"text": ""}, voices, "English") == (None, "text is empty")
    assert s.check({"text": "Hi.", "voice": "ryan"}, voices, "English") == (None, "unknown voice: ryan")
    assert s.check({"text": "Hi.", "speed": 3}, voices, "English")[1] == "speed should be between 0.5 and 2.0"
    assert s.check({"text": "Hi.", "speed": "fast"}, voices, "English")[1].startswith("bad request")
    assert s.check({"text": "x" * 2001}, voices, "English")[1] == "text is longer than 2000 characters"


@pytest.mark.parametrize("rate", [0.7, 1.0, 1.3, 1.8])
def test_the_service_stretches_without_changing_the_pitch(rate):
    np = pytest.importorskip("numpy")  # in the service's own environment; not in ours
    s = service()
    sr = 24000
    t = np.arange(sr) / sr
    tone = (0.5 * np.sin(2 * math.pi * 220 * t)).astype(np.float32)
    out = s.stretch(tone, rate, sr)
    assert abs(len(out) - int(sr / rate)) <= 1
    middle = out[len(out) // 4: 3 * len(out) // 4]
    crossings = np.count_nonzero(np.diff(np.signbit(middle)))
    assert abs(crossings / 2 / (len(middle) / sr) - 220) < 5  # still 220 Hz
