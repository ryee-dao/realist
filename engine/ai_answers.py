"""Reading the Claude command's output and the model's answers: the only code an AI-job repair may change.

The photo analysis (engine/listing_analysis.py) and the listing summaries (engine/listing_summary.py) call `claude -p`
and read what it prints here:

  parse_output(stdout)        the result object and the rate-limit events from `--output-format json` or `stream-json`
  structured(out, default)    the model's structured answer inside that result object
  parse_answer / parse_rewrite   the summaries' answers (and headlines), by the call's own labels

Everything else stays in the big files and is never editable by the repair job (engine/repair/gate.py): the prompts
and response schemas, the command's flags and its locked-down tools, the checks on every answer (validate_tags, the
fact and summary checks) and the publishing rules. This module is pure on purpose: it imports only json and re, reads
no file and calls nothing, so a change here can only change how an answer is read, never what may be published. The
gate refuses a patch that makes it import anything else.
"""
import json
import re  # noqa: F401  (allowed for a repair that needs it)

MISSING = object()
STRUCTURED_KEY = "structured_output"


def parse_output(stdout):
    """(result object, rate-limit infos) from json or stream-json output. The result object is None when no line is
    a result (the caller treats that as a failed call)."""
    text = (stdout or "").strip()
    try:
        out = json.loads(text)
        if isinstance(out, dict):
            return out, []
    except ValueError:
        pass
    result, limits = None, []
    for line in text.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        if event.get("type") == "result":
            result = event
        elif event.get("type") == "rate_limit_event" and isinstance(event.get("rate_limit_info"), dict):
            limits.append(event["rate_limit_info"])
    return result, limits


def structured(out, default=MISSING):
    """The model's structured answer in a result object, or `default` when it has none (MISSING by default: the
    caller then raises its "no structured output" error)."""
    if not isinstance(out, dict) or STRUCTURED_KEY not in out:
        return default
    return out[STRUCTURED_KEY]


def parse_answer(answer, labels):
    """The summaries' first pass: {label: {"facts": list as the model gave it, "summary": text}} for the call's own
    labels (and "headline" when the answer has one: the combined call); anything else is ignored."""
    out = {}
    rows = answer.get("listings") if isinstance(answer, dict) else None
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict) and row.get("id") in labels and row["id"] not in out and isinstance(row.get("facts"), list):
            out[row["id"]] = {"facts": row["facts"], "summary": row.get("summary") if isinstance(row.get("summary"), str) else ""}
            if isinstance(row.get("headline"), str):     # the combined call's headline (listing_summary.COMBINED_SCHEMA)
                out[row["id"]]["headline"] = row["headline"]
    return out


def parse_rewrite(answer, labels, field="summary"):
    """The summaries' second pass: {label: {"summary": text}} for the call's own labels (``field="headline"``: the
    headline pass, {label: {"headline": text}})."""
    out = {}
    rows = answer.get("listings") if isinstance(answer, dict) else None
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict) and row.get("id") in labels and row["id"] not in out and isinstance(row.get(field), str):
            out[row["id"]] = {field: row[field]}
    return out
