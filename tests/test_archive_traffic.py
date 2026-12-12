import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "archive_traffic", Path(__file__).resolve().parent.parent / "scripts" / "archive_traffic.py"
)
archive_traffic = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(archive_traffic)


def test_merge_keeps_history_outside_the_fresh_window():
    history = {"2026-01-01": {"count": 5, "uniques": 2}}
    fresh = {"2026-01-15": {"count": 1, "uniques": 1}}
    merged = archive_traffic.merge_daily(history, fresh)
    assert merged == {
        "2026-01-01": {"count": 5, "uniques": 2},
        "2026-01-15": {"count": 1, "uniques": 1},
    }


def test_merge_takes_the_larger_count_for_an_overlapping_day():
    history = {"2026-01-10": {"count": 3, "uniques": 2}}
    # A partial day grows on the next fetch; a smaller value never wins.
    assert archive_traffic.merge_daily(history, {"2026-01-10": {"count": 7, "uniques": 1}}) == {
        "2026-01-10": {"count": 7, "uniques": 2}
    }


def test_merge_does_not_mutate_inputs_and_sorts_days():
    history = {"2026-02-02": {"count": 1}}
    fresh = {"2026-02-01": {"count": 4}}
    merged = archive_traffic.merge_daily(history, fresh)
    assert list(merged) == ["2026-02-01", "2026-02-02"]
    assert history == {"2026-02-02": {"count": 1}}
