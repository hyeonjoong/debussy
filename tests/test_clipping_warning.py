"""Full-scale clipping warning.

Samples pinned at digital full scale mean the source clipped on capture, which
distorts every level and spectral metric. analyze_audio must raise a UserWarning
(and annotate Result.notes) on such input, stay silent on clean input, and honour
suppress_warnings=True while still recording the note.
"""
from __future__ import annotations

import warnings

import numpy as np
import soundfile as sf
import pytest

from debussy import analyze_audio


def _write(path, y, fs=48000):
    sf.write(path, np.clip(y, -1, 1).astype(np.float32), fs, subtype="PCM_16")
    return str(path)


@pytest.fixture
def clipped(tmp_path):
    fs = 48000
    t = np.arange(int(fs * 3)) / fs
    return _write(tmp_path / "clip.wav", 1.5 * np.sin(2 * np.pi * 300 * t), fs)


@pytest.fixture
def clean(tmp_path):
    fs = 48000
    t = np.arange(int(fs * 3)) / fs
    return _write(tmp_path / "clean.wav", 0.4 * np.sin(2 * np.pi * 300 * t), fs)


def test_clipping_input_warns(clipped):
    with pytest.warns(UserWarning, match="clip"):
        r = analyze_audio(clipped)
    assert "clipping" in r.notes


def test_clean_input_does_not_warn_about_clipping(clean):
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        analyze_audio(clean)
    assert not [w for w in caught if "clip" in str(w.message).lower()]


def test_suppress_warnings_silences_clip_warning(clipped):
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        r = analyze_audio(clipped, suppress_warnings=True)
    assert not [w for w in caught if "clip" in str(w.message).lower()]
    # The note is still recorded even when the warning is suppressed.
    assert "clipping" in r.notes


# Files longer than MAX_ANALYZE_S are analysed from probes. The cap is lowered
# here so a short file takes that path without a minute of audio.

@pytest.fixture
def probe_mode(monkeypatch):
    import debussy._core as core
    monkeypatch.setattr(core, "MAX_ANALYZE_S", 4.0)


def _long(tmp_path, name, clip_from_s=None, clip_to_s=None, dur=10.0):
    fs = 48000
    t = np.arange(int(fs * dur)) / fs
    y = 0.4 * np.sin(2 * np.pi * 300 * t)
    if clip_from_s is not None:
        y[int(fs * clip_from_s):int(fs * clip_to_s)] *= 3.0
    return _write(tmp_path / name, y, fs)


@pytest.mark.slow
def test_probe_mode_records_clipping_note(tmp_path, probe_mode):
    p = _long(tmp_path, "long_clip.wav", 0.0, 10.0)
    with pytest.warns(UserWarning, match="clip"):
        r = analyze_audio(p)
    assert r.analysis_mode == "probe"
    assert "clipping" in r.notes


@pytest.mark.slow
def test_probe_mode_counts_clipping_between_probes(tmp_path, probe_mode):
    # Six 3 s probes over 30 s start at 0, 5.4, 10.8, 16.2, 21.6 and 27 s, so
    # 3 to 5.4 s is in none of them. Clipping there is still in the file.
    p = _long(tmp_path, "late_clip.wav", 4.0, 4.5, dur=30.0)
    with pytest.warns(UserWarning, match="late_clip.wav"):
        r = analyze_audio(p)
    assert "clipping" in r.notes


@pytest.mark.slow
def test_probe_mode_warns_about_clipping_once(tmp_path, probe_mode):
    p = _long(tmp_path, "long_clip.wav", 0.0, 10.0)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        analyze_audio(p)
    clip = [w for w in caught if "clip" in str(w.message).lower()]
    assert len(clip) == 1
    assert "long_clip.wav" in str(clip[0].message)


@pytest.mark.slow
def test_probe_mode_suppress_keeps_clipping_note(tmp_path, probe_mode):
    p = _long(tmp_path, "long_clip.wav", 0.0, 10.0)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        r = analyze_audio(p, suppress_warnings=True)
    assert not [w for w in caught if "clip" in str(w.message).lower()]
    assert "clipping" in r.notes


@pytest.mark.slow
def test_probe_mode_clean_file_has_no_clipping_note(tmp_path, probe_mode):
    r = analyze_audio(_long(tmp_path, "long_clean.wav"), suppress_warnings=True)
    assert r.analysis_mode == "probe"
    assert "clipping" not in r.notes


@pytest.mark.slow
def test_probe_mode_records_uncalibrated_note(tmp_path, probe_mode):
    p = _long(tmp_path, "long_clean.wav")
    r = analyze_audio(p, suppress_warnings=True)
    assert "uncalibrated" in r.notes
    r = analyze_audio(p, calibration_offset_db=94.0, suppress_warnings=True)
    assert "uncalibrated" not in r.notes
