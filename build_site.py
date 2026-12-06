"""
Builds the public website for the UK energy price tracker.

tracker.py fetches the prices and saves them in energy_prices.db. This file
reads that database, works out the figures shown on the web page, and writes
a small website into the "site" folder:

  * site/index.html   the page itself, made from site_template.html
  * site/data.json    every daily figure, for anyone who wants the numbers
  * site/prices.csv   the same figures as a file a spreadsheet can open
  * site/share.png    a picture of the main chart, shown when a link to the
                      page is shared, or if JavaScript is switched off

Nothing here goes to the internet. The page is "static": plain files that
any web host can serve, with no server program behind them.

Run it with:   python build_site.py
"""

import argparse
import calendar
import csv
import html
import json
import os
import sqlite3
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import tracker

TEMPLATE_FILE = "site_template.html"
OUT_DIR = "site"

# A real minus sign. It is as wide as a plus sign, so columns of numbers line up.
MINUS = "\u2212"
# An invisible character that stops a line of text breaking at that point.
# Put after a plus or minus sign, it keeps the sign next to its number.
NO_BREAK = "\u2060"
# What a table shows where a day or month has no daytime price.
NO_VALUE = "n/a"
# UK clock time, which knows when the clocks go forward and back.
UK_TIME = ZoneInfo("Europe/London")
# The time-of-day chart needs at least this many days in a season to draw it.
MIN_DAYS_FOR_A_SEASON = 7


# --- Step 1: read the database ------------------------------------------------

def load_days(db: sqlite3.Connection) -> list[dict]:
    """Return one row per day, oldest first, for days that have every figure.

    Each row holds:
      electricity  £/MWh   Elexon Market Index Price, daily average
      gas_p        p/kWh   National Gas System Average Price
      gas          £/MWh   the same gas price, converted
      cost         £/MWh   cost of making 1 MWh of electricity from gas:
                           the gas burned plus the carbon emitted
      spark        £/MWh   spark spread (electricity minus gas burned)
      clean        £/MWh   clean spark spread (spark spread minus carbon)
      daytime      £/MWh   electricity price for 07:00 to 19:00 only
      clean_daytime £/MWh  clean spark spread for 07:00 to 19:00 only:
                           the daytime price minus the same cost

    The two daytime figures are None (no value) on a day that has no
    daytime price saved yet.
    """
    electricity = tracker.load(db, "electricity")
    daytime = tracker.load(db, "electricity_daytime")
    gas = tracker.load(db, "gas")
    spark = tracker.load(db, "spark_spread")
    clean = tracker.load(db, "clean_spark_spread")
    carbon = tracker.carbon_cost_per_mwh()

    rows = []
    for day in sorted(electricity.keys() & gas.keys() & spark.keys() & clean.keys()):
        gas_gbp = tracker.p_per_kwh_to_gbp_per_mwh(gas[day])
        cost = round(gas_gbp / tracker.EFFICIENCY + carbon, 2)
        day_price = daytime.get(day)
        rows.append({
            "day": day,
            "electricity": electricity[day],
            "gas_p": gas[day],
            "gas": round(gas_gbp, 2),
            "cost": cost,
            "spark": spark[day],
            "clean": clean[day],
            "daytime": day_price,
            "clean_daytime": None if day_price is None else round(day_price - cost, 2),
        })
    return rows


# --- Step 2: work out the figures on the page ---------------------------------

def mean(values: list[float]) -> float:
    """The ordinary average: add them up and divide by how many there are."""
    return sum(values) / len(values)


def trailing_average(values: list[float], window: int = 7) -> list[float | None]:
    """Average of each value and the ones just before it (7 days by default).

    It smooths out day-to-day jumps so the trend is easier to see. The first
    few days have no full week behind them, so they get None (no value). So
    does any day whose week includes a missing figure.
    """
    out = []
    for i in range(len(values)):
        week = values[max(0, i + 1 - window):i + 1]
        if len(week) < window or any(v is None for v in week):
            out.append(None)
        else:
            out.append(round(mean(week), 2))
    return out


def monthly_summary(rows: list[dict]) -> list[dict]:
    """One line per calendar month: how many days, the average of each figure,
    and on how many days the clean spark spread was below zero."""
    months = {}
    for row in rows:
        months.setdefault((row["day"].year, row["day"].month), []).append(row)

    out = []
    for (year, month), group in sorted(months.items()):
        daytime = [r["clean_daytime"] for r in group if r["clean_daytime"] is not None]
        out.append({
            "year": year,
            "month": month,
            "first_day": group[0]["day"],
            "last_day": group[-1]["day"],
            "days": len(group),
            "electricity": mean([r["electricity"] for r in group]),
            "gas": mean([r["gas"] for r in group]),
            "spark": mean([r["spark"] for r in group]),
            "clean": mean([r["clean"] for r in group]),
            # None if the month has no daytime prices at all.
            "clean_daytime": mean(daytime) if daytime else None,
            "negative_days": sum(1 for r in group if r["clean"] < 0),
        })
    return out


def daytime_summary(rows: list[dict]) -> dict | None:
    """Compare the 07:00 to 19:00 spread with the all-day one.

    Only days that have a daytime price are counted, and the all-day average
    is worked out over those same days, so the two are compared like for
    like. Returns None when no day has a daytime price yet.
    """
    days = [r for r in rows if r["clean_daytime"] is not None]
    if not days:
        return None
    below_zero_all_day = [r for r in days if r["clean"] < 0]
    return {
        "days": len(days),
        "average": mean([r["clean_daytime"] for r in days]),
        "all_day_average": mean([r["clean"] for r in days]),
        "positive_days": sum(1 for r in days if r["clean_daytime"] > 0),
        "all_day_positive_days": sum(1 for r in days if r["clean"] > 0),
        "below_zero_all_day": len(below_zero_all_day),
        # Days when the whole day was below zero but 07:00 to 19:00 was above it.
        "rescued_days": sum(1 for r in below_zero_all_day if r["clean_daytime"] > 0),
    }


def load_half_hours(db: sqlite3.Connection) -> dict[date, list]:
    """Return {day: that day's 48 half-hourly prices} for every day that has
    them. Position 0 is midnight to 00:30. A half hour nobody traded in is
    None. Days the tracker could not save 48 prices for are left out."""
    out = {}
    for day, text in tracker.load(db, "electricity_half_hours").items():
        prices = tracker.unpack_prices(text)
        if prices is not None and len(prices) == 48:
            out[day] = prices
    return out


def is_summer_time(day: date) -> bool:
    """True if UK clocks are on British Summer Time at midday on this day.
    The clocks go forward on the last Sunday of March and back on the last
    Sunday of October."""
    return bool(datetime(day.year, day.month, day.day, 12, tzinfo=UK_TIME).dst())


def time_of_day(half_hours: dict[date, list], days_wanted: set) -> dict | None:
    """Average price for each half hour of the day, worked out separately for
    days on summer time and days on winter time.

    Returns {"summer": {...}, "winter": {...}} with, for each season it has
    enough days for: how many days, the first and last of them, and a list
    of 48 average prices (position 0 is midnight to 00:30). Returns None if
    neither season has enough days. Only days in days_wanted are counted,
    so this uses the same days as the rest of the page.
    """
    seasons = {"summer": [], "winter": []}
    for day in sorted(half_hours):
        if day in days_wanted:
            seasons["summer" if is_summer_time(day) else "winter"].append(day)
    out = {}
    for name, days in seasons.items():
        if len(days) < MIN_DAYS_FOR_A_SEASON:
            continue
        prices = []
        for i in range(48):
            traded = [half_hours[day][i] for day in days if half_hours[day][i] is not None]
            prices.append(round(mean(traded), 2) if traded else None)
        out[name] = {"days": len(days), "first_day": days[0], "last_day": days[-1], "prices": prices}
    return out or None


def half_hour_start(i: int) -> str:
    """The clock time half hour number i starts at: 0 -> 00:00, 27 -> 13:30."""
    return f"{i // 2:02d}:{'30' if i % 2 else '00'}"


def season_facts(prices: list) -> dict:
    """The few figures the page quotes about one season's 48 average prices."""
    known = [(p, i) for i, p in enumerate(prices) if p is not None]
    daytime = [p for p, i in known if tracker.DAYTIME_FIRST_PERIOD - 1 <= i <= tracker.DAYTIME_LAST_PERIOD - 1]
    rest = [p for p, i in known if not (tracker.DAYTIME_FIRST_PERIOD - 1 <= i <= tracker.DAYTIME_LAST_PERIOD - 1)]
    cheapest, dearest = min(known), max(known)
    return {
        "cheapest_price": cheapest[0], "cheapest_at": half_hour_start(cheapest[1]),
        "dearest_price": dearest[0], "dearest_at": half_hour_start(dearest[1]),
        "daytime": mean(daytime) if daytime else None,
        "rest": mean(rest) if rest else None,
        # Six four-hour blocks: midnight to 04:00, 04:00 to 08:00, and so on.
        "blocks": [mean([p for p in prices[b * 8:b * 8 + 8] if p is not None])
                   if any(p is not None for p in prices[b * 8:b * 8 + 8]) else None
                   for b in range(6)],
    }


def summary(rows: list[dict]) -> dict:
    """The headline figures. Everything the page says in words comes from here."""
    latest = rows[-1]
    last_30 = rows[-30:]
    clean = [r["clean"] for r in rows]
    weekend = [r["electricity"] for r in rows if r["day"].weekday() >= 5]  # Sat, Sun
    weekday = [r["electricity"] for r in rows if r["day"].weekday() < 5]
    weekend_clean = [r["clean"] for r in rows if r["day"].weekday() >= 5]
    weekday_clean = [r["clean"] for r in rows if r["day"].weekday() < 5]
    # The newest 7 days against the 7 before them. Needs 14 days of prices.
    last_7 = previous_7 = None
    if len(rows) >= 14:
        last_7 = {"average": mean(clean[-7:]), "positive_days": sum(1 for v in clean[-7:] if v > 0)}
        previous_7 = {"average": mean(clean[-14:-7])}
    return {
        "last_7": last_7,
        "previous_7": previous_7,
        "weekend_clean": mean(weekend_clean) if weekend_clean else None,
        "weekday_clean": mean(weekday_clean) if weekday_clean else None,
        "daytime": daytime_summary(rows),
        "latest": latest,
        "first_day": rows[0]["day"],
        "days": len(rows),
        "positive_days": sum(1 for v in clean if v > 0),
        "clean_average": mean(clean),
        "average_30": {key: mean([r[key] for r in last_30])
                       for key in ("electricity", "gas_p", "gas", "cost", "spark", "clean")},
        "days_in_30": len(last_30),
        "best_clean": max(rows, key=lambda r: r["clean"]),
        "worst_clean": min(rows, key=lambda r: r["clean"]),
        "dearest_electricity": max(rows, key=lambda r: r["electricity"]),
        "cheapest_electricity": min(rows, key=lambda r: r["electricity"]),
        "weekend_electricity": mean(weekend) if weekend else None,
        "weekday_electricity": mean(weekday) if weekday else None,
    }


# --- Step 3: turn numbers and dates into text ---------------------------------

def gbp(value: float, signed: bool = False) -> str:
    """Format pounds: 276.12 -> £276.12. With signed=True a gain gets a plus
    sign (+£111.43). A loss always gets a minus sign (−£4.98)."""
    text = f"£{abs(value):,.2f}"
    if round(value, 2) < 0:
        return MINUS + NO_BREAK + text
    if signed and round(value, 2) > 0:
        return "+" + NO_BREAK + text
    return text


def plain(text: str) -> str:
    """Remove the invisible no-break character, for places that are not web
    page text: the picture, the link preview and messages on the screen."""
    return text.replace(NO_BREAK, "")


def long_date(day: date) -> str:
    """Fri 4 Dec 2026"""
    return f"{day:%a} {day.day} {day:%b %Y}"


def short_date(day: date) -> str:
    """4 Dec"""
    return f"{day.day} {day:%b}"


def ordinal(n: int) -> str:
    """1 -> 1st, 2 -> 2nd, 22 -> 22nd, 11 -> 11th"""
    if 10 <= n % 100 <= 20:
        return f"{n}th"
    suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def month_label(m: dict) -> str:
    """'November 2026', or 'July 2026 (from 22nd)' when the month is not
    complete in the data."""
    label = f"{calendar.month_name[m['month']]} {m['year']}"
    days_in_month = calendar.monthrange(m["year"], m["month"])[1]
    if m["first_day"].day > 1:
        label += f" (from {ordinal(m['first_day'].day)})"
    elif m["last_day"].day < days_in_month:
        label += f" (to {ordinal(m['last_day'].day)})"
    return label


# --- Step 4: build the pieces of the page -------------------------------------

def sparkline(values: list[float], width: int = 132, height: int = 34) -> str:
    """A tiny line chart with no axes, drawn as SVG (a picture made of text).
    It shows the shape of the last few weeks at a glance."""
    lo, hi = min(values), max(values)
    span = (hi - lo) or 1  # avoid dividing by zero if every value is equal
    pad = 4
    step = (width - 2 * pad) / max(len(values) - 1, 1)
    points = [(pad + i * step, pad + (hi - v) / span * (height - 2 * pad))
              for i, v in enumerate(values)]
    path = " ".join(f"{'M' if i == 0 else 'L'}{x:.1f},{y:.1f}" for i, (x, y) in enumerate(points))
    end_x, end_y = points[-1]
    return (
        f'<svg class="spark" viewBox="0 0 {width} {height}" width="{width}" height="{height}" '
        f'aria-hidden="true" focusable="false">'
        f'<path d="{path}" fill="none"/>'
        f'<circle cx="{end_x:.1f}" cy="{end_y:.1f}" r="3.5"/></svg>'
    )


def tile(label: str, value: str, unit: str, note: str, values: list[float]) -> str:
    """One of the four boxes under the headline: a label, today's figure,
    a comparison, and a sparkline."""
    return (
        '<article class="tile">'
        f'<h3 class="tile-label">{html.escape(label)}</h3>'
        f'<p class="tile-value">{html.escape(value)}<span class="unit">{html.escape(unit)}</span></p>'
        f'<p class="tile-note">{html.escape(note)}</p>'
        f'{sparkline(values)}'
        '</article>'
    )


def tiles_html(rows: list[dict], s: dict) -> str:
    latest, avg = s["latest"], s["average_30"]
    last = rows[-30:]
    n = s["days_in_30"]
    return "".join([
        tile("Electricity price", gbp(latest["electricity"]), "/MWh",
             f"{n}-day average {gbp(avg['electricity'])}", [r["electricity"] for r in last]),
        tile("Gas price", f"{latest['gas_p']:.2f}p", "/kWh",
             f"That is {gbp(latest['gas'])}/MWh. {n}-day average {avg['gas_p']:.2f}p",
             [r["gas_p"] for r in last]),
        tile("Cost of 1 MWh made from gas", gbp(latest["cost"]), "/MWh",
             f"Gas burned plus carbon. {n}-day average {gbp(avg['cost'])}", [r["cost"] for r in last]),
        tile("Spark spread, before carbon", gbp(latest["spark"], signed=True), "/MWh",
             f"{n}-day average {gbp(avg['spark'], signed=True)}", [r["spark"] for r in last]),
    ])


def hero_sentence(latest: dict) -> str:
    """One plain sentence saying what the headline number means."""
    amount = f"£{abs(latest['clean']):,.0f}"
    day_name = f"{latest['day']:%A}"
    if latest["clean"] > 0:
        return (f"At {day_name}\u2019s prices, a gas power station kept about {amount} from each "
                "megawatt-hour of electricity it sold, after paying for its gas and its carbon emissions.")
    if latest["clean"] < 0:
        return (f"At {day_name}\u2019s prices, a gas power station lost about {amount} on each "
                "megawatt-hour of electricity it sold, once gas and carbon emissions were paid for. "
                "That gives it a reason to switch off.")
    return (f"At {day_name}\u2019s prices, a gas power station broke even: the electricity it sold "
            "just covered its gas and its carbon emissions.")


SEASON_NAMES = {"summer": "summer time", "winter": "winter time"}


def time_of_day_sentence(shape: dict) -> str:
    """One sentence per season: when the cheapest and dearest half hours
    start, and the 07:00 to 19:00 average against the other twelve hours."""
    parts = []
    for name in ("summer", "winter"):
        if name not in shape:
            continue
        f = season_facts(shape[name]["prices"])
        text = (f"With the clocks on {SEASON_NAMES[name]} ({shape[name]['days']} days), the cheapest half hour "
                f"started at {f['cheapest_at']} ({gbp(f['cheapest_price'])}) and the dearest at "
                f"{f['dearest_at']} ({gbp(f['dearest_price'])}).")
        if f["daytime"] is not None and f["rest"] is not None:
            text += (f" From 07:00 to 19:00 the price averaged {gbp(f['daytime'])}, against "
                     f"{gbp(f['rest'])} for the other twelve hours.")
        parts.append(text)
    return " ".join(parts)


def findings_html(s: dict, months: list[dict], shape: dict | None = None) -> str:
    """A short list of what the data shows so far, written from the figures."""
    n, pos = s["days"], s["positive_days"]
    items = []

    share = round(100 * pos / n)
    items.append((
        f"In the money on {pos} of {n} days ({share}%).",
        "Those are the days when the electricity price covered both the gas burned and the carbon emitted."
    ))

    avg = s["clean_average"]
    verdict = ("so on an average day the plant lost money." if avg < 0 else
               "so on an average day the plant made money." if avg > 0 else
               "so on an average day the plant broke even.")
    items.append((
        f"The clean spark spread has averaged {gbp(avg, signed=True)} per MWh,",
        f"{verdict} The best day was {long_date(s['best_clean']['day'])} "
        f"({gbp(s['best_clean']['clean'], signed=True)}) and the worst was "
        f"{long_date(s['worst_clean']['day'])} ({gbp(s['worst_clean']['clean'], signed=True)})."
    ))

    if s["last_7"] is not None:
        now, before = s["last_7"]["average"], s["previous_7"]["average"]
        direction = ("up from" if round(now, 2) > round(before, 2) else
                     "down from" if round(now, 2) < round(before, 2) else "the same as")
        items.append((
            f"The last 7 days averaged {gbp(now, signed=True)} per MWh,",
            f"{direction} {gbp(before, signed=True)} in the 7 days before. "
            f"{s['last_7']['positive_days']} of the 7 were in the money."
        ))

    if len(months) >= 2:
        this, prev = months[-1], months[-2]
        this_name, prev_name = calendar.month_name[this["month"]], calendar.month_name[prev["month"]]
        days_word = "day" if this["days"] == 1 else "days"
        items.append((
            f"{this_name} so far ({this['days']} {days_word}): {gbp(this['clean'], signed=True)}. "
            f"{prev_name}: {gbp(prev['clean'], signed=True)}.",
            f"Electricity has averaged {gbp(this['electricity'])} against {gbp(prev['electricity'])}, "
            f"and gas {gbp(this['gas'])} against {gbp(prev['gas'])}."
        ))

    d = s["daytime"]
    if d is not None:
        better = ("paid better" if round(d["average"], 2) > round(d["all_day_average"], 2) else
                  "paid worse" if round(d["average"], 2) < round(d["all_day_average"], 2) else "paid the same")
        # Say how many days are being compared only when some days have no daytime price.
        over = "" if d["days"] == n else f" over the {d['days']} days that have a daytime price"
        rest = (f"Counting only 07:00 to 19:00, which the power market calls the peak hours on weekdays, "
                f"the clean spark spread has averaged {gbp(d['average'], signed=True)}{over}, against "
                f"{gbp(d['all_day_average'], signed=True)} across the whole day.")
        rest += daytime_months_sentence(months)
        if d["below_zero_all_day"]:
            days_word = "day" if d["below_zero_all_day"] == 1 else "days"
            rest += (f" On {d['rescued_days']} of the {d['below_zero_all_day']} {days_word} when the whole "
                     "day was below zero, the daytime hours were still above it.")
        items.append((f"The daytime hours have {better}.", rest))

    if shape:
        items.append(("The price depends on the time of day.", time_of_day_sentence(shape)))

    if s["weekend_electricity"] is not None and s["weekday_electricity"] is not None:
        cheaper = "cheaper" if s["weekend_electricity"] < s["weekday_electricity"] else "dearer"
        rest = (f"Electricity has averaged {gbp(s['weekend_electricity'])} on Saturdays and Sundays and "
                f"{gbp(s['weekday_electricity'])} on weekdays")
        if s["weekend_clean"] is not None and s["weekday_clean"] is not None:
            rest += (f", which puts the clean spark spread at {gbp(s['weekend_clean'], signed=True)} at "
                     f"weekends and {gbp(s['weekday_clean'], signed=True)} on weekdays")
        items.append((f"Weekends are {cheaper}.", rest + "."))

    return "".join(
        f"<li><strong>{html.escape(lead)}</strong> {html.escape(rest)}</li>" for lead, rest in items
    )


def join_words(words: list[str]) -> str:
    """["July", "August", "September"] -> "July, August and September"."""
    if len(words) <= 1:
        return "".join(words)
    return ", ".join(words[:-1]) + " and " + words[-1]


def daytime_months_sentence(months: list[dict]) -> str:
    """Say in which months the daytime spread beat the all-day one and in
    which it fell short. This only reports what the figures show: the
    daytime hours are not the dearer ones in every season."""
    months = [m for m in months if m["clean_daytime"] is not None]
    # Give the year as well only when the months come from more than one year.
    several_years = len({m["year"] for m in months}) > 1
    def names(group):
        return join_words([calendar.month_name[m["month"]] + (f" {m['year']}" if several_years else "")
                           for m in group])
    higher = [m for m in months if round(m["clean_daytime"], 2) > round(m["clean"], 2)]
    lower = [m for m in months if round(m["clean_daytime"], 2) < round(m["clean"], 2)]
    if higher and lower:
        return (f" The daytime figure was the lower of the two in {names(lower)} "
                f"and the higher in {names(higher)}.")
    if higher and len(months) > 1:
        return " The daytime figure was the higher of the two in every month."
    if lower and len(months) > 1:
        return " The daytime figure was the lower of the two in every month."
    return ""


def monthly_table_html(months: list[dict]) -> str:
    rows = []
    for m in reversed(months):  # newest month first
        rows.append(
            "<tr>"
            f'<th scope="row">{html.escape(month_label(m))}</th>'
            f"<td>{m['days']}</td>"
            f"<td>{gbp(m['electricity'])}</td>"
            f"<td>{gbp(m['gas'])}</td>"
            f"<td>{gbp(m['spark'], signed=True)}</td>"
            f"<td>{gbp(m['clean'], signed=True)}</td>"
            f"<td>{signed_or_blank(m['clean_daytime'])}</td>"
            f"<td>{m['negative_days']} of {m['days']}</td>"
            "</tr>"
        )
    return "".join(rows)


def signed_or_blank(value: float | None) -> str:
    """A signed amount such as +£12.34, or "n/a" where there is no figure."""
    return NO_VALUE if value is None else gbp(value, signed=True)


def daily_table_html(rows: list[dict]) -> str:
    out = []
    for r in reversed(rows):  # newest day first
        out.append(
            "<tr>"
            f'<th scope="row">{long_date(r["day"])}</th>'
            f"<td>{gbp(r['electricity'])}</td>"
            f"<td>{r['gas_p']:.2f}p</td>"
            f"<td>{gbp(r['cost'])}</td>"
            f"<td>{gbp(r['spark'], signed=True)}</td>"
            f"<td>{gbp(r['clean'], signed=True)}</td>"
            f"<td>{NO_VALUE if r['daytime'] is None else gbp(r['daytime'])}</td>"
            f"<td>{signed_or_blank(r['clean_daytime'])}</td>"
            "</tr>"
        )
    return "".join(out)


def season_range(season: dict) -> str:
    """'22 Jul to 24 Oct 2026', for the chart's key."""
    first, last = season["first_day"], season["last_day"]
    if first.year == last.year:
        return f"{short_date(first)} to {short_date(last)} {last.year}"
    return f"{short_date(first)} {first.year} to {short_date(last)} {last.year}"


def time_of_day_section_html(shape: dict | None) -> str:
    """The whole "price by time of day" card: heading, key, an empty box the
    page's own program draws the chart into, and a small table of the same
    figures in four-hour blocks. Returns nothing if there is no data yet."""
    if not shape:
        return ""
    keys = {"summer": "key-gas", "winter": "key-elec"}
    names = {"summer": "Summer time", "winter": "Winter time"}
    present = [name for name in ("summer", "winter") if name in shape]
    legend = "".join(
        f'<li><span class="key key-line {keys[name]}"></span>{names[name]}: '
        f'{html.escape(season_range(shape[name]))}, {shape[name]["days"]} days</li>'
        for name in present)
    facts = {name: season_facts(shape[name]["prices"]) for name in present}
    head = "".join(f'<th scope="col">{names[name]}</th>' for name in present)
    body = ""
    for b in range(6):
        cells = "".join(
            f"<td>{NO_VALUE if facts[name]['blocks'][b] is None else gbp(facts[name]['blocks'][b])}</td>"
            for name in present)
        body += f'<tr><th scope="row">{b * 4:02d}:00 to {b * 4 + 4:02d}:00</th>{cells}</tr>'
    return (
        '<section class="card" aria-labelledby="shape-title">'
        '<div class="card-head">'
        '<h2 id="shape-title">Electricity price by time of day</h2>'
        '<p class="sub">£ per MWh. The average price for each half hour of the day, worked out separately '
        'for days with the clocks on summer time and on winter time. The shaded band is 07:00 to 19:00.</p>'
        '</div>'
        f'<ul class="legend">{legend}</ul>'
        '<div class="chart" id="chart-shape" tabindex="0" role="group" aria-label="Line chart of the average '
        'electricity price for each half hour of the day, from midnight to midnight. Use the left and right '
        'arrow keys to read each half hour. The table below gives the same figures in four-hour blocks."></div>'
        '<p class="chart-hint">Point at the chart, or tap it, to read one half hour.</p>'
        '<div class="table-scroll"><table><thead><tr><th scope="col">Time of day</th>'
        f'{head}</tr></thead><tbody>{body}</tbody></table></div>'
        '</section>'
    )


def chart_data(rows: list[dict], shape: dict | None = None) -> dict:
    """The figures the charts on the page draw, as plain lists.

    The three "day" lists are for 07:00 to 19:00 only. They hold null (no
    value) for any day without a daytime price. "shape" holds the 48 average
    prices by time of day for each season, or null when there are none yet.
    """
    return {
        "shape": ({name: shape[name]["prices"] for name in shape} if shape else None),
        "days": [r["day"].isoformat() for r in rows],
        "electricity": [r["electricity"] for r in rows],
        "gas_p": [r["gas_p"] for r in rows],
        "cost": [r["cost"] for r in rows],
        "spark": [r["spark"] for r in rows],
        "clean": [r["clean"] for r in rows],
        "clean_avg7": trailing_average([r["clean"] for r in rows], 7),
        "electricity_day": [r["daytime"] for r in rows],
        "clean_day": [r["clean_daytime"] for r in rows],
        "clean_day_avg7": trailing_average([r["clean_daytime"] for r in rows], 7),
    }


# --- Step 5: write the files ---------------------------------------------------

def write_csv(rows: list[dict], path: str) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow([
            "day", "electricity_gbp_per_mwh", "gas_p_per_kwh", "gas_gbp_per_mwh",
            "cost_of_1mwh_from_gas_gbp", "spark_spread_gbp_per_mwh", "clean_spark_spread_gbp_per_mwh",
            "electricity_0700_to_1900_gbp_per_mwh", "clean_spark_spread_0700_to_1900_gbp_per_mwh",
        ])
        for r in rows:
            # A day with no daytime price gets two empty cells at the end.
            writer.writerow([r["day"].isoformat(), r["electricity"], r["gas_p"], r["gas"],
                             r["cost"], r["spark"], r["clean"],
                             "" if r["daytime"] is None else r["daytime"],
                             "" if r["clean_daytime"] is None else r["clean_daytime"]])


def draw_share_image(rows: list[dict], path: str) -> None:
    """Draw the main chart as a 1200 x 630 picture. Sites such as LinkedIn show
    it as the preview when someone shares a link to the page."""
    import matplotlib
    matplotlib.use("Agg")  # draw straight to a file; no window needed
    import matplotlib.dates as mdates
    import matplotlib.pyplot as plt

    days = [r["day"] for r in rows]
    electricity = [r["electricity"] for r in rows]
    cost = [r["cost"] for r in rows]
    latest = rows[-1]
    blue, orange, ink, grey = "#257de0", "#f47230", "#141a21", "#56616d"

    fig = plt.figure(figsize=(12, 6.3), dpi=100)
    ax = fig.add_axes([0.065, 0.11, 0.905, 0.56])
    ax.plot(days, electricity, color=blue, linewidth=2.2, label="Electricity price")
    ax.plot(days, cost, color=orange, linewidth=2.2, label="Cost of making it from gas (gas + carbon)")
    ax.fill_between(days, electricity, cost, where=[e >= c for e, c in zip(electricity, cost)],
                    color=blue, alpha=0.12, linewidth=0, interpolate=True)
    ax.fill_between(days, electricity, cost, where=[e < c for e, c in zip(electricity, cost)],
                    color=orange, alpha=0.14, linewidth=0, interpolate=True)
    ax.set_ylim(bottom=0)
    ax.margins(x=0.01)
    ax.xaxis.set_major_locator(mdates.MonthLocator())
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%b"))
    ax.yaxis.set_major_formatter(lambda v, _: f"£{v:,.0f}")
    ax.tick_params(colors=grey, labelsize=13, length=0)
    ax.grid(axis="y", color="#e7eaee", linewidth=1)
    ax.set_axisbelow(True)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color("#c2c8cf")
    ax.legend(loc="upper left", frameon=False, fontsize=13, labelcolor=grey, ncol=2,
              bbox_to_anchor=(0, 1.13), borderaxespad=0, handlelength=1.4)

    fig.text(0.065, 0.905, "UK Energy Price Tracker", fontsize=30, fontweight="bold", color=ink)
    fig.text(0.065, 0.835,
             f"Clean spark spread on {long_date(latest['day'])}: {plain(gbp(latest['clean'], signed=True))} per MWh",
             fontsize=18, color=grey)
    fig.savefig(path, facecolor="white")
    plt.close(fig)


def build(db_path: str = tracker.DB_FILE, out_dir: str = OUT_DIR,
          template_path: str = TEMPLATE_FILE, site_url: str = "",
          repo_url: str = "", now: datetime | None = None) -> dict:
    """Read the database and write the website. Returns the headline figures."""
    now = now or datetime.now(timezone.utc)
    db = tracker.open_db(db_path)
    rows = load_days(db)
    half_hours = load_half_hours(db)
    db.close()
    if not rows:
        raise RuntimeError("The database has no complete days yet. Run tracker.py first.")
    shape = time_of_day(half_hours, {r["day"] for r in rows})

    s = summary(rows)
    months = monthly_summary(rows)
    latest = s["latest"]
    data_age = (now.date() - latest["day"]).days

    if latest["clean"] > 0:
        state_class, state_text = "is-up", "In the money"
    elif latest["clean"] < 0:
        state_class, state_text = "is-down", "Out of the money"
    else:
        state_class, state_text = "is-flat", "Break-even"

    # A warning shown only when the newest prices are more than three days old.
    stale = ""
    if data_age > 3:
        stale = (f'<p class="notice" role="status">The newest prices here are {data_age} days old. '
                 "One of the two data sources may be running late.</p>")

    repo_link = ""
    if repo_url:
        repo_link = f' The code is on <a href="{html.escape(repo_url)}">GitHub</a>.'

    # One more line under the headline figure, when the newest day has a daytime price.
    hero_daytime = ""
    if latest["clean_daytime"] is not None:
        hero_daytime = ('<p class="hero-note">Daytime hours only, 07:00 to 19:00: '
                        f'{gbp(latest["clean_daytime"], signed=True)}.</p>')

    values = {
        "SITE_URL": html.escape(site_url),
        "DATA_JSON": json.dumps(chart_data(rows, shape), separators=(",", ":")),
        "LATEST_DATE": long_date(latest["day"]),
        "LATEST_ISO": latest["day"].isoformat(),
        "FIRST_DATE": long_date(s["first_day"]),
        "DAY_COUNT": str(s["days"]),
        "HERO_VALUE": gbp(latest["clean"], signed=True),
        "HERO_VALUE_PLAIN": plain(gbp(latest["clean"], signed=True)),
        "HERO_SENTENCE": html.escape(hero_sentence(latest)),
        "HERO_AVG_30": gbp(s["average_30"]["clean"], signed=True),
        "DAYS_IN_30": str(s["days_in_30"]),
        "HERO_AVG_ALL": gbp(s["clean_average"], signed=True),
        "HERO_DAYTIME": hero_daytime,
        "STATE_CLASS": state_class,
        "STATE_TEXT": state_text,
        "STALE_NOTICE": stale,
        "TILES": tiles_html(rows, s),
        "FINDINGS": findings_html(s, months, shape),
        "TIME_OF_DAY_SECTION": time_of_day_section_html(shape),
        "MONTHLY_ROWS": monthly_table_html(months),
        "DAILY_ROWS": daily_table_html(rows),
        "EFFICIENCY": f"{tracker.EFFICIENCY:.0%}",
        "GAS_PER_MWH": f"{1 / tracker.EFFICIENCY:g}",
        "CARBON_PRICE": gbp(tracker.CARBON_PRICE_GBP_PER_TONNE),
        "UK_ETS_PRICE": gbp(tracker.UK_ETS_PRICE_GBP_PER_TONNE),
        "UK_ETS_DATE": html.escape(tracker.UK_ETS_PRICE_DATE),
        "CARBON_SUPPORT": gbp(tracker.CARBON_PRICE_SUPPORT_GBP_PER_TONNE),
        "CARBON_COST": gbp(tracker.carbon_cost_per_mwh()),
        "EMISSIONS": f"{tracker.GAS_EMISSIONS_T_PER_MWH:g}",
        "EXAMPLE_ELECTRICITY": gbp(latest["electricity"]),
        "EXAMPLE_GAS": gbp(latest["gas"]),
        "EXAMPLE_GAS_COST": gbp(tracker.p_per_kwh_to_gbp_per_mwh(latest["gas_p"]) / tracker.EFFICIENCY),
        "EXAMPLE_COST": gbp(latest["cost"]),
        "EXAMPLE_CLEAN": gbp(latest["clean"], signed=True),
        "BUILT_AT": f"{long_date(now.date())}, {now:%H:%M} UTC",
        "YEAR": str(now.year),
        "REPO_LINK": repo_link,
    }

    with open(template_path, encoding="utf-8") as f:
        page = f.read()
    for key, value in values.items():
        page = page.replace("{{" + key + "}}", value)

    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "index.html"), "w", encoding="utf-8") as f:
        f.write(page)
    with open(os.path.join(out_dir, "data.json"), "w", encoding="utf-8") as f:
        json.dump(chart_data(rows, shape), f, separators=(",", ":"))
    write_csv(rows, os.path.join(out_dir, "prices.csv"))
    draw_share_image(rows, os.path.join(out_dir, "share.png"))
    return s


def main() -> None:
    parser = argparse.ArgumentParser(description="Build the tracker's website into the site folder.")
    parser.add_argument("--url", default=os.environ.get("SITE_URL", ""),
                        help="the site's public address, used for the link preview picture")
    args = parser.parse_args()

    site_url = args.url
    if site_url and not site_url.endswith("/"):
        site_url += "/"
    # On GitHub's computers these two settings exist and say which repository
    # this is, so the page can link to its own code.
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    repo_url = f"{server}/{repo}" if repo else ""

    s = build(site_url=site_url, repo_url=repo_url)
    print(f"Website written to {OUT_DIR}/ ({s['days']} days, latest {s['latest']['day']}, "
          f"clean spark spread {plain(gbp(s['latest']['clean'], signed=True))}/MWh)")


if __name__ == "__main__":
    main()
