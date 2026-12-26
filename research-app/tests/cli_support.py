"""Exercise the real executable without relying on cwd, a display or a user's settings."""
import json
import os
from pathlib import Path
import subprocess

from test_releases import Workspace

VR = Path(__file__).resolve().parents[1] / "scripts/vr"


class CliCase(Workspace):
    def cli(self, *args, project=None, status=0, stdin=None):
        command = [str(VR), "-p", str(project if project is not None else self.p.root), "--json", *map(str, args)]
        env = {**os.environ, "XDG_CONFIG_HOME": str(self.root / "settings")}
        for key in ("DISPLAY", "WAYLAND_DISPLAY", "QT_QPA_PLATFORM", "PYTHONPATH"):
            env.pop(key, None)
        r = subprocess.run(command, cwd=self.root, env=env, input=stdin or "", capture_output=True,
                           timeout=120, text=True)
        detail = (command, r.returncode, r.stdout[-2400:], r.stderr[-800:])
        self.assertEqual(r.returncode, status, detail)
        self.assertEqual(len(r.stdout.splitlines()), 1, detail)
        result = json.loads(r.stdout)
        self.assertEqual(result["schema"], "visualreflex.cli/1")
        self.assertIs(result["ok"], status == 0, detail)
        return result
