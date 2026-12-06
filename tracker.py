"""
UK energy price tracker.

Fetches two daily UK wholesale prices, works out the spark spread and clean
spark spread, saves everything in a small database, and draws it all on one
chart:

  * Electricity: the Market Index Price from Elexon (the company that runs
    the GB electricity balancing and settlement system).
  * Gas: the System Average Price (SAP) from National Gas (the company that
    runs Britain's high-pressure gas network).

The spark spread is electricity price minus the cost of the gas needed to
make that electricity. It shows roughly what a gas power station earns.
The clean spark spread also subtracts the cost of the plant's carbon
emissions.

It also saves a second electricity price for each day that counts only the
daytime hours, 07:00 to 19:00. The website uses it to work out a daytime
clean spark spread, to show how much the time of day matters. And it keeps
each day's 48 half-hourly prices, so the website can draw the average price
at each time of day.

Run it with:   python tracker.py --days 90
"""

import argparse
import csv
import io
import sqlite3
from datetime import date, datetime, timedelta

import requests

DB_FILE = "energy_prices.db"
CHART_FILE = "prices.png"

# --- Where the data comes from ------------------------------------------------

# Elexon Insights Solution API: Market Index Data. No API key needed.
ELEXON_URL = "https://data.elexon.co.uk/bmrs/api/v1/balancing/pricing/market-index"
# Elexon gets market index data from two exchanges. Only APX (now EPEX Spot)
# reports real prices and volumes; the other (N2EX) shows zeros.
ELEXON_PROVIDER = "APXMIDP"
# Elexon refuses requests covering more than 7 days, so we ask for 6 days at a
# time (each request also starts a couple of hours early; see below).
ELEXON_CHUNK_DAYS = 6

# The daytime hours: 07:00 to 19:00, UK clock time. Elexon numbers the half
# hours of a day from 1 (midnight to 00:30) up to 48, so 07:00 to 19:00 is
# half hours 15 to 38. On weekdays the power market calls these the "peak"
# hours. Saving a price for them alone shows how much the time of day
# matters. They are not always the dearer hours: from July to September 2026
# the daytime price was lower than the all-day one on most days.
# (On the two days a year when the clocks change, a day has 46 or 50 half
# hours and this window is an hour out. That is close enough here.)
DAYTIME_FIRST_PERIOD = 15
DAYTIME_LAST_PERIOD = 38

# National Gas data portal: "Find Gas Data" download. No API key needed.
NATIONAL_GAS_URL = "https://data.nationalgas.com/api/find-gas-data-download"
# Each data series on the portal has an ID. PUBOB603 is "SAP, Actual Day":
# one final price per gas day, in pence per kWh.
SAP_SERIES_ID = "PUBOB603"

# How efficient we assume a gas power station is: 0.5 means 50% of the energy
# in the gas becomes electricity, so 2 MWh of gas makes 1 MWh of electricity.
EFFICIENCY = 0.5

# --- Carbon settings (update these by hand from time to time) ----------------
# These figures came from web search results on 20 October 2026; check them
# against the official sources named below before relying on them.

# What a GB gas power station pays per tonne of CO2 it emits, in £. It is
# two charges added together:
#   * UK ETS allowance price: £62.97/t, the settlement price on 16 October
#     2026 as listed by Purely Energy
#     (https://www.purelyenergy.co.uk/tools/carbon/uk-ets). This moves every
#     day; ICE Futures Europe publishes the official UKA futures settlement.
#   * Carbon Price Support: £18.00/t, the rate set for 2026-27 in the Autumn
#     Budget 2024 and kept for 2027-28 in the Autumn Budget 2025 (see the
#     Budget documents on gov.uk, or Deloitte's summary:
#     https://taxscape.deloitte.com/measures-autumn-budget-2024/climate-change-levy-and-carbon-price-support.aspx).
#     The government has announced it will end from April 2028; set it to 0
#     then.
UK_ETS_PRICE_GBP_PER_TONNE = 62.97
UK_ETS_PRICE_DATE = "16 October 2026"  # the day that UK ETS price is from
CARBON_PRICE_SUPPORT_GBP_PER_TONNE = 18.00
CARBON_PRICE_GBP_PER_TONNE = UK_ETS_PRICE_GBP_PER_TONNE + CARBON_PRICE_SUPPORT_GBP_PER_TONNE

# Tonnes of CO2 (strictly CO2e: all greenhouse gases) released by burning
# 1 MWh of natural gas. 0.18231 kg CO2e per
# kWh on a gross CV basis, from the UK Government's "Greenhouse gas reporting:
# conversion factors 2026" (DESNZ, gov.uk), Fuels > Natural gas > kWh (Gross
# CV). kg per kWh is the same number as tonnes per MWh. Gross CV matches how
# SAP is priced. A new set of factors comes out each June.
GAS_EMISSIONS_T_PER_MWH = 0.18231


# --- Step 1: fetch electricity prices -----------------------------------------

def fetch_electricity(start: date, end: date) -> dict[date, float]:
    """Return {day: daily price in £/MWh} for each day from start to end.

    Elexon publishes a price for every half hour (a "settlement period"),
    so there are 48 a day. To get one number per day we take a
    volume-weighted average: half hours where more electricity was traded
    count for more, just like working out an average price per unit sold.
    """
    return daily_weighted_average(fetch_half_hours(start, end), start, end)


def fetch_half_hours(start: date, end: date) -> list[dict]:
    """Download Elexon's half-hourly price records covering start to end.

    Each record is one half hour: its day, its number within the day (1 to
    48), the price in £/MWh and how much electricity was traded.
    """
    half_hours = []
    chunk_start = start
    while chunk_start <= end:
        chunk_end = min(chunk_start + timedelta(days=ELEXON_CHUNK_DAYS - 1), end)
        # Elexon's days follow UK clock time. In summer (BST) a day's first
        # half hour starts at 23:00 the night before in GMT, which is the time
        # zone the API uses. So we start each request at 22:00 the day before,
        # to be sure we catch it. Extra half hours from the wrong day are
        # thrown away later.
        params = {
            "from": f"{(chunk_start - timedelta(days=1)).isoformat()}T22:00Z",
            "to": f"{(chunk_end + timedelta(days=1)).isoformat()}T00:00Z",
            "dataProviders": ELEXON_PROVIDER,
            "format": "json",
        }
        response = requests.get(ELEXON_URL, params=params, timeout=30)
        response.raise_for_status()  # stop with a clear error if the request failed
        half_hours.extend(response.json()["data"])
        chunk_start = chunk_end + timedelta(days=1)

    return half_hours


def daily_weighted_average(records: list[dict], start: date, end: date,
                           first_period: int = 1, last_period: int = 50) -> dict[date, float]:
    """Turn Elexon's half-hourly records into one weighted price per day.

    By default every half hour of the day counts. Give first_period and
    last_period to count only part of the day: 15 and 38 give the price for
    07:00 to 19:00 (see DAYTIME_FIRST_PERIOD above).
    """
    money = {}   # day -> sum of price x volume  (roughly, £ spent)
    volume = {}  # day -> sum of volume          (MWh traded)
    seen = set()
    for r in records:
        # Our requests overlap slightly, so some half hours arrive twice.
        # Count each (day, half hour) only once.
        key = (r["settlementDate"], r["settlementPeriod"])
        if key in seen:
            continue
        seen.add(key)
        day = date.fromisoformat(r["settlementDate"])
        if not (start <= day <= end) or not r.get("volume"):
            continue  # skip days outside our range and half hours with no trading
        if not (first_period <= r["settlementPeriod"] <= last_period):
            continue  # skip half hours outside the part of the day we want
        money[day] = money.get(day, 0) + r["price"] * r["volume"]
        volume[day] = volume.get(day, 0) + r["volume"]
    return {day: round(money[day] / volume[day], 2) for day in sorted(money)}


def half_hour_prices(records: list[dict], start: date, end: date) -> dict[date, list | None]:
    """Return {day: that day's 48 half-hourly prices, in order}.

    Position 0 in the list is midnight to 00:30, position 1 is 00:30 to
    01:00, and so on. A half hour with no trading has None instead of a
    price. A day that does not have exactly half hours 1 to 48 gets None
    instead of a list: that covers the two days a year when the clocks
    change (46 or 50 half hours) and any day Elexon has only part of.
    """
    days = {}   # day -> {half hour number: price, or None if nothing traded}
    for r in records:
        day = date.fromisoformat(r["settlementDate"])
        if not (start <= day <= end):
            continue
        price = r["price"] if r.get("volume") else None
        days.setdefault(day, {})[r["settlementPeriod"]] = price
    out = {}
    for day in sorted(days):
        if set(days[day]) == set(range(1, 49)):
            out[day] = [days[day][period] for period in range(1, 49)]
        else:
            out[day] = None
    return out


def pack_prices(prices: list | None) -> str:
    """Turn 48 prices into one line of text for the database, such as
    "101.5,98.2,,87" (an empty gap means no price for that half hour).
    A day with no list is saved as an empty line."""
    if prices is None:
        return ""
    return ",".join("" if p is None else f"{p:g}" for p in prices)


def unpack_prices(text: str) -> list | None:
    """The opposite of pack_prices: text from the database back into a list."""
    if not text:
        return None
    return [None if part == "" else float(part) for part in text.split(",")]


def backfill_start(start: date, electricity_days, *saved_days, max_days_back: int = 400) -> date:
    """Work out the first day to download half hours for.

    Normally that is just `start`. But the daytime price and the half-hourly
    prices were added to this program after it had already been running for
    months, so older days in the database had an all-day price and nothing
    else. `saved_days` is one collection of days for each of those newer
    tables. If any day with an all-day price is missing from one of them,
    start the download at the earliest such day, so it gets filled in. Once
    everything is filled this goes back to returning `start`.
    Days more than max_days_back before `start` are left alone, so one odd
    old day can never make every run download years of prices.
    """
    oldest_allowed = start - timedelta(days=max_days_back)
    missing = set()
    for saved in saved_days:
        missing |= set(electricity_days) - set(saved)
    missing = {day for day in missing if day >= oldest_allowed}
    return min([start, *missing])


# --- Step 2: fetch gas prices -------------------------------------------------

def fetch_gas(start: date, end: date) -> dict[date, float]:
    """Return {gas day: System Average Price in p/kWh}.

    SAP is the average price of all gas traded on the "On-the-day Commodity
    Market" for that gas day. A gas day runs 05:00 to 05:00, not midnight to
    midnight. National Gas publishes one SAP per day, so no averaging needed.
    """
    params = {
        "applicableFor": "Y",
        "dateFrom": start.isoformat(),
        "dateTo": end.isoformat(),
        "dateType": "GASDAY",
        "latestFlag": "Y",  # only the latest (final) value for each day
        "ids": SAP_SERIES_ID,
        "type": "CSV",
    }
    response = requests.get(NATIONAL_GAS_URL, params=params, timeout=30)
    response.raise_for_status()
    prices = parse_gas_csv(response.text)
    if not prices:
        raise RuntimeError(
            "National Gas returned no SAP data. Check SAP_SERIES_ID in tracker.py."
        )
    return prices


def parse_gas_csv(text: str) -> dict[date, float]:
    """Read National Gas's CSV: one row per day, with the date and the value."""
    prices = {}
    for row in csv.DictReader(io.StringIO(text)):
        day = datetime.strptime(row["Applicable For"].strip(), "%d/%m/%Y").date()
        prices[day] = float(row["Value"])
    return prices


# --- Step 3: save to and load from the database -------------------------------

def open_db(path: str = DB_FILE) -> sqlite3.Connection:
    """Open the database file (creating it if needed) and make sure our tables exist.

    SQLite keeps a whole database in one ordinary file. Each table is like a
    spreadsheet tab: one row per day, with the date and the price.
    """
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE IF NOT EXISTS electricity (day TEXT PRIMARY KEY, price_gbp_per_mwh REAL)")
    # The same price, counting only the half hours from 07:00 to 19:00.
    db.execute("CREATE TABLE IF NOT EXISTS electricity_daytime (day TEXT PRIMARY KEY, price_gbp_per_mwh REAL)")
    # Each day's 48 half-hourly prices, as one line of text (see pack_prices).
    db.execute("CREATE TABLE IF NOT EXISTS electricity_half_hours (day TEXT PRIMARY KEY, prices TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS gas (day TEXT PRIMARY KEY, price_p_per_kwh REAL)")
    db.execute("CREATE TABLE IF NOT EXISTS spark_spread (day TEXT PRIMARY KEY, spread_gbp_per_mwh REAL)")
    db.execute("CREATE TABLE IF NOT EXISTS clean_spark_spread (day TEXT PRIMARY KEY, spread_gbp_per_mwh REAL)")
    return db


def save(db: sqlite3.Connection, table: str, prices: dict[date, float]) -> None:
    """Store prices. If a day is already saved, replace it with the new value,
    so running the script twice never creates duplicate rows."""
    db.executemany(
        f"INSERT OR REPLACE INTO {table} VALUES (?, ?)",
        [(day.isoformat(), price) for day, price in prices.items()],
    )
    db.commit()


def load(db: sqlite3.Connection, table: str) -> dict[date, float]:
    """Read every saved day from a table, oldest first."""
    rows = db.execute(f"SELECT * FROM {table} ORDER BY day").fetchall()
    return {date.fromisoformat(day): price for day, price in rows}


# --- Step 4: work out the spark spread ----------------------------------------

def p_per_kwh_to_gbp_per_mwh(p_per_kwh: float) -> float:
    """Convert gas from pence per kWh to pounds per MWh.

    1 MWh = 1,000 kWh and £1 = 100p, so multiply by 1,000 and divide by 100,
    which is the same as multiplying by 10. Example: 8p/kWh = £80/MWh.
    """
    return p_per_kwh * 10


def spark_spread(electricity: dict[date, float], gas: dict[date, float],
                 efficiency: float = EFFICIENCY) -> dict[date, float]:
    """Return {day: spark spread in £/MWh} for every day that has both prices.

    spark spread = electricity price - gas price / efficiency

    At 50% efficiency a power station burns 2 MWh of gas for each 1 MWh of
    electricity, so the gas cost per MWh of electricity is the gas price
    divided by 0.5 (that is, doubled). Example: electricity £100/MWh and
    gas 4p/kWh (£40/MWh) gives 100 - 40 / 0.5 = 100 - 80 = £20/MWh.
    """
    spreads = {}
    for day in sorted(electricity.keys() & gas.keys()):  # days in both tables
        gas_cost = p_per_kwh_to_gbp_per_mwh(gas[day]) / efficiency
        spreads[day] = round(electricity[day] - gas_cost, 2)
    return spreads


def carbon_cost_per_mwh(carbon_price: float = CARBON_PRICE_GBP_PER_TONNE,
                        emissions: float = GAS_EMISSIONS_T_PER_MWH,
                        efficiency: float = EFFICIENCY) -> float:
    """Carbon cost, in £, of making 1 MWh of electricity from gas.

    At 50% efficiency the plant burns 2 MWh of gas per MWh of electricity.
    Each MWh of gas releases 0.18231 t of CO2, so that's 0.36462 t, and each
    tonne costs £80.97. Example: 0.18231 / 0.5 x 80.97 = £29.52.
    """
    return emissions / efficiency * carbon_price


def clean_spark_spread(spread: dict[date, float],
                       carbon_cost: float | None = None) -> dict[date, float]:
    """Return {day: clean spark spread in £/MWh}: the spark spread minus
    the carbon cost. The same carbon price is used for every day."""
    if carbon_cost is None:
        carbon_cost = carbon_cost_per_mwh()
    return {day: round(value - carbon_cost, 2) for day, value in spread.items()}


# --- Step 5: plot everything on one chart -------------------------------------

def plot(electricity: dict[date, float], gas: dict[date, float],
         spread: dict[date, float], clean_spread: dict[date, float],
         path: str = CHART_FILE) -> None:
    """Draw both prices and both spreads in the same unit (£/MWh)."""
    import matplotlib
    matplotlib.use("Agg")  # draw straight to a file; no window needed
    import matplotlib.pyplot as plt

    gas_gbp = {day: p_per_kwh_to_gbp_per_mwh(p) for day, p in gas.items()}

    fig, ax = plt.subplots(figsize=(10, 6))
    ax.plot(list(electricity), list(electricity.values()), label="Electricity (Market Index Price)")
    ax.plot(list(gas_gbp), list(gas_gbp.values()), label="Gas (System Average Price)")
    ax.plot(list(spread), list(spread.values()),
            label=f"Spark spread ({EFFICIENCY:.0%} efficiency)")
    ax.plot(list(clean_spread), list(clean_spread.values()),
            label=f"Clean spark spread (carbon £{CARBON_PRICE_GBP_PER_TONNE:.2f}/t)")
    # Below this line, running a gas power station loses money on fuel alone.
    ax.axhline(0, color="black", linewidth=0.8)
    ax.set_title("UK wholesale energy prices and spark spreads, daily")
    ax.set_ylabel("£ per MWh")
    ax.grid(alpha=0.3)
    fig.autofmt_xdate()
    # Put the key below the chart so it never covers a line.
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.18), ncol=2, frameon=False)
    fig.tight_layout()
    fig.savefig(path, dpi=120)
    print(f"Chart saved to {path}")


# --- Put it all together -------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description="Track UK electricity and gas prices.")
    parser.add_argument("--days", type=int, default=90, help="how many past days to fetch")
    args = parser.parse_args()

    # Stop at yesterday: today's prices aren't complete yet.
    end = date.today() - timedelta(days=1)
    start = end - timedelta(days=args.days - 1)
    print(f"Fetching prices from {start} to {end}...")

    db = open_db()
    # One download gives all three electricity figures: the all-day price,
    # the daytime price and the 48 half-hourly prices. Older days that are
    # missing either of the last two are downloaded too (see backfill_start),
    # but their all-day price is not saved again, so the all-day prices
    # already in the database stay exactly as they were.
    half_hours_from = backfill_start(start, load(db, "electricity"),
                                     load(db, "electricity_daytime"), load(db, "electricity_half_hours"))
    if half_hours_from < start:
        print(f"  also filling in older days back to {half_hours_from}")
    half_hours = fetch_half_hours(half_hours_from, end)
    electricity = daily_weighted_average(half_hours, start, end)
    save(db, "electricity", electricity)
    print(f"  electricity: {len(electricity)} days")
    daytime = daily_weighted_average(half_hours, half_hours_from, end,
                                     DAYTIME_FIRST_PERIOD, DAYTIME_LAST_PERIOD)
    save(db, "electricity_daytime", daytime)
    print(f"  electricity, 07:00 to 19:00: {len(daytime)} days")
    by_half_hour = half_hour_prices(half_hours, half_hours_from, end)
    save(db, "electricity_half_hours", {day: pack_prices(p) for day, p in by_half_hour.items()})
    print(f"  electricity, half hour by half hour: {len(by_half_hour)} days")

    gas = fetch_gas(start, end)
    save(db, "gas", gas)
    print(f"  gas: {len(gas)} days")

    # Work out the spark spread from everything in the database, not just
    # what we fetched this time, then store it and plot it.
    electricity, gas = load(db, "electricity"), load(db, "gas")
    spread = spark_spread(electricity, gas)
    save(db, "spark_spread", spread)
    print(f"  spark spread: {len(spread)} days")
    clean = clean_spark_spread(spread)
    save(db, "clean_spark_spread", clean)
    print(f"  clean spark spread: {len(clean)} days "
          f"(carbon cost £{carbon_cost_per_mwh():.2f}/MWh)")
    plot(electricity, gas, spread, clean)


if __name__ == "__main__":
    main()
