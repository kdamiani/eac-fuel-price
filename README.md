# eac-fuel-price

Your electricity price per kWh in Cyprus changes every month, because the Electricity Authority of Cyprus (EAC)
publishes a new fuel adjustment. This tool reads the newest one from the EAC page, adds it to the fixed components of
your tariff, and writes the resulting price into a Home Assistant `input_number` helper. Anything in Home Assistant that
needs the current price, such as the Energy dashboard or a template, can read that helper.

It is a small command line program, written in Python with no dependencies beyond the standard library (Python 3.11 or
newer). It is not affiliated with the EAC. It reads the public web page, so a redesign of that page can break it. In that
case it exits with an error and does not write a price: no price is better than a wrong one.

## What it does

```
$ eac-fuel-price --tariff tariff.toml
monthly consumers November, bimonthly consumers December (LOW voltage): fuel adjustment 9.6314 c/kWh, price 0.3358 EUR/kWh
```

1. Downloads [the EAC fuel price adjustment page](https://www.eac.com.cy/en/supply/for-the-house/electricity-tariffs/fuel-price-adjustment/).
2. Takes the newest row of its table that has a "Revised Fuel Adjustment Price" for your voltage level. The table is
   found by its column headings, not by position, and cells that span several rows or columns are resolved. The table
   labels each row with a month for monthly and one for bimonthly consumers; the tool does not know which of the two
   you are billed by. It uses the newest published value and prints both labels, so you can match them to your bill.
3. Computes `price = (sum of taxable components + fuel adjustment / 100) * (1 + VAT) + sum of untaxed components`,
   rounded to four decimals.
4. With `--ha-url`, compares the price with the helper in Home Assistant. If they differ by 0.00005 or more, it writes
   the new price, reads the helper back to confirm that it kept the value, and runs your notification command, if you
   gave one. Otherwise it changes nothing.

The tests run against the real table: the table as published on 2026-12-21 is stored in `tests/fixtures/` (inside a
minimal page, without the rest of the EAC site), and the tests expect the values shown above for it.

### What it refuses to use

The page is a hand-maintained table, so every value has to pass these checks first. Anything else is an error, and the
helper keeps its old value.

- Every row has as many cells as the heading, and every row names a voltage level (`HIGH`, `MEDIUM`, `LOW`). A damaged
  newest row stops the run; the month before is never used in its place.
- The rows of your voltage level run month by month, oldest first, and there is exactly one table with these columns.
- The price column is in cent/kWh, the number is written the way the EAC writes it (`9,6314`), and it lies between -50
  and 100.
- It is no more than five times, and no less than a fifth, of the month before, or differs from it by no more than
  1 cent/kWh. A shifted comma (a factor of 10) fails here, the real moves of 2026 (down to a third in May, up by half
  in June) do not. If the EAC really changes the value that much, run once with `--max-factor 8` (any factor above
  the default of 5 loosens the check; one between 1 and 5 tightens it).
- It does not go through zero, and it neither starts at nor ends at zero (apart from a move of 1 cent/kWh or less):
  a placeholder `0,00` fails here, and a factor cannot be told for a move through zero. If the EAC really does that,
  run once with `--allow-sign-change`; the move is then taken whatever its size, and only the range above applies.
- If the table has only one month with a value, there is no month before; the tool then compares with the price that
  Home Assistant holds now, taken back to a fuel adjustment with your tariff, by the same two rules. An empty or
  unknown helper has nothing to compare, so the value is taken as it is, apart from the other checks.
- The newest month is at most three months behind the current date (or one month ahead, because the table already lists
  the coming month), so a page that was never updated is noticed. The last label of the table names a year, for example
  "January 2027", and the tool uses it: a page that is a year old is refused as well. From two months behind, the tool
  still works but prints a warning on standard error.
- The page ends properly: a cut-off download is an error, not a smaller table.

## Install

Current Debian and Ubuntu refuse `pip install` outside a virtual environment ("externally-managed-environment"), so
install into one. For a program that a service runs, this puts it in `/usr/local/bin`:

```
sudo python3 -m venv /opt/eac-fuel-price
sudo /opt/eac-fuel-price/bin/pip install .
sudo ln -s /opt/eac-fuel-price/bin/eac-fuel-price /usr/local/bin/eac-fuel-price
```

On a desktop, `pipx install .` does the same for your own user. Or run it from a checkout without installing:
`python -m eac_fuel_price --tariff tariff.toml`.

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
rejected so that a typo does not pass unnoticed. The resulting price must lie above 0 and below 5 EUR/kWh. Compare the
first price the tool prints with the per-kWh price on a recent bill before you rely on it.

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
the user running the tool can read, or in the environment variable `HA_TOKEN`. If both are set, the file is used. The
tool has no option for the token itself, because on the command line other users of the machine could read it in the
process list. It is never printed. If you type it as an option anyway, the error message names the unknown option
and leaves its value out.

```
eac-fuel-price --tariff tariff.toml --ha-url http://homeassistant.local:8123 --ha-token-file ~/.ha-token
```

The token travels with every request to `--ha-url`. With `http://` it crosses your network unencrypted, which is
usually acceptable inside a home network and not on anything else; use an `https://` address wherever you have one. The
tool does not follow redirects from Home Assistant, because that would send the token to wherever the redirect points.
If you get a redirect error, use the address you are redirected to. Calls to Home Assistant also ignore an HTTP proxy
named in the environment (`http_proxy`), because the proxy would see the token; the download of the EAC page uses it.
The address must be the base address of Home Assistant, without a path to its API and without `?` or `#`.

`--entity` selects another `input_number` helper (default `input_number.electricity_price_kwh`). Other kinds of entity
are refused. Use `--dry-run` to read Home Assistant and see what would happen without writing.

In the Energy dashboard, choose "Use an entity with current price" for the grid consumption and pick the helper. In the
Home Assistant frontend source (checked on 2026-12-21) that picker offers sensors and `input_number` helpers, which is
why this tool writes to an `input_number`.

### Notifications

`--notify-command` runs a command whenever the price changes and passes a two-line message on its standard input:
`Electricity price updated: <old> -> <new> EUR/kWh` (`<old>` is `unknown` when the helper had no value) and
`Fuel adjustment <month>: <value> c/kWh`. The command is split like a shell would split it but is not run through a
shell, so quote the arguments you need. It gets 60 seconds (`--notify-timeout SECONDS` changes that, from 1 to 600)
and your environment without `HA_TOKEN`.

```
--notify-command "/usr/local/bin/send-message --to me"
```

If the command fails, the tool exits with 1 although the new price has already been written. Its error message names
only the program and the exit status, never the arguments, because those may contain a password. Do not put a password
in the arguments in the first place: other users of the machine can read the arguments of a running program. Put it in
a script that the command calls, readable only by the user that runs the tool.

## Run it every day

The EAC publishes once a month. Running the tool daily picks the value up shortly after, and nothing is written on days
without a change. [`examples/`](examples/) has a systemd service and timer. The service runs as its own user, so create
that user and the files first:

```
sudo useradd --system --no-create-home --shell /usr/sbin/nologin eac
sudo install -d -m 750 -o root -g eac /etc/eac-fuel-price
sudo install -m 640 -o root -g eac tariff.toml /etc/eac-fuel-price/tariff.toml
sudo install -m 640 -o root -g eac ha-token /etc/eac-fuel-price/ha-token
sudo cp examples/eac-fuel-price.service examples/eac-fuel-price.timer /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now eac-fuel-price.timer
```

A cron line works as well:

```
15 7 * * * HA_TOKEN="$(cat /etc/eac-fuel-price/ha-token)" /usr/local/bin/eac-fuel-price --tariff /etc/eac-fuel-price/tariff.toml --ha-url http://homeassistant.local:8123
```

## When something is wrong

A problem while running ends with `eac-fuel-price: <reason>` on standard error and exit status 1, and nothing is written
to Home Assistant, with two exceptions: a failing notification command, as described above, and a write that Home
Assistant answers badly (no answer in time, an error status) or whose read back shows another value. In those cases
Home Assistant may already hold the new price, although the run reports an error. A wrong call exits with 2 before
anything is downloaded and prints the usage: an unknown option, `--dry-run` without `--ha-url`, or an address, entity
name or notification command that cannot work. Exit status 0 means the run worked, whether or not the price changed.
Typical reasons:

- `layout changed: ...`: the EAC changed the page, or it was cut off. Open an issue and attach the page's table.
- `fuel adjustment jumped from X to Y c/kWh`: see "What it refuses to use". Check the EAC page; if the new value is
  right, run with `--max-factor` (or with `--allow-sign-change`, if the message says so).
- `the newest value is for <month>, which is not close to today's month`: the EAC has not updated the page, or the clock
  of your machine is wrong. The same page two months behind only produces a warning.
- `implausible fuel adjustment` or `implausible price`: the value was outside what the tool accepts and was not used.
- `HTTP 404 ... the helper does not exist`: the entity does not exist in Home Assistant, or the address is not a Home
  Assistant.
- `HTTP 401`: the token is wrong or was revoked.
- `after writing ... the helper holds ...`: Home Assistant did not keep the value. Check the `min`, `max` and `step` of
  the helper.

Limits you should know about:

- Rows without a value yet (a month the EAC has not published) are skipped.
- It only looks at the current state of the page. If your machine was off on the day of a change, the next run catches
  up (the systemd timer in `examples/` has `Persistent=true` for this).
- Downloads are limited to 2 MiB and 60 seconds, answers from Home Assistant to 1 MiB and 30 seconds. The time counts
  for the whole request, from the name lookup to the last byte. A request that gave up is left to a helper thread
  that ends when the server stops sending or the program ends, which for a program that runs once does not matter.
- If the EAC ever stops writing a year into the last month label, only the month is compared with today's date, and a
  page that is exactly twelve months old would pass.

## Development

```
python -m unittest discover -s tests -t .
python -m pip install -e ".[dev]"
ruff check . && ruff format --check . && mypy
```

The tests start a local HTTP server that plays both the EAC page and Home Assistant, so they need no network and no
Home Assistant. Security reports go through the process in [SECURITY.md](SECURITY.md). Licensed under the MIT license.
