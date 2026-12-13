"""The TOML examples in docs/tree.md, docs/en/tree.md and config.example.toml load with load_config (a wrong example once shipped in the docs)."""
import re
import tempfile
import unittest
from pathlib import Path

from sampan.config import load_config

ROOT = Path(__file__).resolve().parent.parent
BASE = """version = 1

[profiles.work-a]
config_dir = "~/.claude-a"
default = true

[profiles.work-b]
config_dir = "~/.claude-b"
"""
BLOCK = re.compile(r"```toml\n(.*?)```", re.S)


def load(text):
    tmp = Path(tempfile.mkdtemp())
    path = tmp / "config.toml"
    path.write_text(text)
    return load_config(path, home=tmp / "home", state_dir=tmp / "state")


class DocsExamplesTest(unittest.TestCase):
    def test_every_toml_block_in_the_tree_docs_loads_and_says_what_the_text_says(self):
        for name in ("docs/tree.md", "docs/en/tree.md"):
            blocks = BLOCK.findall((ROOT / name).read_text())
            self.assertTrue(blocks, name)
            for i, block in enumerate(blocks):
                with self.subTest(doc=name, block=i):
                    cfg = load(BASE + block)
                    self.assertTrue(cfg.tree.explicit)
                    if "[limits.owners]" not in block:  # the 0.37 keys block: only [tree], and no value may be wrong
                        self.assertEqual(cfg.tree.problems, ())
                        self.assertEqual(cfg.tree.unknown, ())
                        continue
                    self.assertEqual(dict(cfg.limits.owners), {"alice": ("work-a",), "bob": ("work-b",)})
                    self.assertEqual(cfg.notify["alice"].command, ("/path/to/notify-script", "--to", "alice"))
                    self.assertEqual(cfg.notify["alice"].problems, ())
                    self.assertEqual(cfg.tree.problems, ())

    def test_config_example_loads_as_it_is_and_with_the_tree_and_notify_lines_uncommented(self):
        text = (ROOT / "config.example.toml").read_text()
        load(text)
        lines = []
        for line in text.splitlines():
            m = re.match(r"# (\[tree\]|\[notify\.\w+\]|mode = .*|owner = .*|root = .*|command = .*|timeout_s = .*)$", line.split("   #")[0].rstrip())
            lines.append(line[2:] if m else line)
        cfg = load("\n".join(lines))
        self.assertTrue(cfg.tree.explicit)
        self.assertEqual(cfg.notify["alice"].problems, ())


if __name__ == "__main__":
    unittest.main()
