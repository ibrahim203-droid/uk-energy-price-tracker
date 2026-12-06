"""Offline tests. They use small examples copied from, or shaped like, the
APIs' real responses, so they run without the internet."""
from datetime import date

import tracker


def test_daily_weighted_average():
    d = date(2026, 1, 1)
    records = [
        {"settlementDate": "2026-01-01", "settlementPeriod": 1, "price": 100, "volume": 300},
        {"settlementDate": "2026-01-01", "settlementPeriod": 2, "price": 60, "volume": 100},
        {"settlementDate": "2026-01-01", "settlementPeriod": 2, "price": 60, "volume": 100},  # repeat: ignored
        {"settlementDate": "2026-01-01", "settlementPeriod": 3, "price": 999, "volume": 0},  # no trading: ignored
        {"settlementDate": "2026-01-02", "settlementPeriod": 1, "price": 50, "volume": 10},  # outside range
    ]
    # (100*300 + 60*100) / 400 = 90
    assert tracker.daily_weighted_average(records, d, d) == {d: 90.0}


def test_daytime_only_average():
    d = date(2026, 1, 1)
    records = [
        {"settlementDate": "2026-01-01", "settlementPeriod": 14, "price": 10, "volume": 100},   # 06:30: too early
        {"settlementDate": "2026-01-01", "settlementPeriod": 15, "price": 100, "volume": 100},  # 07:00: first one in
        {"settlementDate": "2026-01-01", "settlementPeriod": 38, "price": 200, "volume": 300},  # 18:30: last one in
        {"settlementDate": "2026-01-01", "settlementPeriod": 39, "price": 999, "volume": 100},  # 19:00: too late
    ]
    # Daytime, 07:00 to 19:00: (100*100 + 200*300) / 400 = 175
    assert tracker.daily_weighted_average(
        records, d, d, tracker.DAYTIME_FIRST_PERIOD, tracker.DAYTIME_LAST_PERIOD) == {d: 175.0}
    # All day: every half hour counts. (10*100 + 100*100 + 200*300 + 999*100) / 600 = 284.83
    assert tracker.daily_weighted_average(records, d, d) == {d: 284.83}


def test_backfill_start():
    start = date(2026, 12, 1)
    saved = [date(2026, 7, 22), date(2026, 11, 30), date(2026, 12, 1)]
    # Every saved day is in both newer tables: start where we normally would.
    assert tracker.backfill_start(start, saved, saved, saved) == start
    # Older days missing from either table pull the start back to the earliest of them.
    assert tracker.backfill_start(start, saved, saved, [date(2026, 12, 1)]) == date(2026, 7, 22)
    assert tracker.backfill_start(start, saved, saved[1:], saved) == date(2026, 7, 22)
    # A gap inside the normal range changes nothing: it is downloaded anyway.
    assert tracker.backfill_start(start, [date(2026, 12, 3)], [], []) == start
    # A day from years ago is left alone.
    assert tracker.backfill_start(start, [date(2020, 1, 1)], [], []) == start


def test_half_hour_prices():
    d1, d2, d3 = date(2026, 1, 1), date(2026, 1, 2), date(2026, 1, 3)
    records = []
    for period in range(1, 49):                                   # an ordinary day
        records.append({"settlementDate": "2026-01-01", "settlementPeriod": period,
                        "price": 100 + period, "volume": 0 if period == 3 else 50})
    for period in range(1, 51):                                   # a 50-half-hour day (clocks go back)
        records.append({"settlementDate": "2026-01-02", "settlementPeriod": period, "price": 80, "volume": 50})
    records.append({"settlementDate": "2026-01-04", "settlementPeriod": 1, "price": 70, "volume": 50})  # out of range
    prices = tracker.half_hour_prices(records, d1, d3)
    assert list(prices) == [d1, d2]                               # no records at all for 3 Jan
    assert len(prices[d1]) == 48 and prices[d1][0] == 101 and prices[d1][47] == 148
    assert prices[d1][2] is None                                  # nothing traded in the third half hour
    assert prices[d2] is None                                     # not a 48-half-hour day

    # Saving turns a day into one line of text, and loading turns it back.
    text = tracker.pack_prices(prices[d1])
    assert text.startswith("101,102,,104,") and text.count(",") == 47
    assert tracker.unpack_prices(text) == prices[d1]
    assert tracker.pack_prices(None) == "" and tracker.unpack_prices("") is None
    assert tracker.pack_prices([81.69, None, 100.0]) == "81.69,,100"


def test_parse_gas_csv():
    text = (
        "Applicable At,Applicable For,Data Item,Value,Generated Time,Quality Indicator\n"
        "20/10/2026 12:40:00,01/10/2026,\"SAP, Actual Day\",6.1255,20/10/2026 12:41:00,L\n"
    )
    assert tracker.parse_gas_csv(text) == {date(2026, 10, 1): 6.1255}


def test_unit_conversion():
    assert tracker.p_per_kwh_to_gbp_per_mwh(8) == 80


def test_spark_spread():
    d1, d2, d3 = date(2026, 1, 1), date(2026, 1, 2), date(2026, 1, 3)
    electricity = {d1: 100.0, d2: 60.0, d3: 90.0}
    gas = {d1: 4.0, d2: 4.0}  # no gas price for d3, so no spread that day
    # d1: 100 - 40 / 0.5 = 20.   d2: 60 - 80 = -20 (losing money on fuel)
    assert tracker.spark_spread(electricity, gas) == {d1: 20.0, d2: -20.0}
    # A more efficient plant (60%) needs less gas: 100 - 40 / 0.6 = 33.33
    assert tracker.spark_spread(electricity, gas, efficiency=0.6)[d1] == 33.33


def test_carbon_cost_and_clean_spark_spread():
    # 0.2 t CO2 per MWh of gas / 0.5 efficiency = 0.4 t per MWh of power,
    # at £50/t that's £20/MWh.
    assert tracker.carbon_cost_per_mwh(carbon_price=50, emissions=0.2, efficiency=0.5) == 20
    # The real settings: 0.18231 / 0.5 x 80.97 = £29.52/MWh
    assert round(tracker.carbon_cost_per_mwh(), 2) == 29.52
    d1, d2 = date(2026, 1, 1), date(2026, 1, 2)
    assert tracker.clean_spark_spread({d1: 20.0, d2: -20.0}, carbon_cost=20) == {d1: 0.0, d2: -40.0}


def test_save_load_and_plot(tmp_path):
    db = tracker.open_db(str(tmp_path / "test.db"))
    tracker.save(db, "gas", {date(2026, 1, 1): 8.0})
    tracker.save(db, "gas", {date(2026, 1, 1): 9.0})  # same day again: replaced
    assert tracker.load(db, "gas") == {date(2026, 1, 1): 9.0}

    tracker.save(db, "electricity", {date(2026, 1, 1): 85.0, date(2026, 1, 2): 90.0})
    # The daytime table exists from the start and is empty until something is saved.
    assert tracker.load(db, "electricity_daytime") == {}
    tracker.save(db, "electricity_daytime", {date(2026, 1, 1): 95.5})
    assert tracker.load(db, "electricity_daytime") == {date(2026, 1, 1): 95.5}
    chart = tmp_path / "chart.png"
    gas = {date(2026, 1, 1): 8.0, date(2026, 1, 2): 8.5}
    spread = tracker.spark_spread(tracker.load(db, "electricity"), gas)
    tracker.save(db, "spark_spread", spread)
    assert tracker.load(db, "spark_spread") == {date(2026, 1, 1): -75.0, date(2026, 1, 2): -80.0}
    clean = tracker.clean_spark_spread(spread, carbon_cost=20)
    tracker.save(db, "clean_spark_spread", clean)
    assert tracker.load(db, "clean_spark_spread") == {date(2026, 1, 1): -95.0, date(2026, 1, 2): -100.0}
    tracker.plot(tracker.load(db, "electricity"), gas, spread, clean, str(chart))
    assert chart.stat().st_size > 0
