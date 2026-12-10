"""Where each panel of Today sits: its area, its place in the area, its size, or hidden.

The layout is stored as JSON in `settings`. A stored layout is always read through
`normalize`, so a panel added to the code later appears in its default place, and a
panel the code no longer has is dropped.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime

from overview.collectors import iso

KEY = "today.layout"
AREAS = ("l", "r", "strip", "xl", "xr")
AREA_NAMES = {
    "l": "Left",
    "r": "Right",
    "strip": "Bottom row",
    "xl": "Far left (wide screens)",
    "xr": "Far right (wide screens)",
}
SIZES = ("s", "m", "l")
SIZE_NAMES = {"s": "Small", "m": "Medium", "l": "Large"}


@dataclass(frozen=True)
class Panel:
    name: str
    title: str
    area: str
    size: str


# The panels in their default places, in order. The one list every other piece reads.
PANELS = (
    Panel("todo", "To do", "l", "l"),
    Panel("needs", "Needs you", "l", "s"),
    Panel("mail", "Mail", "r", "m"),
    Panel("linkedin", "LinkedIn", "r", "m"),
    Panel("quota", "Plan quota", "strip", "m"),
    Panel("habit", "Habits", "strip", "m"),
    Panel("commits", "Commits", "strip", "m"),
    Panel("week", "This week", "xl", "l"),
    Panel("apps", "Apps", "xl", "m"),
    Panel("sites", "Sites", "xl", "m"),
    Panel("ai30", "AI, 30 days", "xr", "l"),
    Panel("models", "Models", "xr", "m"),
    Panel("moved", "Projects that moved", "xr", "m"),
)
BY_NAME = {p.name: p for p in PANELS}


class LayoutError(ValueError):
    """A layout that cannot be stored as it is."""


def default() -> dict:
    areas: dict[str, list[dict]] = {a: [] for a in AREAS}
    for p in PANELS:
        areas[p.area].append({"name": p.name, "size": p.size})
    return {"areas": areas, "hidden": []}


def normalize(data: object) -> dict:
    """A layout with every known panel exactly once: placed or hidden. Unknown names and
    repeats are dropped; a bad size falls back to the panel's default; a panel missing
    from the layout goes to the end of its default area."""
    areas: dict[str, list[dict]] = {a: [] for a in AREAS}
    hidden: list[str] = []
    seen: set[str] = set()
    raw = data if isinstance(data, dict) else {}
    given = raw.get("areas") if isinstance(raw.get("areas"), dict) else {}
    for area in AREAS:
        items = given.get(area)
        for item in items if isinstance(items, list) else []:
            name = item.get("name") if isinstance(item, dict) else None
            if name not in BY_NAME or name in seen:
                continue
            size = item.get("size")
            seen.add(name)
            areas[area].append(
                {"name": name, "size": size if size in SIZES else BY_NAME[name].size}
            )
    for name in raw.get("hidden") if isinstance(raw.get("hidden"), list) else []:
        if name in BY_NAME and name not in seen:
            seen.add(name)
            hidden.append(name)
    for p in PANELS:
        if p.name not in seen:
            areas[p.area].append({"name": p.name, "size": p.size})
    return {"areas": areas, "hidden": hidden}


def check(data: object) -> dict:
    """A layout sent to be stored: the same shape `normalize` returns, or LayoutError."""
    if not isinstance(data, dict) or not isinstance(data.get("areas"), dict):
        raise LayoutError("a layout has areas and hidden")
    unknown = set(data["areas"]) - set(AREAS)
    if unknown:
        raise LayoutError(f"unknown areas: {', '.join(sorted(unknown))}")
    names: list[str] = []
    for items in data["areas"].values():
        if not isinstance(items, list):
            raise LayoutError("each area is a list of panels")
        for item in items:
            if not isinstance(item, dict) or item.get("name") not in BY_NAME:
                raise LayoutError(f"unknown panel: {item!r}")
            if item.get("size") not in SIZES:
                raise LayoutError(f"{item['name']}: size is one of {', '.join(SIZES)}")
            names.append(item["name"])
    hidden = data.get("hidden", [])
    if not isinstance(hidden, list) or any(n not in BY_NAME for n in hidden):
        raise LayoutError("hidden lists panel names")
    names += hidden
    if len(names) != len(set(names)):
        raise LayoutError("a panel appears twice")
    return normalize(data)


def load(conn: sqlite3.Connection) -> dict:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (KEY,)).fetchone()
    if row is None:
        return default()
    try:
        return normalize(json.loads(row[0]))
    except ValueError:
        return default()


def save(conn: sqlite3.Connection, data: object, now: datetime) -> dict:
    layout = check(data)
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?)"
        " ON CONFLICT (key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
        (KEY, json.dumps(layout, separators=(",", ":")), iso(now)),
    )
    return layout


def reset(conn: sqlite3.Connection) -> dict:
    conn.execute("DELETE FROM settings WHERE key = ?", (KEY,))
    return default()


def describe() -> dict:
    """What the editor needs to name things: panels, areas and sizes in order."""
    return {
        "panels": [
            {"name": p.name, "title": p.title, "area": p.area, "size": p.size} for p in PANELS
        ],
        "areas": [{"key": a, "name": AREA_NAMES[a]} for a in AREAS],
        "sizes": [{"key": s, "name": SIZE_NAMES[s]} for s in SIZES],
    }
