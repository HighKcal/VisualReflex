"""Keep repository skill entry points and runnable examples in sync with the real parser."""
from pathlib import Path
import re
import shlex
import unittest

from visualreflex.cli.main import catalogue

ROOT = Path(__file__).resolve().parents[2]
SKILLS = ROOT / ".agents" / "skills"


class CliSkillTests(unittest.TestCase):
    def test_distributed_skills_match_readme_and_local_links(self):
        readme = (ROOT / "README.md").read_text()
        files = sorted(SKILLS.glob("visualreflex-*/SKILL.md"))
        self.assertEqual(len(files), 4)
        for path in files:
            name = path.parent.name
            with self.subTest(skill=name):
                text = path.read_text()
                self.assertIn(f"({path.relative_to(ROOT)})", readme)
                self.assertTrue(text.startswith(f"---\nname: {name}\ndescription: "))
                meta = (path.parent / "agents/openai.yaml").read_text()
                self.assertIn(f'default_prompt: "${name} ', meta)
                for link in re.findall(r"\]\(([^)]+)\)", text):
                    target = (path.parent / link.partition("#")[0]).resolve()
                    self.assertTrue(target.is_relative_to(ROOT) and target.is_file(), link)

    def test_skill_command_templates_use_current_flags_and_required_options(self):
        parser = catalogue()
        # The guides also mention bare verbs and individual option fragments.
        # Only parse full examples. Never execute a line from Markdown.
        for path in SKILLS.glob("visualreflex-*/SKILL.md"):
            for snippet in re.findall(r"`([^`\n]+)`", path.read_text()):
                args = shlex.split(snippet)
                if args[0] == "./scripts/vr":
                    args.pop(0)
                    while args and args[0] in {"--json", "-p"}:
                        del args[:2 if args[0] == "-p" else 1]
                if len(args) < 2 or args[0].startswith("-") or "/" in args[0]:
                    continue
                with self.subTest(skill=path.parent.name, example=snippet):
                    self.assertIn(args[0], parser.commands)
                    self.assertIn(args[1], parser.commands[args[0]].commands)
                    if len(args) > 2:
                        for i, arg in enumerate(args):
                            if arg in {"--start", "--stop", "--item", "--rev", "--at"}:
                                args[i + 1] = "1"
                        command = parser.parse_args(args)
                        if command._parser.mode in {"create", "write"}:
                            self.assertTrue(getattr(command, "apply", False))
