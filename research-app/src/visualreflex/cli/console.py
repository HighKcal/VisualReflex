"""Compact terminal views for the most common queries. JSON is the full wire format."""
from ..labels import OUTCOMES, RISKS, STATES
from .common import encode


def _line(text):
    # Keep a filename or annotation on one line even on a terminal that interprets controls.
    return "".join(c if c.isprintable() else " " for c in text)


def _counts(items, names):
    return " · ".join(f"{names.get(k, k)} {v:,}" for k, v in sorted(items.items())) or "없음"


def _status(data):
    v, labels, releases = data["videos"], data["labels"], data["releases"]
    lines = [
        f'{data["name"]}  ·  {data["id"]}',
        str(data["path"]),
        f'영상   활성 {v["active"]:,}편 {v["active_frames"]:,}장 · 미작업 {v["unworked"]:,}편 · 보관 {v["archived"]:,}편',
        f'원장   사건 {labels["events"]:,}개 · 주석 {labels["total"]:,}건 · 이력 {labels["revisions"]:,}건',
        f'검수   유효 승인 {labels["approved_current"]:,}건 · 대기·작성 등 {labels["pending"]:,}건'
        f' (재검수 {labels["stale"]:,}건 포함)',
        "승인 주석의 접촉   " + _counts(labels["approved_outcome"], OUTCOMES),
        "승인 주석의 위험   " + _counts(labels["approved_risk"], RISKS),
        f'저장 구간 {data["marks"]:,}개 · 고정 판본 {releases["total"]:,}개',
    ]
    if latest := releases["latest"]:
        lines.append(f'최근 판본   {latest["id"][:12]}  {latest["name"]}')
    return lines + [data["scope"]]


def _row(command, r):
    if command == "label events":
        return (f'{r["event"]}  영상 {len(r["assets"])}편 · 주석 {r["labels"]}건 · 검수 필요 {r["pending"]}건'
                f'  |  위험 {_counts(r["risk"], RISKS)}')
    prefix = r["id"][:12] + "  "
    if command == "label list":
        state = "재검수 필요" if r["stale"] else STATES[r["state"]]
        return (prefix + f'r{r["rev"]} {state}  {r["event"]} / {r["subject"]} / {r["target"]}  '
                f'{r["asset"][:12]} [{r["start"]},{r["stop"]})  '
                f'접촉 {OUTCOMES[r["outcome"]]} · 위험 {RISKS[r["risk"]]}')
    if command == "mark list":
        return prefix + f'[{r["start"]},{r["stop"]})  {r["start_s"]}~{r["stop_s"]}초  {r["name"]}'
    if command == "release list":
        return prefix + f'{r["created"][:10]}  {r["name"]}'
    storage = "보관  " if r["archived"] else ""
    kind = r["origin"] if r["kind"] == "original" else r["kind"]
    return prefix + f'{storage}{r["name"]}  {r["frames"]:,}장 · {kind} · {r["rights"]} · 주석 {r["labels"]}건'


def render(command, data):
    if command in {"project status", "project demo", "study demo"}:
        lines = _status(data)
    elif command == "dataset fitness" and "details" not in data:
        lines = [f'연구 적격성 · {data["task"]} · 원장 {"통과" if data["catalog"]["eligible"] else "보류"}']
        for s in data["active_splits"]:
            c = data["counts"][s]
            lines.append(f'{s:<6} 출처 {c["groups"]}묶음 · {c["assets"]}편 {c["frames"]}장 · '
                         f'사건 {c["events"]}개 · 승인 주석 {c["labels"]}건')
        for name, result in data["questions"].items():
            reason = ", ".join(result["blocked_by"]) or "검사 조건 충족"
            lines.append(f"{name:<20} {reason}")
        lines.extend(data["catalog"]["issues"])
        lines.extend(f'{k} · {v["message"]} ({v["count"]})'
                     for k, v in data["findings"].items() if isinstance(v, dict))
        lines.extend(data["limits"])
        if "out" in data:
            lines.append(f'비공개 보고서   {data["out"]} · {data["report_sha256"]}')
    elif command == "system commands":
        lines = [f'{data["count"]}개 명령 · 세부 사용법은 각 명령 뒤에 --help']
        lines.extend(f'{r["command"]:<22} {r["mode"]:<10} {r["summary"]}' for r in data["items"])
    elif command in {"label list", "label events", "video list", "mark list", "release list"}:
        lines = [f'전체 {data["total"]:,}건 중 {len(data["items"]):,}건 · 전체 ID와 상세 필드는 --json']
        lines.extend(_row(command, item) for item in data["items"])
        if "scope" in data:
            lines.append(data["scope"])
        if data["next_offset"] is not None:
            lines.append(f'다음 페이지   --offset {data["next_offset"]}')
    else:
        return encode(data, pretty=True)
    return "\n".join(map(_line, lines))
