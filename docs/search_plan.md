# Suchplan: Bahnen in DR4-Zeitreihen, die Gaia nicht veröffentlicht

Stand: 2026-11-28, vor dem Release von DR4 und **vor der ersten Kalibrierzahl**. Diese Suche ist **nicht Teil der Wette**. Listen, Manifest, Auswertungsskript und die Klarstellungen bleiben unberührt. Ein Fund ist ein **Kandidat**, keine Entdeckung.

## Welche Sterne

- Die Sterne mit `rank_new <= 1000` aus beiden eingefrorenen Listen.
- DR4-Gegenstück über `dr3_neighbourhood` (kleinster Winkelabstand, dann kleinster Helligkeitsunterschied).
- Ausgeschlossen: Sterne, für die DR4 in `nss_two_body_orbit` oder `nss_multiple_orbits` eine astrometrische Bahn veröffentlicht (jeder Typ im Abruf), Sterne ohne Zeitreihe, Sterne mit weniger als 30 benutzten Transits.
- **Kontrollprobe:** 1.000 zufällige DR3-Sterne der Population (`parallax_over_error >= 10`), nach G-Helligkeitsklassen wie die Kandidaten gezogen, in keiner der Listen, ohne DR3-Bahn. Fester Zufallsstart. Sie laufen durch dieselben Schritte.

## Verfahren

`src/gaia_wobble/epoch_fit.py` unverändert: ein Wert je Transit, Einzelsternmodell, Kepler-Bahn (Gitter, dann Verfeinerung), Statistik `F` (Verbesserung durch die Bahn).

## Schwelle (Rezept, die Zahl folgt aus der Kalibrierung)

- Simulierte Sterne ohne Begleiter mit der Abtastung der 12 Vorab-Sterne (zufällig 0 bis 30 % der Transits entfernt), zwei Rauschmodelle: (a) Gauß mit Zusatzrauschen 0 bis 0,1 mas, (b) dasselbe plus 3 % Ausreißer mit fünffacher Streuung. Je Modell 10.000 Sterne.
- Je Klasse der Transitzahl (unter 60, 60 bis 79, ab 80): 99,9-%-Quantil von `F`, das größere der beiden Rauschmodelle.
- Am Releasetag: **T = Maximum aus dieser Schwelle und dem 99,5-%-Quantil von `F` der Kontrollprobe.**

## Ein Kandidat erfüllt alle Bedingungen

1. `F > T`.
2. Exzentrizität unter 0,9.
3. Periode mindestens 30 Tage, höchstens so lang wie die Zeitspanne der Daten, und nicht innerhalb von 5 % von 365,25 oder 182,62 Tagen.
4. Stabil: Fünfmal zufällig 10 % der Transits weglassen; die Periode ändert sich jedes Mal um weniger als 5 %.

## Danach, von Hand und vor jeder Veröffentlichung

- Nachbarstern innerhalb 2", SIMBAD und bekannte Kataloge (Planeten, Doppelsterne, veränderliche Sterne).
- Masse aus `a0`, Periode und Hauptreihenmasse (`mass_ms`); mit Hinweis auf die Näherung. Massenklassen: unter 13, unter 80 Jupitermassen, darüber Stern.
- Eine Behauptung über einen Begleiter braucht eine unabhängige Messung (zum Beispiel Radialgeschwindigkeit). Ohne sie heißt es „Kandidat“.
- Berichtet werden alle Zahlen: geprüfte Sterne, Kandidaten, Kontrollprobe, auch wenn es kein Kandidat ist.

## Bekannte Grenzen

Simuliertes Rauschen ist sauberer als echtes; deshalb geht die Kontrollprobe in die Schwelle ein. Die Abtastung stammt von nur 12 Sternen. Systeme mit mehr als einem Begleiter und Perioden länger als die Daten findet dieses Verfahren schlecht oder gar nicht.
