import subprocess
import sys


def test_module_help():
    proc = subprocess.run(
        [sys.executable, "-m", "sermon_video", "--help"],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0
    assert "scan" in proc.stdout
    assert "process" in proc.stdout
    assert "run" in proc.stdout
    assert "verify" in proc.stdout


def test_scan_empty_dir(tmp_path):
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "sermon_video",
            "scan",
            "--dir",
            str(tmp_path),
            "--mode",
            "all",
        ],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0
    assert "kinetic jobs" in proc.stdout
    assert "portrait sources" in proc.stdout


def test_export_empty_dir(tmp_path):
    out = tmp_path / "inv.jsonl"
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "sermon_video",
            "export",
            "--dir",
            str(tmp_path),
            "-o",
            str(out),
        ],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0
    assert out.exists()
    assert out.read_text(encoding="utf-8") == ""
