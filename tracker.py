"""
UK energy price tracker.

Fetches two daily UK wholesale prices, works out the spark spread, saves
everything in a small database, and draws it all on one chart:

  * Electricity: the Market Index Price from Elexon (the company that runs
    the GB electricity balancing and settlement system).
  * Gas: the System Average Price (SAP) from National Gas (the company that
    runs Britain's high-pressure gas network).

The spark spread is electricity price minus the cost of the gas needed to
make that electricity. It shows roughly what a gas power station earns.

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

# National Gas data portal: "Find Gas Data" download. No API key needed.
NATIONAL_GAS_URL = "https://data.nationalgas.com/api/find-gas-data-download"
# Each data series on the portal has an ID. PUBOB603 is "SAP, Actual Day":
# one final price per gas day, in pence per kWh.
SAP_SERIES_ID = "PUBOB603"

# How efficient we assume a gas power station is: 0.5 means 50% of the energy
# in the gas becomes electricity, so 2 MWh of gas makes 1 MWh of electricity.
EFFICIENCY = 0.5


# --- Step 1: fetch electricity prices -----------------------------------------

def fetch_electricity(start: date, end: date) -> dict[date, float]:
    """Return {day: daily price in £/MWh} for each day from start to end.

    Elexon publishes a price for every half hour (a "settlement period"),
    so there are 48 a day. To get one number per day we take a
    volume-weighted average: half hours where more electricity was traded
    count for more, just like working out an average price per unit sold.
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

    return daily_weighted_average(half_hours, start, end)


def daily_weighted_average(records: list[dict], start: date, end: date) -> dict[date, float]:
    """Turn Elexon's half-hourly records into one weighted price per day."""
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
        money[day] = money.get(day, 0) + r["price"] * r["volume"]
        volume[day] = volume.get(day, 0) + r["volume"]
    return {day: round(money[day] / volume[day], 2) for day in sorted(money)}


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
    db.execute("CREATE TABLE IF NOT EXISTS gas (day TEXT PRIMARY KEY, price_p_per_kwh REAL)")
    db.execute("CREATE TABLE IF NOT EXISTS spark_spread (day TEXT PRIMARY KEY, spread_gbp_per_mwh REAL)")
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


# --- Step 5: plot everything on one chart -------------------------------------

def plot(electricity: dict[date, float], gas: dict[date, float],
         spread: dict[date, float], path: str = CHART_FILE) -> None:
    """Draw both prices and the spark spread in the same unit (£/MWh)."""
    import matplotlib
    matplotlib.use("Agg")  # draw straight to a file; no window needed
    import matplotlib.pyplot as plt

    gas_gbp = {day: p_per_kwh_to_gbp_per_mwh(p) for day, p in gas.items()}

    fig, ax = plt.subplots(figsize=(10, 5))
    ax.plot(list(electricity), list(electricity.values()), label="Electricity (Market Index Price)")
    ax.plot(list(gas_gbp), list(gas_gbp.values()), label="Gas (System Average Price)")
    ax.plot(list(spread), list(spread.values()),
            label=f"Spark spread ({EFFICIENCY:.0%} efficiency)")
    # Below this line, running a gas power station loses money on fuel alone.
    ax.axhline(0, color="black", linewidth=0.8)
    ax.set_title("UK wholesale energy prices and spark spread, daily")
    ax.set_ylabel("£ per MWh")
    ax.grid(alpha=0.3)
    ax.legend()
    fig.autofmt_xdate()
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
    electricity = fetch_electricity(start, end)
    save(db, "electricity", electricity)
    print(f"  electricity: {len(electricity)} days")

    gas = fetch_gas(start, end)
    save(db, "gas", gas)
    print(f"  gas: {len(gas)} days")

    # Work out the spark spread from everything in the database, not just
    # what we fetched this time, then store it and plot it.
    electricity, gas = load(db, "electricity"), load(db, "gas")
    spread = spark_spread(electricity, gas)
    save(db, "spark_spread", spread)
    print(f"  spark spread: {len(spread)} days")
    plot(electricity, gas, spread)


if __name__ == "__main__":
    main()
