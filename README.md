<img src="assets/readme/hero.svg" width="100%" alt="Overview's Today page headline: $5.83 of AI at API prices so far today, yesterday came to $2.44. 5 h 19 min at the computer, 4 h 12 min of it on projects, 4 commits.">

A local dashboard of where your computer time, AI tokens and money go, per project.
Everything it reads stays in one SQLite file on your machine; nothing is sent anywhere.

[Try it with invented data](#try-it-with-invented-data) · [Install](#use-it) · [What it reads](#what-it-reads)

## Seven pages

| Page | What it answers |
|---|---|
| **Today** | What did today cost, and where did the hours go? Around it: mail to answer, school dates, plan quota, tasks, habits and a year of commits. |
| **Plan** | What is left to do? Tasks, goals and challenges in one list, as a table or a board. |
| **Time** | Where did the last seven days go, by project, app, site and group, and what is not sorted yet? |
| **AI** | What would the last 30 days of tokens cost at API prices, by project and model, and how much of each plan window is left? |
| **Projects** | Which projects moved in the last seven days, and which stood still? |
| **News** | What is new in my feeds since I last looked? Ten newest per kind. |
| **Me** | How far am I from each goal, and is this week ahead of the last? Plus records. |

![The Today page on a 2560 px monitor, filled with the invented demo data: the week, tasks, the day's AI cost, mail, 30 days of AI spend, models, projects, plan quota, habits and half a year of commits](screenshots/today-wide.png)

Today fits one screen at any width: from 2200 px it adds the week, apps and sites, mail,
30 days of AI, models and projects; a laptop keeps the core; a phone stacks it.

| Plan | Time | AI | Projects |
|---|---|---|---|
| ![Plan](screenshots/plan.png) | ![Time](screenshots/time.png) | ![AI](screenshots/ai.png) | ![Projects](screenshots/projects.png) |

| News | Me | Laptop | Phone |
|---|---|---|---|
| ![News](screenshots/news.png) | ![Me](screenshots/me.png) | ![Today at 1600 px](screenshots/today.png) | ![Today on a phone](screenshots/phone.png) |

## What it reads

<img src="assets/readme/sources.svg" width="100%" alt="Nine sources feed one SQLite file, overview.db, on your machine: Git commits, agent logs, OpenRouter, ActivityWatch, mail headers, calendar events, Obsidian note titles, RSS titles and school records. Nothing is sent anywhere.">

Logins go into the system keyring (`overview connect`, `overview secret set NAME`); the
config file holds no passwords.

<details>
<summary>Every source in detail</summary>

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

</details>

## Try it with invented data

```bash
uv sync
uv run overview demo /tmp/overview-demo
OVERVIEW_CONFIG=/tmp/overview-demo/config.toml OVERVIEW_DATA_DIR=/tmp/overview-demo/data \
  uv run overview serve
```

In PowerShell, set the two variables first with `$env:OVERVIEW_CONFIG = "..."`. Then open
http://127.0.0.1:8765.

## Use it

Needs Python 3.13 and [uv](https://docs.astral.sh/uv/). It runs on Linux, macOS and
Windows; time at the computer comes from [ActivityWatch](https://activitywatch.net/).

```bash
uv sync
uv run playwright install chromium   # only without a system Chromium, for school and Teams
uv run overview init              # writes the config file and prints where
uv run overview projects seed     # finds your repositories
uv run overview connect           # logins for mail, calendar, school
uv run overview collect           # reads every source that is due
uv run overview timer install     # collects on a schedule
uv run overview watcher install   # keeps the pages running from login
uv run overview open
```

Edit the config with `config.example.toml` beside you. What changes per system:

| | Linux | macOS | Windows |
|---|---|---|---|
| Config and data | `~/.config/overview`, `~/.local/share/overview` | `~/Library/Application Support/overview` | `%APPDATA%\overview`, `%LOCALAPPDATA%\overview` |
| Schedule and pages | systemd user units | launchd agents | Task Scheduler, Startup folder |
| Secrets | libsecret (`secret-tool`) | Keychain | Credential Locker |
| Activity | Hyprland gets its own window watcher; elsewhere ActivityWatch's app and its watchers | ActivityWatch app | ActivityWatch app |

`uv run overview --help` lists every command, including tasks
(`overview task add "Write the report #project @fri"`), habits and reports in the terminal
(`overview report ai --days 14`).

## Develop

```bash
uv run pytest
uv run ruff check . && uv run ruff format --check .
```

## License

MIT, see [LICENSE](LICENSE).
