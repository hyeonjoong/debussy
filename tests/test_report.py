"""HTML batch report (``debussy FOLDER --report``, ``write_html_report``).

The report is for listening to a set of stimuli next to their measurements, so
what matters is that every row's player points at the right file from wherever
the report is written, that a file which fails is still listed, and that no
file name or note can break out of the page.
"""
from __future__ import annotations

import json
import re
import urllib.parse
from dataclasses import asdict
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from debussy import Result, analyze_audio, write_html_report
from debussy._core import _expand_inputs, main

SR = 22050


def _tone(path, dur=1.0, freq=440.0):
    t = np.arange(int(SR * dur)) / SR
    sf.write(path, (0.3 * np.sin(2 * np.pi * freq * t)).astype(np.float32), SR,
             subtype="PCM_16")
    return str(path)


def _result(**kw):
    base = dict(file="x.wav", duration_s=3.0, sample_rate=SR, laeq_dbfs_a=-20.0,
                dynamic_range_db=5.0, attack_n_onsets=0, attack_mean_ms=None,
                attack_median_ms=None, attack_sd_ms=None, roughness_asper=0.1,
                tempo_bpm=None, modulation_peak_hz=None, spectral_centroid_hz=500.0,
                sharpness_acum=1.0, spectral_slope_beta=-1.5, hnr_db=None,
                lyrics="unknown", delivery="unknown", spectral_flatness=0.1,
                notes="LAeq in dBFS-A (uncalibrated)")
    base.update(kw)
    return Result(**base)


def _srcs(page):
    return [urllib.parse.unquote(s) for s in re.findall(r'<audio[^>]*src="([^"]*)"', page)]


@pytest.fixture
def stimuli(tmp_path):
    d = tmp_path / "stimuli folder"
    d.mkdir()
    _tone(d / "b.wav", freq=330.0)
    _tone(d / "a.wav")
    _tone(d / "호흡 #2.wav", freq=550.0)
    sf.write(d / "empty.wav", np.zeros(0), SR, subtype="PCM_16")
    _tone(d / "._a.wav")                 # macOS resource-fork twin
    (d / "readme.txt").write_text("not audio")
    return d


def test_folder_expands_to_its_audio_sorted_without_hidden_files(stimuli):
    names = [Path(p).name for p in _expand_inputs([str(stimuli)])]
    assert names == ["a.wav", "b.wav", "empty.wav", "호흡 #2.wav"]


def test_cli_report_lists_every_file_and_plays_it_from_another_folder(
        stimuli, tmp_path, monkeypatch, capsys):
    out = tmp_path / "out"
    out.mkdir()
    report = out / "report.html"
    monkeypatch.setattr("sys.argv", ["debussy", str(stimuli), "--report",
                                     str(report), "--suppress-warnings"])
    assert main() == 0
    stdout = capsys.readouterr().out
    assert "[1/4]" in stdout and "[4/4]" in stdout
    assert "=== " not in stdout          # progress lines, not full reports

    page = report.read_text(encoding="utf-8")
    srcs = _srcs(page)
    assert len(srcs) == 4                # three analysed, one failed
    for s in srcs:
        assert not s.startswith("/")
        assert (out / s).resolve().exists(), s
    assert "호흡 #2.wav" in page
    assert "Not analysed" in page and "no audio samples" in page
    assert "3 file(s) analysed, 1 failed" in page


def test_report_embeds_every_result_field(tmp_path):
    p = _tone(tmp_path / "a.wav")
    r = analyze_audio(p, suppress_warnings=True)
    report = tmp_path / "r.html"
    write_html_report([r], str(report), audio_paths=[p])
    page = report.read_text(encoding="utf-8")
    blob = re.search(r'<script type="application/json" id="debussy-results">(.*?)</script>',
                     page, re.S).group(1)
    data = json.loads(blob)
    assert data[0]["file"] == "a.wav"
    assert set(data[0]) == set(asdict(r))


def test_names_and_notes_cannot_break_out_of_the_page(tmp_path):
    r = _result(file="<b>x</b>.wav",
                notes="LAeq in dBFS-A (uncalibrated); </script><script>alert(1)</script>",
                spectral_flatness=float("nan"))
    report = tmp_path / "r.html"
    write_html_report([r], str(report), audio_paths=[str(tmp_path / "<b>x</b>.wav")])
    page = report.read_text(encoding="utf-8")
    assert "<b>x</b>" not in page
    # Only the page's own two script elements may close; inside the JSON a
    # "<script>" is inert text, but a "</script>" would end the element.
    assert page.count("</script>") == 2
    assert "&lt;/script&gt;&lt;script&gt;alert(1)" in page   # the notes cell
    blob = re.search(r'id="debussy-results">(.*?)</script>', page, re.S).group(1)
    assert json.loads(blob)[0]["spectral_flatness"] is None


def test_short_clip_tempo_is_marked_and_withheld_tempo_is_said(tmp_path):
    rows = [_result(file="short.wav", tempo_bpm=120.0, duration_s=3.0),
            _result(file="long.wav", tempo_bpm=90.0, duration_s=20.0),
            _result(file="none.wav", tempo_bpm=None)]
    report = tmp_path / "r.html"
    write_html_report(rows, str(report),
                      audio_paths=[str(tmp_path / r.file) for r in rows])
    page = report.read_text(encoding="utf-8")
    assert page.count('class="num unverified"') == 1
    assert page.count("short-clip tempo") == 1
    assert ">withheld<" in page


def test_uncalibrated_note_is_stated_once_not_per_row(tmp_path):
    rows = [_result(file=f"{i}.wav") for i in range(3)]
    report = tmp_path / "r.html"
    write_html_report(rows, str(report),
                      audio_paths=[str(tmp_path / r.file) for r in rows])
    page = report.read_text(encoding="utf-8")
    # The embedded JSON keeps every note verbatim; count the visible page.
    visible = re.sub(r'<script type="application/json".*?</script>', "", page,
                     flags=re.S)
    assert visible.count("uncalibrated") == 1


def test_audio_paths_must_match_results(tmp_path):
    with pytest.raises(ValueError, match="audio_paths"):
        write_html_report([_result()], str(tmp_path / "r.html"), audio_paths=[])


def test_cli_folder_with_no_audio_exits_nonzero(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["debussy", str(tmp_path)])
    assert main() == 1
    assert "no audio files" in capsys.readouterr().err


# --- Parallel analysis (--jobs) --------------------------------------------------
# Files may finish in any order across worker processes; the CSV and the report
# must still follow the input order and hold the same values as a serial run.

def test_parallel_run_matches_serial_run(stimuli, tmp_path, monkeypatch, capsys):
    out = {}
    for jobs in ("1", "2"):
        csv_path = tmp_path / f"j{jobs}.csv"
        monkeypatch.setattr("sys.argv", ["debussy", str(stimuli), "--csv", str(csv_path),
                                         "--report", str(tmp_path / f"j{jobs}.html"),
                                         "--suppress-warnings", "--jobs", jobs])
        assert main() == 0
        out[jobs] = csv_path.read_text(encoding="utf-8")
    assert out["1"] == out["2"]
    stdout = capsys.readouterr().out
    assert "2 at a time" in stdout
    page = (tmp_path / "j2.html").read_text(encoding="utf-8")
    assert "3 file(s) analysed, 1 failed" in page


@pytest.mark.parametrize("value, ok", [("1", True), ("4", True), ("auto", True),
                                       ("0", False), ("-2", False), ("many", False)])
def test_jobs_argument(value, ok):
    import argparse
    from debussy._core import _jobs_arg
    if ok:
        assert _jobs_arg(value) >= 1
    else:
        with pytest.raises(argparse.ArgumentTypeError):
            _jobs_arg(value)


def test_parallel_run_restores_thread_settings(stimuli, tmp_path, monkeypatch):
    import os
    monkeypatch.delenv("OMP_NUM_THREADS", raising=False)
    monkeypatch.setattr("sys.argv", ["debussy", str(stimuli), "--report",
                                     str(tmp_path / "r.html"), "--suppress-warnings",
                                     "--jobs", "2"])
    assert main() == 0
    assert "OMP_NUM_THREADS" not in os.environ
