"""A single-file HTML report for a batch of analysed stimuli.

Each row carries an audio player next to the eleven reporting items, so a set
of stimuli can be listened to and compared in one place. The page is
self-contained (no network, no external scripts) and refers to the audio files
where they are, by a path relative to the report, so the report and the audio
can be moved together.

Use it from the command line with ``debussy FOLDER --report report.html``, or
from Python::

    from debussy import analyze_audio
    from debussy.report import write_html_report

    paths = ["a.wav", "b.wav"]
    write_html_report([analyze_audio(p) for p in paths], "report.html",
                      audio_paths=paths)
"""
from __future__ import annotations

import html
import json
import math
import os
import statistics
import urllib.parse
from collections.abc import Sequence
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from ._core import TEMPO_TEST_MIN_DURATION_S, UNCALIBRATED_NOTE, Result

__all__ = ["write_html_report", "REPORT_COLUMNS"]

#: Table columns after the file name: (Result field, header, unit, decimals).
#: Items 9 and 10 (lyrics, delivery) are caller-supplied and shown as text.
REPORT_COLUMNS: tuple[tuple[str, str, str, int], ...] = (
    ("duration_s", "Duration", "s", 2),
    ("laeq_dbfs_a", "LAeq", "dB(A)", 1),
    ("dynamic_range_db", "Dynamic range", "dB", 1),
    ("attack_median_ms", "Attack (median)", "ms", 1),
    ("tempo_bpm", "Tempo", "BPM", 1),
    ("modulation_peak_hz", "Modulation peak", "Hz", 2),
    ("spectral_centroid_hz", "Centroid", "Hz", 0),
    ("spectral_slope_beta", "Slope beta", "", 2),
    ("hnr_db", "HNR", "dB", 1),
    ("spectral_flatness", "Flatness", "", 3),
    ("roughness_asper", "Roughness", "asper", 3),
    ("sharpness_acum", "Sharpness", "acum", 2),
)


def _number(v) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _audio_src(audio_path: str, html_dir: Path) -> str:
    """URL for ``audio_path`` as seen from a page in ``html_dir``: relative
    when possible, so the report and the audio can be moved together."""
    p = Path(audio_path).resolve()
    try:
        rel = os.path.relpath(p, html_dir)
    except ValueError:          # different drive on Windows
        return p.as_uri()
    return urllib.parse.quote(Path(rel).as_posix())


def _flags(r: Result) -> list:
    """Short labels for the conditions a listener should know about."""
    out = []
    notes = r.notes or ""
    if "clipping:" in notes:
        out.append("clipping")
    if r.truncation_clicks:
        out.append(f"{r.truncation_clicks} cut-off click(s)")
    if r.tempo_bpm is not None and r.duration_s < TEMPO_TEST_MIN_DURATION_S:
        out.append("short-clip tempo")
    if r.analysis_mode == "probe":
        out.append("probe-based")
    return out


def _cell(r: Result, key: str, decimals: int) -> str:
    v = _number(getattr(r, key))
    if v is None:
        text = "withheld" if key == "tempo_bpm" else "-"
        return f'<td class="num na" data-v="">{text}</td>'
    cls = "num"
    title = ""
    if key == "tempo_bpm" and r.duration_s < TEMPO_TEST_MIN_DURATION_S:
        cls += " unverified"
        title = (f' title="From a {r.duration_s:.1f} s clip. The tempo test is '
                 f'validated from {TEMPO_TEST_MIN_DURATION_S:.0f} s."')
    return f'<td class="{cls}" data-v="{v!r}"{title}>{v:.{decimals}f}</td>'


def _strip_uncalibrated(notes: str | None) -> str:
    notes = notes or ""
    if notes.startswith(UNCALIBRATED_NOTE):
        notes = notes[len(UNCALIBRATED_NOTE):].lstrip("; ")
    return notes


def _notes_html(notes: str | None) -> str:
    """Notes folded away, so one long note does not stretch its row. The
    uncalibrated-LAeq note is said once in the summary instead of per row."""
    text = _strip_uncalibrated(notes)
    if not text:
        return ""
    return f"<details><summary>notes</summary>{html.escape(text)}</details>"


def _results_json(results: Sequence[Result]) -> str:
    """The full Results, embedded so the page holds every field and not only
    the columns shown. Non-finite floats become null, which JSON can carry,
    and "</" is escaped so no value can close the script element."""
    def clean(v):
        if isinstance(v, float) and not math.isfinite(v):
            return None
        return v
    data = [{k: clean(v) for k, v in asdict(r).items()} for r in results]
    return json.dumps(data, default=str, allow_nan=False).replace("</", "<\\/")


def _median_row(results: Sequence[Result]) -> str:
    cells = []
    for key, _, _, decimals in REPORT_COLUMNS:
        vals = [v for v in (_number(getattr(r, key)) for r in results)
                if v is not None]
        cells.append(f'<td class="num">{statistics.median(vals):.{decimals}f}</td>'
                     if vals else '<td class="num na">-</td>')
    return ('<tr><td></td><th scope="row">Median</th>' + "".join(cells)
            + '<td></td><td></td><td></td></tr>')


def write_html_report(results: Sequence[Result], html_path: str,
                      audio_paths: Sequence[str] | None = None,
                      errors: Sequence[tuple[str, str]] | None = None,
                      title: str = "DEBUSSY report") -> None:
    """Write a self-contained HTML page with one row per analysed file.

    Parameters
    ----------
    results
        The :class:`~debussy.Result` objects to tabulate, in display order.
    html_path
        Where to write the page. Parent folders must exist.
    audio_paths
        Path to the audio behind each result, same length and order as
        ``results``; used for the players. Defaults to ``Result.file``, which
        holds only the base name, so pass the paths when the report is not
        written next to the audio.
    errors
        ``(path, message)`` for files that could not be analysed. They are
        listed with a player so they can still be heard.
    title
        Page title and heading.
    """
    from . import __version__

    results = list(results)
    errors = list(errors or [])
    if audio_paths is None:
        audio_paths = [r.file for r in results]
    audio_paths = list(audio_paths)
    if len(audio_paths) != len(results):
        raise ValueError(f"audio_paths has {len(audio_paths)} entries for "
                         f"{len(results)} results")
    html_dir = Path(html_path).resolve().parent
    esc = html.escape

    head = "".join(
        f'<th scope="col" class="num sortable" data-k="{i + 2}">{esc(label)}'
        + (f'<span class="unit">{esc(unit)}</span>' if unit else "") + "</th>"
        for i, (_, label, unit, _) in enumerate(REPORT_COLUMNS))
    n_num = len(REPORT_COLUMNS)

    rows = []
    for r, path in zip(results, audio_paths, strict=True):
        flags = _flags(r)
        flag_html = "".join(f'<span class="flag">{esc(f)}</span>' for f in flags)
        notes = _notes_html(r.notes)
        rows.append(
            f'<tr data-name="{esc(os.path.basename(path).lower())}">'
            f'<td><button class="play" type="button" aria-label="Play">Play</button>'
            f'<audio preload="none" src="{esc(_audio_src(path, html_dir))}"></audio></td>'
            f'<th scope="row" class="file" data-v="{esc(os.path.basename(path).lower())}">'
            f'{esc(os.path.basename(path))}</th>'
            + "".join(_cell(r, k, d) for k, _, _, d in REPORT_COLUMNS)
            + f'<td class="txt">{esc(str(r.lyrics))} / {esc(str(r.delivery))}</td>'
            f'<td class="txt" data-v="{len(flags)}">{flag_html}</td>'
            f'<td class="txt notes">{notes}</td></tr>')
    for path, msg in errors:
        rows.append(
            f'<tr class="error" data-name="{esc(os.path.basename(path).lower())}">'
            f'<td><button class="play" type="button" aria-label="Play">Play</button>'
            f'<audio preload="none" src="{esc(_audio_src(path, html_dir))}"></audio></td>'
            f'<th scope="row" class="file" data-v="{esc(os.path.basename(path).lower())}">'
            f'{esc(os.path.basename(path))}</th>'
            f'<td colspan="{n_num + 3}" class="txt">Not analysed: {esc(msg)}</td></tr>')

    uncal = [r for r in results if (r.notes or "").startswith(UNCALIBRATED_NOTE)]
    summary = (f"{len(results)} file(s) analysed"
               + (f", {len(errors)} failed" if errors else "")
               + (". LAeq is in dBFS-A (uncalibrated)" if uncal and
                  len(uncal) == len(results) else
                  f". LAeq is uncalibrated (dBFS-A) for {len(uncal)} file(s)"
                  if uncal else "")
               + f". DEBUSSY {esc(__version__)}, "
               + esc(datetime.now().strftime("%Y-%m-%d %H:%M")) + ".")
    page = _TEMPLATE.format(
        title=esc(title), summary=summary, head=head,
        rows="\n".join(rows),
        foot=_median_row(results) if results else "",
        min_s=f"{TEMPO_TEST_MIN_DURATION_S:.0f}",
        data=_results_json(results),
    )
    Path(html_path).write_text(page, encoding="utf-8")


_TEMPLATE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
:root {{
  --bg: #ffffff; --fg: #1d1d1f; --muted: #6b6b70; --line: #e2e2e6;
  --head: #f5f5f7; --hi: #fff4d6; --flag: #8a4b00; --flag-bg: #fdeccc;
  --err: #a1260d; --accent: #1f5fbf;
}}
@media (prefers-color-scheme: dark) {{
  :root {{
    --bg: #161618; --fg: #ececf0; --muted: #9a9aa2; --line: #2e2e33;
    --head: #1f1f23; --hi: #3a3214; --flag: #f3c27a; --flag-bg: #3b2a10;
    --err: #ff8a70; --accent: #7fb0ff;
  }}
}}
* {{ box-sizing: border-box; }}
body {{ margin: 0; padding: 16px; background: var(--bg); color: var(--fg);
  font: 14px/1.45 -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; }}
h1 {{ font-size: 20px; margin: 0 0 4px; }}
p.summary {{ margin: 0 0 12px; color: var(--muted); }}
.bar {{ display: flex; flex-wrap: wrap; gap: 12px; align-items: center; margin: 0 0 12px; }}
.bar input[type=search] {{ padding: 6px 8px; min-width: 220px; border: 1px solid var(--line);
  border-radius: 6px; background: var(--bg); color: var(--fg); }}
.wrap {{ overflow-x: auto; border: 1px solid var(--line); border-radius: 8px; }}
table {{ border-collapse: collapse; width: 100%; }}
th, td {{ padding: 6px 8px; border-bottom: 1px solid var(--line); vertical-align: top; }}
thead th {{ position: sticky; top: 0; background: var(--head); text-align: left;
  font-weight: 600; white-space: nowrap; }}
th.sortable {{ cursor: pointer; }}
th.sortable[aria-sort=ascending]::after {{ content: " (asc)"; color: var(--muted); }}
th.sortable[aria-sort=descending]::after {{ content: " (desc)"; color: var(--muted); }}
.unit {{ display: block; font-weight: 400; color: var(--muted); font-size: 12px; }}
.num {{ text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }}
.na {{ color: var(--muted); }}
.unverified {{ color: var(--muted); font-style: italic; }}
th.file {{ font-weight: 500; text-align: left; white-space: nowrap; }}
.notes {{ color: var(--muted); font-size: 12px; min-width: 120px; max-width: 420px; }}
.notes summary {{ cursor: pointer; color: var(--accent); }}
.flag {{ display: inline-block; margin: 0 4px 2px 0; padding: 0 6px; border-radius: 4px;
  background: var(--flag-bg); color: var(--flag); font-size: 12px; white-space: nowrap; }}
tr.error td {{ color: var(--err); }}
tr.playing {{ background: var(--hi); }}
tfoot th, tfoot td {{ font-weight: 600; background: var(--head); }}
button.play {{ min-width: 52px; padding: 3px 8px; border: 1px solid var(--line); border-radius: 6px;
  background: var(--bg); color: var(--accent); cursor: pointer; }}
footer {{ margin-top: 12px; color: var(--muted); font-size: 12px; }}
</style>
</head>
<body>
<h1>{title}</h1>
<p class="summary">{summary}</p>
<div class="bar">
  <input type="search" id="filter" placeholder="Filter by file name" aria-label="Filter by file name">
  <label><input type="checkbox" id="autonext" checked> Play the next row when one ends</label>
  <span id="count"></span>
</div>
<div class="wrap">
<table id="t">
<thead><tr><th scope="col"></th><th scope="col" class="sortable" data-k="1">File</th>{head}
<th scope="col">Lyrics / delivery</th><th scope="col" class="sortable" data-k="-2">Flags</th><th scope="col">Notes</th></tr></thead>
<tbody>
{rows}
</tbody>
<tfoot>{foot}</tfoot>
</table>
</div>
<footer>Click a column header to sort. "withheld" means the tempo test found no
pulse. Tempi in grey italics come from clips shorter than {min_s} s, below the
length the tempo test was validated on. Audio is played from its original
location, relative to this file.</footer>
<script type="application/json" id="debussy-results">{data}</script>
<script>
(function () {{
  var tbody = document.querySelector("#t tbody");
  var filter = document.getElementById("filter");
  var count = document.getElementById("count");
  function rows() {{ return Array.prototype.slice.call(tbody.rows); }}
  function visible() {{ return rows().filter(function (r) {{ return r.style.display !== "none"; }}); }}
  function updateCount() {{ count.textContent = visible().length + " of " + rows().length + " shown"; }}
  filter.addEventListener("input", function () {{
    var q = filter.value.trim().toLowerCase();
    rows().forEach(function (r) {{ r.style.display = !q || r.dataset.name.indexOf(q) >= 0 ? "" : "none"; }});
    updateCount();
  }});
  document.querySelectorAll("th.sortable").forEach(function (th) {{
    th.addEventListener("click", function () {{
      var k = parseInt(th.dataset.k, 10);
      var asc = th.getAttribute("aria-sort") !== "ascending";
      document.querySelectorAll("th.sortable").forEach(function (o) {{ o.removeAttribute("aria-sort"); }});
      th.setAttribute("aria-sort", asc ? "ascending" : "descending");
      var sorted = rows().sort(function (a, b) {{
        var ca = k < 0 ? a.cells[a.cells.length + k] : a.cells[k];
        var cb = k < 0 ? b.cells[b.cells.length + k] : b.cells[k];
        var va = ca && ca.dataset.v !== undefined ? ca.dataset.v : "";
        var vb = cb && cb.dataset.v !== undefined ? cb.dataset.v : "";
        if (va === "" && vb === "") return 0;
        if (va === "") return 1;
        if (vb === "") return -1;
        var na = parseFloat(va), nb = parseFloat(vb);
        var c = (!isNaN(na) && !isNaN(nb)) ? na - nb : va.localeCompare(vb);
        return asc ? c : -c;
      }});
      sorted.forEach(function (r) {{ tbody.appendChild(r); }});
    }});
  }});
  function stopAll(except) {{
    document.querySelectorAll("#t audio").forEach(function (a) {{
      if (a !== except && !a.paused) {{ a.pause(); a.currentTime = 0; }}
    }});
  }}
  rows().forEach(function (row) {{
    var btn = row.querySelector("button.play");
    var audio = row.querySelector("audio");
    btn.addEventListener("click", function () {{
      if (audio.paused) {{ stopAll(audio); audio.play(); }} else {{ audio.pause(); }}
    }});
    audio.addEventListener("play", function () {{ row.classList.add("playing"); btn.textContent = "Stop"; }});
    audio.addEventListener("pause", function () {{ row.classList.remove("playing"); btn.textContent = "Play"; }});
    audio.addEventListener("error", function () {{ btn.textContent = "Missing"; btn.disabled = true; }});
    audio.addEventListener("ended", function () {{
      row.classList.remove("playing"); btn.textContent = "Play";
      if (!document.getElementById("autonext").checked) return;
      var v = visible(), i = v.indexOf(row);
      if (i >= 0 && i + 1 < v.length) v[i + 1].querySelector("button.play").click();
    }});
  }});
  updateCount();
}})();
</script>
</body>
</html>
"""
