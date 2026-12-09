"""AI-job repair: reproduce the failing call ONCE on a hand-made listing and keep its raw output privately.

The repair job never keeps the AI's raw answers between runs (they can quote listing descriptions, and the analysis
store goes to the public data branch). Instead, for a candidate `ai:photos.analyse` or `ai:summary`
(engine/repair/candidates.py ai_records), this makes exactly one call through the job's own code path, with its own
prompts, schema, flags and checks, on a listing invented here (HANDMADE: three plain grey pictures and a made-up
description; no listing data, no image server, no publisher), and saves the command's raw stdout and stderr under the
work folder in $RUNNER_TEMP, never in the repository, a log, an artifact or the pull request. The gate's leak check
treats these files exactly like saved pages, and its replay check runs the patched parser over them.

Outcomes (fixed words; the codes are the run log's):
  saved        the failure happened again (a non-temporary code): the draft goes on with the saved output
  temporary    a usage limit, a timeout or the command unavailable: no draft this run, the attempt is not counted
  healed       the call worked on the hand-made listing: no draft (the job's failure may need its real listings)
  report_only  it failed in a way the editable code (engine/ai_answers.py) cannot fix: the command's flags changed,
               or the answers fail the tag checks (validate_tags), or our own error outside the answer code:
               "needs a person", with the diagnosis
"""
import binascii
import json
import re
import struct
import subprocess
import zlib
from pathlib import Path

from .. import ai_health, runlog

LABELS = ("KQTW", "MZRB", "HXPD")   # the photos' labels (fixed, so the gate's replay sees the same ones)
SUMMARY_LABELS = ("AJ",)
HANDMADE_ROW = {
    "url": "https://example.invalid/repair-evidence/listing-1", "address": "1 Sample Q St, Philadelphia, PA 19106",
    "price": 300000, "date": "2026-03-10", "source": "repair-evidence",
    "photos": [f"https://example.invalid/repair-evidence/photo-{i}" for i in range(1, 4)],
    "description": ("Invented listing for a software self-check: a two-bedroom brick rowhome with a new roof put on "
                    "in 2024, a finished basement and a small rear yard. No real home is described here."),
}
HANDMADE_HOME = {"url": HANDMADE_ROW["url"], "address": HANDMADE_ROW["address"], "price": 300000, "beds": 2,
                 "baths": 1, "type": "Rowhome", "date": "2026-03-10", "source": "repair-evidence",
                 "description": HANDMADE_ROW["description"], "_city": "philadelphia", "_places": ["Philadelphia"]}
FLAG_TEXT = re.compile(r"unknown option|unrecognized option|unexpected argument|invalid option|error: option|"
                       r"unknown flag|no such option", re.I)


def grey_png(shade, width=96, height=72):
    """A plain grey PNG (no file read, no network)."""
    raw = b"".join(b"\x00" + bytes([shade]) * (width * 3) for _ in range(height))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", binascii.crc32(kind + data) & 0xffffffff)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def handmade_loader(url):
    n = int(url.rsplit("-", 1)[-1]) if url.rsplit("-", 1)[-1].isdigit() else 1
    return grey_png(90 + 40 * n), "png"


def manifest_input(component):
    if component == "photos.analyse":
        return {"row": HANDMADE_ROW, "labels": list(LABELS)}
    return {"home": {k: v for k, v in HANDMADE_HOME.items()}, "text": HANDMADE_HOME["description"],
            "labels": list(SUMMARY_LABELS)}


def _code(found):
    return runlog.code(*found)


def call_photos(run, check_binary=True):
    """One tagging call through listing_analysis.analyse_photos (its own prompt, schema, flags and validate_tags)."""
    from .. import listing_analysis as la

    class CLI(la.ClaudeCLI):
        def available(self):
            return super().available() if check_binary else True
    backend = CLI(model=la.DEFAULT_MODEL, run=run)
    try:
        la.analyse_photos(HANDMADE_ROW, backend, len(LABELS), loader=handmade_loader, crop_dir=None, cropper=None,
                          compare=False, labeller=lambda n: list(LABELS[:n]))
    except la.UsageLimit:
        return ("ai", "usage_limit"), None
    except la.BackendUnavailable:
        return ("ai", "unavailable"), None
    except (ValueError, OSError) as exc:
        return runlog.classify(exc, ai=True), None
    except Exception as exc:   # our own fault in the answer-handling code
        return ("internal", type(exc).__name__), ai_health.where_of(exc)
    return None, None


def call_summary(run, check_binary=True):
    """One summary call through listing_summary.summarise (its own prompt, schema, flags and fact checks)."""
    from .. import ai_answers, listing_summary as ls

    class CLI(ls.SummaryCLI):
        def available(self):
            return super().available() if check_binary else True
    backend = CLI(model=ls.MODEL, run=run)
    asker = ls.Asker(backend, 1, None, log=lambda *a: None)
    keep = ls.photo_labels
    ls.photo_labels = lambda n, rand=None: list(SUMMARY_LABELS[:n])
    try:
        got = ls.summarise([(dict(HANDMADE_HOME), HANDMADE_HOME["description"])], asker, reask_max=0,
                           log=lambda *a: None)
    except ls.UsageLimit:
        return ("ai", "usage_limit"), None, None
    except ls.BackendUnavailable:
        return ("ai", "unavailable"), None, None
    except Exception as exc:
        return ("internal", type(exc).__name__), ai_health.where_of(exc), None
    finally:
        ls.photo_labels = keep
    if asker.failed:
        code = sorted(asker.fail_reasons)[0]
        kind, _, reason = code.partition("/")
        return (kind, reason), None, None
    if 0 not in got:
        return None, None, ai_answers   # judged from the raw output by the caller
    return None, None, None


def capture(selection, out_dir, run=subprocess.run, check_binary=True):
    """Make the one call and save its raw output. Returns {"outcome", "code", "why"} (fixed words and codes).
    `run`: subprocess.run (tests and the canary pass a stand-in, with check_binary False)."""
    component = selection.get("component")
    if component not in ai_health.COMPONENTS:
        return {"outcome": "report_only", "code": None, "why": "unknown component"}
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    calls = []

    def capturing(cmd, **kwargs):
        if calls:   # one call only: anything more is answered as a failure without running anything
            raise subprocess.TimeoutExpired(cmd, 0)
        done = run(cmd, **kwargs)
        calls.append(done)
        return done

    where = None
    if component == "photos.analyse":
        found, where = call_photos(capturing, check_binary)
    else:
        found, where, judge = call_summary(capturing, check_binary)
        if found is None and judge is not None and calls:
            out, _ = judge.parse_output(calls[0].stdout)
            found = ("ai", "no_structured_answer") if judge.structured(out, None) is None else ("ai", "unreadable_answer")
    entries = []
    for i, done in enumerate(calls[:1], 1):
        for stream in ("stdout", "stderr"):
            name = f"{i:02d}-call.{stream}.txt"
            (out_dir / name).write_text(str(getattr(done, stream, "") or ""))
            entries.append({"file": name, "stream": stream})
    code = _code(found) if found else None
    manifest = {"component": component, "target": selection.get("target"), "code": code,
                "returncode": calls[0].returncode if calls else None, "calls": len(calls), "entries": entries,
                "input": manifest_input(component)}
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=1))
    if found is None:
        return {"outcome": "healed", "code": None, "why": "the call worked on a hand-made listing"}
    if ai_health.is_temporary(code):
        return {"outcome": "temporary", "code": code, "why": runlog.words(found[1])}
    text = "".join(str(getattr(c, s, "") or "")[-4000:] for c in calls for s in ("stderr", "stdout"))
    if found == ("ai", "cli_error") and FLAG_TEXT.search(text):
        return {"outcome": "report_only", "code": code,
                "why": "the command's flags changed (they are set in the big files, which the job may not edit)"}
    if component == "photos.analyse" and (found == ("ai", "unreadable_answer") or found[0] == "parse"):
        return {"outcome": "report_only", "code": code,
                "why": "the answers fail the tag checks (validate_tags, which the job may not edit)"}
    if found[0] == "internal" and where != "answers":
        return {"outcome": "report_only", "code": code,
                "why": "our own error outside the answer-reading code (engine/ai_answers.py)"}
    return {"outcome": "saved", "code": code, "why": runlog.words(found[1]) if found[0] != "internal" else
            f"our own error ({found[1]}) in the answer-reading code"}
