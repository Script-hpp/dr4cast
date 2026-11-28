# Klarstellung und Nachtrag zu v1.0

**Keine Änderung an Listen, Manifest oder Auswertungsskript.** Dieses Dokument erklärt, was mit dem Tag `v1.0` (Commit `705b357`) schon eingefroren ist, und schließt eine Lücke bei der Sternmasse `m1` für DR4 (Abschnitt d). Es legt sonst nichts Neues fest. Stand: 2026-09-25, vor dem Release von Gaia DR4.

Prüfung, dass die eingefrorenen Teile unverändert sind:

```bash
git diff --stat v1.0 HEAD -- release MANIFEST.md src/gaia_wobble/evaluate_bet.py   # muss leer sein
cd release/v1 && sha256sum -c list1_substellar.csv.sha256 list2_planets.csv.sha256
```

```
8cb67a02c6c757ba5cd4bdfaa3171367fb84f369c2ec60cadcd0784e1900256e  list1_substellar.csv
9a7130bd01be7d04dd882482fa13d000a65976f5654beecab8d64a7bb967d05d  list2_planets.csv
```

## a) Der Tag `v1.0` ist das Einfrieren

`MANIFEST.md` trägt im Kopf „Status: Entwurf (lebendes Dokument)“ und „Eingefroren am: – (noch nicht)“, und Regel 2 im Abschnitt „Wie dieses Dokument funktioniert“ erlaubt Änderungen, „bis DR4 erscheint“. Beides ist veraltet, weil das Manifest nach dem Einfrieren nicht mehr geändert wird (es bleibt unverändert, damit die Prüfsumme des Tags gilt). Es gilt:

- **Eingefroren** sind mit dem GitHub-Release `v1.0` (veröffentlicht 2026-09-25) die Listen in `release/v1/`, `MANIFEST.md` in Version 0.19 und `src/gaia_wobble/evaluate_bet.py`.
- Ab jetzt sind nur zwei Dinge erlaubt: (1) Klarstellungen wie dieses Dokument, die nichts Neues festlegen, und (2) die im Manifest (Abschnitt „Auswertungsskript“) erlaubten Schema-Anpassungen an das echte DR4-Format (nur Datei- und Spaltennamen, mit Diff im Experiment-Log). Jede inhaltliche Ergänzung ist ein gekennzeichneter Nachtrag, wie der in Abschnitt d.
- Der Zenodo-Eintrag mit der DOI gehört zum Release; die DOI wird nach der Vergabe in README und `CITATION.cff` nachgetragen (kein Einfluss auf die eingefrorenen Teile).

## b) Welche Ziele der Wette gelten

Im Abschnitt „Massenschätzung und Ziele“ steht eine Tabelle mit „Wette DR3→DR4: Hauptziel unter 13 M_Jup, Nebenziel unter 80 M_Jup“. Sie stammt aus Version 0.6 und wurde in 0.9 durch zwei gleichrangige Listen ersetzt, ohne dass die Tabelle angepasst wurde. Maßgeblich sind der Abschnitt „Festlegungen“ und das Auswertungsskript:

- **Liste 1:** Ziel `y80` (DR4-Bahn, geschätzte Begleitermasse unter 80 M_Jup).
- **Liste 2:** Hauptziel `y13_ms` (unter 13 M_Jup und `ms_offset < 0,2` mit DR4-Werten); zusätzlich berichtet `y13` (ohne die Bedingung).
- Beide gleichrangig; `y80_ms` wird als Referenz mit ausgegeben. Die Tabelle gilt weiter für den **Backtest** (Spalte DR2→DR3).

## c) Aufteilung der Trainingsdaten

„Validierung“, Punkt 2 („Planetensysteme liegen komplett in Training oder Test“) stammt aus der Zeit, als bekannte Planetensterne das Trainingsziel waren. Für Modell A gilt die Aufteilung nach Himmelsregionen: 5-fach-Kreuzvalidierung, ganze HEALPix-Level-2-Pixel je Fold (`src/gaia_wobble/model_a.py`, `region_folds`). Die Konfidenzintervalle kommen aus einem Bootstrap über die 192 Level-2-Zellen. Die Planeten-Label-Modelle B und B' benutzen dieselbe Aufteilung.

## d) Nachtrag zu `m1` bei DR4 (Lückenfüllung, keine Zieländerung)

**Die Lücke.** Das eingefrorene Skript verlangt für DR4 eine Datei `primary_masses.parquet` mit `source_id` und `m1` (`evaluate_bet.py:20`, `:37`, `:40`), legt aber nicht fest, woher sie kommt. Im Probelauf auf DR3 stammt `m1` aus `binary_masses` (`evaluate_bet.py:119` und `:121`), einem DR3-Produkt; für DR4 gibt es dazu keine Regel. Weil `m1` die Begleitermasse und damit `y80`, `y13` und `y13_ms` bestimmt, muss die Quelle vor dem Release feststehen.

**Offizielle Regel.**

- `m1 = mass_ms` aus der Mamajek-Tabelle (`src/gaia_wobble/data/mamajek_mg_mass.csv`), berechnet mit der DR4-Photometrie und der DR4-Parallaxe: absolute G = G + 5·log10(Parallaxe/mas) − 10, dann lineare Interpolation in der Tabelle (`physics_features.py`, gleiche Formel wie beim Feature).
- Sterne außerhalb des Tabellenbereichs der absoluten G-Helligkeit (−1,19 bis 17,3) bekommen **kein `m1`**; ihre Bahnlösungen bekommen keine Massenschätzung und zählen als Label unbekannt (ausgeschlossen), wie bisher bei fehlendem `m1`. Der Code dafür ist `src/gaia_wobble/primary_masses.py` (`mass_ms_strict`, `build_primary_masses`); er kappt nicht auf die Randwerte, anders als `stellar_mass_ms`. Das Skript `evaluate_bet.py` bleibt unverändert; `primary_masses.py` erzeugt nur seine Eingabedatei aus der Feature-Tabelle des späteren Releases.
- **Zusätzlich berichtet, nicht offiziell:** Ziele mit FLAME-Massen aus DR4 und mit einer Gaia-eigenen Primärmassen-Tabelle, falls es sie gibt.

**Sensitivitätsprüfung an DR3** (vorab, `python -m gaia_wobble.m1_sensitivity`; gleiche Lösungen, gleicher Code `outcomes_from_solutions`, einmal mit `m1` aus `binary_masses`, einmal aus `mass_ms`; DR3-Nahsternkatalog, 10.822 Bahnlösungen ohne die vier zurückgezogenen):

| | `binary_masses` | `mass_ms` |
|---|---|---|
| Lösungen mit `m1` | 10.184 | 10.819 |
| ausgeschlossen (Label unbekannt) | 908 | 447 |

`m1_ms / m1_bm` bei den 10.184 Lösungen mit beiden Werten: Median 0,958, Quartile 0,897 bis 1,0; 95,9 % liegen innerhalb von ±20 %.

| Ziel | `binary_masses` | `mass_ms` | in beiden | nur `binary_masses` | nur `mass_ms` |
|---|---|---|---|---|---|
| `y80` | 1.306 | 1.636 | 1.291 | 15 | 345 |
| `y13` | 17 | 25 | 17 | 0 | 8 |
| `y13_ms` | 4 | 6 | 4 | 0 | 2 |
| `y80_ms` | 430 | 512 | 423 | 7 | 89 |

Von den 345 zusätzlichen `y80`-Zielen hatten 47 in `binary_masses` gar kein `m1`; 298 haben in `binary_masses` ein `m1`, das die Begleitermasse etwas über 80 M_Jup lässt (`mass_ms` ist bei den Lösungen mit beiden Werten im Median 4 % kleiner). Der Median von `ms_offset` der zusätzlichen Ziele (0,46) ist derselbe wie der der übrigen Ziele (0,45). Alle 17 bisherigen `y13`-Ziele bleiben erhalten.

**Die Wahl von `mass_ms` steht unabhängig vom Ergebnis dieser Prüfung fest.** Sie wurde vor der Prüfung getroffen, weil sie heute vollständig festlegbar ist, nur von DR4-Helligkeit, Farbe und Parallaxe und einer Tabelle im Repository abhängt und nichts erst nach dem Release entscheiden lässt.

**Folgen und Grenzen.**

- Modell A wurde mit einem Ziel trainiert, das auf `binary_masses` beruht, und wird nicht neu trainiert. Das Ziel der Wette ist die Fassung mit `mass_ms`; sie ist um etwa ein Viertel größer (in der DR3-Stichprobe 1.636 statt 1.306 Ziele unter 80 M_Jup). Alle Zahlen des Backtests im Experiment-Log benutzen `binary_masses` und bleiben unverändert.
- `mass_ms` ist eine Zwergen-Hauptreihe: Riesen, Unterriesen und unaufgelöste Doppelsterne bekommen eine falsche Masse. Überhelle Systeme (Doppelsterne) bekommen ein größeres `m1` und damit eine etwas größere Begleitermasse, so ist die Erwartung; gemessen wurde das hier nicht.
- Das Ergebnis der Wette hängt damit an der Hauptreihen-Näherung. Das ist eine offene Schwäche.

## e) Konkurrenz-Listen nicht im Repository

Geprüft am Tag `v1.0`: `git ls-tree -r v1.0 --name-only` enthält von den Konkurrenz-Listen (ExoDNN, Kiefer et al., Sahlmann & Gómez) nur `docs/competitors.json` (Prüfsummen) und `src/gaia_wobble/download_competitors.py` (Abrufskript). Die Listen selbst liegen nicht im Repository. (`release/v1/neighbours_dr3.parquet` ist die eigene Nachbartabelle der Listen.)

## f) Nachtrag: Lösungstypen in DR4 (Lückenfüllung, keine Zieländerung)

Stand: 2026-11-28, vor dem Release von DR4.

**Die Lücke.** Das eingefrorene Skript zählt nur Lösungen mit `nss_solution_type == "Orbital"` als Ziel (`evaluate_bet.py`, `outcomes_from_solutions`). Typen, die mit `OrbitalTargetedSearch` oder `OrbitalAlternative` beginnen, sind ausgeschlossen und werden getrennt gezählt. Die Namen der DR4-Typen kennen wir vor dem Release nicht. Wenn Gaia den Typ umbenennt oder aufteilt (zum Beispiel `OrbitalValidated`), hätte die Wette kein einziges Ziel. Eine Schema-Anpassung nach dem Release darf nur Datei- und Spaltennamen ändern, keine Werte. Deshalb muss die Regel jetzt feststehen.

**Offizielle Regel** (`src/gaia_wobble/evaluate_dr4.py`, `normalise_solution_types`, vor dem Aufruf des eingefrorenen Codes):

- Typen, die mit `OrbitalTargetedSearch` oder `OrbitalAlternative` beginnen, bleiben unverändert. Damit sind sie ausgeschlossen und werden getrennt gezählt, wie bisher.
- Jeder andere Typ, der mit `Orbital` beginnt, gilt als `Orbital`.
- Alle anderen Typen sind kein Ziel. Das gilt auch für kombinierte Lösungen wie `AstroSpectroSB1`. So war es im Backtest, der nur `Orbital%`-Lösungen gelesen hat.

**Zusätzlich berichtet, nicht offiziell:** eine Fassung, in der jeder andere Typ mit Thiele-Innes-Elementen ebenfalls als `Orbital` gilt. Die Auswertung gibt für jeden DR4-Typ die Zahl der Zeilen, die Zahl mit Thiele-Innes-Elementen und seine Rolle aus.

## g) Klarstellung: Ablauf der Auswertung DR3→DR4

Stand: 2026-11-28, vor dem Release von DR4.

Das eingefrorene Skript enthält die Bausteine (Ziele, Ausschlüsse, Massenschätzung, Verknüpfungsregel, Metriken). Es hat aber keinen Programmteil, der sie für DR4 zusammensetzt: Sein Aufruf startet nur den Probelauf auf dem Backtest. Den Ablauf legt jetzt `src/gaia_wobble/evaluate_dr4.py` fest. Er übernimmt jede Entscheidung des eingefrorenen Skripts per Import und ändert keine davon. Die Daten lädt `src/gaia_wobble/download_dr4.py`.

1. **Population:** DR3-Sterne mit `parallax_over_error >= 10`. Die Scores von Modell A werden wie in `make_lists.py` neu berechnet. Die Auswertung bricht ab, wenn sie von den Scores in den eingefrorenen Listen abweichen.
2. **Neue Treffer:** Bekannt sind Sterne mit DR3-Bahn unter 80 M_Jup (`known_dr3_orbit80`) und bekannte Planetensterne (NASA-Labels, `labels_bet_dr3`). Das sind dieselben Markierungen wie in den Listen.
3. **Verknüpfung:** über `dr3_neighbourhood`, in derselben Richtung wie im eingefrorenen Backtest. Jede DR4-Quelle mit Bahnlösung bekommt genau einen DR3-Stern: den mit dem kleinsten Winkelabstand, bei Gleichstand den mit dem kleinsten Betrag des Helligkeitsunterschieds. Geladen werden die Verknüpfungen aller DR4-Sterne mit astrometrischer Bahn und die aller Sterne aus unseren Listen, den Konkurrenzlisten und den Kontrollsternen. Ein Stern ohne Verknüpfung zählt als negativ; die Zahl solcher Sterne steht im Bericht.
4. **Label unbekannt:** Diese Sterne fallen aus der Population, wie im Backtest. Zusätzlich wird die wörtliche Liste ausgewertet: die veröffentlichte Datei in der Reihenfolge von `rank_new`. Dort bleiben solche Sterne auf ihrem Platz und zählen als kein Treffer.
5. **Methoden:** Liste 1, Liste 2 (nur `ms_offset < 0,2` mit DR3-Werten), RUWE, `ruwe_z`, die handgebaute Regel mit τ = 2 und die logistische Regression. Die logistische Regression wird wie Modell A behandelt: fünf Regionsmodelle, trainiert auf DR2→DR3, angewendet auf DR3 als Mittelwert der fünf Modelle. Trainingsdaten und Population werden dafür nach `source_id` sortiert, damit das Ergebnis nicht von der Zeilenreihenfolge abhängt (Experiment-Log 2026-11-28). Dazu kommen ExoDNN und Kiefer et al. (jeweils auf ihrer eigenen Teilmenge, dazu Liste 1 auf derselben Teilmenge) und Sahlmann & Gómez (Menge gegen unsere Top 18, alle Treffer, `y80`). Alles wird je einmal mit und ohne Nachbar-Filter ausgewertet.
6. **Nachbar-Filter:** Für die Listen gilt `release/v1/neighbours_dr3.parquet`. Für die obersten 3.000 Sterne jeder anderen Methode wurde vor dem Release `release/eval_dr4/neighbours_methods_dr3.parquet` aus DR3 abgefragt; Prüfsumme im Experiment-Log. Die Auswahl hängt nur von DR3-Werten ab.
7. **HGCA-Teilmenge**, **Bootstrap** (1.000 Wiederholungen über die 192 Level-2-Zellen; Liste 1 mit `y80`, Liste 2 mit `y13_ms` und `y80_ms`, `ruwe_z` und RUWE mit `y80`; nur neue Treffer) und **Kontrollsterne** (Gaia-4 b und Gaia-5 b: Rang in Liste 1, DR4-Lösungstyp, geschätzte Masse) wie im Manifest.
8. **DR4-Daten:** Die Sternmasse `m1` und `ms_offset` kommen aus den DR4-Nahsternen (`parallax >= 4` mas, Rand gegenüber den 5 mas von DR3), mit den Formeln aus `features.py`, `physics_features.py` und Abschnitt d. Eine Schema-Anpassung ändert nur den Namensblock in `download_dr4.py` und Dateinamen.
9. **Nicht vorab programmiert:** der Vergleich mit `nss_masses`. Das Format ist unbekannt; die Tabelle wird geladen, falls es sie gibt, und als zusätzliche Auswertung gekennzeichnet. Die Vergleichsmodelle B und B' wurden nur im Backtest gerechnet und nie auf DR3 angewendet; für DR4 gibt es keine Fassung von ihnen.

**Probelauf vor dem Release:** `python -m gaia_wobble.evaluate_dr4 --rehearsal`. DR3 spielt dabei DR4. Jede „DR4“-ID ist die DR3-ID plus 1, damit jeder Schritt auffällt, der über gleiche `source_id` verknüpft. Zehn Prozent der Bahnsterne bekommen einen zweiten, weiter entfernten Verknüpfungskandidaten. Das Ergebnis steht im Experiment-Log.

## h) Klarstellung: ESA-Entwurf des DR4-Datenmodells

Stand: 2026-11-28, vor dem Release von DR4. Quelle: ESA, „Gaia DR4 pre-release draft data model“ (Datei vom 2026-06-26). Der Entwurf kann sich noch ändern.

- **Neuer Typ `OrbitalPoorlyConstrained`** (astrometrische Bahn mit niedriger Signifikanz, unter 5). Die Regel aus Abschnitt f bleibt unverändert: Der Typ beginnt mit `Orbital` und **zählt offiziell als Ziel**. **Zusätzlich berichtet, nicht offiziell:** eine strenge Fassung, in der er kein Ziel ist. Hinweis zur Einordnung: Die offizielle Fassung ist für die Wette die günstigere, weil sie mehr Lösungen als Ziel zählt, für alle Methoden gleich. Im Backtest gab es diesen Typ nicht.
- **Schema-Namen** (nur Datei- und Spaltennamen, `download_dr4.py`): Die Spalte heißt `solution_type` statt `nss_solution_type`. In `dr3_neighbourhood` heißt die DR4-ID `source_id`. Beides wird beim Abruf auf die Namen umbenannt, die das eingefrorene Skript erwartet. `angular_distance` ist in mas angegeben; die Verknüpfungsregel benutzt nur die Reihenfolge.
