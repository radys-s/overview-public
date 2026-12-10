import pytest

from overview import layout


def names(lay, area):
    return [i["name"] for i in lay["areas"][area]]


def test_without_a_stored_layout_every_panel_sits_in_its_default_place(conn):
    lay = layout.load(conn)
    assert names(lay, "l") == ["todo", "needs"]
    assert names(lay, "strip") == ["quota", "habit", "commits"]
    assert lay["hidden"] == []


def test_a_saved_layout_is_read_back_as_it_was_stored(conn, now):
    lay = layout.default()
    lay["areas"]["l"].insert(0, lay["areas"]["r"].pop(0))  # mail on top of the left
    lay["areas"]["l"][0]["size"] = "l"
    lay["hidden"].append(lay["areas"]["xr"].pop()["name"])  # moved
    layout.save(conn, lay, now)
    back = layout.load(conn)
    assert names(back, "l") == ["mail", "todo", "needs"]
    assert back["areas"]["l"][0]["size"] == "l"
    assert back["hidden"] == ["moved"]
    assert layout.reset(conn) == layout.default() == layout.load(conn)


def test_a_panel_new_to_the_code_appears_and_one_it_no_longer_has_is_dropped():
    stored = {"areas": {"l": [{"name": "gone", "size": "m"}, {"name": "todo", "size": "x"}]}}
    lay = layout.normalize(stored)
    assert names(lay, "l") == ["todo", "needs"]
    assert lay["areas"]["l"][0]["size"] == "l"  # a bad size takes the default
    assert names(lay, "r") == ["mail", "linkedin"]


@pytest.mark.parametrize(
    "bad",
    [
        {"areas": {"top": []}},
        {"areas": {"l": [{"name": "todo", "size": "xl"}]}},
        {"areas": {"l": [{"name": "todo", "size": "m"}], "r": [{"name": "todo", "size": "m"}]}},
        {"areas": {"l": []}, "hidden": ["nope"]},
        ["not", "a", "layout"],
    ],
)
def test_a_layout_that_breaks_the_rules_is_refused(conn, now, bad):
    with pytest.raises(layout.LayoutError):
        layout.save(conn, bad, now)
