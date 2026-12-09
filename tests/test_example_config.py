import tomllib
from pathlib import Path

from overview.config import parse_config

ROOT = Path(__file__).resolve().parent.parent
# public/ in the private repository, the root in the public copy.
EXAMPLE = next(p for p in (ROOT / "public", ROOT) if (p / "config.example.toml").exists())


def test_the_example_config_parses_with_every_top_level_key(tmp_path):
    data = tomllib.loads((EXAMPLE / "config.example.toml").read_text(encoding="utf-8"))
    cfg = parse_config(data, tmp_path)
    assert cfg.git_authors and cfg.worktree_roots and cfg.vault and cfg.agents
    assert cfg.project_roots and cfg.goals and cfg.feeds and cfg.mail_accounts
