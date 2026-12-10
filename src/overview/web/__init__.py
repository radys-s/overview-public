"""The Overview pages: Jinja templates lay out what `pages` builds, one stylesheet and one
script bring it to life. There is no build step; `static/` is served as it is."""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from overview import db, me, pages
from overview.config import Config

HERE = Path(__file__).parent
STATIC = HERE / "static"
NAV = (
    ("today", "/", "Today"),
    ("plan", "/plan", "Plan"),
    ("time", "/time", "Time"),
    ("ai", "/ai", "AI"),
    ("projects", "/projects", "Projects"),
    ("news", "/news", "News"),
    ("me", "/me", "Me"),
)
# A page is built fresh for every request: an open window must never show a stale copy.
FRESH = {"Cache-Control": "no-store"}


def asset_version(folder: Path = STATIC) -> str:
    """A short hash of the static files. It goes into their URLs, so after a deploy an open
    window loads the new stylesheet and script instead of a cached copy."""
    digest = hashlib.sha256()
    for path in sorted(p for p in folder.rglob("*") if p.is_file()):
        digest.update(path.relative_to(folder).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()[:10]


def register(app: FastAPI, cfg: Config, now: Callable[[], datetime]) -> None:
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.globals.update(v=asset_version(), nav=NAV)
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    def render(request: Request, build: Callable[[sqlite3.Connection, datetime], dict]):
        with closing(db.connect(cfg.db_path)) as conn:
            moment = now()
            data = build(conn, moment)
            # The goals ride in every page's header.
            data["goals"] = me.goals(conn, cfg.goals, moment)
        return templates.TemplateResponse(
            request, f"{data['page']}.html", {"p": data}, headers=FRESH
        )

    @app.get("/", response_class=HTMLResponse)
    def today(request: Request):
        return render(request, pages.today)

    @app.get("/time", response_class=HTMLResponse)
    def time(request: Request):
        return render(request, pages.time_page)

    @app.get("/ai", response_class=HTMLResponse)
    def ai(request: Request):
        return render(request, pages.ai_page)

    @app.get("/news", response_class=HTMLResponse)
    def news_view(request: Request):
        return render(request, pages.news_page)

    @app.get("/plan", response_class=HTMLResponse)
    def plan_view(request: Request):
        return render(request, lambda conn, moment: pages.plan_page(conn, moment, cfg.goals))

    @app.get("/me", response_class=HTMLResponse)
    def me_view(request: Request):
        return render(request, lambda conn, moment: pages.me_page(conn, moment, cfg.goals))

    @app.get("/projects", response_class=HTMLResponse)
    def projects(request: Request):
        return render(
            request, lambda conn, moment: pages.projects_page(conn, moment, None, cfg.vault)
        )
