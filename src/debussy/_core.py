#!/usr/bin/env python3
"""
DEBUSSY — Descriptive Evidence-Based aUditory Stimulus SurveY

Computes the 11-item minimum acoustic reporting guideline proposed in the BELL
Therapeutics sound paper (Kim, Ha, Park, Kang, Thayer, Bosi, Eerola — Table 2
of the manuscript "Acoustic Parameters for Autonomic Arousal Modulation: A
Narrative Review and Parameter-Level Evidence Framework").

The reporting guideline is deliberately independent of that review's tier
hierarchy: its items were selected for measurability and tool availability, not
for their tier scores, and two of the eleven correspond to a Tier-3 parameter
or to a descriptor the review does not score at all. Rejecting the tier
assignments is therefore no reason to reject the guideline — or this tool.
Tier grading is an additional, separable convenience; see `_tiers`.

Usage:
    python debussy.py audio.wav
    python debussy.py audio.wav --csv results.csv
    python debussy.py a.wav b.wav c.wav --csv compare.csv

Dependencies:
    pip install librosa mosqito soundfile numpy scipy

Items computed:
    1. LAeq + dynamic range  (dB, A-weighted relative to digital full scale)
    2. Attack time distribution (ms; mean / median / SD across detected onsets)
    3. Roughness (asper, Daniel-Weber via mosqito; mean over time)
    4. Tempo / modulation rate (BPM; modulation peak Hz)
    5. Spectral centroid (Hz; mean)
    6. Sharpness (acum, DIN 45692 via mosqito; mean)
    7. Spectral slope β (dimensionless; linear fit of log10(P) vs log10(f))
    8. Harmonicity / HNR (dB; autocorrelation-based, mean over voiced frames)
   11. Spectral Flatness (dimensionless; mean)

Not auto-detected (supply manually with flags):
    9. Lyrics presence   --lyrics yes|no
   10. Delivery method   --delivery "free-field|headphones|binaural|bone-conduction|..."

Notes on calibration:
    Digital audio files do not encode absolute SPL. LAeq is therefore reported
    in dBFS-A (A-weighted, full-scale relative). For true dB SPL, calibrate
    against a reference recording and apply --calibration-offset DB.
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import io
import json
import os
import sys
import warnings
from dataclasses import dataclass, asdict, field
from typing import Optional, Tuple

import numpy as np
import soundfile as sf
import scipy.signal as sps

from . import _tiers


# ---------- A-weighting (IEC 61672-1) ----------

def a_weighting_filter(fs: float):
    """Return SOS coefficients for an A-weighting filter at sample rate fs."""
    f1, f2, f3, f4 = 20.598997, 107.65265, 737.86223, 12194.217
    A1000 = 1.9997  # gain at 1 kHz (dB), used to normalise

    nums = [(2 * np.pi * f4) ** 2 * (10 ** (A1000 / 20)), 0.0, 0.0, 0.0, 0.0]
    dens = np.convolve(
        [1.0, 4 * np.pi * f4, (2 * np.pi * f4) ** 2],
        [1.0, 4 * np.pi * f1, (2 * np.pi * f1) ** 2],
    )
    dens = np.convolve(np.convolve(dens, [1.0, 2 * np.pi * f3]), [1.0, 2 * np.pi * f2])

    b, a = sps.bilinear(nums, dens, fs)
    return sps.tf2sos(b, a)


def laeq_dbfs(y: np.ndarray, fs: int) -> float:
    """A-weighted equivalent continuous level in dBFS-A (full-scale relative)."""
    sos = a_weighting_filter(fs)
    y_a = sps.sosfilt(sos, y)
    rms = np.sqrt(np.mean(y_a ** 2) + 1e-20)
    return 20.0 * np.log10(rms + 1e-20)


#: Short-term level at or below which a window counts as digital silence and is
#: left out of the dynamic range. Exact zeros sit at the -200 dB floor of the
#: log; 16-bit audio cannot go below about -96 dBFS and a lone 24-bit LSB in a
#: 50 ms window is about -172 dBFS, so nothing audible is dropped.
DIGITAL_SILENCE_DB = -160.0


def _dynamic_range_from_levels(db: np.ndarray) -> float:
    """p95-p5 span of short-term levels, ignoring digital silence.

    Silence between events used to enter at the -200 dB floor, so a clip with
    a gap reported its distance to that floor: four BELL-001 breathing stimuli
    in the published benchmark came out at 162.6 and 176.9 dB. A clip that is
    silent throughout has no span, so 0 dB, as before."""
    db = db[db > DIGITAL_SILENCE_DB]
    if db.size == 0:
        return 0.0
    return float(np.percentile(db, 95) - np.percentile(db, 5))


def dynamic_range_db(y: np.ndarray, fs: int, win_ms: float = 50.0) -> float:
    """Crest-style dynamic range: difference between 95th and 5th percentile
    of short-term RMS levels (dB), over the windows that are not digital
    silence (see :data:`DIGITAL_SILENCE_DB`)."""
    win = max(1, int(fs * win_ms / 1000))
    hop = max(1, win // 2)
    # A clip of one window or less holds at most a single short-term RMS value,
    # whose p95-p5 span is 0 dB — the same answer _stream_level_metrics already
    # returns when it collects no full window. The frame loop below stops before
    # i = len(y) - win, so at exactly one window it built an empty array and
    # np.percentile raised a bare IndexError out of analyze_audio. The hop
    # stride is deliberately left alone: extending it to pick up that final
    # frame would move dynamic_range_db for every longer input and break
    # reproduction of the published benchmark values.
    if len(y) <= win:
        return 0.0
    rms = np.array([
        np.sqrt(np.mean(y[i:i + win] ** 2) + 1e-20)
        for i in range(0, len(y) - win, hop)
    ])
    db = 20.0 * np.log10(rms + 1e-20)
    return _dynamic_range_from_levels(db)


# ---------- Attack time ----------

def attack_times_ms(y: np.ndarray, fs: int, librosa) -> dict:
    """Estimate per-onset attack times (10%–90% rise time of local envelope)."""
    onsets = librosa.onset.onset_detect(
        y=y, sr=fs, units="samples", backtrack=True
    )
    if len(onsets) < 2:
        return {"n_onsets": int(len(onsets)), "mean_ms": None,
                "median_ms": None, "sd_ms": None,
                "frac_below_reference_ms": None, "n_below_reference_ms": 0}

    env = np.abs(sps.hilbert(y))
    smoothing_n = max(1, int(0.005 * fs))  # 5 ms smoothing
    env = np.convolve(env, np.ones(smoothing_n) / smoothing_n, mode="same")

    attacks = []
    for k, on in enumerate(onsets):
        end = onsets[k + 1] if k + 1 < len(onsets) else min(on + int(0.5 * fs), len(env))
        seg = env[on:end]
        if len(seg) < int(0.005 * fs):
            continue
        peak = seg.max()
        if peak <= 0:
            continue
        thr10 = 0.10 * peak
        thr90 = 0.90 * peak
        i10 = np.argmax(seg >= thr10)
        # i90 search after i10
        post = seg[i10:]
        i90 = np.argmax(post >= thr90)
        if i90 == 0 and post[0] < thr90:
            continue
        attack_samples = i90
        attacks.append(attack_samples / fs * 1000.0)

    if not attacks:
        return {"n_onsets": int(len(onsets)), "mean_ms": None,
                "median_ms": None, "sd_ms": None,
                "frac_below_reference_ms": None, "n_below_reference_ms": 0}
    arr = np.array(attacks)
    return {
        "n_onsets": int(len(onsets)),
        "mean_ms": float(np.mean(arr)),
        "median_ms": float(np.median(arr)),
        "sd_ms": float(np.std(arr)),
        # Both the SHARE and the COUNT of onsets faster than the onset-duration
        # reference value (ATTACK_REFERENCE_MS, defined with the other screening
        # values below — read here rather than repeated, so a protocol that sets
        # its own limit gets a share counted against that limit). Count matters:
        # a couple of incidental sharp transients in a long file should not read
        # the same as pervasive sharp onsets. NOTE: librosa onset + 10-90% rise
        # is an envelope descriptor, not a validated startle metric (it ignores
        # absolute level), so this annotates rather than hard-fails the Tier-1
        # check.
        "frac_below_reference_ms": float(np.mean(arr < ATTACK_REFERENCE_MS) * 100.0),
        "n_below_reference_ms": int(np.sum(arr < ATTACK_REFERENCE_MS)),
    }


# ---------- Tempo / modulation rate ----------

#: Minimum mean mutual agreement for a tempo to be reported.
#:
#: Set by the beatless class rather than tuned for coverage: it is the lowest
#: value that rejects every aperiodic signal in
#: ``tests/test_tempo_applicability.py`` (highest such signal 0.690) and every
#: track in the beatless half of the validation corpus (highest 0.686).
#:
#: Against the 998 GTZAN tracks carrying human tempo annotations (Marchand &
#: Peeters), the rule withholds tempo from 15.2 per cent of them and raises the
#: accuracy of the tempi still reported, measured against those annotations
#: with octave and 3:2 relations allowed, from 92.1 to 97.4 per cent.
#:
#: That trade is worth stating rather than only the headline. Withholding
#: removes 95 tempi that did match the annotation along with 57 that did not,
#: so it costs about 1.7 correct values for each incorrect one it suppresses.
#: It is the right default for a reporting tool, where an unmarked wrong value
#: propagates and a missing one does not, but it is a default: pass both
#: statistics as ``None`` to :func:`tempo_bpm` for the unchecked estimate, and
#: both are reported in :class:`Result` so a different threshold can be
#: applied downstream.
#:
#: Withholding is not evenly spread across material, and the pattern follows
#: difficulty rather than genre as such. Classical loses 48 per cent of tracks
#: and jazz 29, against 4 to 14 for the remaining eight genres; but on the
#: withheld classical tracks the unchecked estimator was right only 62 per
#: cent of the time, against 96 on the ones kept, and classical has the lowest
#: unchecked accuracy of any genre at 80 per cent. Slow, rubato and
#: non-percussive material is where tempo estimation actually fails, and it is
#: also common in relaxation and sleep audio, so users working with that
#: repertoire should expect a high proportion of absent tempi. No lower
#: threshold avoids this: at 0.65 classical still loses 42 per cent while a
#: quarter of the beatless corpus starts passing.
BEAT_AGREEMENT_REFERENCE = 0.69

#: Minimum onset flux for a tempo to be reported: the mean of the
#: onset-strength envelope. The envelope is a difference of log-magnitude mel
#: spectra, so this is invariant to playback level; it is computed after
#: resampling to :data:`_TEMPO_TEST_SR`, which makes it invariant to input
#: sample rate as well.
#:
#: Agreement alone is not enough. A tone under very slow amplitude modulation
#: has almost no onsets, but every committee member locks onto the same swell,
#: so they agree with each other while agreeing about nothing in the signal,
#: and it crosses the agreement reference at some excerpt lengths and not
#: others. Flux separates that case with a wide margin and at no cost:
#: sustained tones, chords and slow swells reach 0.086 at most, while the
#: lowest of the 998 annotated GTZAN tracks is 0.609, and the condition
#: withholds none of them.
ONSET_FLUX_REFERENCE = 0.15

#: Internal sample rate for the tempo applicability statistics. Both are
#: computed on audio resampled to this rate so that the same signal gives the
#: same answer whatever rate it arrives at: librosa's onset envelope uses a
#: hop length fixed in samples, so at native rates the envelope means of one
#: click train span 0.165 to 0.665 across 16-48 kHz, against 0.439 to 0.442
#: once resampled.
_TEMPO_TEST_SR = 22050

#: Shortest excerpt for which the applicability test was validated. Below this
#: the committee has too few beats to agree or disagree about; the test is
#: still applied, since reporting an unchecked tempo is the worse failure, but
#: results on shorter excerpts are outside what has been verified. Long files
#: analysed from probes run the test on windows of this length rather than on
#: the probes themselves (see ``_probe_tempo``).
TEMPO_TEST_MIN_DURATION_S = 15.0


def _short_tempo_note(duration_s: float) -> str:
    """Note recorded when a tempo is reported for a clip shorter than
    :data:`TEMPO_TEST_MIN_DURATION_S`."""
    return (f"tempo from a {duration_s:.1f} s clip: the test that withholds "
            f"tempo from beatless audio is validated from "
            f"{TEMPO_TEST_MIN_DURATION_S:.0f} s, so tempo_bpm is unverified")


def _beat_f_measure(ref: np.ndarray, est: np.ndarray, tol: float = 0.07) -> float:
    """Beat-tracking F-measure between two beat sequences, 70 ms tolerance."""
    if len(ref) == 0 or len(est) == 0:
        return 0.0
    used = np.zeros(len(est), dtype=bool)
    tp = 0
    for r in ref:
        d = np.abs(est - r)
        d[used] = np.inf
        j = int(np.argmin(d))
        if d[j] <= tol:
            tp += 1
            used[j] = True
    prec, rec = tp / len(est), tp / len(ref)
    return 0.0 if prec + rec == 0 else 2 * prec * rec / (prec + rec)


def _to_test_rate(y: np.ndarray, fs: int, librosa):
    """Resample to the fixed internal rate used by both applicability statistics."""
    if fs == _TEMPO_TEST_SR:
        return y, fs
    return librosa.resample(np.asarray(y, dtype=np.float32), orig_sr=fs,
                            target_sr=_TEMPO_TEST_SR), _TEMPO_TEST_SR


def onset_flux(y: np.ndarray, fs: int, librosa) -> Optional[float]:
    """Mean of the onset-strength envelope: how much spectral change is present.

    The envelope is a difference of log-magnitude mel spectra, so the value
    does not move with playback level. Dividing it by signal RMS, which looks
    like the natural normalisation, would reintroduce exactly the level
    dependence it already lacks.
    """
    try:
        y, fs = _to_test_rate(y, fs, librosa)
        env = librosa.onset.onset_strength(y=y, sr=fs)
        return float(env.mean()) if np.any(env) else 0.0
    except Exception:
        return None


def beat_agreement(y: np.ndarray, fs: int, librosa) -> Optional[float]:
    """Mean pairwise agreement between beat sequences from several trackers.

    A beat tracker returns a number for any input. Given material with no
    recurring onsets it returns the mode of its own tempo prior, which reads as
    a confident estimate and is an artefact of the peak-picker rather than a
    property of the signal. Committee agreement is the established way to
    detect that without ground truth: where a beat grid exists, trackers
    starting from different features recover the same one; where none exists,
    each follows its own artefact and they disagree.

    Members differ in onset feature (default spectral flux, a 32-band mel
    variant, a lagged variant) and in tracker (dynamic-programming beat
    tracking for the first three, peak-picking on the predominant-local-pulse
    curve for the fourth). Agreement is the mean pairwise beat F-measure at the
    conventional 70 ms tolerance, so the value is bounded in [0, 1].

    After Holzapfel, Davies, Zapata, Oliveira & Gouyon (2012), "Selective
    sampling for beat tracking evaluation", IEEE TASLP 20(9), 2539-2548, who
    use mutual agreement between independent trackers to identify pieces on
    which beat tracking fails.

    Single statistics computed from one onset envelope were tried first and do
    not work. Onset density is actively misleading, scoring broadband noise
    above music. Autocorrelation peak prominence, tempogram contrast and
    window-to-window tempo agreement each separate the synthetic controls but
    reject 87 per cent or more of annotated music at any threshold that also
    rejects the controls. The pulse-clarity model of Lartillot, Eerola,
    Toiviainen & Fornari (2008) grades how clear an existing pulse is and is
    not an applicability test: a sustained tone has a near-constant onset
    envelope whose autocorrelation stays high at every lag.
    """
    try:
        y, fs = _to_test_rate(y, fs, librosa)
        envs = [
            librosa.onset.onset_strength(y=y, sr=fs),
            librosa.onset.onset_strength(y=y, sr=fs, n_mels=32),
            librosa.onset.onset_strength(y=y, sr=fs, lag=2),
        ]
        seqs = []
        for env in envs:
            if not np.any(env):
                continue
            _, beats = librosa.beat.beat_track(onset_envelope=env, sr=fs,
                                               units="time")
            if len(beats) > 2:
                seqs.append(np.asarray(beats, dtype=float))
        if np.any(envs[0]):
            pulse = librosa.beat.plp(onset_envelope=envs[0], sr=fs)
            idx = librosa.util.peak_pick(pulse, pre_max=5, post_max=5,
                                         pre_avg=5, post_avg=5, delta=0.05,
                                         wait=5)
            beats = librosa.frames_to_time(idx, sr=fs)
            if len(beats) > 2:
                seqs.append(np.asarray(beats, dtype=float))
        if len(seqs) < 2:
            return 0.0
        vals = [_beat_f_measure(seqs[i], seqs[j])
                for i in range(len(seqs)) for j in range(i + 1, len(seqs))]
        return float(np.mean(vals)) if vals else 0.0
    except Exception:
        return None


def tempo_bpm(y: np.ndarray, fs: int, librosa,
              agreement: Optional[float] = None,
              flux: Optional[float] = None) -> Optional[float]:
    """Dominant tempo in BPM, or ``None`` when no stable pulse is present.

    Withheld when either supplied statistic falls below its reference value.
    An absent tempo states "no stable pulse" honestly, where a number would
    assert a periodicity the signal does not have. Pass both as ``None`` for
    the raw estimate with no applicability test.
    """
    if agreement is not None and agreement < BEAT_AGREEMENT_REFERENCE:
        return None
    if flux is not None and flux < ONSET_FLUX_REFERENCE:
        return None
    try:
        t = librosa.feature.tempo(y=y, sr=fs)
        return float(np.atleast_1d(t)[0])
    except Exception:
        return None


#: Level, relative to the file peak, above which a step straight to digital
#: silence is treated as an edit artefact rather than a natural ending. A cut
#: at -60 dB is inaudible; one at -20 dB is a click.
TRUNCATION_FLOOR_DB = -45.0

#: Amplitude at or below which a sample counts as digital silence.
_DIGITAL_SILENCE = 1e-5

#: How long the silence has to last for the step to count as a truncation
#: rather than a momentary zero crossing of a loud waveform.
_TRUNCATION_GAP_MS = 5.0


def truncation_clicks(y: np.ndarray, fs: int) -> dict:
    """Count points where audible signal steps straight to digital silence.

    A sound that is cut off rather than faded leaves a step discontinuity, and
    a step is broadband: it is audible as a click and it is detected as an
    onset, because acoustically it is one. In stimulus sets assembled by
    concatenating rendered events this is a common and easily missed defect,
    and it matters twice over. It adds a sharp transient at a fixed lag after
    every event, which is itself an arousal-relevant feature, and it doubles
    the apparent event count, which corrupts every statistic derived from
    onsets, :func:`timing_regularity` included.

    Found in stimuli sent by Kyurim Kang, where each rendered drum and piano
    event ended in a step of -32 and -20 dB relative to peak. The metronome
    events in the same set were cut too, but had already decayed to -62 dB, so
    no click resulted and no spurious onset was detected. That contrast is the
    whole of the phenomenon: what matters is the level at the cut, not that a
    cut happened.

    Returns the count and the largest step, in dB relative to the file peak.
    A short fade at the end of each event removes the step, but how short is
    short enough depends on the level at the cut: in the set described above a
    5 ms fade was sufficient for the drum events, cut at -32 dB, while the
    piano events, cut at -20 dB, still produced one spurious onset each until
    the fade reached about 20 ms.

    A zero count does not by itself certify the endings, because this
    function measures the waveform rather than the consequence: a 5 ms fade
    drops the last audible sample below the floor while the transition can
    still be fast enough to be detected as an onset. :func:`abrupt_endings`
    covers that case, and a clean bill needs both to be zero.
    """
    y = np.asarray(y, dtype=float)
    empty = {"n": 0, "max_step_db": None}
    peak = float(np.abs(y).max()) if y.size else 0.0
    if peak <= 0:
        return empty
    gap = max(int(_TRUNCATION_GAP_MS / 1000.0 * fs), 1)
    if y.size < gap + 2:
        return empty

    quiet = (np.abs(y) <= _DIGITAL_SILENCE).astype(np.int64)
    # A run of `gap` silent samples starting at i+1.
    csum = np.concatenate(([0], np.cumsum(quiet)))
    starts = np.arange(1, y.size - gap + 1)
    silent_after = (csum[starts + gap] - csum[starts]) == gap

    loud = np.abs(y[:y.size - gap]) > peak * 10.0 ** (TRUNCATION_FLOOR_DB / 20.0)
    hit = np.nonzero(loud[: len(silent_after)] & silent_after)[0]
    if hit.size == 0:
        return empty
    step = float(np.abs(y[hit]).max() / peak)
    return {"n": int(hit.size), "max_step_db": float(20.0 * np.log10(step))}



#: Window, in milliseconds relative to the end of the audible signal, in which
#: a detected onset is attributed to the ending rather than to whatever comes
#: next.
#:
#: The window is asymmetric because the two cases sit on opposite sides. An
#: ending that clicks is detected at the transition or, since onset detection
#: backtracks to the preceding energy minimum, shortly before it. Audio
#: resuming after a brief dropout is detected shortly after. Measured across
#: 2,921 silence transitions drawn from constructed stimuli, real stimulus
#: sets and the 60-track validation corpus, this window captures 97.5 per
#: cent of the endings in files whose onset count is demonstrably corrupted
#: and none of the transitions in files that are not. Widening the lower
#: bound to -40 ms adds one percentage point of the former and the first of
#: the latter, which is the wrong trade: telling someone their clean stimulus
#: is broken costs more than missing one ending in a file already flagged by
#: the others.
ABRUPT_ENDING_WINDOW_MS = (-30.0, 2.5)


def abrupt_endings(y: np.ndarray, fs: int, librosa,
                   onsets_s: Optional[np.ndarray] = None) -> dict:
    """Count endings that the onset detector fires on.

    :func:`truncation_clicks` asks what the waveform does, and answers it by
    the level at which the signal is cut. That is the right question for
    whether a click is audible, and the wrong one for whether the onset
    statistics can be trusted, because the two come apart. Fading an event
    over 5 ms drops the last audible sample far below the truncation floor,
    so no click is reported, while the transition is still fast relative to
    the analysis window and still produces an onset: in the stimuli that
    prompted this, the piano files at a 5 ms fade reported zero truncation
    clicks and still returned twice the true onset count.

    So this asks the question that matters directly. It finds every point
    where audible signal gives way to sustained digital silence, and counts
    those coinciding with a detected onset. An ending that is detected as an
    onset will inflate the event count and every interval statistic derived
    from it, whatever the waveform looks like.

    Reported alongside :func:`truncation_clicks`, not instead of it: the
    truncation count and step size say what is wrong with the file and how
    audible it is, this says whether it reaches the numbers. A clean bill
    needs both to be zero.

    Returns the count and the number of silence transitions examined. The
    count is a conservative lower bound on how many endings are reaching the
    statistics, for the reason given at :data:`ABRUPT_ENDING_WINDOW_MS`:
    where backtracking carries the onset far enough back, the ending is
    missed. Read it as evidence that the endings need fixing, not as an
    inventory of which ones. Pass ``onsets_s`` to reuse onsets already
    detected elsewhere.
    """
    y = np.asarray(y, dtype=float)
    empty = {"n": 0, "n_transitions": 0}
    gap = max(int(_TRUNCATION_GAP_MS / 1000.0 * fs), 1)
    if y.size < gap + 2:
        return empty

    quiet = np.abs(y) <= _DIGITAL_SILENCE
    csum = np.concatenate(([0], np.cumsum(quiet.astype(np.int64))))
    starts = np.arange(1, y.size - gap + 1)
    run = (csum[starts + gap] - csum[starts]) == gap
    # The transition is the last audible sample, not any sample inside silence.
    ends = np.nonzero((~quiet[: len(run)]) & run)[0]
    if ends.size == 0:
        return empty

    if onsets_s is None:
        try:
            onsets_s = librosa.onset.onset_detect(y=y, sr=fs, units="time",
                                                  backtrack=True)
        except Exception:
            return {"n": 0, "n_transitions": int(ends.size)}
    onsets_s = np.asarray(onsets_s, dtype=float)
    if onsets_s.size == 0:
        return {"n": 0, "n_transitions": int(ends.size)}

    lo, hi = (v / 1000.0 for v in ABRUPT_ENDING_WINDOW_MS)
    t_end = ends / float(fs)
    nearest = onsets_s[np.argmin(np.abs(onsets_s[None, :] - t_end[:, None]),
                                 axis=1)]
    offset = nearest - t_end
    return {"n": int(np.count_nonzero((offset >= lo) & (offset <= hi))),
            "n_transitions": int(ends.size)}


def timing_regularity(y: np.ndarray, fs: int, librosa) -> dict:
    """Inter-onset interval statistics: how evenly spaced the events are.

    Tempo says how fast events recur and the modulation peak says at what rate
    the envelope fluctuates. Neither says whether the recurrence is even, and
    two stimuli built to the same mean tempo, one isochronous and one jittered,
    can return the same value for both. These statistics separate them.

    ``ioi_cv`` is the coefficient of variation of the intervals, the
    conventional index of timing variability. ``npvi`` is the normalised
    pairwise variability index, the mean absolute difference between
    successive intervals as a percentage of their running mean; it responds to
    local unevenness and, unlike the coefficient of variation, is largely
    unaffected by a gradual change of tempo across the excerpt. Reporting both
    distinguishes a piece that is locally even but speeds up from one that is
    uneven throughout.

    Onsets are detected with the same call used for the attack-time
    distribution, so the two descriptions refer to the same events. Detection
    is frame-based, so intervals are quantised to the analysis hop and a
    perfectly isochronous sequence returns a small non-zero value rather than
    exactly zero: about 0.01 for the coefficient of variation and 2 for nPVI
    at the default settings. Read those as the floor of the measurement, not
    as detected irregularity.

    These statistics are only as good as the onsets they are built from. A
    spurious onset between two real ones splits one interval into two unequal
    parts and inflates both figures sharply: on a stimulus set whose events
    were each cut off rather than faded, the resulting click was detected as a
    second onset per event and an isochronous sequence returned a coefficient
    of variation of 0.52 instead of about 0.01. Check
    :func:`truncation_clicks` and :func:`abrupt_endings` before reading these
    numbers; when either reports a non-zero count, fix the stimulus rather
    than the statistic.

    Suggested by Kyurim Kang, who found that periodic and aperiodic stimuli
    matched for mean tempo were not separable by any descriptor then reported.
    """
    empty = {"ioi_median_s": None, "ioi_cv": None, "npvi": None, "onsets_s": None}
    try:
        onsets = librosa.onset.onset_detect(y=y, sr=fs, units="time",
                                            backtrack=True)
    except Exception:
        return empty
    d = np.diff(np.asarray(onsets, dtype=float))
    d = d[d > 0]
    if len(d) < 3:
        return dict(empty, onsets_s=np.asarray(onsets, dtype=float))
    mean = float(d.mean())
    if mean <= 0:
        return empty
    pairs = np.abs(d[:-1] - d[1:]) / ((d[:-1] + d[1:]) / 2.0)
    return {
        "ioi_median_s": float(np.median(d)),
        "ioi_cv": float(d.std(ddof=1) / mean),
        "npvi": float(100.0 * pairs.mean()),
        "onsets_s": np.asarray(onsets, dtype=float),
    }



def event_rate_per_min(ioi_median_s: Optional[float]) -> Optional[float]:
    """Events per minute, from the median inter-onset interval.

    Reported beside :data:`Result.tempo_bpm`, which estimates periodicity from
    the onset envelope, because the two answer different questions and come
    apart exactly where it matters. On material with one event per beat they
    agree. On jittered sequences the envelope estimate degrades badly while
    the interval median does not: across the aperiodic stimuli that prompted
    this, built with an inter-onset coefficient of variation near 0.12, the
    envelope estimate missed the constructed tempo by a median of 12.3 BPM and
    was withheld altogether for two of nine files, while the interval median
    recovered it to within 0.8 BPM for all nine.

    The converse holds on music, which is why this does not replace
    ``tempo_bpm``. Where a beat carries several events the interval median
    tracks the subdivision, not the beat: across the validation corpus this
    figure runs a median of 2.3 times the envelope tempo. Their ratio is
    therefore the useful reading. Near one, the events are the beat. Well
    above one, either the material subdivides or the onsets include something
    that is not an event, which is worth checking against
    :func:`abrupt_endings` before interpreting either number.
    """
    if not ioi_median_s or ioi_median_s <= 0:
        return None
    return 60.0 / float(ioi_median_s)


def modulation_peak(y: np.ndarray, fs: int) -> dict:
    """Dominant amplitude-modulation rate and how well defined that peak is.

    The rate alone does not say whether there is a peak worth reporting. A
    jittered stimulus spreads its envelope energy across neighbouring rates, so
    the argmax can land on a harmonic or on noise while still being returned as
    a single confident number. ``prominence_db`` is the peak height over the
    median of the analysis band, in decibels: near 0 dB when the envelope
    spectrum is flat, and tens of decibels when one rate dominates. The ratio
    itself spans several orders of magnitude between a metronome and a
    jittered sequence, which is why it is reported logarithmically.

    For scale: across the 60-track validation corpus the lowest prominence is
    about 15 dB, jittered click sequences built to a fixed mean tempo reach 10
    to 23 dB, and a signal with no envelope fluctuation at all sits near 0 dB.
    The peak frequency is reported whatever the prominence, since a low value
    is information about the stimulus rather than a reason to withhold the
    measurement; read the two together.

    Prominence was suggested by Kyurim Kang, who noted that the peak frequency
    by itself cannot express how regular the modulation is.
    """
    env = np.abs(sps.hilbert(y))
    # downsample envelope to ~200 Hz
    target_fs = 200
    if fs > target_fs:
        env = sps.resample_poly(env, target_fs, fs)
    else:
        target_fs = fs
    empty = {"peak_hz": None, "prominence_db": None}
    level = float(np.mean(env))
    depth = float(np.std(env)) / level if level > 0 else 0.0
    if depth < 1e-6:
        # A constant envelope has no modulation rate. Silence and DC reach the
        # spectrum as floating-point noise, whose argmax is an arbitrary bin
        # and was being returned as though it were a measurement.
        return empty
    env = env - level
    n = len(env)
    if n < target_fs:
        return empty
    spec = np.abs(np.fft.rfft(env))
    freqs = np.fft.rfftfreq(n, 1.0 / target_fs)
    mask = (freqs >= 0.5) & (freqs <= 20.0)
    if not mask.any():
        return empty
    band = spec[mask]
    band_f = freqs[mask]
    idx = int(np.argmax(band))
    if not np.isfinite(band[idx]) or band[idx] <= 0:
        # Silence and DC give an all-zero band, where argmax is the first bin.
        # Returning its frequency would report a modulation rate for a signal
        # that has no envelope fluctuation at all.
        return empty
    med = float(np.median(band))
    prom = (float(20.0 * np.log10(band[idx] / med))
            if med > 0 else None)
    return {"peak_hz": float(band_f[idx]), "prominence_db": prom}


def modulation_peak_hz(y: np.ndarray, fs: int) -> Optional[float]:
    """Dominant amplitude-modulation rate (Hz) in the 0.5-20 Hz range.

    Thin wrapper over :func:`modulation_peak`, kept because it is part of the
    published API. New code should prefer ``modulation_peak``, which also
    returns how well defined the peak is.
    """
    return modulation_peak(y, fs)["peak_hz"]


# ---------- Spectral features ----------

def spectral_centroid_hz(y: np.ndarray, fs: int, librosa) -> float:
    sc = librosa.feature.spectral_centroid(y=y, sr=fs)
    return float(np.mean(sc))


def spectral_flatness(y: np.ndarray, librosa) -> float:
    sf_ = librosa.feature.spectral_flatness(y=y)
    return float(np.mean(sf_))


def spectral_slope(y: np.ndarray, fs: int) -> dict:
    """Linear fit of log10(power) vs log10(frequency), 50 Hz – fs/2.
    Returns beta (slope), and the analysis band edges."""
    # Largest power of two that FITS the signal (floor, not ceil): rounding up
    # would make n exceed len(y) for clips shorter than 65536 samples (~1.4 s),
    # so y[:n] and np.hanning(n) would mismatch and raise. Benchmark tracks are
    # far longer than 65536 samples, so their window (and slope) is unchanged.
    n = 1 << int(np.floor(np.log2(min(len(y), 65536))))
    if n < 1024:
        return {"beta": None, "band_lo_hz": None, "band_hi_hz": None}
    seg = y[:n] * np.hanning(n)
    spec = np.abs(np.fft.rfft(seg)) ** 2
    freqs = np.fft.rfftfreq(n, 1.0 / fs)
    lo, hi = 50.0, fs / 2.0
    mask = (freqs >= lo) & (freqs < hi) & (spec > 0)
    if mask.sum() < 16:
        return {"beta": None, "band_lo_hz": lo, "band_hi_hz": hi}
    lf = np.log10(freqs[mask])
    lp = np.log10(spec[mask] + 1e-30)
    beta, _ = np.polyfit(lf, lp, 1)
    return {"beta": float(beta), "band_lo_hz": lo, "band_hi_hz": float(hi)}


# ---------- HNR (autocorrelation-based, à la Praat) ----------

def hnr_db(y: np.ndarray, fs: int,
           f0_min: float = 75.0, f0_max: float = 600.0,
           frame_ms: float = 40.0, hop_ms: float = 10.0) -> Optional[float]:
    frame = int(fs * frame_ms / 1000)
    hop = int(fs * hop_ms / 1000)
    if len(y) < frame:
        return None
    lag_min = max(1, int(fs / f0_max))
    lag_max = min(frame - 1, int(fs / f0_min))
    if lag_max <= lag_min:
        return None

    vals = []
    window = np.hanning(frame)
    for i in range(0, len(y) - frame, hop):
        seg = (y[i:i + frame] - np.mean(y[i:i + frame])) * window
        e0 = np.sum(seg * seg)
        if e0 <= 1e-10:
            continue
        # voicing gate: skip near-silent frames (–40 dB below max RMS)
        # (added below after collecting RMS)
        ac = np.correlate(seg, seg, mode="full")
        ac = ac[len(seg) - 1:]
        ac0 = ac[0]
        if ac0 <= 0:
            continue
        ac_norm = ac / ac0
        peak = np.max(ac_norm[lag_min:lag_max + 1])
        peak = float(np.clip(peak, 1e-6, 0.9999))
        hnr = 10.0 * np.log10(peak / (1.0 - peak))
        vals.append((hnr, np.sqrt(np.mean(seg * seg))))
    if not vals:
        return None
    rms_max = max(v[1] for v in vals)
    if rms_max <= 0:
        return None
    thresh = rms_max * 0.01  # -40 dB gate
    voiced = [v[0] for v in vals if v[1] >= thresh and v[0] > 0]
    if not voiced:
        return None
    return float(np.mean(voiced))


# ---------- Psychoacoustics (mosqito) ----------

def psychoacoustics(y: np.ndarray, fs: int, suppress_warnings: bool = False) -> dict:
    """Compute roughness (asper) and sharpness (acum) using mosqito.

    mosqito's metrics require 48 kHz, so any other sample rate is resampled
    internally. DEBUSSY emits a UserWarning to that effect (some mosqito builds
    additionally print their own notice to stdout, others stay silent — hence a
    library-owned warning here rather than depending on mosqito's output).
    ``suppress_warnings=True`` silences both: it skips the DEBUSSY warning and
    redirects any mosqito stdout into a throwaway buffer, so batch runs stay quiet.
    """
    out = {"roughness_asper": None, "sharpness_acum": None,
           "roughness_coverage_pct": None}

    if fs != 48000 and not suppress_warnings:
        warnings.warn(
            f"psychoacoustic metrics: {fs} Hz signal is resampled to 48 kHz by "
            f"mosqito for roughness/sharpness.",
            UserWarning, stacklevel=2,
        )

    def _quiet():
        return (contextlib.redirect_stdout(io.StringIO())
                if suppress_warnings else contextlib.nullcontext())

    try:
        from mosqito.sq_metrics import roughness_dw
        with _quiet():
            R, _, _, _ = roughness_dw(y, fs, overlap=0.5)
        R = np.asarray(R, dtype=float)
        finite = R[np.isfinite(R)]
        if not finite.size:
            raise ValueError("mosqito returned no finite roughness values")
        out["roughness_asper"] = float(np.mean(finite))
        # Temporal coverage: share of the duration whose instantaneous roughness
        # exceeds the roughness reference value (ROUGHNESS_REFERENCE_ASPER,
        # defined with the other screening values below — read here rather than
        # repeated, so re-pointing the constant moves the coverage figure with
        # it). The whole-file mean can stay below the reference value while
        # brief rough passages still cross it; coverage exposes that proportion.
        out["roughness_coverage_pct"] = float(
            np.mean(finite > ROUGHNESS_REFERENCE_ASPER) * 100.0)
    except Exception as e:
        out["_roughness_err"] = str(e)
    try:
        from mosqito.sq_metrics import sharpness_din_st
        with _quiet():
            S = sharpness_din_st(y, fs, weighting="din")
        # An all-NaN series (zero loudness, i.e. silence, makes DIN 45692
        # divide by zero) is undefined, not a value: NaN would slip past every
        # ``is None`` check downstream and fail the exemplar comparison.
        S = np.asarray(S, dtype=float)
        finite = S[np.isfinite(S)]
        if not finite.size:
            raise ValueError("mosqito returned no finite sharpness values "
                             "(zero loudness)")
        out["sharpness_acum"] = float(np.mean(finite))
    except Exception as e:
        out["_sharpness_err"] = str(e)
    # (Zwicker loudness was previously computed here but never surfaced in
    # Result — dropped to avoid the wasted per-probe runtime.)
    return out


# ---------- Pipeline ----------

@dataclass
class Result:
    file: str
    duration_s: float
    sample_rate: int
    laeq_dbfs_a: float
    dynamic_range_db: float
    attack_n_onsets: int
    attack_mean_ms: Optional[float]
    attack_median_ms: Optional[float]
    attack_sd_ms: Optional[float]
    roughness_asper: Optional[float]
    tempo_bpm: Optional[float]
    modulation_peak_hz: Optional[float]
    spectral_centroid_hz: float
    sharpness_acum: Optional[float]
    spectral_slope_beta: Optional[float]
    hnr_db: Optional[float]
    lyrics: str  # "yes" / "no" / "unknown"
    delivery: str
    spectral_flatness: float
    crest_factor_db: Optional[float] = None
    # Applicability of tempo_bpm, reported alongside it rather than hidden, so
    # a withheld tempo carries the evidence for withholding it.
    beat_agreement: Optional[float] = None
    onset_flux: Optional[float] = None
    modulation_peak_prominence_db: Optional[float] = None
    # Timing regularity: whether recurring events are evenly spaced.
    truncation_clicks: Optional[int] = None
    abrupt_endings: Optional[int] = None
    event_rate_per_min: Optional[float] = None
    truncation_max_step_db: Optional[float] = None
    ioi_median_s: Optional[float] = None
    ioi_cv: Optional[float] = None
    npvi: Optional[float] = None
    # --- Temporal coverage (exploratory; additive — does NOT alter the 12
    # headline parameters or the validation benchmark). Each reports the
    # PROPORTION of the stimulus that sits beyond a Tier-1 reference value, so a
    # long clip that is calm on average but has brief harsh passages no longer
    # passes silently. ---
    # % time roughness above ROUGHNESS_REFERENCE_ASPER
    roughness_coverage_pct: Optional[float] = None
    # share / count of onsets faster than ATTACK_REFERENCE_MS
    sharp_onset_pct: Optional[float] = None
    sharp_onset_count: int = 0
    # "full"  = whole file analysed (exact, used for every benchmark track)
    # "probe" = long file estimated from evenly spaced probes (coverage is a
    #           SAMPLE — rare events may be missed, so "clean" is never certified)
    # "truncated" = long file, only the first window analysed (no seeking)
    analysis_mode: str = "full"
    notes: str = ""

    def to_dict(self) -> dict:
        """Return every reporting parameter and metadata field as a plain dict."""
        return asdict(self)

    def to_json(self, *, indent: Optional[int] = 2) -> str:
        """Serialise the full Result to a JSON string.

        Round-trips through :meth:`to_dict`: ``json.loads(r.to_json())`` equals
        ``r.to_dict()``, and ``Result(**r.to_dict())`` reconstructs an equal
        Result. ``indent=None`` yields a compact single-line encoding.
        """
        return json.dumps(asdict(self), indent=indent, ensure_ascii=False)


# --- Long-file handling -------------------------------------------------------
# mosqito's roughness runs at ~1.7x real time and an 8 h file would not fit in
# memory, so files longer than MAX_ANALYZE_S are characterised from evenly
# spaced short probes spanning the whole recording rather than by a duration
# cap (long ambient/sleep pieces are legitimate stimuli). Short files — which
# includes every validation-benchmark track — are analysed in full, byte for
# byte as before, so the published parameter values are unchanged.
# Default kept just above the longest validation-benchmark track (45.1 s) so
# every benchmark track is still analysed in full (byte-identical reproduction),
# while any longer upload takes the bounded probe path. The psychoacoustic
# metrics (mosqito roughness/sharpness) run ~real-time on broadband audio, so a
# dense 45 s clip can take ~1 minute on a slow CPU. The interactive Space lowers
# this via DEBUSSY_MAX_ANALYZE_S so even short dense clips stay responsive; the
# library keeps the 50 s default for exact benchmark reproduction.
MAX_ANALYZE_S = float(os.environ.get("DEBUSSY_MAX_ANALYZE_S", "50.0"))
PROBE_S = 3.0             # length of each probe window (s)
PROBE_BUDGET_S = 18.0     # total audio analysed for long files (s)

# Per-field rounding used when aggregating probes (matches _result_from_signal).
_NDIG = {
    "laeq_dbfs_a": 2, "dynamic_range_db": 2, "crest_factor_db": 2,
    "attack_mean_ms": 2, "attack_median_ms": 2, "attack_sd_ms": 2,
    "roughness_asper": 3, "tempo_bpm": 1, "modulation_peak_hz": 3,
    "modulation_peak_prominence_db": 1, "truncation_max_step_db": 1,
    "event_rate_per_min": 1, "ioi_median_s": 4, "ioi_cv": 3, "npvi": 1,
    "beat_agreement": 3, "onset_flux": 2,
    "spectral_centroid_hz": 1, "sharpness_acum": 3, "spectral_slope_beta": 3,
    "hnr_db": 2, "spectral_flatness": 4,
}

# Samples at or above this magnitude count as pinned at digital full scale.
CLIP_LEVEL = 0.999
UNCALIBRATED_NOTE = "LAeq in dBFS-A (uncalibrated)"


def _clipping_note(n_clip: int, file: str, suppress_warnings: bool) -> str:
    """Warn (unless suppressed) about ``n_clip`` full-scale samples in
    ``file`` and return the note recorded on the Result, or "" if none."""
    if not n_clip:
        return ""
    if not suppress_warnings:
        warnings.warn(
            f"input appears to clip: {n_clip} sample(s) at digital full scale "
            f"(|amplitude| >= {CLIP_LEVEL}) in {file}; level and spectral "
            f"metrics may be distorted.",
            UserWarning, stacklevel=3,
        )
    return f"clipping: {n_clip} full-scale sample(s)"


def _result_from_signal(y: np.ndarray, fs: int, file: str, duration_s: float,
                        lyrics: str, delivery: str,
                        calibration_offset_db: float = 0.0,
                        extra_note: str = "", analysis_mode: str = "full",
                        suppress_warnings: bool = False,
                        whole_file_notes: bool = True) -> Result:
    """Compute a full Result from an in-memory mono signal.

    ``whole_file_notes=False`` is for probes: the calibration and clipping
    notes describe the whole file, so :func:`analyse` adds them once from the
    streamed file instead of warning and noting per probe."""
    import librosa  # lazy

    laeq = laeq_dbfs(y, fs) + calibration_offset_db
    drange = dynamic_range_db(y, fs)
    peak = float(np.max(np.abs(y))) if y.size else 0.0
    rms = float(np.sqrt(np.mean(y * y)) + 1e-20)
    crest_db = float(20.0 * np.log10(peak / rms)) if peak > 0 else None

    # Clip detection: samples at digital full scale mean the source clipped on
    # capture, which distorts every level and spectral metric. Warn once (unless
    # suppressed) and annotate the Result so downstream reports can flag it.
    clip_note = ""
    if whole_file_notes:
        n_clip = int(np.count_nonzero(np.abs(y) >= CLIP_LEVEL)) if y.size else 0
        clip_note = _clipping_note(n_clip, file, suppress_warnings)

    att = attack_times_ms(y, fs, librosa)
    agree = beat_agreement(y, fs, librosa)
    oflux = onset_flux(y, fs, librosa)
    bpm = tempo_bpm(y, fs, librosa, agreement=agree, flux=oflux)
    mod = modulation_peak(y, fs)
    timing = timing_regularity(y, fs, librosa)
    trunc = truncation_clicks(y, fs)
    abrupt = abrupt_endings(y, fs, librosa, onsets_s=timing.get('onsets_s'))
    sc = spectral_centroid_hz(y, fs, librosa)
    sl = spectral_slope(y, fs)
    flat = spectral_flatness(y, librosa)
    hnr = hnr_db(y, fs)
    psy = psychoacoustics(y, fs, suppress_warnings=suppress_warnings)

    notes = []
    if whole_file_notes and calibration_offset_db == 0.0:
        notes.append(UNCALIBRATED_NOTE)
    if clip_note:
        notes.append(clip_note)
    if abrupt["n"] and not trunc["n"]:
        notes.append(
            f"{abrupt['n']} of {abrupt['n_transitions']} ending(s) detected as "
            f"an onset: faded, but still fast enough to register, so onset "
            f"count and IOI statistics are inflated")
    if trunc["n"]:
        notes.append(
            f"{trunc['n']} truncation click(s), largest step "
            f"{trunc['max_step_db']:.0f} dB below peak: events cut rather than "
            f"faded. Each is detected as an onset, so onset count and "
            f"IOI statistics are inflated")
    for k in ("_roughness_err", "_sharpness_err"):
        if psy.get(k):
            notes.append(f"{k.strip('_')}: {psy[k]}")
    # The withholding rule still runs on short clips, but on 3 s of pink noise
    # it passed and reported 129 BPM. Say so next to the number, since a CSV
    # column cannot. Probes get their tempo from longer windows (_probe_tempo).
    if (whole_file_notes and bpm is not None
            and duration_s < TEMPO_TEST_MIN_DURATION_S):
        notes.append(_short_tempo_note(duration_s))
    if extra_note:
        notes.append(extra_note)

    return Result(
        file=file,
        duration_s=duration_s,
        sample_rate=int(fs),
        laeq_dbfs_a=round(laeq, 2),
        dynamic_range_db=round(drange, 2),
        attack_n_onsets=att["n_onsets"],
        attack_mean_ms=round(att["mean_ms"], 2) if att["mean_ms"] is not None else None,
        attack_median_ms=round(att["median_ms"], 2) if att["median_ms"] is not None else None,
        attack_sd_ms=round(att["sd_ms"], 2) if att["sd_ms"] is not None else None,
        roughness_asper=round(psy["roughness_asper"], 3) if psy["roughness_asper"] is not None else None,
        tempo_bpm=round(bpm, 1) if bpm is not None else None,
        beat_agreement=round(agree, 3) if agree is not None else None,
        onset_flux=round(oflux, 2) if oflux is not None else None,
        modulation_peak_prominence_db=(round(mod['prominence_db'], 1)
                                       if mod['prominence_db'] is not None else None),
        truncation_clicks=trunc['n'],
        abrupt_endings=abrupt['n'],
        event_rate_per_min=(round(_er, 1)
                            if (_er := event_rate_per_min(timing['ioi_median_s']))
                            is not None else None),
        truncation_max_step_db=(round(trunc['max_step_db'], 1)
                                if trunc['max_step_db'] is not None else None),
        ioi_median_s=(round(timing['ioi_median_s'], 4)
                      if timing['ioi_median_s'] is not None else None),
        ioi_cv=round(timing['ioi_cv'], 3) if timing['ioi_cv'] is not None else None,
        npvi=round(timing['npvi'], 1) if timing['npvi'] is not None else None,
        modulation_peak_hz=(round(mod['peak_hz'], 3)
                            if mod['peak_hz'] is not None else None),
        spectral_centroid_hz=round(sc, 1),
        sharpness_acum=round(psy["sharpness_acum"], 3) if psy["sharpness_acum"] is not None else None,
        spectral_slope_beta=round(sl["beta"], 3) if sl["beta"] is not None else None,
        hnr_db=round(hnr, 2) if hnr is not None else None,
        lyrics=lyrics,
        delivery=delivery,
        spectral_flatness=round(flat, 4),
        crest_factor_db=round(crest_db, 2) if crest_db is not None else None,
        roughness_coverage_pct=(round(psy["roughness_coverage_pct"], 1)
                                if psy.get("roughness_coverage_pct") is not None else None),
        sharp_onset_pct=(round(att["frac_below_reference_ms"], 1)
                         if att.get("frac_below_reference_ms") is not None else None),
        sharp_onset_count=int(att.get("n_below_reference_ms", 0) or 0),
        analysis_mode=analysis_mode,
        notes="; ".join(notes),
    )


def _stream_level_metrics(path: str, calibration_offset_db: float = 0.0,
                          win_ms: float = 50.0) -> dict:
    """Whole-file LAeq (A-weighted energy), dynamic range (p95-p5 of short-term
    RMS), crest factor and full-scale sample count, computed by streaming the
    file in blocks. These are cheap O(n) operations, so for long files they are
    computed exactly over the WHOLE recording rather than estimated from probes
    — unlike the dynamic range, in particular, a few short probes cannot capture
    the true quiet-to-loud span of a long piece."""
    import scipy.signal as sps
    info = sf.info(path)
    fs = int(info.samplerate)
    win = max(1, int(fs * win_ms / 1000))
    sos = a_weighting_filter(fs)
    zi = sps.sosfilt_zi(sos) * 0.0

    sum_sq_a = 0.0      # A-weighted energy → LAeq
    n_a = 0
    sum_sq = 0.0        # broadband energy → global RMS for crest
    n_tot = 0
    peak = 0.0
    n_clip = 0          # samples at digital full scale, anywhere in the file
    st_db = []          # short-term RMS levels (dB) → dynamic range
    carry = np.empty(0, dtype=np.float64)

    for block in sf.blocks(path, blocksize=fs * 30, dtype="float64",
                           always_2d=False):
        if block.ndim > 1:
            block = np.mean(block, axis=1)
        block = np.asarray(block, dtype=np.float64)
        if block.size:
            peak = max(peak, float(np.max(np.abs(block))))
            n_clip += int(np.count_nonzero(np.abs(block) >= CLIP_LEVEL))
        sum_sq += float(np.sum(block * block)); n_tot += block.size
        ya, zi = sps.sosfilt(sos, block, zi=zi)
        sum_sq_a += float(np.sum(ya * ya)); n_a += ya.size
        buf = np.concatenate([carry, block])
        nwin = len(buf) // win
        if nwin:
            frames = buf[:nwin * win].reshape(nwin, win)
            rms = np.sqrt(np.mean(frames * frames, axis=1) + 1e-20)
            st_db.append(20.0 * np.log10(rms + 1e-20))
            carry = buf[nwin * win:]
        else:
            carry = buf

    laeq = 10.0 * np.log10(sum_sq_a / max(n_a, 1) + 1e-20) + calibration_offset_db
    rms_tot = np.sqrt(sum_sq / max(n_tot, 1) + 1e-20)
    crest = float(20.0 * np.log10(peak / rms_tot)) if peak > 0 else None
    if st_db:
        dr = _dynamic_range_from_levels(np.concatenate(st_db))
    else:
        dr = 0.0
    return {"laeq_dbfs_a": round(float(laeq), 2),
            "dynamic_range_db": round(dr, 2),
            "crest_factor_db": round(crest, 2) if crest is not None else None,
            "n_clip": n_clip}


def _pool_tempo(windows: list) -> dict:
    """Pool ``(agreement, flux, tempo)`` triples from the tempo windows of one
    file. The statistics are the median across windows, and the withholding
    rule of :func:`tempo_bpm` is applied to those pooled values, so a Result
    never reports a tempo next to statistics that would have withheld it. The
    tempo itself is the median over the windows that reported one."""
    from statistics import median

    def med(i, field):
        vals = [w[i] for w in windows if w[i] is not None]
        return round(float(median(vals)), _NDIG[field]) if vals else None

    agree = med(0, "beat_agreement")
    flux = med(1, "onset_flux")
    bpm = med(2, "tempo_bpm")
    if agree is not None and agree < BEAT_AGREEMENT_REFERENCE:
        bpm = None
    if flux is not None and flux < ONSET_FLUX_REFERENCE:
        bpm = None
    return {"beat_agreement": agree, "onset_flux": flux, "tempo_bpm": bpm}


def _probe_tempo(path: str, total: int, fs: int, n_windows: int) -> dict:
    """Tempo and its applicability statistics for a long file, from evenly
    spaced windows of :data:`TEMPO_TEST_MIN_DURATION_S`.

    The 3 s probes are too short for the applicability test: with so few beats
    the committee members have little to disagree about, and white noise that
    is withheld when analysed whole passes on most of its probes. Beat tracking
    is cheap next to the psychoacoustic metrics, so the windows can be as long
    as the shortest excerpt the test was validated on.
    """
    import librosa  # lazy

    frames = int(TEMPO_TEST_MIN_DURATION_S * fs)
    span = total - frames
    starts = ([0] if span <= 0
              else [int(round(span * i / (n_windows - 1)))
                    for i in range(n_windows)])
    windows = []
    for s in starts:
        try:
            blk, _ = sf.read(path, start=s, stop=min(s + frames, total),
                             always_2d=False)
        except Exception:
            continue
        if blk.ndim > 1:
            blk = np.mean(blk, axis=1)
        blk = blk.astype(np.float64)
        agree = beat_agreement(blk, fs, librosa)
        flux = onset_flux(blk, fs, librosa)
        windows.append((agree, flux, tempo_bpm(blk, fs, librosa,
                                               agreement=agree, flux=flux)))
    return _pool_tempo(windows)


def _aggregate_probes(results: list, file: str, duration_s: float, fs: int,
                      lyrics: str, delivery: str, note: str,
                      level_override: dict, tempo_override: dict) -> Result:
    """Pool per-probe Results: the expensive psychoacoustic / spectral metrics
    are the median across probes; level metrics are overridden with the exact
    whole-file streamed values, and tempo with the values from longer tempo
    windows; onset count is summed; coverage is pooled but NEVER used to
    certify "clean" (see tier1_items).

    Truncation clicks and abrupt endings are counts of defects, so they are
    summed like the onset count, and the largest step is the largest across
    probes. A median would report a file as clean whenever the defects fall in
    fewer than half the probes, and could land between two counts."""
    from statistics import median

    def med(field):
        vals = [getattr(r, field) for r in results if getattr(r, field) is not None]
        return round(float(median(vals)), _NDIG.get(field, 3)) if vals else None

    def avg(field):
        vals = [getattr(r, field) for r in results if getattr(r, field) is not None]
        return round(float(sum(vals) / len(vals)), 1) if vals else None

    def total(field):
        vals = [getattr(r, field) for r in results if getattr(r, field) is not None]
        return int(sum(vals)) if vals else None

    def largest(field):
        vals = [getattr(r, field) for r in results if getattr(r, field) is not None]
        return max(vals) if vals else None

    return Result(
        file=file,
        duration_s=duration_s,
        sample_rate=int(fs),
        laeq_dbfs_a=level_override.get("laeq_dbfs_a"),
        dynamic_range_db=level_override.get("dynamic_range_db"),
        attack_n_onsets=sum((getattr(r, "attack_n_onsets", 0) or 0) for r in results),
        attack_mean_ms=med("attack_mean_ms"),
        attack_median_ms=med("attack_median_ms"),
        attack_sd_ms=med("attack_sd_ms"),
        roughness_asper=med("roughness_asper"),
        tempo_bpm=tempo_override["tempo_bpm"],
        beat_agreement=tempo_override["beat_agreement"],
        onset_flux=tempo_override["onset_flux"],
        modulation_peak_prominence_db=med("modulation_peak_prominence_db"),
        truncation_clicks=total("truncation_clicks"),
        abrupt_endings=total("abrupt_endings"),
        event_rate_per_min=med("event_rate_per_min"),
        truncation_max_step_db=largest("truncation_max_step_db"),
        ioi_median_s=med("ioi_median_s"),
        ioi_cv=med("ioi_cv"),
        npvi=med("npvi"),
        modulation_peak_hz=med("modulation_peak_hz"),
        spectral_centroid_hz=med("spectral_centroid_hz") or 0.0,
        sharpness_acum=med("sharpness_acum"),
        spectral_slope_beta=med("spectral_slope_beta"),
        hnr_db=med("hnr_db"),
        lyrics=lyrics,
        delivery=delivery,
        spectral_flatness=med("spectral_flatness") or 0.0,
        crest_factor_db=level_override.get("crest_factor_db"),
        roughness_coverage_pct=avg("roughness_coverage_pct"),
        sharp_onset_pct=avg("sharp_onset_pct"),
        sharp_onset_count=sum((getattr(r, "sharp_onset_count", 0) or 0) for r in results),
        analysis_mode="probe",
        notes=note,
    )


def analyse(path: str, lyrics: str = "unknown", delivery: str = "unknown",
            calibration_offset_db: float = 0.0,
            suppress_warnings: bool = False) -> Result:
    info = sf.info(path)
    fs = int(info.samplerate)
    total = int(info.frames)
    dur = float(total) / float(fs) if fs else 0.0

    # Short files (incl. every benchmark track): analyse in full, unchanged.
    if dur <= MAX_ANALYZE_S:
        y, fs2 = sf.read(path, always_2d=False)
        if y.ndim > 1:
            y = np.mean(y, axis=1)
        if len(y) == 0:
            # Otherwise scipy's A-weighting filter fails with a reshape error
            # that does not mention the file.
            raise ValueError(f"{os.path.basename(path)}: file contains no "
                             f"audio samples, nothing to analyse")
        y = y.astype(np.float64)
        return _result_from_signal(y, fs2, os.path.basename(path),
                                   round(len(y) / fs2, 3),
                                   lyrics, delivery, calibration_offset_db,
                                   suppress_warnings=suppress_warnings)

    # Long files: evenly spaced short probes spanning the whole recording.
    probe_frames = int(PROBE_S * fs)
    n_probes = max(4, int(PROBE_BUDGET_S / PROBE_S))
    span = total - probe_frames
    starts = ([0] if span <= 0
              else [int(round(span * i / (n_probes - 1))) for i in range(n_probes)])

    probes = []
    for s in starts:
        try:
            blk, _ = sf.read(path, start=s, stop=min(s + probe_frames, total),
                             always_2d=False)
        except Exception:
            continue
        if blk.ndim > 1:
            blk = np.mean(blk, axis=1)
        if len(blk) >= int(0.5 * fs):
            probes.append(blk.astype(np.float64))

    if not probes:
        # Seeking unsupported for this format: fall back to the first window.
        y, fs2 = sf.read(path, start=0, stop=min(int(MAX_ANALYZE_S * fs), total),
                         always_2d=False)
        if y.ndim > 1:
            y = np.mean(y, axis=1)
        y = y.astype(np.float64)
        note = (f"truncated: first {len(y) / fs2:.0f}s of {dur:.0f}s "
                f"(format does not support seeking for probe-based analysis)")
        return _result_from_signal(y, fs2, os.path.basename(path), round(dur, 3),
                                   lyrics, delivery, calibration_offset_db,
                                   extra_note=note, analysis_mode="truncated",
                                   suppress_warnings=suppress_warnings)

    results = [_result_from_signal(p, fs, "probe", round(len(p) / fs, 3),
                                   lyrics, delivery, calibration_offset_db,
                                   suppress_warnings=suppress_warnings,
                                   whole_file_notes=False)
               for p in probes]
    # Level metrics (esp. dynamic range) cannot be recovered from short probes,
    # so compute them exactly over the whole file by streaming. Clipping is
    # counted in the same pass, so it is found wherever it falls, not only
    # inside a probe, and warned about once for the file rather than per probe.
    level = _stream_level_metrics(path, calibration_offset_db)
    # The tempo applicability test is not valid on 3 s probes, so tempo comes
    # from windows as long as the shortest excerpt it was validated on.
    tempo = _probe_tempo(path, total, fs, n_probes)
    notes = []
    if calibration_offset_db == 0.0:
        notes.append(UNCALIBRATED_NOTE)
    clip_note = _clipping_note(level["n_clip"], os.path.basename(path),
                               suppress_warnings)
    if clip_note:
        notes.append(clip_note)
    analysed_s = int(len(results) * PROBE_S)
    pct = 100.0 * analysed_s / dur if dur else 0.0
    notes.append(
        f"probe-based: {len(results)}x{PROBE_S:.0f}s probes (~{analysed_s}s, "
        f"{pct:.1f}% of {dur:.0f}s); level metrics exact (whole-file stream), "
        f"psychoacoustic/spectral = median across probes, tempo from "
        f"{n_probes}x{TEMPO_TEST_MIN_DURATION_S:.0f}s windows; coverage is a "
        f"sample so 'clean' is NOT certified")
    return _aggregate_probes(results, os.path.basename(path), round(dur, 3),
                             fs, lyrics, delivery, "; ".join(notes), level,
                             tempo)


def print_report(r: Result) -> None:
    rows = [
        ("File",                            r.file),
        ("Duration (s)",                    r.duration_s),
        ("Sample rate (Hz)",                r.sample_rate),
        ("",                                ""),
        ("1. LAeq (dBFS-A)",                r.laeq_dbfs_a),
        ("   Dynamic range (dB, p95-p5)",   r.dynamic_range_db),
        ("2. Attack time mean (ms)",        r.attack_mean_ms),
        ("   Attack time median (ms)",      r.attack_median_ms),
        ("   Attack time SD (ms)",          r.attack_sd_ms),
        ("   Onsets detected",              r.attack_n_onsets),
        ("3. Roughness (asper)",            r.roughness_asper),
        ("4. Tempo (BPM)",                  r.tempo_bpm),
        ("   Beat agreement",               r.beat_agreement),
        ("   Onset flux",                   r.onset_flux),
        ("   Modulation peak prominence dB", r.modulation_peak_prominence_db),
        ("   Truncation clicks",            r.truncation_clicks),
        ("   Abrupt endings",               r.abrupt_endings),
        ("   Event rate (per min)",         r.event_rate_per_min),
        ("   IOI median (s)",               r.ioi_median_s),
        ("   IOI CV",                       r.ioi_cv),
        ("   nPVI",                         r.npvi),
        ("   Modulation peak (Hz)",         r.modulation_peak_hz),
        ("5. Spectral centroid (Hz)",       r.spectral_centroid_hz),
        ("6. Sharpness (acum)",             r.sharpness_acum),
        ("7. Spectral slope β",             r.spectral_slope_beta),
        ("8. HNR (dB)",                     r.hnr_db),
        ("9. Lyrics presence",              r.lyrics),
        ("10. Delivery method",             r.delivery),
        ("11. Spectral flatness",           r.spectral_flatness),
    ]
    width = max(len(k) for k, _ in rows)
    for k, v in rows:
        if k == "":
            print()
            continue
        print(f"  {k.ljust(width)} : {v}")
    if r.notes:
        print(f"\n  notes: {r.notes}")


def write_csv(results: list[Result], csv_path: str) -> None:
    fields = list(asdict(results[0]).keys())
    new_file = not os.path.exists(csv_path) or os.path.getsize(csv_path) == 0
    # Result has gained fields between releases, and DictWriter writes by
    # position under whatever header the file already has. Appending to a
    # report started with an older version would shift every value after the
    # first missing column, silently, so refuse before writing anything.
    if not new_file:
        with open(csv_path, newline="", encoding="utf-8") as f:
            header = next(csv.reader(f), [])
        if header != fields:
            missing = [k for k in fields if k not in header]
            extra = [k for k in header if k not in fields]
            if missing or extra:
                diff = (f"missing: {', '.join(missing) or 'none'}; "
                        f"unexpected: {', '.join(extra) or 'none'}")
            else:
                diff = "same fields, different order"
            raise ValueError(
                f"{csv_path}: existing header does not match the Result fields "
                f"of this version ({diff}). Write to a new file instead of "
                f"appending.")
    with open(csv_path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        if new_file:
            w.writeheader()
        for r in results:
            w.writerow(asdict(r))


# ---------- Public API alias (matches handoff doc / Gradio app) ----------

def analyze_audio(audio_file: str,
                  delivery_method: str = "unknown",
                  lyrics_presence: Optional[str] = None,
                  calibration_offset_db: float = 0.0,
                  suppress_warnings: bool = False) -> Result:
    """Canonical entry point for programmatic use.

    Parameters
    ----------
    audio_file:
        Path to a WAV/FLAC/OGG file readable by ``soundfile``.
    delivery_method:
        Free-text delivery descriptor recorded on the Result.
    lyrics_presence:
        ``'yes'``, ``'no'``, ``None`` or ``'unknown'`` (anything else → ``'unknown'``).
    calibration_offset_db:
        dB offset added to LAeq for SPL calibration (default 0 → dBFS-A).
    suppress_warnings:
        When ``True``, silence the 48 kHz resample notice and the full-scale
        clipping warning — useful for quiet batch runs.
    """
    lyrics = lyrics_presence if lyrics_presence in ("yes", "no") else "unknown"
    return analyse(audio_file, lyrics=lyrics,
                   delivery=delivery_method or "unknown",
                   calibration_offset_db=calibration_offset_db,
                   suppress_warnings=suppress_warnings)


# ---------- Three-tier framework (paper Sections 3-4) ----------
#
# Tier 1 — Universal Design Check (hard pass/fail or info-only)
# Tier 2 — Directional Guidelines (in-range vs out-of-range, optimize per person)
# Tier 3 — Exploratory / Report Only (no threshold yet)

def _fmt(v, n=3):
    if v is None:
        return "—"
    if isinstance(v, float):
        if abs(v) < 0.01:
            return f"{v:.4f}"
        if abs(v) < 100:
            return f"{v:.{n}g}"
        return f"{v:.1f}"
    return str(v)


def _minus(v) -> str:
    """Format a negative number with a typographic minus (U+2212), for prose."""
    return _fmt(v).replace("-", "−")


_SEVERITY = {"PASS": 0, "CAUTION": 1, "FAIL": 2}


def _worst_status(*statuses):
    """Most severe of the given statuses (FAIL > CAUTION > PASS); None if none
    are gradeable. Used so coverage can only make a verdict more conservative."""
    cand = [s for s in statuses if s in _SEVERITY]
    return max(cand, key=lambda s: _SEVERITY[s]) if cand else None


# ---------- Screening values ----------
#
# IMPORTANT — what these numbers are, and what they are not.
#
# The companion review labels every numeric value it quotes as a *reference
# value* or *exemplar* drawn from the cited studies, explicitly NOT as an
# evidence-derived threshold: what the literature supports is the direction of
# each principle, not its cut-point. Attack time, for instance, has never been
# manipulated parametrically alongside autonomic measurement, so "50 ms" is an
# onset duration that appears in the alarm-design literature, not a validated
# criterion.
#
# DEBUSSY still has to answer a yes/no question — "is this stimulus admissible
# for my protocol?" — so it adopts those reference values as the defaults of
# its own screening rubric. That is a tool-level design decision, not a claim
# inherited from the review, and the distinction matters: a FAIL here means
# "outside the range the cited literature reports", never "shown to raise
# autonomic arousal".
#
# They are named constants rather than inline literals so that a protocol
# needing different limits can state its own, and so that a future revision of
# the review changes one line each.

#: Roughness reference value (asper). Near or below this figure in the cited
#: literature; the amygdala selectivity is for the 30–150 Hz amplitude-
#: modulation band, and this whole-file aggregate is a proxy for it.
ROUGHNESS_REFERENCE_ASPER = 0.3

#: Share-of-duration bands above the roughness reference value. Provisional
#: screening heuristics of DEBUSSY's own — the review reports no coverage
#: figure at all.
ROUGHNESS_COVERAGE_CAUTION_PCT = 2.0
ROUGHNESS_COVERAGE_FAIL_PCT = 10.0

#: Onset duration reference value (ms), from the alarm-design literature.
ATTACK_REFERENCE_MS = 50.0

#: A sharp-onset pattern is annotated only when it is both substantial and
#: non-incidental. It downgrades PASS→CAUTION and never fails on its own:
#: envelope rise time ignores absolute level, so it describes onset shape
#: rather than measuring startle.
SHARP_ONSET_SHARE_PCT = 25.0
SHARP_ONSET_MIN_COUNT = 5

#: Tempo exemplar range (BPM). The review holds tempo in Tier 2 precisely
#: because this range is a starting point to be matched to the individual's
#: resting heart rate, so IN_RANGE here means "at the population default",
#: not "correct for this listener".
TEMPO_EXEMPLAR_BPM = (60.0, 80.0)

#: Sharpness exemplar upper bound (acum) — quoted as provisional in the review.
SHARPNESS_EXEMPLAR_ACUM = 1.5

#: Spectral slope β preferred band (pink-to-brown). DEBUSSY's own default; the
#: review treats β as an interior optimum set to listener tolerance.
SPECTRAL_SLOPE_PREFERRED_BETA = (-2.0, -1.0)

#: Above this β the spectrum is white-like enough to call out specifically.
SPECTRAL_SLOPE_WHITE_BETA = -0.5


def _check_tier(expected: int, *keys: str) -> None:
    """Guard against the graders drifting from the evidence table.

    Each grader below declares which parameters it renders. If a revision of
    the companion review moves one across tiers, editing the score in `_tiers`
    is enough to make this fail loudly here rather than silently emit a
    parameter under a tier it no longer belongs to.
    """
    for key in keys:
        actual = _tiers.parameter(key).tier
        if actual != expected:
            raise RuntimeError(
                f"{key!r} is Tier {actual} in the evidence table but is rendered "
                f"by tier{expected}_items(). Move its block to tier{actual}_items()."
            )


def tier1_items(r: Result) -> list[dict]:
    """Tier 1 — parameters supporting a fixed design constraint.

    Graded against DEBUSSY's screening rubric (see the constants above), whose
    defaults are the reference values reported in the companion review.
    """
    _check_tier(1, "roughness", "onset_dynamics", "event_structure", "predictability")
    items = []

    # Roughness — coverage informs the verdict but only in the SAFE direction:
    # the status is the more severe of (a) the whole-file check against the
    # reference value and (b) the proportion of time above it. So a high mean
    # still fails even if coverage looks low, and a low mean is downgraded when
    # rough passages recur. On long files coverage is sampled (probes), so a
    # "clean" reading is never certified.
    ref = ROUGHNESS_REFERENCE_ASPER
    target = (f"mean < {_fmt(ref)}, "
              f"≤ {_fmt(ROUGHNESS_COVERAGE_CAUTION_PCT)}% time > {_fmt(ref)}")
    v = r.roughness_asper
    cov = r.roughness_coverage_pct
    probe = (r.analysis_mode != "full")
    if v is None and cov is None:
        items.append({"parameter": "Roughness", "value": "—", "unit": "asper",
                      "target": target, "status": "N/A",
                      "note": "Roughness unavailable"})
    else:
        base = None if v is None else ("PASS" if v < ref else "FAIL")
        if cov is None:
            cov_status, cov_note = None, "no coverage time series"
        elif cov <= ROUGHNESS_COVERAGE_CAUTION_PCT:
            cov_status, cov_note = "PASS", f"{_fmt(cov)}% of time above {_fmt(ref)} asper"
        elif cov <= ROUGHNESS_COVERAGE_FAIL_PCT:
            cov_status, cov_note = "CAUTION", f"intermittent — {_fmt(cov)}% of time above {_fmt(ref)} asper"
        else:
            cov_status, cov_note = "FAIL", f"frequent — {_fmt(cov)}% of time above {_fmt(ref)} asper"
        status = _worst_status(base, cov_status)
        # A sample cannot prove the absence of brief rough events.
        if probe and status == "PASS":
            status, cov_note = "CAUTION", cov_note + " (sampled — clean not certified)"
        items.append({"parameter": "Roughness", "value": _fmt(v), "unit": "asper",
                      "target": target,
                      "status": status or "N/A", "note": cov_note})

    # Attack time — the verdict is a whole-file median check against the
    # reference value. The share/count of sharp onsets is reported and can
    # raise a CAUTION, but is NOT a hard fail: librosa onset + 10-90% rise is
    # an envelope descriptor, not a validated startle metric (it ignores
    # absolute level), and a couple of incidental transients should not condemn
    # a long, quiet piece.
    ref = ATTACK_REFERENCE_MS
    target = f"median > {_fmt(ref)}"
    v = r.attack_median_ms
    sp = r.sharp_onset_pct
    nsharp = r.sharp_onset_count or 0
    if v is None and sp is None:
        items.append({"parameter": "Attack time (median)", "value": "—", "unit": "ms",
                      "target": target, "status": "N/A",
                      "note": "Too few onsets detected"})
    else:
        if v is None:
            status, note = "N/A", "median undefined"
        else:
            status = "PASS" if v > ref else "FAIL"
            note = f"median {_fmt(v)} ms"
        # Sharp-onset annotation can only downgrade PASS→CAUTION, and only when
        # the pattern is both substantial (share) and non-incidental (count).
        if (status == "PASS" and sp is not None
                and sp > SHARP_ONSET_SHARE_PCT and nsharp >= SHARP_ONSET_MIN_COUNT):
            status = "CAUTION"
        if sp is not None:
            note += f"; {_fmt(sp)}% of onsets < {_fmt(ref)} ms (n={nsharp})"
        items.append({"parameter": "Attack time (median)", "value": _fmt(v), "unit": "ms",
                      "target": target, "status": status, "note": note})

    # Event structure — informational (dynamic range + crest factor)
    dr = r.dynamic_range_db
    cf = r.crest_factor_db
    ev_val = f"DR {_fmt(dr)} dB / crest {_fmt(cf)} dB"
    items.append({"parameter": "Event structure", "value": ev_val, "unit": "",
                  "target": "lower = calmer", "status": "INFO",
                  "note": "Dynamic range + crest factor (event-free preferred)"})

    # Predictability — not auto-detectable
    items.append({"parameter": "Predictability", "value": "—", "unit": "",
                  "target": "—", "status": "MANUAL",
                  "note": "Structural property — manual assessment required"})
    return items


def tier2_items(r: Result) -> list[dict]:
    """Tier 2 — parameters with an established direction but an individual optimum.

    Reported in-range vs out-of-range against the exemplar values, never passed
    or failed: the review's whole reason for holding a parameter here is that
    the value has to be chosen per listener.
    """
    _check_tier(2, "tempo", "sharpness", "pitch", "spectral_slope", "complexity")
    items = []

    # Tempo — exemplar range, to be matched to individual resting heart rate
    lo, hi = TEMPO_EXEMPLAR_BPM
    v = r.tempo_bpm
    if v is None:
        items.append({"parameter": "Tempo", "value": "—", "unit": "BPM",
                      "status": "N/A",
                      "guidance": "Tempo not detected"})
    elif lo <= v <= hi:
        items.append({"parameter": "Tempo", "value": _fmt(v), "unit": "BPM",
                      "status": "IN_RANGE",
                      "guidance": f"Within the exemplar range ({_fmt(lo)}–{_fmt(hi)} BPM) — "
                                  f"adapt toward the listener's resting heart rate"})
    else:
        items.append({"parameter": "Tempo", "value": _fmt(v), "unit": "BPM",
                      "status": "OUT_OF_RANGE",
                      "guidance": "Outside the exemplar range — personalization recommended"})

    # Sharpness — provisional exemplar upper bound
    ref = SHARPNESS_EXEMPLAR_ACUM
    v = r.sharpness_acum
    if v is None:
        items.append({"parameter": "Sharpness", "value": "—", "unit": "acum",
                      "status": "N/A",
                      "guidance": "Sharpness not computed"})
    elif v < ref:
        items.append({"parameter": "Sharpness", "value": _fmt(v), "unit": "acum",
                      "status": "IN_RANGE",
                      "guidance": f"Below the provisional exemplar (< {_fmt(ref)} acum)"})
    else:
        items.append({"parameter": "Sharpness", "value": _fmt(v), "unit": "acum",
                      "status": "OUT_OF_RANGE",
                      "guidance": "Above the provisional exemplar — consider reducing "
                                  "high-frequency energy"})

    # Spectral centroid — directional only, no absolute threshold
    v = r.spectral_centroid_hz
    items.append({"parameter": "Spectral centroid", "value": _fmt(v), "unit": "Hz",
                  "status": "DIRECTIONAL",
                  "guidance": "Lower values associated with calmer perception (no absolute threshold)"})

    # Spectral slope β — preferred pink-to-brown band
    lo, hi = SPECTRAL_SLOPE_PREFERRED_BETA
    v = r.spectral_slope_beta
    if v is None:
        items.append({"parameter": "Spectral slope β", "value": "—", "unit": "",
                      "status": "N/A",
                      "guidance": "Slope not computed"})
    elif lo <= v <= hi:
        items.append({"parameter": "Spectral slope β", "value": _fmt(v), "unit": "",
                      "status": "IN_RANGE",
                      "guidance": f"Within preferred pink-to-brown range "
                                  f"({_minus(lo)} to {_minus(hi)})"})
    elif v > SPECTRAL_SLOPE_WHITE_BETA:
        items.append({"parameter": "Spectral slope β", "value": _fmt(v), "unit": "",
                      "status": "OUT_OF_RANGE",
                      "guidance": "White-like spectrum — consider steeper roll-off"})
    else:
        items.append({"parameter": "Spectral slope β", "value": _fmt(v), "unit": "",
                      "status": "OUT_OF_RANGE",
                      "guidance": f"Outside preferred {_minus(lo)} to {_minus(hi)} range"})

    # Complexity — not auto-detectable
    items.append({"parameter": "Complexity", "value": "—", "unit": "",
                  "status": "MANUAL",
                  "guidance": "Composite property — manual assessment required"})

    return items


def tier3_items(r: Result) -> list[dict]:
    """Tier 3 — exploratory adjuncts, reported without a design target."""
    _check_tier(3, "harmonicity", "familiarity", "semantic_content")
    items = []

    # HNR — no universal threshold
    v = r.hnr_db
    items.append({
        "parameter": "Harmonicity / HNR",
        "value": _fmt(v),
        "unit": "dB",
        "interpretation": ("Higher = more tonal" if v is not None else "—"),
        "note": "No universal threshold — large cross-cultural variation (Lahdelma & Eerola, 2022)",
    })

    # Familiarity — listener-dependent
    items.append({
        "parameter": "Familiarity",
        "value": "—",
        "unit": "",
        "interpretation": "Listener-dependent",
        "note": "Cannot be assessed from audio signal alone",
    })

    # Semantic content (lyrics) — caller-supplied. Moved here from Tier 2 by
    # the score audit: no study manipulates lyric presence with an autonomic
    # outcome, so the basis is design convention plus corpus description. It
    # remains reporting-guideline item 9 regardless of its tier.
    items.append({
        "parameter": "Semantic content (lyrics)",
        "value": r.lyrics or "unknown",
        "unit": "",
        "interpretation": "Listener-language dependent",
        "note": "Instrumental stimuli are conventional in autonomic protocols; "
                "the convention is not backed by autonomic data",
    })

    # Spectral flatness — proposed descriptor
    v = r.spectral_flatness
    if v is None:
        interp = "—"
    elif v < 0.1:
        interp = "Tonal"
    elif v < 0.4:
        interp = "Mixed"
    else:
        interp = "Noise-like"
    items.append({
        "parameter": "Spectral flatness (unweighted)",
        "value": _fmt(v, n=4),
        "unit": "",
        "interpretation": interp,
        "note": "Proposed descriptor, autonomic evidence pending. Unweighted "
                "geometric-to-arithmetic mean ratio, a measure of tonality "
                "rather than of a perceptual attribute. The reporting set "
                "recommends the perceptual variant, in which the energy at "
                "each frequency is weighted by the masking energy there "
                "(Bosi & Goldberg, 2003, p. 218); that variant needs a "
                "masking model and is not implemented yet",
    })
    return items


# ---------- Temporal coverage (exploratory, length-aware) ----------
#
# The 12 headline parameters are whole-file aggregates (means / percentiles),
# so a long stimulus that is calm on average can still contain brief passages
# beyond a Tier-1 reference value — and a mean hides them. Coverage reports the
# PROPORTION of the stimulus that sits beyond each reference value, which is the
# clinically relevant quantity for a "do no harm / no startle" design check
# (a single sharp onset can drive arousal regardless of the average).
#
# This is additive and report-only: it does not change any of the 12
# parameters or the validation benchmark.

def coverage_items(r: Result) -> list[dict]:
    items = []

    # The "threshold" key is the rendered reference value, built from the
    # constants rather than retyped. (The key name predates the reference-value
    # wording and is kept as-is: callers index on it.)
    rough_limit = f"{_fmt(ROUGHNESS_REFERENCE_ASPER)} asper"
    rough_ref = f"> {rough_limit}"
    attack_ref = f"< {_fmt(ATTACK_REFERENCE_MS)} ms"

    v = r.roughness_coverage_pct
    if v is None:
        items.append({"parameter": "Roughness coverage", "value": "—",
                      "threshold": rough_ref,
                      "interpretation": "—",
                      "note": "Roughness time series unavailable"})
    else:
        if v == 0:
            interp = "Clean — never above the reference value"
        elif v < 5:
            interp = "Brief excursions only"
        elif v < 25:
            interp = "Intermittent rough passages"
        else:
            interp = "Sustained roughness"
        sampled = " (sampled — clean not certified)" if r.analysis_mode != "full" else ""
        note = f"Share of duration above {rough_limit}" + sampled
        items.append({"parameter": "Roughness coverage", "value": f"{_fmt(v)} %",
                      "threshold": rough_ref,
                      "interpretation": interp,
                      "note": note})

    v = r.sharp_onset_pct
    n = r.sharp_onset_count or 0
    if v is None:
        items.append({"parameter": "Sharp-onset share", "value": "—",
                      "threshold": attack_ref,
                      "interpretation": "—",
                      "note": "Too few onsets detected"})
    else:
        if n == 0:
            interp = "No startle-range onsets"
        elif v < 10 or n < 5:
            interp = "A few sharp onsets (incidental)"
        elif v < 33:
            interp = "Notable share of sharp onsets"
        else:
            interp = "Predominantly sharp onsets"
        items.append({"parameter": "Sharp-onset share", "value": f"{_fmt(v)} % (n={n})",
                      "threshold": attack_ref,
                      "interpretation": interp,
                      "note": "Envelope descriptor, not a validated startle metric — annotation only"})

    return items


def plot_coverage(r: Result):
    """Horizontal bars showing the proportion of the stimulus that sits beyond
    each Tier-1 reference value (0 % = never, 100 % = throughout)."""
    import matplotlib.pyplot as plt
    rows = [
        (f"Roughness > {_fmt(ROUGHNESS_REFERENCE_ASPER)} asper", r.roughness_coverage_pct),
        (f"Onsets < {_fmt(ATTACK_REFERENCE_MS)} ms",             r.sharp_onset_pct),
    ]
    labels = [a for a, _ in rows]
    vals = [(b if b is not None else 0.0) for _, b in rows]

    def _col(p):
        if p is None:
            return "#cccccc"
        if p == 0:
            return "#2ca02c"
        if p < 5:
            return "#a8d08d"
        if p < 25:
            return "#f4b400"
        return "#d62728"

    colors = [_col(b) for _, b in rows]
    fig, ax = plt.subplots(figsize=(7.5, 2.4), dpi=110)
    ax.barh(range(len(labels)), vals, color=colors, edgecolor="white")
    ax.set_yticks(range(len(labels)))
    ax.set_yticklabels(labels, fontsize=9)
    ax.invert_yaxis()
    ax.set_xlim(0, 100)
    ax.set_xlabel("% of stimulus duration beyond the reference value", fontsize=9)
    for i, (b) in enumerate(vals):
        txt = "—" if rows[i][1] is None else f"{b:.0f}%"
        ax.text(min(b + 2, 95), i, txt, va="center", fontsize=8)
    ax.set_title("Temporal coverage — how much, not just whether (exploratory)",
                 fontsize=10)
    fig.tight_layout()
    return fig


# Backwards-compatible aliases for older callers
def tier1_compliance(r: Result) -> dict:
    items = tier1_items(r)
    n_pass = sum(1 for it in items if it["status"] == "PASS")
    n_eval = sum(1 for it in items if it["status"] in ("PASS", "FAIL", "CAUTION"))
    # Re-shape to match old API
    checks = []
    for it in items:
        if it["status"] in ("PASS", "FAIL", "CAUTION", "N/A"):
            checks.append({
                "parameter": it["parameter"],
                "value": it["value"],
                "unit": it["unit"],
                "target": it["target"],
                "status": it["status"],
                "note": it["note"],
            })
    return {"checks": checks, "n_pass": n_pass, "n_eval": n_eval, "items": items}


def format_compliance(r: Result) -> str:
    """Text rendering of all three tiers for the CLI."""
    lines = ["", "=== Tier 1 — Fixed Design Constraints ===",
             "    Screened against reference values from the companion review,",
             "    which reports them as exemplars rather than validated cut-offs."]
    for it in tier1_items(r):
        mark = {"PASS": "[PASS]", "FAIL": "[FAIL]", "CAUTION": "[CAUT]",
                "INFO": "[INFO]", "MANUAL": "[MAN ]", "N/A": "[N/A ]"}[it["status"]]
        lines.append(f"  {mark} {it['parameter']:24} {str(it['value']):>22} {it['unit']:6}"
                     f"  target {it['target']:<14}  {it['note']}")
    lines += ["", "=== Tier 2 — Directional, Optimum Set Per Listener ==="]
    for it in tier2_items(r):
        mark = {"IN_RANGE": "[ IN ]", "OUT_OF_RANGE": "[OUT ]", "DIRECTIONAL": "[DIR ]",
                "MANUAL": "[MAN ]", "N/A": "[N/A ]"}[it["status"]]
        lines.append(f"  {mark} {it['parameter']:24} {str(it['value']):>14} {it['unit']:6}  {it['guidance']}")
    lines += ["", "=== Tier 3 — Exploratory / Report Only ==="]
    for it in tier3_items(r):
        lines.append(f"  [INFO] {it['parameter']:24} {str(it['value']):>14} {it['unit']:6}"
                     f"  {it['interpretation']:<14}  {it['note']}")
    return "\n".join(lines)


# ---------- Visualization ----------

def plot_spectrogram(audio_file: str):
    """Render a mel-spectrogram of the audio file. Returns a matplotlib Figure."""
    import librosa
    import librosa.display
    import matplotlib.pyplot as plt
    y, fs = sf.read(audio_file, always_2d=False)
    if y.ndim > 1:
        y = np.mean(y, axis=1)
    y = y.astype(np.float64)
    S = librosa.feature.melspectrogram(y=y, sr=fs, n_mels=128, fmax=fs / 2)
    S_db = librosa.power_to_db(S, ref=np.max)
    fig, ax = plt.subplots(figsize=(8, 3.5), dpi=110)
    img = librosa.display.specshow(S_db, x_axis="time", y_axis="mel",
                                   sr=fs, fmax=fs / 2, ax=ax)
    fig.colorbar(img, ax=ax, format="%+2.0f dB")
    ax.set_title("Mel spectrogram")
    fig.tight_layout()
    return fig


def plot_parameter_radar(r: Result):
    """Radar of 6 auto-detected, normalisable parameters with Tier 1 zones shaded."""
    import matplotlib.pyplot as plt

    # Tuples: (label, value, tier1_max_for_axis, lower_is_better)
    axes = [
        ("Dynamic range\n(dB)",      r.dynamic_range_db,      30.0,  True),
        ("Attack mean\n(ms, inv.)",  r.attack_mean_ms,        200.0, False),
        ("Roughness\n(asper)",       r.roughness_asper,       1.0,   True),
        ("Sharpness\n(acum)",        r.sharpness_acum,        4.0,   True),
        ("Spectral slope β\n(inv.)", -(r.spectral_slope_beta or 0), 4.0, False),
        ("Spectral centroid\n(kHz)", (r.spectral_centroid_hz or 0)/1000.0, 8.0, True),
    ]
    vals = [min((v if v is not None else 0) / mx, 1.0) for _, v, mx, _ in axes]
    labels = [a[0] for a in axes]
    N = len(labels)
    theta = np.linspace(0, 2 * np.pi, N, endpoint=False).tolist()
    theta_closed = theta + [theta[0]]
    vals_closed = vals + [vals[0]]

    fig, ax = plt.subplots(figsize=(5.5, 5.5), subplot_kw=dict(polar=True), dpi=110)
    ax.plot(theta_closed, vals_closed, color="#1f77b4", linewidth=2)
    ax.fill(theta_closed, vals_closed, alpha=0.25, color="#1f77b4")
    ax.set_xticks(theta)
    ax.set_xticklabels(labels, fontsize=8)
    ax.set_yticks([0.25, 0.5, 0.75, 1.0])
    ax.set_yticklabels(["", "", "", ""])
    ax.set_ylim(0, 1.0)
    ax.set_title(f"DEBUSSY parameter profile — {r.file}", fontsize=10, pad=15)
    fig.tight_layout()
    return fig


def plot_tier_compliance(r: Result):
    """Stacked bar across all three tiers: green/red for Tier 1 pass/fail,
    amber for Tier 2 in/out-of-range, grey for info/manual/exploratory."""
    import matplotlib.pyplot as plt
    rows, colors = [], []
    status_color = {
        "PASS":         "#2ca02c",
        "FAIL":         "#d62728",
        "CAUTION":      "#e67e22",
        "IN_RANGE":     "#f4b400",
        "OUT_OF_RANGE": "#e67e22",
        "DIRECTIONAL":  "#bbbbbb",
        "INFO":         "#888888",
        "MANUAL":       "#888888",
        "N/A":          "#cccccc",
    }
    for it in tier1_items(r):
        rows.append(("T1 · " + it["parameter"], it["status"]))
    for it in tier2_items(r):
        rows.append(("T2 · " + it["parameter"], it["status"]))
    for it in tier3_items(r):
        rows.append(("T3 · " + it["parameter"], "INFO"))
    labels = [r_[0] for r_ in rows]
    colors = [status_color.get(r_[1], "#888") for r_ in rows]
    fig, ax = plt.subplots(figsize=(7.5, 5.5), dpi=110)
    ax.barh(range(len(labels)), [1] * len(labels), color=colors, edgecolor="white", linewidth=0.8)
    ax.set_yticks(range(len(labels)))
    ax.set_yticklabels(labels, fontsize=8)
    ax.invert_yaxis()
    ax.set_xticks([])
    ax.set_xlim(0, 1)
    n_t1_pass = sum(1 for it in tier1_items(r) if it["status"] == "PASS")
    n_t1_eval = sum(1 for it in tier1_items(r) if it["status"] in ("PASS", "FAIL", "CAUTION"))
    ax.set_title(f"Three-tier framework — Tier 1: {n_t1_pass}/{n_t1_eval} pass", fontsize=10)
    fig.tight_layout()
    return fig


#: Extensions picked up when a folder is given on the command line.
AUDIO_EXTENSIONS = (".wav", ".flac", ".ogg", ".oga", ".aif", ".aiff", ".mp3")


def _expand_inputs(paths: list) -> list:
    """Replace each folder in ``paths`` with the audio files directly inside
    it, sorted by name. Hidden files are skipped, which also drops the "._"
    resource-fork twins macOS writes next to every file on some drives."""
    out = []
    for p in paths:
        if os.path.isdir(p):
            out.extend(os.path.join(p, f) for f in sorted(os.listdir(p))
                       if f.lower().endswith(AUDIO_EXTENSIONS)
                       and not f.startswith(".")
                       and os.path.isfile(os.path.join(p, f)))
        else:
            out.append(p)
    return out


def _cli_analyse(path: str, opts: dict) -> tuple:
    """Analyse one file for the CLI: ``(Result or None, error or None,
    seconds)``. Top-level so worker processes can import it."""
    import time

    if opts.get("suppress_warnings"):
        # librosa warns when a frame is longer than a short clip's onset
        # envelope. It is harmless, and in a 200-file run it landed in the
        # middle of a progress line. Set per file because importing mosqito
        # puts a "default" filter in front of any set earlier.
        warnings.filterwarnings("ignore", message=r"n_fft=\d+ is too large",
                                category=UserWarning)
    t0 = time.monotonic()
    try:
        r = analyse(path, **opts)
    except Exception as e:
        return None, str(e), time.monotonic() - t0
    return r, None, time.monotonic() - t0


#: Thread-pool variables pinned to 1 in worker processes, so that N workers
#: on N cores do not each start a BLAS or OpenMP pool of N threads.
_SINGLE_THREAD_ENV = ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS",
                      "VECLIB_MAXIMUM_THREADS", "NUMEXPR_NUM_THREADS",
                      "NUMBA_NUM_THREADS")


def _cpu_count() -> int:
    n = getattr(os, "process_cpu_count", os.cpu_count)()
    return max(1, n or 1)


def _jobs_arg(value: str) -> int:
    if value == "auto":
        return _cpu_count()
    try:
        n = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("expected a positive integer or 'auto'")
    if n < 1:
        raise argparse.ArgumentTypeError("expected a positive integer or 'auto'")
    return n


def _run_parallel(files: list, opts: dict, jobs: int):
    """Yield ``(index, Result or None, error or None, seconds)`` as files
    finish, analysing up to ``jobs`` at once in separate processes."""
    from concurrent.futures import ProcessPoolExecutor, as_completed

    saved = {k: os.environ.get(k) for k in _SINGLE_THREAD_ENV}
    for k in _SINGLE_THREAD_ENV:
        os.environ.setdefault(k, "1")
    try:
        ex = ProcessPoolExecutor(max_workers=jobs)
        try:
            futures = {ex.submit(_cli_analyse, p, opts): i for i, p in enumerate(files)}
            for fut in as_completed(futures):
                try:
                    r, err, secs = fut.result()
                except Exception as e:          # a worker died, e.g. out of memory
                    r, err, secs = None, f"worker failed: {e}", 0.0
                yield futures[fut], r, err, secs
        except BaseException:
            ex.shutdown(wait=False, cancel_futures=True)
            raise
        else:
            ex.shutdown()
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Compute the 11-item minimum acoustic reporting guideline for audio file(s).")
    ap.add_argument("files", nargs="+",
                    help="Audio file(s) or folder(s) (wav/flac/mp3, anything soundfile/librosa "
                         "can read). A folder stands for the audio files directly inside it.")
    ap.add_argument("--csv", help="Append results to this CSV file (created if missing)")
    ap.add_argument("--report", metavar="HTML",
                    help="Write an HTML report with an audio player on every row. "
                         "Prints one progress line per file instead of the full report.")
    ap.add_argument("--lyrics", choices=["yes", "no", "unknown"], default="unknown",
                    help="Item #9 — lyrics presence")
    ap.add_argument("--delivery", default="unknown",
                    help="Item #10 — delivery method (e.g. 'headphones', 'free-field', 'binaural', 'bone-conduction')")
    ap.add_argument("--calibration-offset-db", type=float, default=0.0,
                    help="Add this dB offset to LAeq for SPL calibration (default 0 — output in dBFS-A)")
    ap.add_argument("--suppress-warnings", action="store_true",
                    help="Silence mosqito's 'resampled to 48 kHz' notice and the full-scale clipping warning")
    ap.add_argument("-j", "--jobs", type=_jobs_arg, default=1, metavar="N",
                    help="Analyse up to N files at once in separate processes; 'auto' uses "
                         f"every CPU core ({_cpu_count()} here). Results keep the input order. "
                         "Default 1.")
    args = ap.parse_args()

    files = []
    for p in _expand_inputs(args.files):
        if os.path.exists(p):
            files.append(p)
        else:
            print(f"SKIP (not found): {p}", file=sys.stderr)
    if not files:
        print("no audio files found in: " + ", ".join(args.files), file=sys.stderr)
        return 1
    opts = dict(lyrics=args.lyrics, delivery=args.delivery,
                calibration_offset_db=args.calibration_offset_db,
                suppress_warnings=args.suppress_warnings)
    brief = bool(args.report)
    n = len(files)
    jobs = min(args.jobs, n)
    outcome = [None] * n            # (Result or None, error or None) by input index

    if jobs == 1:
        for i, p in enumerate(files):
            if brief:
                print(f"[{i + 1}/{n}] {p} ", end="", flush=True)
            else:
                if i > 0:
                    print()
                print(f"=== {p} ===")
            r, err, secs = _cli_analyse(p, opts)
            outcome[i] = (r, err)
            if err is not None:
                if brief:
                    print("failed")
                print(f"  ERROR: {err}", file=sys.stderr)
            elif brief:
                print(f"ok ({secs:.1f} s)", flush=True)
            else:
                print_report(r)
    else:
        print(f"analysing {n} file(s), {jobs} at a time", flush=True)
        for done, (i, r, err, secs) in enumerate(_run_parallel(files, opts, jobs), 1):
            outcome[i] = (r, err)
            if err is not None:
                print(f"[{done}/{n}] {files[i]} failed", flush=True)
                print(f"  ERROR: {err}", file=sys.stderr)
            elif brief:
                print(f"[{done}/{n}] {files[i]} ok ({secs:.1f} s)", flush=True)
            else:
                print(f"\n=== {files[i]} ===")
                print_report(r)

    results = [o[0] for o in outcome if o[1] is None]
    analysed_paths = [p for p, o in zip(files, outcome) if o[1] is None]
    errors = [(p, o[1]) for p, o in zip(files, outcome) if o[1] is not None]

    status = 0 if results else 1
    if args.csv and results:
        try:
            write_csv(results, args.csv)
        except ValueError as e:
            print(f"  ERROR: {e}", file=sys.stderr)
            status = 1
        else:
            print(f"\nwrote {len(results)} row(s) to {args.csv}")
    if args.report and (results or errors):
        from .report import write_html_report
        write_html_report(results, args.report, audio_paths=analysed_paths,
                          errors=errors)
        print(f"wrote the report for {len(results)} file(s) to {args.report}"
              + (f" ({len(errors)} failed)" if errors else ""))
    return status


if __name__ == "__main__":
    sys.exit(main())
