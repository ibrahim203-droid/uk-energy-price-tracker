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


def test_save_load_and_plot(tmp_path):
    db = tracker.open_db(str(tmp_path / "test.db"))
    tracker.save(db, "gas", {date(2026, 1, 1): 8.0})
    tracker.save(db, "gas", {date(2026, 1, 1): 9.0})  # same day again: replaced
    assert tracker.load(db, "gas") == {date(2026, 1, 1): 9.0}

    tracker.save(db, "electricity", {date(2026, 1, 1): 85.0, date(2026, 1, 2): 90.0})
    chart = tmp_path / "chart.png"
    gas = {date(2026, 1, 1): 8.0, date(2026, 1, 2): 8.5}
    spread = tracker.spark_spread(tracker.load(db, "electricity"), gas)
    tracker.save(db, "spark_spread", spread)
    assert tracker.load(db, "spark_spread") == {date(2026, 1, 1): -75.0, date(2026, 1, 2): -80.0}
    tracker.plot(tracker.load(db, "electricity"), gas, spread, str(chart))
    assert chart.stat().st_size > 0
