# Hoboken 5-Tab Commuter Pack (Bus + NJT Rail + PATH + Citi Bike + Weather)

Configures all 5 bottom-bar views (`BUS | RAIL | PATH | BIKES | WEATHER`) using live Port Authority **RidePATH** (`path_rail` at `HOB`), **NJ Transit Bus 126**, **NJ Transit Rail**, **Citi Bike**, and **Open-Meteo Weather**.

## Usage

```bash
cp config/examples/path_hoboken/site.json config/site.json
cp config/examples/path_hoboken/feeds.json config/feeds.json
cp config/examples/path_hoboken/schedule.json config/schedule.json
```

All 13 PATH station codes are supported (`HOB`, `NEW`, `EXP`, `GRV`, `JSQ`, `HAR`, `NWK`, `WTC`, `CHR`, `09S`, `14S`, `23S`, `33S`), or omit `station` to auto-select the nearest PATH station to `site.json`.
