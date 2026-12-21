# Changelog

## 0.1.0

First release. It reads the newest fuel adjustment from the Electricity Authority of Cyprus (EAC) page, works out the
price per kWh from a tariff file, and keeps a Home Assistant `input_number` (or `number`) helper at that price. An
optional command is run when the price changes. Tested against the page as published on 2026-12-21.
