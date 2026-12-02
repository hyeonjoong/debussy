"""Short-clip edge cases (<3 s).

BELL-001 breath stimuli are frequently only a second or two long, so the
pipeline must stay robust on very short inputs rather than crash or return
non-finite level metrics. Onset-derived attack fields may legitimately be None
when there are too few onsets to estimate a rise time.
"""
from __future__ import annotations

import math

import numpy as np
import soundfile as sf
import pytest

from debussy import analyze_audio, Result

SR = 44100


@pytest.fixture
def short_wav(tmp_path):
    def _make(dur_s, freq=440.0, amp=0.4):
        t = np.arange(int(SR * dur_s)) / SR
        y = amp * np.sin(2 * np.pi * freq * t)
        p = tmp_path / f"clip_{dur_s}.wav"
        sf.write(p, y.astype(np.float32), SR, subtype="PCM_16")
        return str(p)
    return _make


@pytest.mark.parametrize("dur", [0.5, 1.0, 2.0])
def test_short_clip_returns_result(short_wav, dur):
    r = analyze_audio(short_wav(dur))
    assert isinstance(r, Result)
    assert abs(r.duration_s - dur) < 0.05


@pytest.mark.parametrize("dur", [0.5, 1.0, 2.0])
def test_short_clip_level_metrics_finite(short_wav, dur):
    r = analyze_audio(short_wav(dur))
    assert r.laeq_dbfs_a is not None and math.isfinite(r.laeq_dbfs_a)
    assert r.dynamic_range_db is not None and r.dynamic_range_db >= 0.0


def test_subsecond_clip_attack_degrades_gracefully(short_wav):
    # A 0.5 s pure tone rarely yields two onsets, so the attack estimate is
    # undefined — the fields must be None, never a crash or a bogus number.
    r = analyze_audio(short_wav(0.5))
    if r.attack_n_onsets < 2:
        assert r.attack_mean_ms is None
        assert r.attack_median_ms is None
        assert r.attack_sd_ms is None


# --- Clips of exactly one dynamic-range window -------------------------------
# dynamic_range_db() frames the signal into 50 ms windows and reports the p95-p5
# span of their RMS levels. A clip of exactly one window long left the frame
# loop empty, so np.percentile raised a bare IndexError out of analyze_audio —
# one sample shorter or longer was fine. A single window has one RMS value, so
# the span is 0 dB, which is what the streaming long-file path already returns
# when it collects no full window.

WIN_MS = 50.0  # dynamic_range_db's default window


@pytest.mark.parametrize("sr", [44100, 48000])
def test_dynamic_range_at_exactly_one_window(sr):
    from debussy._core import dynamic_range_db

    win = int(sr * WIN_MS / 1000)
    y = 0.4 * np.sin(2 * np.pi * 440 * np.arange(win) / sr)
    assert dynamic_range_db(y, sr) == 0.0
    # The samples either side of the boundary must stay finite too.
    assert math.isfinite(dynamic_range_db(y[:-1], sr))
    assert math.isfinite(dynamic_range_db(np.concatenate([y, y[:1]]), sr))


@pytest.mark.parametrize("sr", [44100, 48000])
def test_one_window_clip_analyses_without_crashing(tmp_path, sr):
    n = int(sr * WIN_MS / 1000)  # exactly one window, as dynamic_range_db frames it
    y = 0.4 * np.sin(2 * np.pi * 440 * np.arange(n) / sr)
    p = tmp_path / f"one_window_{sr}.wav"
    sf.write(p, y.astype(np.float32), sr, subtype="PCM_16")
    r = analyze_audio(str(p))
    assert isinstance(r, Result)
    assert r.dynamic_range_db == 0.0


# --- Files with no samples ----------------------------------------------------
# A zero-length file reached the A-weighting filter with an empty array, and
# analyze_audio raised scipy's "cannot reshape array of size 0 into shape (0)",
# which says nothing about the file. There is nothing to measure, so the error
# must name the file and say it is empty, and the CLI must skip it and carry on.

@pytest.mark.parametrize("channels", [1, 2])
def test_empty_file_raises_a_clear_error(tmp_path, channels):
    p = tmp_path / "empty.wav"
    sf.write(p, np.zeros((0, channels)), SR, subtype="PCM_16")
    with pytest.raises(ValueError, match=r"empty\.wav.*no audio samples"):
        analyze_audio(str(p))


def test_cli_skips_an_empty_file_and_analyses_the_rest(tmp_path, short_wav,
                                                       monkeypatch, capsys):
    from debussy._core import main

    empty = tmp_path / "empty.wav"
    sf.write(empty, np.zeros(0), SR, subtype="PCM_16")
    monkeypatch.setattr("sys.argv", ["debussy", str(empty), short_wav(1.0)])
    assert main() == 0
    err = capsys.readouterr().err
    assert "no audio samples" in err
    assert "reshape" not in err


# --- Digital silence and dynamic range -----------------------------------------
# Windows of exact zeros used to enter the p95-p5 span at the -200 dB floor of
# the log, so a stimulus with a silent gap reported its distance to that floor.
# Four BELL-001 breathing stimuli in the published benchmark came out at 162.6
# and 176.9 dB this way.

def test_silent_gaps_do_not_set_the_dynamic_range(tmp_path):
    from debussy._core import dynamic_range_db
    t = np.arange(int(SR * 0.5)) / SR
    tone = 0.3 * np.sin(2 * np.pi * 440 * t)
    y = np.concatenate([tone, np.zeros(SR), 0.03 * tone, np.zeros(SR)])
    dr = dynamic_range_db(y, SR)
    # The two tones are 20 dB apart; windows straddling a tone's edge add a
    # little. Counting the silence put this near 180 dB.
    assert 15.0 < dr < 40.0, dr


def test_streamed_and_in_memory_dynamic_range_agree_on_silent_gaps(tmp_path):
    from debussy._core import _stream_level_metrics, dynamic_range_db
    t = np.arange(int(SR * 0.5)) / SR
    y = np.tile(np.concatenate([0.3 * np.sin(2 * np.pi * 440 * t),
                                np.zeros(SR)]), 4)
    p = tmp_path / "gaps.wav"
    sf.write(p, y.astype(np.float32), SR, subtype="FLOAT")
    streamed = _stream_level_metrics(str(p))["dynamic_range_db"]
    # Streamed windows do not overlap and the in-memory ones do, so the few
    # windows straddling an edge differ; both were near 180 dB before.
    assert streamed < 10.0, streamed
    assert abs(streamed - dynamic_range_db(y, SR)) < 6.0


def test_all_silent_clip_has_zero_dynamic_range():
    from debussy._core import dynamic_range_db
    assert dynamic_range_db(np.zeros(SR * 2), SR) == 0.0


# --- Tempo on clips shorter than the validated range ---------------------------
# The test that withholds tempo from beatless audio was validated from 15 s.
# Below that it still runs, and 3 s of pink noise passed it at 129 BPM, so a
# tempo from a short clip carries a note saying it is unverified.

def _click_train(tmp_path, dur_s, bpm=120.0, name="clicks.wav"):
    y = np.zeros(int(SR * dur_s))
    for k in range(0, len(y) - 441, int(SR * 60.0 / bpm)):
        y[k:k + 441] += 0.5 * np.hanning(441)
    p = tmp_path / name
    sf.write(p, y.astype(np.float32), SR, subtype="PCM_16")
    return str(p)


def test_short_clip_tempo_is_noted_as_unverified(tmp_path):
    r = analyze_audio(_click_train(tmp_path, 3.0), suppress_warnings=True)
    assert r.tempo_bpm is not None
    assert "tempo from a 3.0 s clip" in r.notes
    assert "unverified" in r.notes


def test_validated_length_tempo_has_no_short_clip_note(tmp_path):
    r = analyze_audio(_click_train(tmp_path, 16.0), suppress_warnings=True)
    assert r.tempo_bpm is not None
    assert "s clip" not in r.notes


def test_short_clip_without_tempo_has_no_tempo_note(short_wav):
    # A steady tone is withheld, and a withheld tempo needs no caveat.
    r = analyze_audio(short_wav(2.0), suppress_warnings=True)
    assert r.tempo_bpm is None
    assert "tempo from a" not in (r.notes or "")
