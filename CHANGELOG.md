# Changelog

All notable changes to DEBUSSY will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.7.0] - 2026-12-02

### Added

- `-j N` / `--jobs N` analyses up to N files at once in separate processes;
  `--jobs auto` uses every CPU core. Output keeps the input order, and the
  values are identical to a one-at-a-time run. Worker processes are limited to
  one BLAS/OpenMP thread each so they do not compete for the same cores.

## [0.6.0] - 2026-12-02

### Fixed (changes published values)

- Dynamic range no longer counts digital silence. Windows of exact zeros
  entered the p95-p5 span at the -200 dB floor of the log, so a stimulus with
  a silent gap reported its distance to that floor rather than its own range.
  Windows at or below `DIGITAL_SILENCE_DB` (-160 dBFS, below anything 16- or
  24-bit audio can hold) are now left out, in both the in-memory and the
  streamed path. In the 60-track benchmark this moves 33 of 60 values: four
  BELL-001 breathing stimuli go from 162.6 and 176.9 dB to 61.0 and 47.1 dB,
  and the DEAM tracks, whose excerpts end in one silent window, move by 0.01
  to 0.34 dB. In `summary_statistics.csv` the C median goes from 65.63 to
  58.665 dB and the A and B medians from 7.8 and 11.695 to 7.78 and 11.68; the
  effect sizes, p and q are unchanged, and no other row changes. Figure 1 is
  regenerated, and labels Cliff's delta and the spectral slope with the
  Greek letters the caption uses. In the DEAM sensitivity draws, rebuilt from
  the source audio and checked to reproduce every stored value under the old
  rule first, five of 600 values move (LB132 from 188.35 to 42.8 dB); in
  `sensitivity_power.py` only the fourth significant digit of two dynamic-range
  p values changes. The FMA draw could not be recomputed (its source archive is
  no longer available locally) and has no value above 74 dB.

### Added

- `--report PATH` and `debussy.write_html_report`: a single-file HTML report
  with an audio player on every row, sortable columns, a file-name filter and
  playback that moves on to the next row, so a batch of stimuli can be heard
  next to its measurements. Every `Result` field is embedded as JSON. With
  `--report` the CLI prints one progress line per file instead of the full
  report, and a file that fails is listed with its reason rather than dropped.
- The CLI accepts a folder and analyses the audio files directly inside it, in
  name order, skipping hidden files such as the `._` copies macOS writes.
- A tempo from a clip shorter than 15 s now carries a note that it is
  unverified. The test that withholds tempo from beatless audio was validated
  from 15 s and still runs on shorter clips, where 3 s of pink noise passed it
  at 129 BPM. `TEMPO_TEST_MIN_DURATION_S` had been defined but not used.

- The Zenodo DOI, in the README badge, the README's citation section and
  `CITATION.cff` (#10). 10.5281/zenodo.23753201 resolves to the latest
  archived release; 0.5.1 is 10.5281/zenodo.23753202.

### Fixed

- Linux CI no longer installs ffmpeg, which no test uses. Its 66 MB of
  dependencies took 7.5 minutes from a slow mirror and ran the install step
  past its time limit.
- `write_csv` and `--csv` no longer append to a CSV whose header is not the
  current `Result` schema. `Result` gained fields in 0.4.0, and appending to a
  report started with 0.3.x wrote the new rows under the old header, so every
  value after the first missing column sat in the wrong column with no error.
  It now raises `ValueError` naming the missing and unexpected columns and
  leaves the file unchanged; the CLI prints the message and exits 1. An
  existing empty file now gets a header, where before its first data row was
  read back as one.
- A file with no audio samples now raises `ValueError` naming the file and
  saying it is empty. It used to fail inside scipy's A-weighting filter with
  "cannot reshape array of size 0 into shape (0)", which the CLI printed as
  the only explanation.
- In probe mode, `truncation_clicks` and `abrupt_endings` are now summed over
  the probes and `truncation_max_step_db` is the largest step in any probe.
  All three were the median across probes, so a long file whose cut-off events
  fell in fewer than half the probes reported zero, and with six probes a
  count could come out as 0.5. Files analysed in full are unchanged.
- Files longer than `DEBUSSY_MAX_ANALYZE_S` no longer get a tempo for
  broadband noise. Probe mode ran the tempo applicability test on its 3 s
  probes, which is well under the 15 s it was validated from; with so few
  beats the trackers rarely disagree, and 60 s of white noise, withheld when
  analysed whole, was reported at about 123 BPM. The median was also taken
  only over probes that reported a tempo, so one passing probe was enough.
  `tempo_bpm`, `beat_agreement` and `onset_flux` now come from evenly spaced
  15 s windows, and tempo is withheld when the pooled `beat_agreement` or
  `onset_flux` falls below its reference value. Files analysed in full,
  including every benchmark track, are unchanged.
- In probe mode, `Result.notes` now records clipping and the uncalibrated-LAeq
  note, as it does for files analysed in full. Both were dropped with the
  per-probe notes, so a clipped file longer than `DEBUSSY_MAX_ANALYZE_S` came
  back with no `clipping` note. Full-scale samples are now counted over the
  whole file in the level-metrics stream, so clipping between probes is found
  too, and the warning is issued once naming the file instead of once per
  probe naming "probe". Files analysed in full are unchanged.

## [0.5.1] - 2026-10-29

This is the first release archived on Zenodo, which mints a DOI for each
release from now on (#10).

### Added

- `.zenodo.json`, so the archive's title, authors, ORCIDs, affiliations and
  licence come from the repository and match `paper/paper.md`, rather than
  being edited by hand on Zenodo for each release.

### Fixed

- CI jobs now time out instead of hanging (#21). The Linux audio-dependency
  step had hung on `apt-get update` four times, and with no job timeout each
  hang held its pull request unmergeable for up to GitHub's six-hour default.
  The step now bounds the dpkg lock wait, retries the update three times and
  fails after eight minutes; the job fails after twenty.
- A documentation build for a pull request no longer cancels the site deploy
  from `main` (#56). Both shared one concurrency group, so on 2026-10-29 two
  deploys were cancelled by PR builds started minutes later. The group is now
  keyed on the ref.

## [0.5.0] - 2026-10-29

### Added

- `debussy.masking`, an implementation of MPEG-1 Psychoacoustic Model 1
  (ISO/IEC 11172-3 Annex D.1): threshold in quiet, Bark scale, tonal and
  noise masker identification and decimation, the level-dependent spreading
  function, and the global masked threshold. Marina Bosi named this model as
  the reference to follow when we asked which one to take for item 11 of the
  reporting set.

  The standard's conformance vectors are not public, so this is not certified
  bit-exact and does not claim to be. It is checked against every published
  quantity it is built from and every property it must have: the absolute
  threshold against the Terhardt formula and at its minimum, the Bark scale
  against Zwicker's tabulated band edges to within a fifth of a Bark, the
  spreading function's continuity at all three breakpoints together with its
  upward asymmetry and level dependence, tonal-versus-noise classification by
  power share rather than masker count, reduction to the threshold in quiet
  on silence, monotonicity in masker level at roughly a decibel per decibel,
  and locality. One of those checks caught a 3 dB error in the level
  normalisation during development, which would have biased every threshold
  because the spreading function is level-dependent.

  The perceptually weighted flatness this enables is deliberately not
  included. The masked threshold is derived from the signal, so dividing the
  signal by it flattens whatever is measured and a pure tone comes out
  flatter than noise, inverting the ordering a tonality measure has to
  produce. Which normalisation the source intends is a question for the
  author rather than for guesswork, and it is outstanding.

- CI runs the test matrix on Python 3.13 and 3.14, and the matching
  classifiers are declared (#20). `requires-python` has always been `>=3.10`
  with no upper bound, so pip installed on both and nothing verified that
  the package ran. Both pass on Linux and macOS; the matrix was added first
  and the classifiers only after reading the result.

- A reference page for `debussy.masking` on the documentation site, and a
  pointer to it from the API overview. The module was published with no page
  of its own while every other submodule had one, so the only description of
  a public module was its source. The page states the calling convention and
  the constants, walks the four steps of the threshold calculation, and
  records what the tests do and do not establish. Every figure quoted in it
  was measured from the module rather than carried over from the commit that
  added it.

  The overview says plainly that `analyze_audio()` does not call the module
  and that no field of `Result` comes from it, so a reader cannot mistake the
  masked threshold for a reported parameter while the weighted flatness is
  still outstanding.

- **Tests for the statistics in `validation/`** (`tests/test_validation_stats.py`).
  `sensitivity_power.py` and `analyze_results.py` each implement
  Benjamini-Hochberg, Cliff's delta and the sign-agreement count by hand in a
  few lines, where a sign flip or an off-by-one would change a published number
  without changing anything a reader can see. Both copies are now checked
  against `scipy.stats.false_discovery_control` and a quadratic
  straight-from-the-definition BH, against hand-computed Cliff's delta cases
  including ties and NaN, and end-to-end on the released matrices for the
  reported counts (11/12 for the primary sensitivity arm, and the 60-track
  benchmark's null). `pandas` is now part of the `test` extra, since the
  validation scripts read the matrices with it.

- `CITATION.cff`, so the software can be cited by version from GitHub's
  sidebar, and GitHub Discussions for usage questions and design arguments
  from outside the original team (#49).

### Fixed

- `debussy.masking` claimed in its module docstring that input at a sample
  rate other than 48 kHz "is resampled". It is not, and it cannot be:
  `global_masking_threshold_db` takes one frame and has no sample-rate
  argument, so a frame at the wrong rate is read as if it were at 48 kHz and
  every masker lands at the wrong frequency. The docstring now states the
  real contract, that the caller resamples and frames, and the frame length
  it requires. `tests/test_masking.py` pins that a frame of any other length
  is rejected rather than quietly padded or truncated.

  Also dropped an unused `typing.Optional` import from the same module.

- `analyze_results.cliffs_delta` no longer dilutes its result when passed NaN.
  A NaN compares False in both directions, so it stayed in the `x.size * y.size`
  denominator while contributing to neither count, pulling the delta towards
  zero. Its callers drop NaNs before calling, so no published number changes:
  the summary table regenerates byte-identical with and without the fix. The
  function now matches its docstring and its sibling in `sensitivity_power.py`.

- `validation/data/summary_statistics.csv` is the output of the script
  published beside it again (#44). The committed file was the 2026-05-27 run,
  and the commit that published it had extended `analyze_results.py` in the
  same breath to append Benjamini-Hochberg q-values, without re-running the
  artefact against the extended script. The published table therefore lacked
  `BH_q_A_vs_B`, the column the validation section's claim that no A-vs-B
  contrast survives correction rests on, and spelled one parameter
  `Spectral slope β` where the script writes `Spectral slope beta`. Every
  column the two versions share is byte-identical, so no benchmark number
  moves; what was broken was reproducibility, not arithmetic.

  `analyze_results.py --check` recomputes the table and exits non-zero if the
  published file has drifted from it, naming the lines that differ, so the
  claim in `validation/README.md` that the script reproduces the published
  statistics is now checkable in one command. It is not wired into the test
  suite: the validation scripts need pandas and the `test` extra does not
  install it.

- Sharpness on digital silence is `None` with the reason in `Result.notes`,
  as the troubleshooting page already said it would be, instead of `NaN`.
  mosqito's DIN 45692 sharpness divides by zero loudness on silence and
  returns an all-NaN series, and `NaN` passed every `is None` check: the
  Tier 2 report marked silence `OUT_OF_RANGE` as "Above the provisional
  exemplar", `to_json()` wrote a bare `NaN` that strict JSON parsers reject,
  and a Result decoded from its own JSON no longer compared equal to the
  original. Roughness gets the same guard. Both metrics are unchanged
  unless mosqito returns no finite value at all, or an infinite one, which
  is now excluded from the mean rather than propagated.

## [0.4.0] — 2026-09-21

### Added

- `abrupt_endings()` with `ABRUPT_ENDING_WINDOW_MS`, and `event_rate_per_min()`.
  `Result` gains `abrupt_endings` and `event_rate_per_min`. These close the two
  limitations recorded against the previous entries.

  `abrupt_endings` counts endings that the onset detector fires on, rather
  than endings whose waveform steps. `truncation_clicks` asks what the
  waveform does and answers by the level at the cut, which is right for
  audibility and wrong for whether the statistics can be trusted: a 5 ms fade
  drops the last audible sample below the truncation floor while the
  transition is still fast enough to be detected, so the piano stimuli that
  prompted this reported zero clicks at a 5 ms fade and still returned twice
  the true onset count. Both are reported; a clean bill needs both at zero.
  Calibrated on 2,921 silence transitions: the window captures 97.5 per cent
  of endings in files whose onset count is demonstrably corrupted and none in
  files that are not. Across 54 runs of the stimuli that prompted it (18
  files at three fade lengths) the flag agrees with whether the onset count
  is corrupted in every case, and no file in the 60-track validation corpus
  is flagged.

  `event_rate_per_min` reports 60 over the median inter-onset interval beside
  `tempo_bpm`, which estimates periodicity from the onset envelope. The two
  agree on material with one event per beat and come apart where it matters:
  on jittered sequences with an interval coefficient of variation near 0.12
  the envelope estimate missed the constructed tempo by a median of 12.3 BPM
  and was withheld for two of nine files, while the interval median recovered
  it to within 0.8 BPM for all nine. It does not replace `tempo_bpm`, because
  on music the interval median tracks subdivisions, running a median of 2.3
  times the envelope tempo across the validation corpus. Their ratio is the
  reading: near one the events are the beat.

- `truncation_clicks()`, counting points where audible signal steps straight
  to digital silence, with `TRUNCATION_FLOOR_DB`. `Result` gains
  `truncation_clicks` and `truncation_max_step_db`, and a non-zero count is
  stated in the analysis notes. Found in stimuli sent by Kyurim Kang: each
  rendered drum and piano event ended in a step of -32 and -20 dB relative to
  peak, which is broadband and therefore detected as an onset, so an
  isochronous sequence returned twice the true event count and a coefficient
  of variation of 0.52 where the constructed value was zero. Metronome events
  in the same set were cut identically but had decayed to -62 dB first, so no
  click resulted. The level at the cut is what decides it, not the cut. Zero
  false positives across the 60-track validation corpus. The check detects a
  step into digital silence, not an ending that is faded but still abrupt, so
  a zero count does not on its own certify the endings: in the same set a 5 ms
  fade cleared the drum events but the piano events needed about 20 ms.

- `timing_regularity()`, reporting `ioi_median_s`, `ioi_cv` and `npvi`, and
  `modulation_peak()`, which returns the modulation rate together with
  `prominence_db`, the peak height over the median of the analysis band. All
  four appear in `Result`. Reported by Kyurim Kang, who crossed three timbres
  with periodic and aperiodic timing at a fixed mean tempo and found that
  nothing then reported distinguished the two: tempo and modulation rate both
  describe how fast events recur, neither describes how evenly. On those
  stimuli the coefficient of variation separates the conditions completely and
  recovers the constructed jitter to within 0.04.
- `tests/test_timing_regularity.py`: the same construction, so the measured
  variability is checked against the built-in value rather than assumed, plus
  the measurement floor, sparse input and degenerate input.

- `beat_agreement()` and `onset_flux()`, with reference constants
  `BEAT_AGREEMENT_REFERENCE`, `ONSET_FLUX_REFERENCE` and
  `TEMPO_TEST_MIN_DURATION_S`, deciding whether a tempo estimate applies to a
  signal at all (#31). `Result` gains `beat_agreement` and `onset_flux`, both
  reported beside `tempo_bpm` so a withheld tempo carries the evidence for
  withholding it.
- `tests/test_tempo_applicability.py`: fifteen synthesised signals whose answer
  is fixed by construction, checked at four excerpt lengths. The public tempo
  benchmarks annotate a wide range of tempi but contain almost no material with
  no tempo, so the beatless class has to be constructed rather than found.

### Changed

- `tempo_bpm()` returns `None` unless both conditions hold. A beat tracker
  returns a number for any input; given material with no recurring onsets it
  returns the mode of its own tempo prior, which reads as a confident estimate
  and is an artefact. Pass both statistics as `None` for the unchecked
  estimate.
- Validated against the 998 GTZAN tracks carrying human tempo annotations
  (Marchand & Peeters). The rule withholds tempo from 15.2 per cent of them and
  raises the accuracy of the tempi still reported, measured against those
  annotations with octave and 3:2 relations allowed, from 92.1 to 97.4 per
  cent. Over a third of the withheld tracks carried an estimate that did not
  match the annotation in any case.
- On the 60-track validation corpus the rule withholds tempo from all 20
  beatless sleep-audio tracks and from 10 of the 40 music tracks. No other
  parameter is affected: checked by recomputing the published matrix, where
  all fourteen non-tempo numeric columns agree to within 0.0000 per cent.
  Analysis cost rises by about 0.4 s per 45 s excerpt.
- Withholding costs about 1.7 correct tempi for each incorrect one it
  suppresses, and is concentrated in slow, rubato and non-percussive material:
  classical loses 48 per cent of tracks and jazz 29, against 4 to 14 per cent
  elsewhere. That follows difficulty rather than genre, since the unchecked
  estimator was right on only 62 per cent of the withheld classical tracks
  against 96 per cent of those kept. Both statistics are reported in `Result`
  and the check is opt-out, so nothing is lost that a caller wants to keep.
- `modulation_peak_hz()` no longer reports a rate for silence. An all-zero
  envelope spectrum has an argmax like any other, and its frequency was being
  returned as though it were a measurement. A constant signal still returns a
  rate, because the analytic envelope of a constant has edge artefacts, but it
  comes with a prominence near 0 dB, which is what that number is for: across
  the 60-track corpus the lowest prominence is about 15 dB.
- Mean and median attack time can differ substantially on material whose
  onsets are not uniform, and the median is the more stable summary. Both were
  already reported; the documentation now says which to prefer and why.


### Notes

Method after Holzapfel, Davies, Zapata, Oliveira & Gouyon (2012), "Selective
sampling for beat tracking evaluation", IEEE TASLP 20(9), 2539-2548: mutual
agreement between independent trackers identifies material on which beat
tracking fails, without ground truth.

Single statistics computed from one onset envelope were tried first and do not
work. Onset density is actively misleading, scoring broadband noise above
music. Autocorrelation peak prominence, tempogram contrast, onset flux alone
and window-to-window tempo agreement each separate the synthetic controls but
reject 87 per cent or more of annotated music at any threshold that also
rejects the controls. The pulse-clarity model of Lartillot, Eerola, Toiviainen
& Fornari (2008) grades how clear an existing pulse is and is not an
applicability test: a sustained tone has a near-constant onset envelope whose
autocorrelation stays high at every lag.

Agreement alone is not enough either, and not length-stable: a tone under very
slow amplitude modulation has almost no onsets, but every committee member
locks onto the same swell, so they agree with each other while agreeing about
nothing in the signal, and it crosses the agreement reference at some excerpt
lengths and not others. Onset flux separates that case with a wide margin and
at no cost, since sustained tones, chords and slow swells reach 0.086 at most
while the lowest of the 998 annotated tracks is 0.609, and the condition
withholds none of them.

Both statistics are computed after resampling to a fixed internal rate, and
flux is the mean onset envelope rather than that mean divided by signal RMS.
The RMS normalisation looks natural and is wrong: the envelope is a difference
of log-magnitude spectra and already carries no level dependence, so dividing
by RMS introduces one, and a click train raised 12 dB would lose its tempo.
The hop length is fixed in samples, so without resampling the envelope mean of
one click train spans 0.165 to 0.665 across 16 to 48 kHz. Tests cover both
invariances.

## [0.3.0] — 2026-09-03

Companion-review alignment and the power-sensitivity release. Every
change below landed through a reviewed pull request (#3, #13, #14,
#22–#24, #26–#30).

### Added
- **The primary power-sensitivity arm** (`validation/data/parameters_sensitivity_narrow150.csv`).
  The published arousal bands are held exactly fixed and 150 tracks per group are
  drawn at random within each, so the only difference from the released
  benchmark is *n*. **Eleven of twelve** A-vs-B contrasts survive
  Benjamini-Hochberg, against zero of twelve in the benchmark drawn from the
  identical population. This is the arm that separates "underpowered" from
  "bands too narrow", and it settles it as the former: the published contrast
  was real and could not be seen at *n*=10. `sensitivity_power.py` now reports
  this arm first and marks the other two draws' sign agreement against it.
- **Power-sensitivity analysis for the A-vs-B contrast** (`validation/sensitivity_power.py`
  plus two 300-track matrices in `validation/data/`). The 60-track benchmark
  reports that nothing survives Benjamini-Hochberg correction, which on its own
  cannot distinguish "the parameters do not separate these categories" from
  "this design cannot see effects of that size". Simulated power at the observed
  effect sizes puts the published design at **11-30 %**, so the null was
  uninformative. A 150-per-group draw from the same DEAM pool, by a stated rule
  and the same 45 s standardisation, separates on **ten of twelve** with
  *q* < 0.001; an independent FMA draw (ambient/drone/minimal against the rest,
  compared only within FMA) agrees with it on ten of twelve signs.
- **Issue forms for bug reports and feature requests**
  (`.github/ISSUE_TEMPLATE/`). CONTRIBUTING already listed what a usable bug
  report contains — Python version, OS, `debussy.__version__`, a minimal
  reproducer, expected vs actual — but none of it was asked for at filing time,
  so a reporter had to find and read CONTRIBUTING first. The bug form prompts
  for those fields directly and asks reporters to *describe* problem audio
  rather than attach it; the feature form asks for the autonomic-arousal use
  case, which is the scope test CONTRIBUTING applies. Blank issues stay enabled.

### Changed
- **The paper, the docs and `validation/README.md` now say that the published
  A-vs-B effect sizes are unstable in sign** and must not be read as findings.
  Four of them — LAeq, spectral centroid, sharpness, spectral flatness — are
  positive at *n*=10 and strongly negative in both larger draws, which is the
  direction the acoustics predict. **The released 60-track benchmark data is
  unchanged**; this documents what it can and cannot support.
- **`attack_times_ms()` return keys renamed** `frac_below_50ms` →
  `frac_below_reference_ms` and `n_below_50ms` → `n_below_reference_ms`. The old
  names hard-coded a number the caller is invited to change. `Result` fields
  (`sharp_onset_pct`, `sharp_onset_count`) are unaffected.
- Code and API-doc prose describing these two numbers now calls them reference
  values rather than thresholds, matching the constants block that already
  said so. The `"threshold"` key returned by `coverage_items()` keeps its name;
  only its rendered value is now derived from the constants.
- **Tier data is now a single source of truth** (`debussy._tiers`). Every
  parameter's four evidence scores, evidence class and design implication live
  in one table, and the tier is *derived* from them by the review's banding plus
  its boundary rule — so moving a parameter is a one-line score edit rather than
  a hunt through graders and prose. `docs/reference_ranges.md` is generated from
  that table by `tools/gen_reference_ranges.py`; the graders in `_core` assert
  their membership against it; and tests fail if the derived tiers stop matching
  the published ones or if the documentation falls behind. The scores are
  exported (`PARAMETERS`, `parameters_in_tier`, `parameter`) so users can apply
  their own weighting instead of accepting the published assignment.
- **Scores updated to the companion review's score audit.** Five Effect Evidence
  scores were lowered (roughness 4→2, onset dynamics 4→3, sharpness 3→2, pitch
  3→2, semantic content 2→1) and one Appraisal Independence score raised (onset
  dynamics 2→3). Composites: roughness 12→10, sharpness 8→7, pitch 7→6, semantic
  content 5→4.
- **Semantic content (lyrics) moved from Tier 2 to Tier 3** — the one audit
  change that shifted a tier. It is now reported by `tier3_items()` with an
  `interpretation` rather than by `tier2_items()` with a `status`. It remains
  item 9 of the reporting guideline regardless of tier.
- **The Tier-1 boundary rule is now mechanical**: a parameter in the 9–12 band is
  held in Tier 2 if and only if its Appraisal Independence is below 3. Tempo is
  the only parameter it touches. This replaces the previous prose rationale,
  which could not be checked.
- **Numeric limits are reframed as reference values, not thresholds.** The review
  labels every figure it quotes an exemplar drawn from the cited studies and
  states that the evidence supports the *direction* of each principle, not its
  cut-point. DEBUSSY's grading is unchanged in behaviour, but the values are now
  named constants (`ROUGHNESS_REFERENCE_ASPER`, `ATTACK_REFERENCE_MS`,
  `TEMPO_EXEMPLAR_BPM`, …) documented as defaults of DEBUSSY's own screening
  rubric, overridable per protocol. A `FAIL` means "outside the range the cited
  literature reports", never "shown to raise autonomic arousal".
- Documentation now states that the eleven-item reporting guideline is
  independent of the tier hierarchy, so rejecting the tiers is no reason to
  reject the tool.
- **`CONTRIBUTING.md` now says where to seek support.** It covered how to
  contribute and how to report a bug, but a user with a usage question had
  nowhere obvious to go and would reasonably have filed a bug report by
  default. A "Getting help" section now points at the documentation first and
  then at the issue tracker under the `question` label, notes that Discussions
  is not enabled so the two share one tracker, and warns that reporters without
  triage rights cannot apply the label themselves.
- **The 60-track benchmark is now documented on the site, not only in the
  paper.** `docs/validation.md` gained the category composition, the 58/60
  completeness result and the A-vs-B and category-C statistics, which previously
  existed only in `paper/paper.md`; the page had said the numbers were
  "maintained in paper/paper.md" and described the benchmark by the wrong
  categories. Its reference-range paragraph also still called the values
  "directional guidance" and Tier 2 "soft", which the score audit had already
  replaced everywhere else.

### Fixed
- **The temporal-coverage metrics now read the reference-value constants
  instead of repeating them as literals.** `ROUGHNESS_REFERENCE_ASPER` and
  `ATTACK_REFERENCE_MS` are documented as named constants so a protocol needing
  different limits can state its own, but `roughness_coverage_pct` counted
  frames above a hard-coded `0.3`, `sharp_onset_pct`/`sharp_onset_count`
  counted onsets below a hard-coded `50.0`, and `coverage_items()` /
  `plot_coverage()` printed those numbers as literal strings. Re-pointing a
  constant therefore moved the Tier-1 mean check but not the coverage figure
  graded against `ROUGHNESS_COVERAGE_CAUTION_PCT` /
  `ROUGHNESS_COVERAGE_FAIL_PCT`, so a stimulus could be cautioned or failed
  against a limit nobody had set. Default output is unchanged — the constants
  hold the same values the literals did.
- `attack_times_ms()` omitted the sharp-onset count key entirely on the
  fewer-than-two-onsets path, where the other early return supplies it.
- **A clip exactly one 50 ms window long no longer crashes `analyze_audio()`.**
  `dynamic_range_db()` guarded only `len(y) < win`, but its frame loop stops
  before `i = len(y) - win`, so at exactly one window it built an empty array
  and `np.percentile` raised a bare `IndexError` — a clip one sample shorter or
  longer analysed fine. Such a clip holds a single short-term RMS value, so it
  now reports a 0 dB span, matching what the streaming long-file path already
  returned when it collected no full window. Longer inputs are unaffected, so
  the published benchmark values are unchanged.

## [0.2.2] — 2026-08-10

### Changed
- **Terminology aligned with the companion review.** The project described
  itself throughout as computing "twelve reporting parameters", which conflated
  two distinct things in the parent manuscript: its **Table 1** evaluates
  *twelve* acoustic parameters and scores them into three tiers, while its
  **Table 2** proposes an *eleven-item* minimum reporting guideline. DEBUSSY
  implements Table 2. README, the documentation site, package metadata, the
  CLI help text and the module docstrings now say so, and each artifact spells
  out that the two lists are different.
- **`docs/reference_ranges.md` rewritten against Table 1.** The previous version
  put spectral slope, tempo and modulation rate in Tier 3 and named only two
  Tier-2 parameters. Tiers, composite evidence scores and design strategies now
  match the review, including the two boundary cases (predictability enters
  Tier 1 at 9 points; tempo scores 10 but is held in Tier 2 because training and
  culture modulate the tempo–arousal relationship).
- **API reference pages written.** All six were placeholder stubs reading
  "Stub created …, will be expanded" — visible on the published site since the
  docs deployment landed. Each family page now documents its functions, units,
  fixed internal choices, when a value is legitimately `None`, and which
  reporting item it serves.

### Fixed
- Removed a leftover generated comment stamp from `docs/api/index.md`.

## [0.2.1] — 2026-08-10

First release published to PyPI.

### Fixed
- **Roughness and sharpness silently returned `None` on a clean install.**
  `mosqito` imports `matplotlib` inside `roughness_dw` and `sharpness_din_st`
  but does not declare it as a dependency, so an environment without matplotlib
  lost both psychoacoustic parameters — two of the eleven reporting items —
  with the failure recorded only in `Result.notes` and no error raised. It went
  unnoticed because development environments happened to have matplotlib
  installed. `matplotlib` is now a required dependency, and a regression test
  asserts both parameters compute on a strongly modulated tone (the existing
  psychoacoustic tests skip on `None`, so they could not catch this).
- **`py.typed` was declared in `[tool.setuptools.package-data]` but absent from
  the source tree**, so the marker never shipped and the annotated public API
  provided no type information to consumers. The file now exists and is verified
  present in both the wheel and the sdist.

### Added
- Publish-on-tag workflow using PyPI Trusted Publishing (OIDC), with a TestPyPI
  dry-run path and a guard that refuses to publish when the git tag and the
  packaged version disagree.

## [0.2.0] — 2026-08-10

### Added
- **`suppress_warnings=True`** on `analyze_audio()` / `analyse()` and
  `--suppress-warnings` on the CLI: silences the 48 kHz resample notice and the
  full-scale clipping warning for quiet batch runs.
- **`Result.to_dict()` and `Result.to_json()`** — lossless serialisation of every
  reporting field; `json.loads(r.to_json())` round-trips back to an equal `Result`.
- **Clipping detection**: a `UserWarning` and a `Result.notes` annotation when the
  input contains samples at digital full scale, whose level and spectral metrics
  are therefore suspect.
- **Documentation site** at <https://hyeonjoong.github.io/debussy>, built with
  mkdocs-material and deployed from CI; installation, CLI reference, per-family
  API pages, validation, reference ranges, tool comparison, FAQ, troubleshooting.
- **`validation/`** — the audio manifest, the raw per-track parameter matrix, the
  summary statistics, and the two scripts that regenerate them, so every number
  in the paper's validation section can be checked. `analyze_results.py` also
  computes the Benjamini–Hochberg q-values the paper reports.
- Runnable examples: `batch_report.py`, `csv_writer.py`, `json_export.py`.

### Fixed
- **`spectral_slope` crashed on clips shorter than ~1.4 s**: the FFT window was
  rounded *up* to the next power of two, which could exceed the signal length.
  It now rounds down. Values for the validation-benchmark tracks are unchanged.
- The 48 kHz resample notice is now a DEBUSSY-owned `UserWarning` rather than a
  read of mosqito's stdout, which some builds emit and others do not.

### Changed
- Test suite expanded from 22 to 56 tests, covering short clips, stereo downmix,
  the resample path, calibration offset, empty-onset handling, serialisation,
  clipping, the noise floor, import time, long-input probe mode, `write_csv`
  round-trips and the CLI. Three placeholder tests that were skipped, and so
  asserted nothing, were replaced with real ones.
- The scheduled workflow that paced commits has been retired; the heartbeat
  check remains with a 30-day threshold.

### Added (0.1.x development)
- **Temporal-coverage descriptors** (`Result.roughness_coverage_pct`,
  `Result.sharp_onset_pct`, `Result.sharp_onset_count`) and `coverage_items()` /
  `plot_coverage()`: the proportion of a stimulus that crosses each Tier-1
  threshold, so a long clip that is calm on average no longer hides brief harsh
  passages. Additive — the twelve headline parameters and their validated
  values are unchanged (regression-locked against golden values on short files).
- **Conservative coverage-gated Tier-1 roughness**: the status is the *more
  severe* of the paper's whole-file 0.3 asper check and the proportion of time
  above 0.3 asper (new `CAUTION` status for intermittent roughness). Coverage
  can only make a verdict more conservative, never rescue a high mean. The
  per-frame threshold and the 2 %/10 % bands are documented as provisional
  screening heuristics, not validated cut-offs.
- **Length-aware analysis of long files** (`Result.analysis_mode`): recordings
  longer than 90 s are characterised from evenly spaced short probes spanning
  the whole file (bounded memory/runtime) rather than via a duration limit, so
  long-form ambient/sleep stimuli are supported. Level metrics (LAeq, dynamic
  range, crest) are computed *exactly* over the whole file by streaming — they
  are not estimated from probes. Coverage on long files is a **sample**, so a
  "clean" roughness reading is **never certified** (capped at `CAUTION`). Short
  files — including every validation-benchmark track — are still analysed in
  full, byte for byte.

### Changed
- Sharp-onset share is now an **annotation**, not a hard fail: librosa onset +
  10–90 % rise is an envelope descriptor, not a validated startle metric (it
  ignores absolute level), so it can only downgrade an otherwise-passing attack
  check to `CAUTION` (and only when both substantial and non-incidental,
  `n ≥ 5`). The Tier-1 attack verdict remains the paper's median-onset rule.

### Fixed
- Corrected `Homepage`/`Repository`/`Issues`/CI/clone URLs to the actual
  repository owner (`github.com/hyeonjoong/debussy`).

## [0.1.0] — 2026-05-27

### Added
- Initial library release split from the Hugging Face Space demo.
- `analyze_audio()` single-call entry point returning the `Result` dataclass
  with the reporting items defined in the companion paper.
- Family submodules: `debussy.level`, `debussy.envelope`, `debussy.spectral`,
  `debussy.tonal`, `debussy.psychoacoustic`.
- Tier-1 / Tier-2 / Tier-3 framework helpers (`tier1_items`, `tier2_items`,
  `tier3_items`, `tier1_compliance`, `format_compliance`).
- Optional plotting helpers (`plot_spectrogram`, `plot_parameter_radar`,
  `plot_tier_compliance`).
- `pyproject.toml` packaging (PEP 621).
- pytest test suite.
- GitHub Actions CI on Python 3.10, 3.11, 3.12.

### Validation
- 60-track open-dataset + clinical benchmark:
  - A2 (DEAM low-arousal, *n*=10)
  - B1 (DEAM mid-to-high arousal, *n*=15)
  - B2 (FMA medium, *n*=15, genre-stratified)
  - C1 (BELL-001 SleepThera, *n*=20, breath-paced biofeedback stimuli)
- Fifty-eight of sixty tracks produce twelve non-null parameters in
  physiologically plausible range; the two exceptions are ~10 s breath clips
  with no autocorrelation peak above the voicing gate, so HNR is undefined.
  No failures, no out-of-range values.

[Unreleased]: https://github.com/hyeonjoong/debussy/compare/v0.7.0...HEAD
[0.7.0]: https://github.com/hyeonjoong/debussy/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/hyeonjoong/debussy/compare/v0.5.1...v0.6.0
[0.5.1]: https://github.com/hyeonjoong/debussy/compare/v0.5.0...v0.5.1
[0.5.0]: https://github.com/hyeonjoong/debussy/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/hyeonjoong/debussy/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/hyeonjoong/debussy/compare/v0.2.2...v0.3.0
[0.2.2]: https://github.com/hyeonjoong/debussy/compare/v0.2.1...v0.2.2
[0.2.1]: https://github.com/hyeonjoong/debussy/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/hyeonjoong/debussy/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/hyeonjoong/debussy/releases/tag/v0.1.0
