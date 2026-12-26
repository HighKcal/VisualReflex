"""Check Codex's actual repository skill catalogue without accounts, model calls or network."""
import argparse
import json
from pathlib import Path
import shutil
import signal
import subprocess
from tempfile import TemporaryDirectory

APP = Path(__file__).resolve().parents[1]
ROOT = APP.parent


def call(server, method, params, ident=None):
    payload = {"method": method, "params": params}
    if ident is not None:
        payload["id"] = ident
    server.stdin.write(json.dumps(payload) + "\n")
    server.stdin.flush()
    if ident is None:
        return None
    for line in server.stdout:
        msg = json.loads(line)
        if msg.get("id") == ident:
            if "error" in msg:
                raise ValueError(msg["error"])
            return msg["result"]
    raise RuntimeError("Codex App Server가 응답을 보내기 전에 종료했습니다.")


def probe(executable, home):
    def limit(signum, frame):
        raise TimeoutError("skills/list 응답을 받지 못했습니다.")

    (home / ".codex").mkdir()
    (home / "tmp").mkdir()
    env = {"HOME": str(home), "CODEX_HOME": str(home / ".codex"), "PATH": "/usr/bin:/bin",
           "LANG": "C.UTF-8", "TMPDIR": str(home / "tmp"), "XDG_CONFIG_HOME": str(home / "config")}
    command = ["unshare", "--user", "--map-root-user", "--net", executable, "app-server", "--stdio"]
    dirs = [str(ROOT), str(APP), str(APP / "src" / "visualreflex"), str(home)]
    before = signal.signal(signal.SIGALRM, limit)
    try:
        with subprocess.Popen(command, cwd=ROOT, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              text=True, encoding="utf-8") as server:
            try:
                signal.alarm(30)
                info = call(server, "initialize", {"clientInfo": {"name": "visualreflex_qa",
                                                                 "title": "VisualReflex QA", "version": "1.0"}}, 1)
                call(server, "initialized", {})
                result = call(server, "skills/list", {"cwds": dirs, "forceReload": True}, 2)
                server.stdin.close()
                server.wait(timeout=8)
            finally:
                signal.alarm(0)
                if server.poll() is None:
                    server.kill()
    finally:
        signal.signal(signal.SIGALRM, before)
    expected = {p.parent.name: p for p in (ROOT / ".agents/skills").glob("visualreflex-*/SKILL.md")}
    checks = []
    for row in result["data"]:
        cwd = row["cwd"]
        active = {s["name"]: s for s in row["skills"] if s["name"].startswith("visualreflex-")}
        wanted = expected if cwd in dirs[:-1] else {}
        valid = (active.keys() == wanted.keys() and not row.get("errors")
                 and all(Path(active[k]["path"]).resolve() == p and active[k]["enabled"] and
                         active[k]["scope"] == "repo" and active[k]["description"] for k, p in wanted.items()))
        checks.append(dict(cwd=cwd if cwd in dirs[:-1] else "outside", skills=sorted(active),
                           errors=row.get("errors", []), ok=valid))
    passed = (bool(expected) and sorted(r["cwd"] for r in result["data"]) == sorted(dirs)
              and all(r["ok"] for r in checks))
    return dict(ok=passed, user_agent=info["userAgent"], network="isolated", method="skills/list", checks=checks)


def main():
    parser = argparse.ArgumentParser(description="Ubuntu 격리 환경에서 저장소 스킬 탐색만 점검합니다.")
    parser.add_argument("--codex", default=shutil.which("codex"), help="Codex 실행 파일의 위치")
    args = parser.parse_args()
    if not args.codex or not Path(args.codex).is_file():
        parser.error("--codex로 기존 실행 파일 경로를 지정하세요.")
    if not shutil.which("unshare"):
        parser.error("네트워크를 격리할 수 없어 실행하지 않았습니다.")
    with TemporaryDirectory(prefix="vr-discovery-") as temp:
        report = probe(str(Path(args.codex).absolute()), Path(temp))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
