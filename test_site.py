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
# The price for 07:00 to 19:00 only, in £/MWh. Higher than the all-day price
# on most days, as in real life.
DAYTIME = {
    date(2026, 1, 29): 140.0,
    date(2026, 1, 30): 200.0,
    date(2026, 1, 31): 135.0,
    date(2026, 2, 1): 110.0,
    date(2026, 2, 2): 230.0,
    date(2026, 2, 3): 160.0,
}


def make_db(path, daytime=None):
    """Save the made-up prices the same way tracker.py does. Daytime prices
    are only saved when given, like a database from before they were added."""
    db = tracker.open_db(str(path))
    tracker.save(db, "electricity", ELECTRICITY)
    if daytime:
        tracker.save(db, "electricity_daytime", daytime)
    tracker.save(db, "gas", GAS)
    spread = tracker.spark_spread(ELECTRICITY, GAS)
    tracker.save(db, "spark_spread", spread)
    tracker.save(db, "clean_spark_spread", tracker.clean_spark_spread(spread))
    return db


def test_trailing_average():
    values = [1, 2, 3, 4, 5]
    # No full window for the first two days, then (1+2+3)/3, (2+3+4)/3, (3+4+5)/3.
    assert build_site.trailing_average(values, window=3) == [None, None, 2.0, 3.0, 4.0]
    # A missing figure blanks every average whose window includes it.
    assert build_site.trailing_average([1, None, 3, 4, 5], window=3) == [None, None, None, None, 4.0]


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
    # This database has no daytime prices, so those two figures are empty.
    assert all(r["daytime"] is None and r["clean_daytime"] is None for r in rows)


def test_daytime_figures(tmp_path):
    rows = build_site.load_days(make_db(tmp_path / "test.db", DAYTIME))
    carbon = tracker.carbon_cost_per_mwh()
    cost = round(100 + carbon, 2)                       # the same every day: £129.52
    assert [r["daytime"] for r in rows] == [DAYTIME[d] for d in sorted(DAYTIME)]
    assert [r["clean_daytime"] for r in rows] == [round(DAYTIME[d] - cost, 2) for d in sorted(DAYTIME)]

    d = build_site.summary(rows)["daytime"]
    assert d["days"] == 6
    assert round(d["average"], 2) == round(sum(DAYTIME.values()) / 6 - cost, 2)          # 162.5 - 129.52
    assert round(d["all_day_average"], 2) == round(sum(ELECTRICITY.values()) / 6 - cost, 2)
    # Daytime is above zero when its price is above £129.52: every day but 1 Feb (£110).
    assert d["positive_days"] == 5
    assert d["all_day_positive_days"] == 3
    # The whole day was below zero on 29 Jan, 31 Jan and 1 Feb. On the first
    # two the daytime price (£140, £135) still beat the cost.
    assert d["below_zero_all_day"] == 3
    assert d["rescued_days"] == 2

    january, february = build_site.monthly_summary(rows)
    assert round(january["clean_daytime"], 2) == round((140 + 200 + 135) / 3 - cost, 2)
    assert round(february["clean_daytime"], 2) == round((110 + 230 + 160) / 3 - cost, 2)


def test_some_days_without_a_daytime_price(tmp_path):
    first_three = {day: DAYTIME[day] for day in sorted(DAYTIME)[:3]}   # January only
    rows = build_site.load_days(make_db(tmp_path / "test.db", first_three))
    assert [r["clean_daytime"] is None for r in rows] == [False, False, False, True, True, True]
    assert build_site.summary(rows)["daytime"]["days"] == 3
    january, february = build_site.monthly_summary(rows)
    assert january["clean_daytime"] is not None and february["clean_daytime"] is None
    assert build_site.chart_data(rows)["clean_day"][3:] == [None, None, None]


def test_daytime_months_sentence():
    def month(number, clean, daytime, year=2026):
        return {"year": year, "month": number, "clean": clean, "clean_daytime": daytime}
    mixed = [month(8, -2.0, -14.0), month(9, -28.0, -40.0), month(10, -20.6, -18.6), month(11, 25.0, 40.0)]
    assert build_site.daytime_months_sentence(mixed) == (
        " The daytime figure was the lower of the two in August and September "
        "and the higher in October and November.")
    assert build_site.daytime_months_sentence(mixed[2:]) == (
        " The daytime figure was the higher of the two in every month.")
    # Months with no daytime price are left out, and one month alone says nothing.
    assert build_site.daytime_months_sentence([month(7, 1.0, None), month(8, 1.0, 2.0)]) == ""
    # Across two years the year is given, so "December" is not ambiguous.
    two_years = [month(12, 5.0, 9.0, 2026), month(1, 5.0, 1.0, 2027)]
    assert build_site.daytime_months_sentence(two_years) == (
        " The daytime figure was the lower of the two in January 2027 and the higher in December 2026.")
    assert build_site.join_words(["July", "August", "September"]) == "July, August and September"


def test_summer_time():
    # In 2026 the clocks go forward on Sun 29 March and back on Sun 25 October.
    assert not build_site.is_summer_time(date(2026, 3, 28))
    assert build_site.is_summer_time(date(2026, 3, 29))
    assert build_site.is_summer_time(date(2026, 10, 24))
    assert not build_site.is_summer_time(date(2026, 10, 25))
    assert [build_site.half_hour_start(i) for i in (0, 1, 27, 47)] == ["00:00", "00:30", "13:30", "23:30"]


def test_time_of_day():
    # Eight summer days and three winter days. Every half hour costs £100,
    # except 13:00 to 13:30 (position 26), which costs £40 on the first
    # summer day and £60 on the rest, and nobody traded in the very first
    # half hour of the second summer day.
    def day_prices(lunch):
        prices = [100.0] * 48
        prices[26] = lunch
        return prices
    summer_days = [date(2026, 7, n) for n in range(1, 9)]
    half_hours = {day: day_prices(60.0) for day in summer_days}
    half_hours[summer_days[0]] = day_prices(40.0)
    half_hours[summer_days[1]][0] = None
    for n in (1, 2, 3):
        half_hours[date(2026, 12, n)] = day_prices(100.0)
    wanted = set(half_hours)

    shape = build_site.time_of_day(half_hours, wanted)
    assert list(shape) == ["summer"]                       # three winter days are too few to draw
    summer = shape["summer"]
    assert (summer["days"], summer["first_day"], summer["last_day"]) == (8, date(2026, 7, 1), date(2026, 7, 8))
    assert len(summer["prices"]) == 48
    assert summer["prices"][26] == 57.5                    # (40 + 7 x 60) / 8
    assert summer["prices"][0] == 100.0                    # the missing one is left out of the average
    # A day that is not wanted (no gas price, say) is not counted.
    assert build_site.time_of_day(half_hours, wanted - {summer_days[0]})["summer"]["days"] == 7
    assert build_site.time_of_day({}, set()) is None

    facts = build_site.season_facts(summer["prices"])
    assert (facts["cheapest_at"], facts["cheapest_price"]) == ("13:00", 57.5)
    assert facts["dearest_price"] == 100.0
    # 07:00 to 19:00 is 24 half hours: 23 at £100 and one at £57.50.
    assert round(facts["daytime"], 3) == round((23 * 100 + 57.5) / 24, 3)
    assert facts["rest"] == 100.0
    assert facts["blocks"][0] == 100.0 and round(facts["blocks"][3], 3) == round((7 * 100 + 57.5) / 8, 3)
    sentence = build_site.time_of_day_sentence(shape)
    assert "summer time (8 days), the cheapest half hour started at 13:00 (£57.50)" in sentence
    assert "winter time" not in sentence


def test_build_with_half_hourly_prices(tmp_path, monkeypatch):
    monkeypatch.setattr(build_site, "MIN_DAYS_FOR_A_SEASON", 3)    # the test database has only six days
    db = make_db(tmp_path / "test.db", DAYTIME)
    prices = [100.0] * 14 + [150.0] * 24 + [100.0] * 10            # dearer from 07:00 to 19:00
    tracker.save(db, "electricity_half_hours", {day: tracker.pack_prices(prices) for day in ELECTRICITY})
    tracker.save(db, "electricity_half_hours", {date(2026, 2, 3): ""})   # one day without a full set
    db.close()
    out = tmp_path / "site"
    build_site.build(db_path=str(tmp_path / "test.db"), out_dir=str(out),
                     now=datetime(2026, 2, 4, 6, 30, tzinfo=timezone.utc))
    page = (out / "index.html").read_text(encoding="utf-8")
    assert not re.findall(r"\{\{[A-Z_0-9]+\}\}", page)
    assert 'id="chart-shape"' in page and "Electricity price by time of day" in page
    assert "Winter time: 29 Jan to 2 Feb 2026, 5 days" in page         # all six days are in winter; one has no set
    assert "Summer time:" not in page
    assert "The price depends on the time of day." in page
    assert "From 07:00 to 19:00 the price averaged £150.00, against £100.00 for the other twelve hours." in page
    assert '<th scope="row">08:00 to 12:00</th><td>£150.00</td>' in page
    data = json.loads((out / "data.json").read_text(encoding="utf-8"))
    assert list(data["shape"]) == ["winter"] and data["shape"]["winter"] == prices


def test_last_seven_days_and_weekends():
    """summary() compares the newest 7 days with the 7 before, and weekends with weekdays."""
    def row(day, clean):
        return {"day": day, "electricity": 100.0, "gas_p": 5.0, "gas": 50.0, "cost": 100.0,
                "spark": clean, "clean": clean, "daytime": None, "clean_daytime": None}
    # 14 days, Thu 1 Jan to Wed 14 Jan 2026. The clean spread is 1, 2, ... 14.
    rows = [row(date(2026, 1, n), float(n)) for n in range(1, 15)]
    s = build_site.summary(rows)
    assert s["last_7"] == {"average": 11.0, "positive_days": 7}     # (8 + ... + 14) / 7
    assert s["previous_7"] == {"average": 4.0}                      # (1 + ... + 7) / 7
    # Weekend days are 3, 4, 10 and 11 Jan: (3 + 4 + 10 + 11) / 4 = 7.
    assert s["weekend_clean"] == 7.0
    assert s["weekday_clean"] == (sum(range(1, 15)) - 28) / 10      # 7.7
    assert s["daytime"] is None
    # With fewer than 14 days there is nothing to compare.
    assert build_site.summary(rows[:13])["last_7"] is None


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
    assert all(len(data[key]) == 6 for key in (
        "electricity", "gas_p", "cost", "spark", "clean", "clean_avg7",
        "electricity_day", "clean_day", "clean_day_avg7"))
    assert data["clean_avg7"] == [None] * 6                 # fewer than 7 days: no weekly average yet
    # No daytime prices in this database: the lists are there but empty, the
    # extra line under the headline is left out and the tables say "n/a".
    assert data["clean_day"] == [None] * 6
    # No half-hourly prices either: no time-of-day chart.
    assert data["shape"] is None and 'id="chart-shape"' not in page
    assert "Daytime hours only" not in page and "The daytime hours have" not in page
    assert "<td>n/a</td>" in page

    with open(out / "prices.csv", newline="", encoding="utf-8") as f:
        table = list(csv.reader(f))
    assert len(table) == 7 and table[0][0] == "day" and table[-1][0] == "2026-02-03"
    assert table[0][-2:] == ["electricity_0700_to_1900_gbp_per_mwh", "clean_spark_spread_0700_to_1900_gbp_per_mwh"]
    assert table[-1][-2:] == ["", ""]
    assert (out / "share.png").stat().st_size > 10_000


def test_build_with_daytime_prices(tmp_path):
    make_db(tmp_path / "test.db", DAYTIME).close()
    out = tmp_path / "site"
    now = datetime(2026, 2, 4, 6, 30, tzinfo=timezone.utc)
    build_site.build(db_path=str(tmp_path / "test.db"), out_dir=str(out), now=now)
    page = (out / "index.html").read_text(encoding="utf-8")
    assert not re.findall(r"\{\{[A-Z_0-9]+\}\}", page)
    sign = build_site.NO_BREAK
    # 3 Feb: daytime £160 minus the £129.52 cost.
    assert f"Daytime hours only, 07:00 to 19:00: +{sign}£30.48." in page
    assert "The daytime hours have paid better." in page
    assert "The daytime figure was the higher of the two in every month." in page
    assert "On 2 of the 3 days when the whole day was below zero" in page
    assert "<td>n/a</td>" not in page
    assert 'id="spread-switch"' in page

    data = json.loads((out / "data.json").read_text(encoding="utf-8"))
    assert data["electricity_day"] == [DAYTIME[d] for d in sorted(DAYTIME)]
    assert data["clean_day"][-1] == 30.48
    with open(out / "prices.csv", newline="", encoding="utf-8") as f:
        table = list(csv.reader(f))
    assert table[-1][-2:] == ["160.0", "30.48"]


def test_old_prices_get_a_warning(tmp_path):
    make_db(tmp_path / "test.db").close()
    out = tmp_path / "site"
    now = datetime(2026, 2, 10, 6, 30, tzinfo=timezone.utc)  # a week after the last price
    build_site.build(db_path=str(tmp_path / "test.db"), out_dir=str(out), now=now)
    assert "The newest prices here are 7 days old" in (out / "index.html").read_text(encoding="utf-8")
