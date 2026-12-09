"""Configuration: where the data lives and which folders and accounts to read.

The config file is user data, not code. It lives outside the repository
(`~/.config/overview/config.toml`) and is created by `overview init`.
"""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

AREAS = ("personal", "work", "school", "olympiad", "other")
ROOT_MODES = ("repos", "self")
FEED_KINDS = ("release", "lab", "olympiad", "tech", "world")


class ConfigError(ValueError):
    """The config file is missing a value or holds one that cannot be used."""


@dataclass(frozen=True)
class ProjectRoot:
    """A folder that holds projects.

    mode "repos": every git repository found up to `depth` levels below `path` is a project.
    mode "self": `path` itself is one project, git repository or not.
    """

    path: Path
    area: str
    mode: str = "repos"
    depth: int = 3


@dataclass(frozen=True)
class ExtraProject:
    """A project that is not a repository, defined by the folders that belong to it."""

    slug: str
    name: str
    area: str
    paths: tuple[Path, ...]


@dataclass(frozen=True)
class ClaudeAccount:
    name: str
    config_dir: Path


@dataclass(frozen=True)
class Feed:
    """An RSS or Atom feed. Kind "release" drops pre-releases and is shown as one line."""

    name: str
    url: str
    kind: str


@dataclass(frozen=True)
class Goal:
    """Something to reach: a day to count down to, or hours a week at the computer, on one
    project or area when it names one."""

    name: str
    day: date | None = None
    hours: float | None = None
    project: str | None = None
    area: str | None = None


@dataclass(frozen=True)
class MailAccount:
    """An IMAP inbox; its app password is the keyring secret `mail-<name>`."""

    name: str
    address: str
    host: str = "imap.gmail.com"


@dataclass(frozen=True)
class Config:
    data_dir: Path
    project_roots: tuple[ProjectRoot, ...] = ()
    worktree_roots: tuple[Path, ...] = ()
    extra_projects: tuple[ExtraProject, ...] = ()
    claude_accounts: tuple[ClaudeAccount, ...] = ()
    feeds: tuple[Feed, ...] = ()
    mail_accounts: tuple[MailAccount, ...] = ()
    goals: tuple[Goal, ...] = ()
    i4_user: str | None = None
    i4_url: str | None = None
    vault: Path | None = None
    git_authors: tuple[str, ...] = ()
    ccusage_cmd: tuple[str, ...] = ("pnpm", "dlx", "ccusage@20.1.2")
    agents: tuple[str, ...] = field(default=("claude", "codex", "opencode", "grok"))
    codex_home: Path = field(default_factory=lambda: Path.home() / ".codex")
    grok_home: Path = field(default_factory=lambda: Path.home() / ".grok")
    opencode_db: Path = field(
        default_factory=lambda: Path.home() / ".local/share/opencode/opencode.db"
    )

    @property
    def db_path(self) -> Path:
        return self.data_dir / "overview.sqlite"


def default_config_path(env: dict[str, str] | None = None) -> Path:
    env = os.environ if env is None else env
    if env.get("OVERVIEW_CONFIG"):
        return Path(env["OVERVIEW_CONFIG"]).expanduser()
    base = Path(env.get("XDG_CONFIG_HOME") or Path.home() / ".config").expanduser()
    return base / "overview" / "config.toml"


def default_data_dir(env: dict[str, str] | None = None) -> Path:
    env = os.environ if env is None else env
    if env.get("OVERVIEW_DATA_DIR"):
        return Path(env["OVERVIEW_DATA_DIR"]).expanduser()
    base = Path(env.get("XDG_DATA_HOME") or Path.home() / ".local" / "share").expanduser()
    return base / "overview"


def _path(value: object, key: str) -> Path:
    if not isinstance(value, str) or not value:
        raise ConfigError(f"{key} must be a non-empty string, got {value!r}")
    return Path(value).expanduser()


def _area(value: object, key: str) -> str:
    if value not in AREAS:
        raise ConfigError(f"{key} must be one of {', '.join(AREAS)}, got {value!r}")
    return str(value)


def _tables(data: dict, key: str) -> list[dict]:
    """The [[key]] tables of the file, or a ConfigError when the key holds something else
    (a [key] table, a list of strings)."""
    items = data.get(key, [])
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise ConfigError(f"{key} must be a list of tables, written [[{key}]] in the file")
    return items


def _feeds(items: list) -> tuple[Feed, ...]:
    feeds = []
    for i, item in enumerate(items):
        name, url, kind = item.get("name"), item.get("url"), item.get("kind")
        if not isinstance(name, str) or not name.strip():
            raise ConfigError(f"feeds[{i}].name must be a non-empty string")
        if not isinstance(url, str) or not url.startswith(("https://", "http://")):
            raise ConfigError(f"feeds[{i}].url must be an http(s) address, got {url!r}")
        if kind not in FEED_KINDS:
            raise ConfigError(
                f"feeds[{i}].kind must be one of {', '.join(FEED_KINDS)}, got {kind!r}"
            )
        feeds.append(Feed(name.strip(), url, kind))
    names = [f.name for f in feeds]
    if len(set(names)) != len(names):
        raise ConfigError(f"feeds names must be unique, got {names}")
    return tuple(feeds)


def _goals(items: list) -> tuple[Goal, ...]:
    goals = []
    for i, item in enumerate(items):
        name, day, hours = item.get("name"), item.get("date"), item.get("hours")
        if not isinstance(name, str) or not name.strip():
            raise ConfigError(f"goals[{i}].name must be a non-empty string")
        if (day is None) == (hours is None):
            raise ConfigError(f"goals[{i}] needs either date (a countdown) or hours (a week)")
        project, area = item.get("project"), item.get("area")
        if day is not None:
            if isinstance(day, str):
                try:
                    day = date.fromisoformat(day)
                except ValueError:
                    raise ConfigError(f"goals[{i}].date must be YYYY-MM-DD, got {day!r}") from None
            if not isinstance(day, date) or project or area:
                raise ConfigError(f"goals[{i}]: a countdown takes a date and nothing else")
            goals.append(Goal(name.strip(), day=day))
            continue
        if isinstance(hours, bool) or not isinstance(hours, int | float) or hours <= 0:
            raise ConfigError(f"goals[{i}].hours must be a number above 0, got {hours!r}")
        if project is not None and area is not None:
            raise ConfigError(f"goals[{i}] takes project or area, not both")
        if project is not None and (not isinstance(project, str) or not project):
            raise ConfigError(f"goals[{i}].project must be a project's slug")
        if area is not None:
            _area(area, f"goals[{i}].area")
        goals.append(Goal(name.strip(), hours=float(hours), project=project, area=area))
    return tuple(goals)


def _mail_accounts(items: list) -> tuple[MailAccount, ...]:
    accounts = []
    for i, item in enumerate(items):
        name, address = item.get("name"), item.get("address")
        if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,30}", name):
            raise ConfigError(
                f"mail_accounts[{i}].name must be lowercase letters, digits and -, got {name!r}"
            )
        if not isinstance(address, str) or "@" not in address:
            raise ConfigError(f"mail_accounts[{i}].address must be a mail address")
        host = item.get("host", "imap.gmail.com")
        if not isinstance(host, str) or not host:
            raise ConfigError(f"mail_accounts[{i}].host must be a host name")
        accounts.append(MailAccount(name, address.strip(), host))
    names = [a.name for a in accounts]
    if len(set(names)) != len(names):
        raise ConfigError(f"mail_accounts names must be unique, got {names}")
    return tuple(accounts)


def parse_config(data: dict, data_dir: Path) -> Config:
    """Build a Config from parsed TOML. Raises ConfigError naming the bad key."""
    roots = []
    for i, item in enumerate(_tables(data, "project_roots")):
        mode = item.get("mode", "repos")
        if mode not in ROOT_MODES:
            raise ConfigError(
                f"project_roots[{i}].mode must be one of {', '.join(ROOT_MODES)}, got {mode!r}"
            )
        roots.append(
            ProjectRoot(
                path=_path(item.get("path"), f"project_roots[{i}].path"),
                area=_area(item.get("area"), f"project_roots[{i}].area"),
                mode=mode,
                depth=int(item.get("depth", 3)),
            )
        )
    extras = []
    for i, item in enumerate(_tables(data, "extra_projects")):
        paths = item.get("paths", [])
        extras.append(
            ExtraProject(
                slug=str(item["slug"]),
                name=str(item.get("name", item["slug"])),
                area=_area(item.get("area", "other"), f"extra_projects[{i}].area"),
                paths=tuple(_path(p, f"extra_projects[{i}].paths") for p in paths),
            )
        )
    accounts = tuple(
        ClaudeAccount(
            name=str(item["name"]),
            config_dir=_path(item.get("config_dir"), f"claude_accounts[{i}].config_dir"),
        )
        for i, item in enumerate(data.get("claude_accounts", []))
    )
    names = [a.name for a in accounts]
    if len(set(names)) != len(names):
        raise ConfigError(f"claude_accounts names must be unique, got {names}")
    kwargs: dict = {
        "feeds": _feeds(_tables(data, "feeds")),
        "mail_accounts": _mail_accounts(_tables(data, "mail_accounts")),
        "goals": _goals(_tables(data, "goals")),
    }
    school = data.get("i4", {})
    if not isinstance(school, dict):
        raise ConfigError('i4 must be a table: [i4] with user = "..." and url = "https://..."')
    if "user" in school:
        user = school["user"]
        if not isinstance(user, str) or not re.fullmatch(
            r"-?[a-z]{2,20}\.[a-z]{2}(\d{2})?", user, re.I
        ):
            raise ConfigError(f"i4.user must be an i4 login name such as novak.ja21, got {user!r}")
        kwargs["i4_user"] = user
    if "url" in school:
        url = school["url"]
        if not isinstance(url, str) or not url.startswith("https://"):
            raise ConfigError(f"i4.url must be an https address, got {url!r}")
        kwargs["i4_url"] = url
    if "user" in school and "url" not in school:
        raise ConfigError(
            'i4.url is missing: your school\'s i4 address, such as "https://i4.example.cz/"'
        )
    if "git_authors" in data:
        authors = data["git_authors"]
        if not isinstance(authors, list) or not all(
            isinstance(a, str) and a.strip() for a in authors
        ):
            raise ConfigError("git_authors must be a list of non-empty strings")
        kwargs["git_authors"] = tuple(authors)
    if "ccusage_cmd" in data:
        cmd = data["ccusage_cmd"]
        if not isinstance(cmd, list) or not cmd or not all(isinstance(c, str) for c in cmd):
            raise ConfigError("ccusage_cmd must be a non-empty list of strings")
        kwargs["ccusage_cmd"] = tuple(cmd)
    if "agents" in data:
        kwargs["agents"] = tuple(str(a) for a in data["agents"])
    for key in ("codex_home", "grok_home", "opencode_db", "vault"):
        if key in data:
            kwargs[key] = _path(data[key], key)
    return Config(
        data_dir=data_dir,
        project_roots=tuple(roots),
        worktree_roots=tuple(_path(p, "worktree_roots") for p in data.get("worktree_roots", [])),
        extra_projects=tuple(extras),
        claude_accounts=accounts,
        **kwargs,
    )


def load_config(path: Path | None = None, data_dir: Path | None = None) -> Config:
    path = path or default_config_path()
    data_dir = data_dir or default_data_dir()
    if not path.exists():
        raise ConfigError(f"no config at {path}; run `overview init` to create it")
    with path.open("rb") as fh:
        return parse_config(tomllib.load(fh), data_dir)


DEFAULT_FEEDS = (
    Feed("Claude Code", "https://github.com/anthropics/claude-code/releases.atom", "release"),
    Feed("Codex", "https://github.com/openai/codex/releases.atom", "release"),
    Feed("OpenCode", "https://github.com/anomalyco/opencode/releases.atom", "release"),
    Feed("T3 Code", "https://github.com/pingdotgg/t3code/releases.atom", "release"),
    Feed("Omarchy", "https://github.com/basecamp/omarchy/releases.atom", "release"),
    Feed("Hyprland", "https://github.com/hyprwm/Hyprland/releases.atom", "release"),
    Feed("OpenAI", "https://openai.com/news/rss.xml", "lab"),
    Feed("Google DeepMind", "https://deepmind.google/blog/rss.xml", "lab"),
    Feed("Hugging Face", "https://huggingface.co/blog/feed.xml", "lab"),
    Feed("Simon Willison", "https://simonwillison.net/atom/everything/", "lab"),
    Feed("IOAI", "https://ioai-official.org/feed/", "olympiad"),
    Feed("Ahead of AI", "https://magazine.sebastianraschka.com/feed", "olympiad"),
    Feed("Hacker News", "https://hnrss.org/frontpage?points=300", "tech"),
    Feed("Root.cz", "https://www.root.cz/rss/clanky/", "tech"),
    Feed("uv", "https://github.com/astral-sh/uv/releases.atom", "release"),
    Feed("FastAPI", "https://github.com/fastapi/fastapi/releases.atom", "release"),
    Feed("Playwright", "https://github.com/microsoft/playwright/releases.atom", "release"),
    Feed("PyTorch", "https://github.com/pytorch/pytorch/releases.atom", "release"),
    Feed("Google Research", "https://research.google/blog/rss/", "lab"),
    Feed("Latent Space", "https://www.latent.space/feed", "lab"),
    Feed("Import AI", "https://importai.substack.com/feed", "lab"),
    Feed("Interconnects", "https://www.interconnects.ai/feed", "lab"),
    Feed("Daily Papers", "https://papers.takara.ai/api/feed", "lab"),
    Feed("KSP", "https://ksp.mff.cuni.cz/ksp.feed", "olympiad"),
    Feed("Python", "https://blog.python.org/feeds/posts/default", "tech"),
    Feed("Arch Linux", "https://archlinux.org/feeds/news/", "tech"),
    Feed("ČT24", "https://ct24.ceskatelevize.cz/rss/hlavni-zpravy", "world"),
    Feed("Lupa", "https://www.lupa.cz/rss/clanky/", "world"),
    Feed("CzechCrunch", "https://cc.cz/feed/", "world"),
    Feed("BBC World", "http://feeds.bbci.co.uk/news/world/rss.xml", "world"),
)


def feeds_toml(feeds: tuple[Feed, ...] = DEFAULT_FEEDS) -> list[str]:
    lines = ["# News feeds; kind is release, lab, olympiad or tech. Drop what you do not read."]
    for feed in feeds:
        lines += [
            "[[feeds]]",
            f'name = "{feed.name}"',
            f'url = "{feed.url}"',
            f'kind = "{feed.kind}"',
            "",
        ]
    return lines


_AREA_BY_FOLDER = {
    "Osobni": "personal",
    "Prace": "work",
    "Skola": "school",
    "Ostatni": "other",
}


def default_config_text(home: Path) -> str:
    """A starting config that lists only folders which exist under `home`."""

    def tilde(p: Path) -> str:
        return "~/" + p.relative_to(home).as_posix()

    # TOML wants top-level keys before the first table, so they are written first.
    lines = [
        "# Overview configuration. Paths may start with ~.",
        "# Edit freely, then run `overview projects seed` to apply.",
        "",
    ]
    worktrees = home / ".t3" / "worktrees"
    if worktrees.is_dir():
        lines += [f'worktree_roots = ["{tilde(worktrees)}"]', ""]
    projekty = home / "Projekty"
    roots: list[tuple[Path, str, str]] = []
    for folder, area in _AREA_BY_FOLDER.items():
        if (projekty / folder).is_dir():
            roots.append((projekty / folder, area, "repos"))
    if (projekty / "IOAI").is_dir():
        roots.append((projekty / "IOAI", "olympiad", "self"))
    for extra in (home / "projects", home / ".t3" / "projects"):
        if extra.is_dir():
            roots.append((extra, "personal", "repos"))
    for path, area, mode in roots:
        lines += [
            "[[project_roots]]",
            f'path = "{tilde(path)}"',
            f'area = "{area}"',
            f'mode = "{mode}"',
            "",
        ]
    scratch = home / ".t3" / "scratch"
    if scratch.is_dir():
        lines += [
            "[[extra_projects]]",
            'slug = "scratch"',
            'name = "Scratch threads"',
            'area = "other"',
            f'paths = ["{tilde(scratch)}"]',
            "",
        ]
    lines += [
        "[[extra_projects]]",
        'slug = "temp"',
        'name = "Temporary and eval runs"',
        'area = "other"',
        'paths = ["/tmp"]',
        "",
    ]
    for folder in sorted(home.glob(".claude*")):
        if not (folder / "projects").is_dir():
            continue
        suffix = folder.name.removeprefix(".claude").lstrip("-")
        lines += [
            "[[claude_accounts]]",
            f'name = "{(suffix or "a").upper()}"',
            f'config_dir = "{tilde(folder)}"',
            "",
        ]
    vault = home / "Documents" / "Obsidian Vault"
    if vault.is_dir():
        lines.insert(3, f'vault = "{tilde(vault)}"')
        lines.insert(4, "")
    lines += feeds_toml()
    return "\n".join(lines)
