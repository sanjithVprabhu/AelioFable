"""Standard XES emission, so any off-the-shelf mining tool can read our logs."""
from __future__ import annotations

from datetime import datetime, timezone
from xml.sax.saxutils import escape

from .events import Event


def _iso(ts_ns: int) -> str:
    return datetime.fromtimestamp(ts_ns / 1e9, tz=timezone.utc).isoformat()


def write_xes(events: list[Event], path: str) -> None:
    by_case: dict[str, list[Event]] = {}
    for e in events:
        by_case.setdefault(e.case_id, []).append(e)
    with open(path, "w") as f:
        f.write('<?xml version="1.0" encoding="UTF-8"?>\n')
        f.write('<log xes.version="1.0" xmlns="http://www.xes-standard.org/">\n')
        f.write('<extension name="Concept" prefix="concept" '
                'uri="http://www.xes-standard.org/concept.xesext"/>\n')
        f.write('<extension name="Time" prefix="time" '
                'uri="http://www.xes-standard.org/time.xesext"/>\n')
        for cid, evs in by_case.items():
            f.write(f'<trace><string key="concept:name" value="{escape(cid, {chr(34): "&quot;"})}"/>\n')
            for e in evs:
                name = e.activity if e.kind == "execute_tool" else e.kind
                f.write('<event>'
                        f'<string key="concept:name" value="{escape(name, {chr(34): "&quot;"})}"/>'
                        f'<date key="time:timestamp" value="{_iso(e.ts)}"/>'
                        '</event>\n')
            f.write('</trace>\n')
        f.write('</log>\n')
