# UK Energy Price Tracker

Daily UK gas and electricity price tracker, with spark spread and clean spark
spread.

It downloads two wholesale prices and works out the spark spread (roughly
what a gas power station earns). It also works out the clean spark spread
(the same, after paying for carbon emissions), for the whole day and for the
daytime hours alone (07:00 to 19:00). It saves everything in a small database
file and draws it all on one chart. A GitHub Actions workflow runs
it automatically every day, saves the new data and chart back here, and
rebuilds the website.

**Live website:** <https://ibrahim203-droid.github.io/uk-energy-price-tracker/>
shows the latest prices, three charts you can point at, a switch between the
whole day and the daytime hours, the average price at each time of day, and
the figures month by month. It is rebuilt every day.

## Quick start

```bash
pip install -r requirements.txt
python tracker.py --days 90
```

This creates `energy_prices.db` (the database) and `prices.png` (the chart).
Run it again any time: new days get added and existing days are updated, never
duplicated.

To build the website on your own computer, run `python build_site.py` and
open `site/index.html` in a browser.

![Latest chart](prices.png)

## What the data shows so far

From 22 July to 27 November 2026 (129 days), assuming 50% efficiency and the
same carbon price (£80.97/t) for every day. All figures are averages in £/MWh.

| Month (2026) | Days | Electricity | Gas | Spark spread | Clean spark spread | Days the clean spread was negative |
|---|---|---|---|---|---|---|
| July (from 22nd) | 10 | 113.3 | 49.7 | 14.0 | −15.5 | 5 |
| August | 31 | 130.3 | 51.6 | 27.1 | −2.4 | 16 |
| September | 30 | 129.6 | 64.3 | 0.9 | −28.6 | 19 |
| October | 31 | 153.6 | 72.4 | 8.9 | −20.6 | 20 |
| November (to 27th) | 27 | 208.1 | 75.7 | 56.6 | 27.1 | 3 |

- **Most days were close to break-even.** After paying for gas and carbon, a
  gas plant made money on 66 of the 129 days. The clean spark spread
  averaged −£7.72/MWh.
- **November turned it round.** Electricity averaged 35% more than in October
  (£208.1 against £153.6) while gas rose only 5% (£75.7 against £72.4). So
  the clean spark spread went from −£20.6 to +£27.1. Electricity drove the
  change, not gas.
- **Weekends are cheaper.** Electricity averaged £129.89 on Saturdays and
  Sundays and £158.75 on weekdays, when more power is used.
- **Extremes.** The cheapest day for electricity was Saturday 19 September
  (£33.78, spark spread −£100.32). The dearest was Monday 9 November
  (£290.45, spark spread +£145.57).

These numbers are a snapshot. The chart above updates every day, and the
[website](https://ibrahim203-droid.github.io/uk-energy-price-tracker/) works the
same figures out again from the latest data.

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

All the code is in `tracker.py`, split into six steps.

### Step 1: Get electricity prices (`fetch_electricity`)

The program asks Elexon's website for the half-hourly prices. An API is just
a web address that returns data instead of a web page. Elexon only allows 7
days per request, so the program asks for 6 days at a time.

Two small wrinkles, both handled for you:

- **Summer time.** Elexon's days follow UK clock time, but its web address
  works in GMT. In summer, a day's first half hour starts at 23:00 GMT the
  night before. So each request starts a couple of hours early, and anything
  belonging to the wrong day is thrown away.
- **Repeats.** Because the requests overlap slightly, a few half hours come
  back twice. The program counts each half hour only once.

To turn 48 half-hourly prices into one daily price it uses a
**volume-weighted average**. Half hours with more electricity traded count
for more. It works like your average price per item when you buy 3 items at
£1 and 1 at £5: the answer is (3×1 + 1×5) / 4 = £2, not (1 + 5) / 2 = £3.

**The daytime price.** The same download gives a second price for each day
that counts only 07:00 to 19:00. Elexon numbers a day's half hours from 1
(midnight) to 48, so that window is half hours 15 to 38. On weekdays the
power market calls these the "peak" hours. Comparing the two prices shows how
much the time of day matters. `daily_weighted_average` does both sums: by
default it counts every half hour, and given 15 and 38 it counts only the
daytime ones.

The first guess was that the daytime hours would always pay better. The data
says otherwise. Over 22 July to 5 December 2026 (137 days) the daytime clean
spark spread averaged −£6.85/MWh against −£4.80 for the whole day. It was the
lower of the two in July, August and September and the higher in October,
November and December. This tracker does not measure why.

**The 48 half-hourly prices.** The same download is also kept as it came:
`half_hour_prices` puts each day's 48 prices in order, and `pack_prices`
turns them into one line of text for the database. The website uses them to
draw the average price at each time of day. A half hour nobody traded in is
left blank. The two days a year when the clocks change have 46 or 50 half
hours, so they are saved as an empty line and left out of that chart.

The daytime price and the half-hourly prices were added on 6 December 2026,
months after the tracker started. So the first run after each was added
downloads the older days again and fills them in (`backfill_start` works out
how far back to go). The all-day prices already saved are left exactly as
they were.

### Step 2: Get gas prices (`fetch_gas`)

The program asks the National Gas data portal for SAP as a CSV file, which is
a spreadsheet saved as plain text. It reads the date and the price from each
row. SAP is already one price per day, so nothing needs averaging.

### Step 3: Save to a database (`open_db`, `save`, `load`)

SQLite stores a whole database in one ordinary file, so there is no server to
set up. There are six tables. Think of each one as a spreadsheet tab, with
one row per day:

| table          | columns                        |
|----------------|--------------------------------|
| `electricity`  | `day`, `price_gbp_per_mwh`     |
| `electricity_daytime` | `day`, `price_gbp_per_mwh` (07:00 to 19:00 only) |
| `electricity_half_hours` | `day`, `prices` (the 48 half-hourly prices as text) |
| `gas`          | `day`, `price_p_per_kwh`       |
| `spark_spread` | `day`, `spread_gbp_per_mwh`    |
| `clean_spark_spread` | `day`, `spread_gbp_per_mwh` |

`day` is the "primary key", which means each date can appear only once. If
you save a day that is already there, the new value replaces the old one.

### Step 4: Work out the spark spread (`spark_spread`)

The **spark spread** is the gap between what a gas power station gets for
selling 1 MWh of electricity and what it pays for the gas to make it. It is
like a bakery's margin between the price of a loaf and the cost of its flour.

```
spark spread = electricity price − (gas price ÷ efficiency)
```

**Why divide by efficiency?** A power station can't turn all the energy in
gas into electricity; a lot is lost as heat. We assume 50% efficiency, which
is typical for a modern gas plant. So it burns 2 MWh of gas to make 1 MWh of
electricity, and dividing the gas price by 0.5 is the same as doubling it.

**Worked example** with real data, 10 October 2026:

1. Electricity: £81.69/MWh.
2. Gas: 6.524p/kWh, which is £65.24/MWh (multiply by 10; see step 5).
3. Gas needed for 1 MWh of electricity: £65.24 ÷ 0.5 = £130.48.
4. Spark spread: £81.69 − £130.48 = **−£48.79/MWh**.

A **positive** spread means a gas plant covers its fuel cost, with money left
over for staff, maintenance and profit. A **negative** spread means it would
lose money on fuel alone, so it has a reason to switch off that day.

The spread is only worked out for days that have both prices. To try a
different efficiency, change `EFFICIENCY` near the top of `tracker.py`.

Two simplifications to keep in mind:

- It ignores the cost of carbon. Step 5 adds that.
- A gas day runs 05:00 to 05:00, while an electricity day runs midnight to
  midnight. The program simply pairs prices with the same date.

### Step 5: Add the carbon cost (`carbon_cost_per_mwh`, `clean_spark_spread`)

Burning gas releases CO₂, and in Great Britain a power station has to pay
for every tonne it emits. The **clean spark spread** is the spark spread
minus that carbon cost:

```
clean spark spread = spark spread − carbon cost
carbon cost        = (CO₂ per MWh of gas ÷ efficiency) × carbon price
```

The plant pays two carbon charges, which are added together:

- **UK ETS (Emissions Trading Scheme).** The plant must hand in one
  "allowance" for each tonne of CO₂. Allowances are bought and sold, so
  their price moves like any market price.
- **Carbon Price Support.** An extra tax per tonne that only power
  stations in Great Britain pay, on top of the UK ETS.

**Worked example** with the settings in `tracker.py`:

1. Carbon price: £62.97 (UK ETS) + £18.00 (Carbon Price Support) = £80.97
   per tonne.
2. Burning 1 MWh of gas releases 0.18231 tonnes of CO₂.
3. At 50% efficiency, 1 MWh of electricity needs 2 MWh of gas, so it
   releases 0.18231 ÷ 0.5 = 0.36462 tonnes.
4. Carbon cost: 0.36462 × £80.97 = **£29.52 per MWh of electricity**.
5. On 10 October 2026: −£48.79 − £29.52 = **−£78.31/MWh**.

**Where the figures come from, and how to update them.** They are set near
the top of `tracker.py`, under "Carbon settings":

| Setting | Value | Source | How often it changes |
|---|---|---|---|
| UK ETS price | £62.97/t | UKA settlement on 16 Oct 2026, as listed by [Purely Energy](https://www.purelyenergy.co.uk/tools/carbon/uk-ets). ICE Futures Europe publishes the official settlement. | Every trading day |
| Carbon Price Support | £18.00/t | Set for 2026-27 in the Autumn Budget 2024, kept for 2027-28 in the Autumn Budget 2025 ([Deloitte summary](https://taxscape.deloitte.com/measures-autumn-budget-2024/climate-change-levy-and-carbon-price-support.aspx); see the Budget documents on gov.uk). | Each Budget. The government has announced it ends from April 2028; set it to 0 then. |
| Gas emissions factor | 0.18231 t CO₂e per MWh | UK Government "Greenhouse gas reporting: conversion factors 2026" (DESNZ, on gov.uk): Fuels > Natural gas > kWh (Gross CV). | Each June |

To update the carbon price, change `UK_ETS_PRICE_GBP_PER_TONNE` and the
date beside it, `UK_ETS_PRICE_DATE`. Carbon Price Support has its own line,
`CARBON_PRICE_SUPPORT_GBP_PER_TONNE`. The website quotes all three, so it
always says which carbon price it used.

These figures came from web search results on 20 October 2026. The official
pages (gov.uk, ICE) couldn't be opened from the computer this was built on.
Check them against those pages before relying on them.

Two simplifications:

- **One carbon price for every day.** The real UK ETS price moved during
  these 90 days, but the program uses today's setting for all of them. So
  older days are only approximate.
- **CO₂e, not just CO₂.** The government factor counts all greenhouse
  gases from burning gas (CO₂ plus small amounts of methane and nitrous
  oxide). The UK ETS only charges for the CO₂, so the carbon cost comes out
  very slightly too high.

### Step 6: Draw the chart (`plot`)

The two prices are quoted in different units, so the chart first converts gas
into the same unit as electricity:

> 1 MWh = 1,000 kWh and £1 = 100p, so **p/kWh × 10 = £/MWh**.
> For example, 8p/kWh is £80/MWh.

Now all four lines share one y-axis: electricity, gas, the spark spread
and the clean spark spread. The black line at £0 makes it easy to spot days
when a spread was negative.

## Daily automatic updates

The file `.github/workflows/daily-update.yml` tells GitHub to run the
tracker for you every morning, on GitHub's own computers. Your computer
doesn't need to be on.

**What happens each morning:**

1. At 06:17 UTC, GitHub starts a fresh computer. That's 07:17 UK time in
   summer and 06:17 in winter, because GitHub's clock doesn't change for
   British Summer Time.
2. It downloads this repository and installs Python and the packages.
3. It runs `python tracker.py --days 7`. That fetches the last 7 days, so
   if a run is missed or a price gets corrected, the next run fixes it.
   Older days stay in the database.
4. It saves the updated `energy_prices.db` and `prices.png` back into the
   repository as a new commit by "github-actions[bot]". The chart at the
   top of this README updates with it.
5. It runs `python build_site.py` and publishes the result with GitHub
   Pages. See "The website" below.

**Running it by hand:** open the repository on GitHub, click the **Actions**
tab, choose **Daily price update** on the left, then click **Run workflow**
and **Run workflow** again. After a minute or two you'll see a green tick
and a new commit.

**Status:** it has run on 46 of the 47 days from 20 October to 5 December
2026. GitHub skipped 1 December, and the next morning's run filled in the
missing day. Each run adds a commit by "github-actions[bot]" called "Daily
price update for" the date it fetched up to.

Good to know:

- If a run fails, for example because one of the data websites is down,
  GitHub normally emails you. The next morning's run tries again.
- GitHub starts scheduled jobs late when it is busy. Since late October most
  runs here have started between 12:00 and 18:30 UTC rather than at 06:17.
  For daily prices that doesn't matter.
- In a public repository, GitHub turns scheduled workflows off after 60
  days without activity. If that happens, the Actions tab shows a button
  to turn it back on.
- The carbon settings in `tracker.py` don't update themselves. Change them
  by hand when the prices move.

## The website

`build_site.py` turns the database into a small website in a folder called
`site`. It never goes to the internet: it only reads `energy_prices.db`.

1. It reads every day from the database and works out the cost of making
   1 MWh of electricity from gas (the gas burned plus the carbon). The
   daytime clean spark spread is the daytime electricity price minus that
   same cost.
2. It works out the figures the page quotes: the latest day, 30-day
   averages, the last 7 days against the 7 before, weekends against
   weekdays, the daytime hours against the whole day, the average price for
   each half hour of the day (separately for days on summer time and on
   winter time), the month-by-month table, and how many days were above
   zero.
3. It fills in the blanks in `site_template.html`. Blanks look like
   `{{HERO_VALUE}}`. The template holds the page's layout, colours and the
   small program that draws the three charts in the visitor's browser. A
   switch above the second chart changes it between the whole day and
   07:00 to 19:00 only. The third chart shows the price by time of day.
4. It also writes `data.json` and `prices.csv` (the figures, for anyone who
   wants them) and `share.png` (the picture shown when the link is shared).

The page is "static": plain files with no server program behind them. The
workflow hands the `site` folder to GitHub Pages, which serves it at the
address above. In the repository's settings, under Pages, the source is set
to "GitHub Actions".

The sentences under "What the data shows so far" on the page are written by
`build_site.py` from the figures, so they change as new prices arrive.

## Checked against live data

The program was run against both live websites on 20 October 2026, fetching
90 days (22 July to 19 October):

- **Electricity:** all 90 days came back, each with all 48 half hours. One
  day (10 October) was worked out by hand from Elexon's raw data and matched
  the database exactly (£81.69/MWh).
- **Electricity provider:** `APXMIDP` is the right choice. Elexon's other
  provider, `N2EXMIDP`, reports zero for both price and volume.
- **Gas series ID:** the right ID is `PUBOB603` ("SAP, Actual Day"). The ID
  first guessed, `PUBOBJ1067`, returned nothing.
- **Gas CSV columns:** `Applicable For` (a date like `01/10/2026`) and
  `Value` are correct. Prices are in pence per kWh. The portal defines a
  related price as "SAP + 0.0533 p/kWh", which confirms the unit.
- Running the script twice left 90 rows in each table, so no duplicates.
- **Spark spread:** worked out for all 90 days. One day (10 October) was
  checked by hand and matched (−£48.79/MWh). Over the 90 days the spread
  ran from −£100.32 to +£77.20/MWh, averaging +£14.20. It was negative on 23
  days.
- **Clean spark spread:** worked out for all 90 days, with a carbon cost of
  £29.52/MWh. One day (10 October) was checked by hand and matched
  (−£78.31/MWh). It ran from −£129.84 to +£47.68/MWh, averaging −£15.32. It
  was negative on 52 of the 90 days.
- **Daily run:** running `python tracker.py --days 7` (what the workflow
  does) kept all 90 days in the database and the chart.

## Tests

```bash
pip install pytest
python -m pytest
```

The tests run without the internet. They use small examples, some copied
from the real responses, to check the averaging (including ignoring repeated
half hours, and counting only the daytime half hours), putting a day's 48
half-hourly prices in order (and skipping clock-change days), how far back
to download when older days are missing something, the CSV reading, the unit conversion, the spark spread
(including days missing a price, and a different efficiency), the carbon
cost and clean spark spread, the database and the chart.

`test_site.py` checks the website builder the same way: it makes a six-day
database with made-up prices, then checks the averages, the month table, the
daytime figures (including days that have none), the price by time of day
(including which days count as summer time), the last-7-days and weekend
comparisons, the wording of dates and money, and that every blank in the page
gets filled.

## About

Built by Ibrahim U., a first-year BSc Economics student at the University of
Surrey, using Python, SQLite, GitHub Actions and Claude Code.

Contains BMRS data © Elexon Limited copyright and database right 2026. Gas
prices come from National Gas Transmission's data portal. This is a learning
project, not trading advice.
