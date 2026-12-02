# Troubleshooting

## `LibsndfileError` / "Format not recognised" when reading a file

`soundfile` uses libsndfile, whose codec support varies by platform and build.
For MP3/M4A or exotic formats, transcode to WAV first:

```bash
ffmpeg -i input.mp3 -ac 1 -ar 48000 output.wav
```

`-ar 48000` writes 48 kHz so mosqito does not need to resample; `-ac 1` downmixes
to mono (DEBUSSY averages channels anyway).

## `ffmpeg: command not found`

Install ffmpeg via your package manager (`brew install ffmpeg`,
`apt install ffmpeg`, `choco install ffmpeg`). DEBUSSY itself does not call
ffmpeg, but it is the simplest way to prepare unsupported inputs.

## A "[Warning] Signal resampled to 48 kHz" line appears

This is printed by mosqito when the input is not already 48 kHz — it is
informational, not an error. Pass `suppress_warnings=True` (Python) or
`--suppress-warnings` (CLI) to silence it. The reported `sample_rate` stays the
file's native rate.

## A `clipping: N full-scale sample(s)` warning appears

The input has samples pinned at digital full scale (|amplitude| ≥ 0.999), which
distorts level and spectral metrics. Re-export the stimulus with headroom (peak
below 0 dBFS). The warning is recorded in `Result.notes`; `suppress_warnings=True`
silences the warning but keeps the note.

For a file analysed from probes (see below), full-scale samples are counted over
the whole file while the level metrics are streamed, not only inside the probes,
and the warning is issued once for the file.

## Analysis of a long file seems approximate

Files longer than `DEBUSSY_MAX_ANALYZE_S` (default 50 s) use probe-based
analysis: level metrics are exact (whole-file stream) but psychoacoustic and
spectral metrics are the median across evenly spaced 3 s probes, and a "clean"
verdict is never certified from a sample. Onset, truncation-click and
abrupt-ending counts are summed over the probes, so they count what the probes
contain rather than the whole file, and `truncation_max_step_db` is the largest
step found in any probe. Tempo is the exception among the sampled metrics: the
test that withholds it from beatless material was validated from 15 s upward,
so `tempo_bpm`, `beat_agreement` and `onset_flux` come from evenly spaced 15 s
windows instead, and tempo is withheld whenever the pooled `beat_agreement` or
`onset_flux` is below its reference value. Check `Result.analysis_mode` — it is
`"probe"` (or `"truncated"` when the format cannot be seeked) rather than
`"full"`.

## Roughness or sharpness is `None`

mosqito could not compute the metric for this signal (e.g. near-silence or a
signal too short for its analysis window). The underlying error is appended to
`Result.notes`. Level, spectral, and tonal metrics are unaffected.
