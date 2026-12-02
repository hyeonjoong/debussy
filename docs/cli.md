# Command-line interface

Installing the package adds a `debussy` console script (equivalently
`python -m debussy._core`).

```bash
debussy STIMULUS.wav [MORE.wav ...] [options]
debussy FOLDER [options]
```

## Options

| Option | Description |
|---|---|
| `--csv PATH` | Append each result as a row to `PATH` (created if missing), in the `Result` field schema. An existing file with a different header is not appended to; the command exits 1. |
| `--report PATH` | Write an HTML report to `PATH` with an audio player on every row (see below). Prints one progress line per file instead of the full report. |
| `--lyrics {yes,no,unknown}` | Record whether the stimulus contains lyrics (default `unknown`). |
| `--delivery TEXT` | Free-text delivery descriptor (e.g. `headphones`, `free-field`). |
| `--calibration-offset-db FLOAT` | dB offset added to LAeq for SPL calibration (default `0` → output in dBFS-A). |
| `--suppress-warnings` | Silence the 48 kHz resample notice and the full-scale clipping warning. |

## Examples

```bash
# One file, human-readable report
debussy stimulus.wav

# A folder's worth, appended to a CSV, quiet
debussy stimuli/*.wav --csv report.csv --suppress-warnings

# With SPL calibration
debussy stimulus.wav --calibration-offset-db 94.0

# Every audio file in a folder, with a report you can listen through
debussy stimuli/ --report report.html --csv report.csv --suppress-warnings
```

A folder stands for the audio files directly inside it (`.wav`, `.flac`,
`.ogg`, `.aif`, `.aiff`, `.mp3`), in name order; hidden files, including the
`._` copies macOS leaves on some drives, are skipped. Files are analysed one at
a time, and a file that fails is reported and skipped rather than stopping the
run.

## Listening report

`--report` writes a single HTML page that opens in any browser without a
network connection. Each row has a Play button next to the eleven reporting
items, so a set of stimuli can be heard and compared in one place.

- Click a column header to sort, for example by roughness, and type in the
  filter box to narrow by file name.
- With "Play the next row when one ends" ticked, the rows play in the order
  shown, so a sorted table plays from one end of a parameter to the other.
- The players point at the audio where it is, by a path relative to the
  report. Move the report and the audio folder together, or write the report
  next to the audio.
- Files that could not be analysed are listed in red with the reason, and can
  still be played.
- A tempo from a clip shorter than 15 s is shown in grey italics and flagged
  "short-clip tempo": the test that withholds tempo from beatless audio is
  validated from 15 s upward, and below that a tempo is unverified.
- Every `Result` field, not only the columns shown, is embedded in the page as
  JSON (the `debussy-results` script element).

Analysis runs one file at a time. On an Apple-silicon laptop, 200 three-second
music excerpts took 11 minutes (about 4 s each, at most 6 s); steady tones and
other simple signals are faster.

The command prints a per-parameter report per file (one progress line per file
with `--report`) and exits `0` if at least one file was analysed, `1` otherwise. For programmatic use call
`debussy.analyze_audio()` — see the [Quickstart](quickstart.md).
