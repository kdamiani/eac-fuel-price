# Changelog

## 0.1.0

First release. It reads the newest fuel adjustment from the Electricity Authority of Cyprus (EAC) page, works out the
price per kWh from a tariff file, and keeps a Home Assistant `input_number` helper at that price. After a write it reads
the helper back. An optional command is run when the price changes, with 60 seconds by default and `--notify-timeout`
to change that. Tested against the page as published on 2026-12-21.

The page is checked before a value is used: complete rows, month by month in order, unit cent/kWh, one table, a value
between -50 and 100 cent/kWh that does not jump by more than `--max-factor` (default 5, up or down) from the month
before and does not go through zero or start or end at zero unless `--allow-sign-change` says so (from the price Home
Assistant holds, if the table has only one month with a value), a month between one month ahead and three months
behind the current date including the year, and a download that ends properly. A move of 1 cent/kWh or less always
passes.

The access token is never printed, goes only to the address given with `--ha-url`, is not sent on after a redirect,
does not go through an HTTP proxy from the environment, and is not passed on to the notification command. Every request
has one time limit for the whole exchange. A call that cannot work (a malformed address, entity or command) exits with
2 before anything is downloaded.
