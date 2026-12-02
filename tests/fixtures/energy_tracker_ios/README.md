# Test data

Synthetic meter readings in the CSV export format of the iOS app "Energy Tracker"
(one file per meter, `Datum;Zählerstand;Beschreibung`, newest line first, date with
time, decimal comma). The values are generated (seasonal pattern, rising consumption,
random noise) and are **not** real readings. They keep the special cases of real
exports: several readings on one day (electricity) and an identical duplicate line
(water).
