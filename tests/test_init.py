"""The first run (SES-35): sayit-session init (the machine, the engines chosen and installed, the voices), the
engines' checklist, setup's progress (bars, spinners) and recommendations, and the hint when nothing is set up.
Setups, the GPU, the disk and uv are faked: nothing is downloaded or installed."""
import builtins
import io
import shutil
import sys

import pytest

from sayit_session import cli, picker, settings as sm, setup, tts

GPU = {"name": "NVIDIA GeForce RTX 4060 Laptop GPU", "memory_mb": 8188}


@pytest.fixture
def machine(monkeypatch):
    """A machine with uv, claude, an audio command, a GPU and 78 GB free; setups that only say they ran."""
    state = {"ready": set(), "ran": [], "fail": set(), "gpu": GPU, "free": 78 * 10 ** 9}
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(setup, "gpu", lambda: state["gpu"])
    monkeypatch.setattr(setup, "free_disk", lambda: state["free"])
    monkeypatch.setattr(setup, "status", lambda name: {"ready": name in state["ready"], "variant": "gpu"})

    def fake(name):
        def run(models, variant, say):
            state["ran"].append(name)
            if name in state["fail"]:
                raise setup.SetupError(f"{name} broke")
            say(f"  {name}: set up")
            state["ready"].add(name)
        return run
    monkeypatch.setattr(setup, "SETUPS", {n: fake(n) for n in tts.KINDS})
    return state


def test_init_yes_installs_what_this_machine_should_have(machine, capsys):
    assert cli.main(["init", "--yes"]) == 0
    out = capsys.readouterr().out
    assert machine["ran"] == ["kokoro", "qwen"]
    assert "✓ uv" in out and "✓ GPU: NVIDIA GeForce RTX 4060 Laptop GPU, 8 GB" in out and "✓ free disk: 78.0 GB" in out
    assert "Ready." in out and "cd ~/your-project && sayit-session" in out
    assert sm.resolve()[0]["voices"]["reader"] == "kokoro:af_heart@1.0"  # the settings file was written


def test_init_again_does_only_whats_missing(machine, capsys):
    machine["ready"].add("kokoro")
    assert cli.main(["init", "--yes"]) == 0
    assert machine["ran"] == ["qwen"]
    machine["ran"].clear()
    assert cli.main(["init", "--yes"]) == 0
    assert machine["ran"] == []


def test_without_a_gpu_qwen_isnt_recommended_but_can_be_asked_for(machine, capsys):
    machine["gpu"] = None
    assert cli.main(["init", "--yes"]) == 0
    assert machine["ran"] == ["kokoro"] and "✗ GPU: none" in capsys.readouterr().out
    assert cli.main(["init", "--engines", "qwen"]) == 0
    assert machine["ran"] == ["kokoro", "qwen"]
    assert cli.main(["init", "--engines", "kokoro,piper"]) == 2
    assert "no engine 'piper'" in capsys.readouterr().err


def test_init_says_what_stops_it(machine, monkeypatch, capsys):
    machine["free"] = 3 * 10 ** 9  # Kokoro fits, Qwen doesn't
    assert cli.main(["init", "--yes"]) == 0 and machine["ran"] == ["kokoro"]
    assert cli.main(["init", "--engines", "qwen"]) == 1
    assert "qwen take 9.1 GB; 3.0 GB free" in capsys.readouterr().err
    monkeypatch.setattr(shutil, "which", lambda name: None if name == "uv" else f"/usr/bin/{name}")
    assert cli.main(["init", "--engines", "qwen"]) == 1
    err = capsys.readouterr()
    assert "uv is needed" in err.err and "✗ uv" in err.out


def test_a_failing_engine_doesnt_stop_the_others(machine, capsys):
    machine["fail"].add("kokoro")
    assert cli.main(["init", "--yes"]) == 1
    out = capsys.readouterr().out
    assert machine["ran"] == ["kokoro", "qwen"] and "✗ kokoro broke" in out
    assert "kokoro   failed: sayit-session setup kokoro" in out and "qwen     set up" in out


def test_without_a_terminal_a_number_per_engine(machine, monkeypatch, capsys):
    answers = iter(["2"])
    monkeypatch.setattr(builtins, "input", lambda prompt="": next(answers))
    assert cli.main(["init"]) == 0 and machine["ran"] == ["qwen"]
    assert "engines to install" not in capsys.readouterr().err
    monkeypatch.setattr(builtins, "input", lambda prompt="": "")
    machine["ready"].clear()
    machine["ran"].clear()
    assert cli.main(["init"]) == 0 and machine["ran"] == ["kokoro", "qwen"]  # Enter: the recommended

    def eof(prompt=""):
        raise EOFError
    monkeypatch.setattr(builtins, "input", eof)
    machine["ready"].clear()
    machine["ran"].clear()
    assert cli.main(["init"]) == 0 and machine["ran"] == ["kokoro", "qwen"]


def test_on_a_terminal_checkboxes_then_the_voices(machine, monkeypatch, capsys):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    shown = []

    def keys(p, paint):
        shown.append("\n".join(p.lines(140, 20, lambda t, s: t)))
        for k in ("down", "space", "\n"):  # Qwen unticked: Kokoro only
            p.key(k)
    monkeypatch.setattr(picker, "show", keys)
    picked = []
    monkeypatch.setattr(cli, "pick_voices", lambda: picked.append(True) or 0)
    monkeypatch.setattr(builtins, "input", lambda prompt="": "")
    assert cli.main(["init"]) == 0
    assert machine["ran"] == ["kokoro"] and picked == [True]
    assert "[x] Kokoro" in shown[0] and "[x] Qwen3-TTS 0.6B" in shown[0]
    assert "recommended: NVIDIA GeForce RTX 4060 Laptop GPU" in shown[0]
    assert "to install: 9.6 GB on disk, 78.0 GB free" in shown[0]
    monkeypatch.setattr(builtins, "input", lambda prompt="": "n")
    assert cli.main(["init"]) == 0 and picked == [True]  # no voices this time

    def leave(p, paint):
        p.key("q")
    monkeypatch.setattr(picker, "show", leave)
    machine["ran"].clear()
    assert cli.main(["init"]) == 0 and machine["ran"] == []
    assert "nothing installed" in capsys.readouterr().out


def test_the_checklist():
    rows = [{"name": "kokoro", "label": "Kokoro", "size": 5 * 10 ** 8, "note": "recommended", "ticked": False,
             "installed": True},
            {"name": "qwen", "label": "Qwen", "size": 9 * 10 ** 9, "note": "recommended", "ticked": True,
             "installed": False}]
    c = picker.Checklist("Voice engines", rows, 4 * 10 ** 9, setup.human)
    text = "\n".join(c.lines(120, 20, lambda t, s: t))
    assert "[ ] Kokoro" in text and "✓ installed" in text and "[x] Qwen" in text
    assert "to install: 9.0 GB on disk, 4.0 GB free" in text
    c.key("space")  # Kokoro ticked: set up again, nothing more to download
    c.key("down")
    c.key("space")
    assert c.chosen() == ["kokoro"] and c.needed() == 0
    assert "(ticked: set up again)" in "\n".join(c.lines(120, 20, lambda t, s: t))
    c.key("\n")
    assert c.done == "ok"


def test_a_report_draws_a_bar_on_a_terminal_and_lines_elsewhere(monkeypatch):
    out = io.StringIO()
    r = setup.Report(out)
    r.bar("model", 0, 100 * 10 ** 6)
    r.bar("model", 50 * 10 ** 6, 100 * 10 ** 6)  # under 10 s since the last line: not printed
    r.bar("model", 100 * 10 ** 6, 100 * 10 ** 6, final=True)
    r("done")
    assert out.getvalue().splitlines()[0].startswith("  model") and "0 MB of 100 MB" in out.getvalue()
    assert "100 MB of 100 MB" in out.getvalue() and out.getvalue().count("\n") == 3

    class Tty(io.StringIO):
        def isatty(self):
            return True
    out = Tty()
    r = setup.Report(out)
    r.spin("torch", "3 MB so far")
    r.end()
    assert out.getvalue().startswith("\r\033[K  torch") and out.getvalue().endswith("3 MB so far\n")


def test_watch_shows_a_folder_growing_and_says_why_a_command_failed(tmp_path):
    folder = tmp_path / "f"
    folder.mkdir()
    grow = ("import sys, time, pathlib\n"
            "for i in range(4):\n"
            "    pathlib.Path(sys.argv[1], f'{i}').write_bytes(b'x' * 1000)\n"
            "    time.sleep(0.1)\n")
    out = io.StringIO()
    setup.watch([sys.executable, "-c", grow, str(folder)], "model", setup.Report(out), folder, 4000)
    assert out.getvalue().splitlines()[-1].startswith("  model") and "████████████████████████" in out.getvalue()
    with pytest.raises(setup.SetupError, match="it went wrong"):
        setup.watch([sys.executable, "-c", "import sys; sys.exit('it went wrong')"], "x", setup.Report(io.StringIO()))


def test_recommendations():
    free = 78 * 10 ** 9
    assert setup.recommend("kokoro", None, free) == (True, "recommended")
    assert setup.recommend("qwen", GPU, free) == (True, "recommended: NVIDIA GeForce RTX 4060 Laptop GPU")
    assert setup.recommend("qwen", None, free)[1] == "wants an NVIDIA GPU (on the CPU it's slow)"
    assert setup.recommend("qwen", {"name": "small", "memory_mb": 2048}, free)[1] == \
        "wants a GPU with 4 GB; this one has 2"
    assert setup.recommend("qwen", GPU, 5 * 10 ** 9)[1] == "takes 9.1 GB; 5.0 GB free"


def test_the_gpu_is_read_from_nvidia_smi(tmp_path, monkeypatch):
    smi = tmp_path / "bin" / "nvidia-smi"
    smi.write_text("#!/bin/sh\nif [ \"$1\" = -L ]; then echo 'GPU 0: Test GPU'; else echo 'Test GPU, 8188'; fi\n")
    smi.chmod(0o755)
    monkeypatch.setenv("PATH", f"{smi.parent}:/usr/bin:/bin")
    assert setup.gpu() == {"name": "Test GPU", "memory_mb": 8188}
    monkeypatch.setenv("PATH", "/nonexistent")
    assert setup.gpu() is None


def test_a_first_run_points_at_init(session, capsys):
    sm.ensure_global()
    for name in tts.KINDS:  # nothing answers on these ports
        sm.set_value(f"engines.{name}.port", str(setup.free_port()))
    session.turn("hi", "hello")
    assert cli.main(["ea55d16c", "--no-you"]) == 1
    assert "no voice engine is set up yet: sayit-session init" in capsys.readouterr().err
