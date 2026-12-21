# eac-fuel-price

Your electricity price per kWh in Cyprus changes every month, because the Electricity Authority of Cyprus (EAC)
publishes a new fuel adjustment. This tool reads the newest one from the EAC page, adds it to the fixed components of
your tariff, and writes the resulting price into a Home Assistant number helper. Anything in Home Assistant that needs
the current price, such as the Energy dashboard or a template, can read that helper.

It is a small command line program, written in Python with no dependencies beyond the standard library (Python 3.11 or
newer). It is not affiliated with the EAC. It reads the public web page, so a redesign of that page can break it. In that
case it exits with an error and leaves your helper untouched.

## What it does

```
$ eac-fuel-price --tariff tariff.toml
monthly consumers November, bimonthly consumers December (LOW voltage): fuel adjustment 9.6314 c/kWh, price 0.3358 EUR/kWh
```

1. Downloads [the EAC fuel price adjustment page](https://www.eac.com.cy/en/supply/for-the-house/electricity-tariffs/fuel-price-adjustment/).
2. Takes the newest row of its table that has a "Revised Fuel Adjustment Price" for your voltage level. The table is
   found by its column headings, not by position, and cells that span several rows or columns are resolved.
3. Computes `price = (sum of taxable components + fuel adjustment / 100) * (1 + VAT) + sum of untaxed components`,
   rounded to four decimals.
4. With `--ha-url`, compares the price with the helper in Home Assistant. If they differ by at least 0.00005, it writes
   the new price and runs your notification command, if you gave one. Otherwise it changes nothing.

The tests run against the real table: the page as published on 2026-12-21 is stored in `tests/fixtures/`, and the tests
expect the values shown above for it.

## Install

```
python -m pip install .
```

Or run it from a checkout without installing: `python -m eac_fuel_price --tariff tariff.toml`.

## Tariff file

The EAC publishes only the fuel adjustment. The other parts of the price are on your bill, so you write them down once.
Copy [`examples/tariff.toml`](examples/tariff.toml) and replace every value with those from your own bill; the numbers in
the example are from one domestic bill in 2026 and will not match every customer or stay valid.

```toml
vat = 0.05          # a fraction: 0.05 means 5 %

[taxable]           # VAT applies to these and to the fuel adjustment
generation = 0.1789 # EUR per kWh
network = 0.0393
public_service_obligations = 0.00051

[untaxed]           # added after VAT; this section is optional
res_fund = 0.005
```

Names are free text. Values must be numbers of at least 0, `[taxable]` needs at least one entry, and unknown keys are
rejected so that a typo does not pass unnoticed. Compare the first price the tool prints with the per-kWh price on a
recent bill before you rely on it.

`--voltage` chooses the row of the EAC table: `low` (the default), `medium` or `high`.

## Home Assistant

Create the helper first, either under Settings, Devices & services, Helpers, or in YAML:

```yaml
input_number:
  electricity_price_kwh:
    name: Electricity price
    min: 0
    max: 2          # must be above your price
    step: 0.0001
    unit_of_measurement: EUR/kWh
    mode: box
```

Then create a long-lived access token on your Home Assistant user profile (Security tab) and put it in a file that only
the user running the tool can read, or in the environment variable `HA_TOKEN`. The token is never accepted as a command
line argument, where other users on the machine could see it.

```
eac-fuel-price --tariff tariff.toml --ha-url http://homeassistant.local:8123 --ha-token-file ~/.ha-token
```

`--entity` selects another helper (default `input_number.electricity_price_kwh`). `input_number` and `number` entities
work. Use `--dry-run` to read Home Assistant and see what would happen without writing.

In the Energy dashboard, choose "Use an entity with current price" for the grid consumption and pick the helper. In the
Home Assistant frontend source (checked on 2026-12-21) that picker offers sensors and `input_number` helpers, so use an
`input_number` helper there, not a `number` entity.

### Notifications

`--notify-command` runs a command whenever the price changes and passes a two-line message on its standard input. The
command is split like a shell would split it but is not run through a shell, so quote the arguments you need.

```
--notify-command "/usr/local/bin/send-message --to me"
```

If the command fails, the tool exits with 1 although the new price has already been written.

## Run it every day

The EAC publishes once a month. Running the tool daily picks the value up shortly after, and nothing is written on days
without a change. [`examples/`](examples/) has a systemd service and timer; a cron line works as well:

```
15 7 * * * HA_TOKEN="$(cat /etc/eac-fuel-price/ha-token)" /usr/local/bin/eac-fuel-price --tariff /etc/eac-fuel-price/tariff.toml --ha-url http://homeassistant.local:8123
```

## When something is wrong

Every problem ends with `eac-fuel-price: <reason>` on standard error and exit status 1, and nothing is written to Home
Assistant, with one exception: a failing notification command, as described above. Exit status 0 means the run worked,
whether or not the price changed. Typical reasons:

- `layout changed: no table with Voltage, Monthly, Bimonthly and Revised Fuel Adjustment Price columns`: the EAC changed
  the page. Open an issue and attach the page's table.
- `implausible fuel adjustment` or `implausible price`: the value was outside what the tool accepts (fuel adjustment
  between -50 and 100 c/kWh, price above 0 and below 5 EUR/kWh) and was not used.
- `HTTP 404 ... (create the helper first)`: the entity does not exist in Home Assistant.
- `HTTP 401`: the token is wrong or was revoked.

Limits you should know about:

- The tool assumes the table lists months in time order, oldest first, as the EAC publishes it now. If the EAC reverses
  the order, the tool would take the wrong row, so compare the first run against the page.
- Rows without a value yet (a month the EAC has not published) are skipped.
- It only looks at the current state of the page. If your machine was off on the day of a change, the next run catches
  up (the systemd timer in `examples/` has `Persistent=true` for this).

## Development

```
python -m unittest discover -s tests -t .
python -m pip install ruff==0.17.3 mypy==2.4.1
ruff check . && ruff format --check . && mypy
```

The tests start a local HTTP server that plays both the EAC page and Home Assistant, so they need no network and no
Home Assistant. Security reports go through the process in [SECURITY.md](SECURITY.md). Licensed under the MIT license.
