"""Offline tests for build_site.py. They make a tiny database with made-up
prices, so the expected answers can be worked out by hand."""
import csv
import json
import re
from datetime import date, datetime, timezone

import build_site
import tracker

# Six days across two months. Electricity in £/MWh, gas in p/kWh.
ELECTRICITY = {
    date(2026, 1, 29): 100.0,
    date(2026, 1, 30): 180.0,
    date(2026, 1, 31): 90.0,   # a Saturday
    date(2026, 2, 1): 110.0,   # a Sunday
    date(2026, 2, 2): 200.0,
    date(2026, 2, 3): 150.0,
}
GAS = {day: 5.0 for day in ELECTRICITY}  # 5p/kWh = £50/MWh every day


def make_db(path):
    """Save the made-up prices the same way tracker.py does."""
    db = tracker.open_db(str(path))
    tracker.save(db, "electricity", ELECTRICITY)
    tracker.save(db, "gas", GAS)
    spread = tracker.spark_spread(ELECTRICITY, GAS)
    tracker.save(db, "spark_spread", spread)
    tracker.save(db, "clean_spark_spread", tracker.clean_spark_spread(spread))
    return db


def test_trailing_average():
    values = [1, 2, 3, 4, 5]
    # No full window for the first two days, then (1+2+3)/3, (2+3+4)/3, (3+4+5)/3.
    assert build_site.trailing_average(values, window=3) == [None, None, 2.0, 3.0, 4.0]


def test_gbp():
    sign = build_site.NO_BREAK  # the invisible "keep together" character
    assert build_site.gbp(276.12) == "£276.12"
    assert build_site.gbp(1234.5) == "£1,234.50"
    assert build_site.gbp(111.43, signed=True) == "+" + sign + "£111.43"
    assert build_site.gbp(-4.98) == build_site.MINUS + sign + "£4.98"
    assert build_site.gbp(-0.001, signed=True) == "£0.00"  # rounds to zero: no sign
    assert build_site.plain(build_site.gbp(-4.98)) == build_site.MINUS + "£4.98"


def test_dates_and_month_labels():
    assert build_site.long_date(date(2026, 12, 4)) == "Fri 4 Dec 2026"
    assert [build_site.ordinal(n) for n in (1, 2, 3, 4, 11, 12, 13, 21, 22, 23, 31)] == [
        "1st", "2nd", "3rd", "4th", "11th", "12th", "13th", "21st", "22nd", "23rd", "31st"]
    full = {"year": 2026, "month": 11, "first_day": date(2026, 11, 1), "last_day": date(2026, 11, 30)}
    started_late = {"year": 2026, "month": 7, "first_day": date(2026, 7, 22), "last_day": date(2026, 7, 31)}
    not_finished = {"year": 2026, "month": 12, "first_day": date(2026, 12, 1), "last_day": date(2026, 12, 4)}
    assert build_site.month_label(full) == "November 2026"
    assert build_site.month_label(started_late) == "July 2026 (from 22nd)"
    assert build_site.month_label(not_finished) == "December 2026 (to 4th)"


def test_load_days(tmp_path):
    rows = build_site.load_days(make_db(tmp_path / "test.db"))
    assert [r["day"] for r in rows] == sorted(ELECTRICITY)
    first = rows[0]
    carbon = tracker.carbon_cost_per_mwh()
    # Gas £50/MWh at 50% efficiency costs £100 per MWh of electricity, plus carbon.
    assert first["gas"] == 50.0
    assert first["cost"] == round(100 + carbon, 2)
    assert first["spark"] == 0.0                      # 100 - 100
    assert first["clean"] == round(0 - carbon, 2)
    # Electricity minus the cost is the clean spark spread (to the nearest penny).
    for r in rows:
        assert abs((r["electricity"] - r["cost"]) - r["clean"]) < 0.011


def test_summary_and_months(tmp_path):
    rows = build_site.load_days(make_db(tmp_path / "test.db"))
    s = build_site.summary(rows)
    carbon = tracker.carbon_cost_per_mwh()
    assert s["days"] == 6
    assert s["latest"]["day"] == date(2026, 2, 3)
    # The clean spread is electricity - 100 - carbon, so it is above zero only
    # when electricity is above about £129.52: on 30 Jan, 2 Feb and 3 Feb.
    assert s["positive_days"] == 3
    assert round(s["clean_average"], 2) == round(sum(ELECTRICITY.values()) / 6 - 100 - carbon, 2)
    assert s["dearest_electricity"]["day"] == date(2026, 2, 2)
    assert s["cheapest_electricity"]["day"] == date(2026, 1, 31)
    assert s["weekend_electricity"] == 100.0           # (90 + 110) / 2
    assert s["weekday_electricity"] == 157.5           # (100 + 180 + 200 + 150) / 4

    months = build_site.monthly_summary(rows)
    assert [(m["year"], m["month"], m["days"]) for m in months] == [(2026, 1, 3), (2026, 2, 3)]
    january = months[0]
    assert round(january["electricity"], 2) == round((100 + 180 + 90) / 3, 2)
    assert january["gas"] == 50.0
    assert january["negative_days"] == 2               # 29 Jan and 31 Jan
    assert build_site.month_label(january) == "January 2026 (from 29th)"
    assert build_site.month_label(months[1]) == "February 2026 (to 3rd)"


def test_build_writes_the_site(tmp_path):
    make_db(tmp_path / "test.db").close()
    out = tmp_path / "site"
    now = datetime(2026, 2, 4, 6, 30, tzinfo=timezone.utc)
    build_site.build(db_path=str(tmp_path / "test.db"), out_dir=str(out),
                     site_url="https://example.org/tracker/", repo_url="https://example.org/code", now=now)

    page = (out / "index.html").read_text(encoding="utf-8")
    assert not re.findall(r"\{\{[A-Z_0-9]+\}\}", page)     # every blank was filled in
    assert "Clean spark spread, Tue 3 Feb 2026" in page
    assert "In the money" in page
    assert 'content="https://example.org/tracker/share.png"' in page
    assert 'href="https://example.org/code"' in page
    assert "days old" not in page                           # prices are fresh: no warning

    data = json.loads((out / "data.json").read_text(encoding="utf-8"))
    assert data["days"] == [d.isoformat() for d in sorted(ELECTRICITY)]
    assert all(len(data[key]) == 6 for key in ("electricity", "gas_p", "cost", "spark", "clean", "clean_avg7"))
    assert data["clean_avg7"] == [None] * 6                 # fewer than 7 days: no weekly average yet

    with open(out / "prices.csv", newline="", encoding="utf-8") as f:
        table = list(csv.reader(f))
    assert len(table) == 7 and table[0][0] == "day" and table[-1][0] == "2026-02-03"
    assert (out / "share.png").stat().st_size > 10_000


def test_old_prices_get_a_warning(tmp_path):
    make_db(tmp_path / "test.db").close()
    out = tmp_path / "site"
    now = datetime(2026, 2, 10, 6, 30, tzinfo=timezone.utc)  # a week after the last price
    build_site.build(db_path=str(tmp_path / "test.db"), out_dir=str(out), now=now)
    assert "The newest prices here are 7 days old" in (out / "index.html").read_text(encoding="utf-8")
