import pytest
from fastapi.testclient import TestClient

from overview import demo
from overview.api import create_app
from overview.config import load_config


def test_the_demo_fills_every_page(tmp_path, now):
    config, data = demo.make(tmp_path / "demo", now)
    cfg = load_config(config, data)
    assert [g.name for g in cfg.goals] == ["Olympiad finals", "Atlas", "Practice"]
    client = TestClient(create_app(cfg, now=lambda: now), base_url="http://127.0.0.1")
    for path in ("/", "/time", "/ai", "/projects", "/news", "/me"):
        page = client.get(path)
        assert page.status_code == 200, path
        assert "No source has run yet" not in page.text
    assert "Atlas" in client.get("/projects").text
    assert "Sparse attention" in client.get("/news").text


def test_the_demo_goes_only_into_a_new_folder(tmp_path, now):
    (tmp_path / "mine.txt").write_text("keep", encoding="utf-8")
    with pytest.raises(FileExistsError):
        demo.make(tmp_path, now)
    assert [p.name for p in tmp_path.iterdir()] == ["mine.txt"]
