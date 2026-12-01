"""Checks what a run hands back against its role's form.

Everything a run returns is untrusted: the agent may have been fooled by what it read. These are
pure functions. Each takes the run's output and what is needed to check it, and returns
(form, "") with only the known fields, cleaned, or (None, reason). A field over its size fails
the whole form; it is never cut to fit. Unknown fields are dropped.

Every role may instead answer {"incident": n, "unsure": "..."}: it stopped because it could not
tell, which is a valid outcome and not a failure.

The Lookout's form, per incident:

    incident     an id from the job
    level        1-4
    class        bug-ours | external | server | data | security | noise
    confidence   high | medium | low
    summary      at most 300 characters: what happened
    cause        at most 500; `file` (a path in the code) and `line` optional, checked to exist
    evidence     at most 5 strings, each one of the incident's stored sample lines
    fixable      yes | no | unsure
    affected     users | nobody | unknown
    needs        at most 5 strings of at most 160: what the owner must do
    noise_rule   optional: `contains` (8-120 characters, must occur in a sample line) and `reason`

The Engineer's: incident, summary (at most 500), test_added (a path, optional). The Gunner's:
incident, verdict (approve | changes), checked and problems (at most 6 each, of 200 and 300).
"""

import re

CLASSES = ("bug-ours", "external", "server", "data", "security", "noise")
CONFIDENCE = ("high", "medium", "low")
FIXABLE = ("yes", "no", "unsure")
AFFECTED = ("users", "nobody", "unknown")
PATH = re.compile(r"^(?!/)(?!.*(?:^|/)\.\.(?:/|$))[A-Za-z0-9_.@+-][A-Za-z0-9_./@+ -]{0,199}$")
# Control characters, the line and paragraph separators, zero-width characters and direction overrides.
CONTROL = re.compile("[\x00-\x1f\x7f-\x9f  ​-‏‪-‮⁦-⁩﻿]")


class Bad(ValueError):
    pass


def text(value, limit: int, *, name: str, empty: bool = False) -> str:
    """One line of at most `limit` characters: control characters and line breaks out, ends trimmed."""
    if not isinstance(value, str):
        raise Bad(f"{name}: not text")
    value = re.sub(r"\s+", " ", CONTROL.sub(" ", value[:limit * 4 + 4])).strip()   # far over its size fails below, uncleaned
    if len(value) > limit:
        raise Bad(f"{name}: over {limit} characters")
    if not value and not empty:
        raise Bad(f"{name}: empty")
    return value


def texts(value, count: int, limit: int, *, name: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise Bad(f"{name}: not a list")
    if len(value) > count:
        raise Bad(f"{name}: more than {count}")
    return [text(v, limit, name=name) for v in value]


def choice(value, allowed: tuple, *, name: str) -> str:
    if not isinstance(value, str) or value not in allowed:
        raise Bad(f"{name}: not one of {', '.join(allowed)}")
    return value


def number(value, low: int, high: int, *, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise Bad(f"{name}: not a whole number {low}-{high}")
    return value


def path(value, *, name: str, exists=None) -> str:
    value = text(value, 200, name=name)
    if not PATH.match(value):
        raise Bad(f"{name}: not a path inside the code")
    if exists is not None and not exists(value):
        raise Bad(f"{name}: no such file in the code")
    return value


def incident_id(value, job_incidents) -> int:
    value = number(value, 1, 2**62, name="incident")
    if value not in set(job_incidents):
        raise Bad("incident: not one of the job's")
    return value


def _unsure(output: dict, job_incidents) -> dict | None:
    if "unsure" not in output:
        return None
    return {"incident": incident_id(output.get("incident"), job_incidents),
            "unsure": text(output["unsure"], 300, name="unsure")}


def _checked(build):
    """Wraps a form builder: any Bad becomes (None, reason), anything else that breaks too."""
    def run(output, *args, **kwargs):
        if not isinstance(output, dict):
            return None, "the output is not an object"
        try:
            return build(output, *args, **kwargs), ""
        except Bad as ex:
            return None, str(ex)
        except (TypeError, ValueError, KeyError, AttributeError, RecursionError) as ex:
            return None, f"malformed: {type(ex).__name__}"
    return run


def stored_sample(line, stored) -> str | None:
    """The stored sample an evidence line stands for, or None. An agent copies a line as the tool
    that showed it wrote it, with a line number or a time and a source in front, so a line that
    ends with a stored sample counts as that sample. Only the stored text is ever kept."""
    if not isinstance(line, str):
        return None
    line = line.strip()
    if line in stored:
        return line
    ends = [s for s in stored if len(s.strip()) >= 8 and line.endswith(s.strip())]
    return max(ends, key=len) if ends else None


def _verdict(v, job_incidents, samples: dict, exists) -> dict:
    if not isinstance(v, dict):
        raise Bad("a verdict is not an object")
    unsure = _unsure(v, job_incidents)
    if unsure:
        return unsure
    inc = incident_id(v.get("incident"), job_incidents)
    stored = set(samples.get(inc, ()))
    form = {
        "incident": inc,
        "level": number(v.get("level"), 1, 4, name="level"),
        "class": choice(v.get("class"), CLASSES, name="class"),
        "confidence": choice(v.get("confidence"), CONFIDENCE, name="confidence"),
        "summary": text(v.get("summary"), 300, name="summary"),
        "fixable": choice(v.get("fixable"), FIXABLE, name="fixable"),
        "affected": choice(v.get("affected", "unknown"), AFFECTED, name="affected"),
        "needs": texts(v.get("needs"), 5, 160, name="needs"),
        "evidence": [],
    }
    cause = v.get("cause")
    where = cause if isinstance(cause, dict) else v          # {"text": ..., "file": ..., "line": ...} is taken too
    form["cause"] = text(cause.get("text") if isinstance(cause, dict) else cause, 500, name="cause")
    if where.get("file") is not None:
        form["file"] = path(where["file"], name="file", exists=exists)
        if where.get("line") is not None:
            form["line"] = number(where["line"], 1, 1_000_000, name="line")
    evidence = v.get("evidence") or []
    if not isinstance(evidence, list) or len(evidence) > 5:
        raise Bad("evidence: not a list of at most 5")
    for line in evidence:
        sample = stored_sample(line, stored)
        if sample is None:
            raise Bad("evidence: a line that is not one of the incident's stored samples")
        form["evidence"].append(sample)   # the stored line itself, never the agent's copy of it
    rule = v.get("noise_rule")
    if rule is not None:
        if not isinstance(rule, dict):
            raise Bad("noise_rule: not an object")
        contains = text(rule.get("contains"), 120, name="noise_rule.contains")
        if len(contains) < 8:
            raise Bad("noise_rule.contains: under 8 characters")
        if not any(contains in s for s in stored):
            raise Bad("noise_rule.contains: in none of the sample lines")
        form["noise_rule"] = {"contains": contains, "reason": text(rule.get("reason"), 200, name="noise_rule.reason")}
    return form


@_checked
def lookout(output: dict, job_incidents, samples: dict, exists=None) -> dict:
    """{"verdicts": [...]}, one per incident of the job at most; a single verdict may come bare.
    samples: incident id -> its stored sample lines. exists: path -> bool, in the copy of the code."""
    verdicts = output.get("verdicts", [output] if "incident" in output else None)
    if not isinstance(verdicts, list) or not verdicts:
        raise Bad("verdicts: missing")
    if len(verdicts) > len(set(job_incidents)):
        raise Bad("verdicts: more than the job's incidents")
    done = [_verdict(v, job_incidents, samples, exists) for v in verdicts]
    if len({v["incident"] for v in done}) != len(done):
        raise Bad("verdicts: one incident twice")
    return {"verdicts": done}


VERDICTS = ("approve", "changes")


@_checked
def engineer(output: dict, job_incidents, samples=None, exists=None) -> dict:
    """What the Engineer says about its change: a summary and the test it added. The change itself
    is the patch the runner made; which files changed, the commit and the pull request are the
    clerk's, never the agent's word. `test_added` is checked against the patch's files later."""
    unsure = _unsure(output, job_incidents)
    if unsure:
        return unsure
    form = {"incident": incident_id(output.get("incident"), job_incidents),
            "summary": text(output.get("summary"), 500, name="summary")}
    if output.get("test_added") not in (None, ""):
        form["test_added"] = path(output["test_added"], name="test_added")
    return form


@_checked
def gunner(output: dict, job_incidents, samples=None, exists=None) -> dict:
    """approve (with what was checked, and no problem) or changes (with at least one problem), or unsure."""
    unsure = _unsure(output, job_incidents)
    if unsure:
        return unsure
    form = {"incident": incident_id(output.get("incident"), job_incidents),
            "verdict": choice(output.get("verdict"), VERDICTS, name="verdict"),
            "checked": texts(output.get("checked"), 6, 200, name="checked"),
            "problems": texts(output.get("problems"), 6, 300, name="problems")}
    if form["verdict"] == "approve" and (form["problems"] or not form["checked"]):
        raise Bad("verdict: an approval names what was checked and no problem")
    if form["verdict"] == "changes" and not form["problems"]:
        raise Bad("verdict: changes without a problem")
    return form


# A role's name -> its checker.
FORMS = {"lookout": lookout, "engineer": engineer, "gunner": gunner}
