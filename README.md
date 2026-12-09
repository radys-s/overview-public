<img src="assets/icon.svg" width="64" height="64" alt="">

# Overview

A local dashboard of where your computer time, AI tokens and money go, per project.
Everything it reads stays in one SQLite file on your machine; nothing is sent anywhere.

![Today, on a 1600 px wide screen, filled with the invented demo data](screenshots/today.png)

## What it shows

- **Today**: AI spend at API list prices, today and yesterday; tokens per provider; the day
  as one line of active time per project; an account per project (active time, fresh
  tokens, price, the week). Around it: mail to answer, school dates, plan quota, tasks,
  daily habits with a 90-day ruler and a year of commits.
- **Time**: the last seven days, where the time went by project, app, site and group, and
  what is not sorted yet.
- **AI**: 30 days of API price, the week by project and by model, and every plan window.
- **News**: RSS feeds by kind, ten newest each, with what is new since your last look.
- **Me**: goals (a countdown to a date, or weekly hours on a project), this week against
  last week, and records.

| News | Me | Time | Phone |
|---|---|---|---|
| ![News](screenshots/news.png) | ![Me](screenshots/me.png) | ![Time](screenshots/time.png) | ![Today on a phone](screenshots/phone.png) |

## Sources

| Source | What is read |
|---|---|
| Git repositories under your project folders | your own commits |
| [ccusage](https://github.com/ryoppippi/ccusage) and the agents' own logs | tokens per model, project and day for Claude Code, Codex, OpenCode and Grok |
| OpenRouter | requests and cost, with an API key |
| ActivityWatch | the front window and whether you are at the computer |
| IMAP (Gmail) | sender, subject and tab of new mail, never the body |
| iCal | calendar events |
| An Obsidian vault | note titles and a few frontmatter fields, never the text |
| RSS and Atom feeds | titles and links |
| i4 (Czech school system) and Microsoft 365 | assignments, tests and grades, off until configured |

Logins go into the system keyring (`overview connect`, `overview secret set NAME`); the
config file holds no passwords.

## Try it with invented data

```bash
uv sync
uv run overview demo /tmp/overview-demo
OVERVIEW_CONFIG=/tmp/overview-demo/config.toml OVERVIEW_DATA_DIR=/tmp/overview-demo/data \
  uv run overview serve
```

Then open http://127.0.0.1:8765.

## Use it

Needs Python 3.13 and [uv](https://docs.astral.sh/uv/). The pages and collectors run on
any Linux; the window watcher is written for Hyprland (it reads Hyprland's sockets,
`swayidle` and `pactl`) and reports to [ActivityWatch](https://activitywatch.net/).

```bash
uv sync
uv run overview init              # writes ~/.config/overview/config.toml
$EDITOR ~/.config/overview/config.toml   # see config.example.toml
uv run overview projects seed     # finds your repositories
uv run overview connect           # logins for mail, calendar, school
uv run overview collect           # reads every source that is due
uv run overview timer install     # collects on a schedule (systemd user timer)
uv run overview watcher install   # ActivityWatch, the window watcher and the pages
uv run overview open
```

The database lives in `~/.local/share/overview/`. `uv run overview --help` lists every
command, including tasks (`overview task add "Write the report #project @fri"`), habits
and reports in the terminal (`overview report ai --days 14`).

## Develop

```bash
uv run pytest
uv run ruff check . && uv run ruff format --check .
```

## License

MIT, see [LICENSE](LICENSE).
