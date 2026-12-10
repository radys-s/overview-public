"""Local HTTP API over the report queries.

It answers only when asked as localhost: the data is private, and a web page that points
its own domain at 127.0.0.1 must not be able to read it.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import closing
from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta
from typing import Annotated

from fastapi import Body, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.middleware.trustedhost import TrustedHostMiddleware

from overview import daily, days, db, habits, layout, pages, reports, tasks, web
from overview.collectors import iso
from overview.config import Config

HOSTS = ("127.0.0.1", "localhost")
READS = frozenset({"GET", "HEAD", "OPTIONS"})


def same_origin(request: Request) -> bool:
    """Whether a request that changes data comes from this API's own pages or no browser.

    The host check stops a foreign name pointed at 127.0.0.1, but any website can still
    make the browser send a form here. Browsers name the sending page in `Origin`, or at
    least say how it relates in `Sec-Fetch-Site`; tools such as curl send neither.
    """
    origin = request.headers.get("origin")
    if origin is not None:
        return origin == f"{request.url.scheme}://{request.headers.get('host', '')}"
    return request.headers.get("sec-fetch-site") in (None, "same-origin", "none")


class TaskIn(BaseModel):
    """A new task as typed ("Fix login #alpha @fri"); a field set here wins."""

    text: str
    due: date | None = None
    project: str | None = None
    repeat: str | None = None


class TaskChange(BaseModel):
    due: date | None


class TaskStatus(BaseModel):
    status: str


class HabitAnswer(BaseModel):
    """Kept, not kept, or null to take the answer back."""

    kept: bool | None


def habit_json(item: habits.Progress, last_days: int) -> dict:
    habit = item.habit
    return {
        "id": habit.id,
        "name": habit.name,
        "kind": habit.kind,
        "challenge": habit.challenge,
        "first_day": habit.first_day.isoformat(),
        "last_day": habit.last_day.isoformat() if habit.last_day else None,
        "watches": list(habit.watches),
        "limit_minutes": habit.limit_minutes,
        "day_number": item.day_number,
        "total_days": item.total_days,
        "kept": item.kept,
        "failed": item.failed,
        "streak": item.streak,
        "best": item.best,
        "days": [
            {"day": s.day.isoformat(), "status": s.status, "by": s.by, "minutes": s.minutes}
            for s in item.states[-last_days:]
        ],
    }


PRICE_NOTE = "API list-price estimate of the tokens used, not what the plans cost."


def create_app(
    cfg: Config,
    today: Callable[[], date] = date.today,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> FastAPI:
    with closing(db.connect(cfg.db_path)) as conn:
        db.migrate(conn)

    app = FastAPI(title="Overview", docs_url="/api/docs", openapi_url="/api/openapi.json")
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(HOSTS))

    @app.middleware("http")
    async def refuse_cross_site_writes(request: Request, call_next):
        if request.method not in READS and not same_origin(request):
            return JSONResponse({"detail": "cross-site request refused"}, status_code=403)
        return await call_next(request)

    def lived_today() -> date:
        return days.lived_day(now())

    def dicts(rows: list) -> list[dict]:
        return [dict(row) for row in rows]

    @app.get("/api/health")
    def health() -> dict:
        with closing(db.connect(cfg.db_path)) as conn:
            return {"sources": dicts(reports.source_health(conn))}

    @app.get("/api/projects")
    def projects() -> dict:
        with closing(db.connect(cfg.db_path)) as conn:
            return {"projects": dicts(reports.project_list(conn))}

    @app.get("/api/quota")
    def quota() -> dict:
        with closing(db.connect(cfg.db_path)) as conn:
            return {"windows": reports.quota_status(conn, iso(now()))}

    @app.get("/api/ai/usage")
    def ai_usage(days: int = Query(7, ge=1, le=366)) -> dict:
        since = (today() - timedelta(days=days - 1)).isoformat()
        with closing(db.connect(cfg.db_path)) as conn:
            return {
                "since": since,
                "price_note": PRICE_NOTE,
                "by_project": dicts(reports.usage_by_project(conn, since)),
                "by_model": dicts(reports.usage_by_model(conn, since)),
                "by_day": dicts(reports.usage_by_day(conn, since)),
            }

    @app.get("/api/time")
    def time_spent(days: int = Query(7, ge=1, le=366)) -> dict:
        since = (today() - timedelta(days=days - 1)).isoformat()
        with closing(db.connect(cfg.db_path)) as conn:
            return {
                "since": since,
                "by_project": dicts(reports.time_by_project(conn, since)),
                "by_app": dicts(reports.time_by_app(conn, since)),
                "by_site": dicts(reports.time_by_site(conn, since)),
                "by_day": dicts(reports.time_by_day(conn, since)),
                "by_group": dicts(reports.time_by_group(conn, since)),
                "inbox": reports.inbox(conn, since),
            }

    @app.get("/api/tasks")
    def task_list() -> dict:
        day = lived_today()
        with closing(db.connect(cfg.db_path)) as conn:
            return {
                "today": day.isoformat(),
                "open": tasks.open_tasks(conn, day),
                "done_today": tasks.done_on(conn, day),
            }

    @app.post("/api/tasks", status_code=201)
    def task_add(body: TaskIn) -> dict:
        with closing(db.connect(cfg.db_path)) as conn:
            try:
                entry = tasks.parse_entry(body.text, lived_today())
                task_id = tasks.add(
                    conn,
                    entry.title,
                    now(),
                    due=body.due or entry.due,
                    project=body.project or entry.project,
                    repeat=body.repeat or entry.repeat,
                )
            except tasks.TaskError as exc:
                raise HTTPException(400, str(exc)) from None
        return {"id": task_id}

    def _task_call(action: Callable[[], object]) -> object:
        try:
            return action()
        except tasks.TaskError as exc:
            raise HTTPException(404 if str(exc).startswith("no task") else 400, str(exc)) from None

    @app.post("/api/tasks/{task_id}/done")
    def task_done(task_id: int) -> dict:
        with closing(db.connect(cfg.db_path)) as conn:
            following = _task_call(lambda: tasks.done(conn, task_id, now(), lived_today()))
        return {"next_id": following}

    @app.put("/api/tasks/{task_id}/status")
    def task_status(task_id: int, body: TaskStatus) -> dict:
        with closing(db.connect(cfg.db_path)) as conn:
            following = _task_call(
                lambda: tasks.set_status(conn, task_id, body.status, now(), lived_today())
            )
        return {"id": task_id, "status": body.status, "next_id": following}

    @app.patch("/api/tasks/{task_id}")
    def task_move(task_id: int, body: TaskChange) -> dict:
        with closing(db.connect(cfg.db_path)) as conn:
            _task_call(lambda: tasks.move(conn, task_id, body.due))
        return {"id": task_id, "due_day": body.due.isoformat() if body.due else None}

    @app.delete("/api/tasks/{task_id}", status_code=204)
    def task_drop(task_id: int) -> Response:
        with closing(db.connect(cfg.db_path)) as conn:
            _task_call(lambda: tasks.drop(conn, task_id))
        return Response(status_code=204)

    @app.get("/api/layout")
    def layout_read() -> dict:
        with closing(db.connect(cfg.db_path)) as conn:
            return {"layout": layout.load(conn), **layout.describe()}

    @app.put("/api/layout")
    def layout_save(body: Annotated[dict, Body()]) -> dict:
        with closing(db.connect(cfg.db_path)) as conn:
            try:
                return {"layout": layout.save(conn, body, now())}
            except layout.LayoutError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from None

    @app.delete("/api/layout")
    def layout_reset() -> dict:
        with closing(db.connect(cfg.db_path)) as conn:
            return {"layout": layout.reset(conn)}

    @app.get("/api/bar")
    def bar() -> dict:
        """For a desktop bar: how many things need an action, and whether one presses."""
        with closing(db.connect(cfg.db_path)) as conn:
            return pages.bar(conn, now())

    @app.get("/api/today")
    def today_view() -> dict:
        moment = now()
        day = days.lived_day(moment)
        with closing(db.connect(cfg.db_path)) as conn:
            brief = daily.brief(conn, moment)
            return {
                "today": day.isoformat(),
                "title": brief.title,
                "brief": list(brief.lines),
                "habits": [habit_json(i, 14) for i in habits.report(conn, day)],
                "tasks": tasks.open_tasks(conn, day),
                "done_today": tasks.done_on(conn, day),
                "numbers": asdict(daily.numbers(conn, day)),
            }

    @app.get("/api/habits")
    def habit_list(days_shown: int = Query(14, alias="days", ge=1, le=366)) -> dict:
        day = lived_today()
        with closing(db.connect(cfg.db_path)) as conn:
            items = habits.report(conn, day)
        return {"today": day.isoformat(), "habits": [habit_json(i, days_shown) for i in items]}

    @app.put("/api/habits/{habit_id}/days/{day}")
    def habit_answer(habit_id: int, day: date, body: HabitAnswer) -> dict:
        today = lived_today()
        with closing(db.connect(cfg.db_path)) as conn:
            try:
                habit = habits.get(conn, habit_id)
                habits.answer(conn, habit, day, body.kept, now(), today)
            except habits.HabitError as exc:
                status = 404 if str(exc).startswith("no habit") else 400
                raise HTTPException(status, str(exc)) from None
            return habit_json(habits.progress(conn, habit, today), 14)

    web.register(app, cfg, now)
    return app
