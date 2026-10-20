# uk-energy-tracker

Daily UK gas and electricity price tracker, with a spark spread to come.

It downloads two wholesale prices, saves them in a small database file, and
draws them on one chart.

## Quick start

```bash
pip install -r requirements.txt
python tracker.py --days 90
```

This creates `energy_prices.db` (the database) and `prices.png` (the chart).
Run it again any time: new days get added and existing days are updated, never
duplicated.

## What the two prices are

**Electricity: Market Index Price (£/MWh).** Elexon runs the system that
settles who owes what in the GB electricity market. Every half hour it
records the average price that electricity traded at on the short-term
power exchanges. That gives 48 prices a day.

**Gas: System Average Price, or SAP (pence/kWh).** National Gas runs
Britain's high-pressure gas pipes. Each "gas day" (05:00 to 05:00) it
publishes the average price of gas bought and sold for delivery that same
day. That is one price per day.

## How the program works, step by step

All the code is in `tracker.py`, split into four steps.

### Step 1: Get electricity prices (`fetch_electricity`)

The program asks Elexon's website for the half-hourly prices. An API is just
a web address that returns data instead of a web page. It asks for a week at
a time so each request stays small.

To turn 48 half-hourly prices into one daily price it uses a
**volume-weighted average**. Half hours with more electricity traded count
for more. It works like your average price per item when you buy 3 items at
£1 and 1 at £5: the answer is (3×1 + 1×5) / 4 = £2, not (1 + 5) / 2 = £3.

### Step 2: Get gas prices (`fetch_gas`)

The program asks the National Gas data portal for SAP as a CSV file, which is
a spreadsheet saved as plain text. It reads the date and the price from each
row. SAP is already one price per day, so nothing needs averaging.

### Step 3: Save to a database (`open_db`, `save`, `load`)

SQLite stores a whole database in one ordinary file, so there is no server to
set up. There are two tables. Think of each one as a spreadsheet tab, with
one row per day:

| table         | columns                        |
|---------------|--------------------------------|
| `electricity` | `day`, `price_gbp_per_mwh`     |
| `gas`         | `day`, `price_p_per_kwh`       |

`day` is the "primary key", which means each date can appear only once. If
you save a day that is already there, the new value replaces the old one.

### Step 4: Draw the chart (`plot`)

The two prices are quoted in different units, so the chart first converts gas
into the same unit as electricity:

> 1 MWh = 1,000 kWh and £1 = 100p, so **p/kWh × 10 = £/MWh**.
> For example, 8p/kWh is £80/MWh.

Now both lines share one y-axis and you can compare them directly.

## Adding the spark spread later

The **spark spread** is roughly what a gas power station earns per MWh of
electricity before its other costs:

```
spark spread = electricity price − (gas price ÷ efficiency)
```

A typical modern gas plant is about 50% efficient. That means it burns 2 MWh
of gas to make 1 MWh of electricity, so you divide the gas price by 0.5. Both
prices are already in the database, so you only need to match the days in
the two tables, convert gas with `p_per_kwh_to_gbp_per_mwh`, and apply the
formula. Adding a carbon price turns this into the "clean spark spread".

## Things to check on the first real run

The code was written without being able to reach either website. The offline
tests pass, but these details haven't been confirmed against live data yet:

- **Gas series ID.** `SAP_SERIES_ID` in `tracker.py` should be the National
  Gas portal ID for "SAP, Actual Day". If the script says no SAP data came
  back, find the right ID on <https://data.nationalgas.com> (Find Gas Data,
  then Prices) and paste it in.
- **Gas CSV column names.** The code expects columns called `Applicable For`
  (a date like `01/10/2026`) and `Value`. If the real file uses different
  names, change them in `parse_gas_csv`.
- **Electricity provider.** The code uses `APXMIDP` because that provider
  reports volumes. If prices come back empty, check the volumes in Elexon's
  response.

## Tests

```bash
pip install pytest
python -m pytest
```

The tests use small hand-written examples, not real market data. They check
the averaging, the CSV reading, the unit conversion, the database and the
chart.
