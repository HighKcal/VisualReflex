"""Supplementary investigation records. Never promote an observation to physical truth."""
from __future__ import annotations


def stream_truth(value, asset: str) -> dict:
    """Private evaluator data for one frozen original, outside the sequential RGB input."""
    tables = value["tables"]
    selected = set(value["included"])
    labels = {a["id"] for a in tables["annotations"] if a["asset"] == asset and a["id"] in selected}
    latest = {r["annotation"]: r for r in tables["revisions"] if r["annotation"] in labels}
    events = []
    for key in sorted(latest):
        r = latest[key]
        item = r["data"]
        events.append(dict(label=key, revision=r["rev"], event=item["event"], subject=item["subject"],
                           target=item["target"], interval=[item["start"], item["stop"]],
                           first_seen=item["first_seen"], contact=item["contact"], outcome=item["outcome"],
                           risk=item["risk"], movement=item["movement"], direction=item["direction"],
                           review=None))
    return dict(source=None, events=events, windows=[], unmarked="unknown")
