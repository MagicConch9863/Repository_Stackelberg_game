# Entwicklungsleitfaden

Einrichtung und Startbefehle stehen in der [README](../README.md). `run.py --list` zeigt alle Experimente an; `run.py --experiment <Name>` zeigt den Einstiegspunkt eines Experiments.

## Experimente und Codemodule

| Experiment | Konfiguration | Hauptmodule | Ablauf |
|---|---|---|---|
| S1–S4 | `experiments/reference_modes/experiment.json` | `core/modules/reference_modes/` | Keine Optimierung, fester Tarif mit Marktreaktion, Stackelberg-Preisbildung und zentrale Optimierung; `run_reference_modes.py` koordiniert die Berechnungen. |
| Prognose und OL/MPC | `experiments/forecast_comparison/experiment.json` | `core/modules/forecast_mpc/` | Prognose, rollierende Optimierung und Reaktionen der nachgelagerten Akteure; Einstiegspunkt ist `run_experiment.py`. |
| Vier Stunden, Peak-to-Valley | `experiments/four_hour_p2v/config/experiment.json` | `core/modules/four_hour_p2v/` | `run_case_four_hour_test.py` berechnet die Zeitreihe; `prediction.py` erstellt die Prognose. |
| Vier Stunden, Spitzenleistung | `experiments/four_hour_peak/config/experiment.json` | `core/modules/four_hour_peak/` | `solve_window_four_hour_peak_ramp.py` formuliert die Ziele für Spitzenleistung und Rampen; die Zeitreihenberechnung wird mit der Peak-to-Valley-Reihe geteilt. |
| MPC-Horizont | `experiments/horizon/config/experiment.json` | `core/modules/horizon/` | `run_case_horizon_screening.py` führt Fälle aus; `solve_policy_horizon_screening.py` legt den Lösungsablauf fest. |
| Zufalls-Seeds | `experiments/monte_carlo/config/experiment.json` | `core/modules/monte_carlo/` | `run_case_monte_carlo_3seeds.py` führt Fälle aus; `run_suite_monte_carlo_3seeds.py` stellt Aufgaben zusammen. |
| Störungskorrelation | `experiments/correlation/config/plan.json` | `core/modules/correlation/` | `prepare_study_queue.py` erstellt Aufgaben; `run_queue.py` steuert ihre Ausführung. |
| Neuplanungsintervall | `experiments/update_interval/config/` | `core/modules/update_interval/` | `prepare_update_interval_test.py` erstellt Aufgaben; `run_case_update_interval_test.py` führt sie aus. |
| Fester Endpunkt | `experiments/fixed_endpoint/config/` | `core/modules/fixed_endpoint/` | OL/MPC-Zeitreihen und Neuplanung bis zu einem festen Tagesendpunkt. |

## Eingaben und Ausführungsreihenfolge

Unter `inputs/` enthalten `fixed_endpoint/`, `four_hour_p2v/`, `horizon/` und `shared_model/` Szenariozeitreihen beziehungsweise gemeinsame Modelldaten. Nach Auswahl eines Experiments zuerst dessen Konfiguration prüfen. `--materialize` stellt die Dateien zusammen; `--execute` startet die Berechnung. Programmparameter folgen auf ein zusätzliches `--`.

- S1–S4 und der Prognosevergleich verwenden ihre jeweils registrierten Eingaben und Einstiegspunkte.
- Die beiden Vier-Stunden-Zielfunktionen verwenden dieselben saisonalen Eingaben. Die Eingabevorbereitung des Horizontvergleichs liest außerdem Ergebnisse der Vier-Stunden-Reihe.
- Die Aufgaben zur Störungskorrelation verwenden Eingaben und Ergebnisse des Horizont- und Seed-Vergleichs. Der Vergleich der Neuplanungsintervalle verwendet Modell und Eingaben des Horizontvergleichs.
- OL und MPC eines Falls mit festem Endpunkt verwenden dasselbe Arbeitsverzeichnis. Beim ersten OL-Lauf wird ein vollständiger Plan vom Startzeitpunkt bis zum Tagesende gespeichert. MPC liest diesen Plan, führt den ersten Schritt aus und plant danach schrittweise neu. Fehlt der Plan, zuerst OL ausführen. Für entsprechend konfigurierte AR(1)-Fälle kann `--prepare-initial` den ersten MPC-Plan berechnen; für den Methodenvergleich werden weiterhin OL-Ergebnisse benötigt. Szenario, Datum und Startzeit stehen in der Fallkonfiguration.

Die Zeitreihenprogramme der Vier-Stunden-, Horizont- und Seed-Reihen akzeptieren `--input`, `--season`, `--family`, `--scenario`, `--method` und `--seed`. Beim Horizontvergleich kommen `--horizon` und `--objective` hinzu. Gültige Werte stehen in der jeweiligen Konfiguration und den Parameterdefinitionen des Programms. Batch-Aufgaben sind in den zugehörigen Dateien `run_suite.py`, `run_queue.py` oder `coordinator.py` beschrieben.

## Module für den festen Endpunkt

`experiments/fixed_endpoint/config/cases.json` enthält die Einstiegspunkte und Algorithmuskombinationen. `configs.json` enthält Modellparameter, Eingaben und Ausführungsoptionen unter `execution`. Der Rechenweg lautet `run_managed_case.py → run_case.py → solve_window.py → Gurobi`.

| Datei | Aufgabe |
|---|---|
| `algorithms/common_*.py` | Szenarien lesen, Prognosen für den aktuellen Horizont erstellen und Ausgabepfade festlegen. |
| `algorithms/run_case_*.py` | OL- oder MPC-Zeitreihe fortschreiben, Zustand speichern und Kennzahlen berechnen. |
| `algorithms/solve_window_*.py` | Modell für einen Planungsschritt formulieren und die Lösungen der nachgelagerten Akteure prüfen. |
| `algorithms/initial_reference_*.py` | Ersten Referenzplan aufbauen und prüfen. |
| `execution/run_managed_case.py` | Referenzstrategie und Lösungsbudget anhand von `execution` wählen, Threads festlegen und die Zeitreihenberechnung starten. |
| `execution/coordinator_base.py` | Batch-Aufgaben, Parallelität und Fortsetzung verwalten. |
| `validation/quality_reviews.py` | Lösungsqualität und erneut zu berechnende Horizonte prüfen. |

Bei `historical` gehen bereits realisierte Spitzen- und Talwerte in die Neuplanung ein. `remaining` berechnet die Peak-to-Valley-Differenz nur für den verbleibenden Horizont. `solve_window_threshold.py` ergänzt weitere Grenzen für diese Differenz. `execution.reference` wählt die Referenzstrategie, `execution.budget` die Zeitbudgets. Weitere numerische Parameter stehen in der Fallkonfiguration.

## Änderungen am Modell und an Experimenten

| Änderung | Stelle im Projekt |
|---|---|
| Datum, Szenario, Seed und Eingaben | `experiments/<Reihe>/`, `inputs/<Reihe>/` |
| Prognose | Prognosemodul der jeweiligen Reihe; für den festen Endpunkt `algorithms/common_*.py` |
| Zielfunktion des übergeordneten Akteurs und physikalische Nebenbedingungen | `algorithms/solve_window_*.py` |
| Modell der nachgelagerten Akteure | `core/modules/forecast_mpc/` |
| MPC-Zustandsübergabe und Ausgabekennzahlen | `algorithms/run_case_*.py` |
| Lösungsbudget und Referenzstrategie | Experimentkonfiguration, `execution/run_managed_case.py` |

Nach Änderungen an Code oder Experimentkonfiguration die Dateizuordnung und die SHA-256-Werte in `config/registry.json` aktualisieren. `core/registry.py` prüft diese Zuordnung bei der Zusammenstellung.

## Ergebnisdateien

Die Ergebnisse liegen im gewählten Arbeitsverzeichnis unter dem jeweiligen Experiment. `official_timeseries.csv` enthält die tatsächlich ausgeführte Zeitreihe, `metrics.json` Kennzahlen wie Peak-to-Valley-Differenz oder Spitzenleistung und `solver_log.json` Status und Gap der einzelnen Planungsschritte. `progress.json` und `checkpoint.json` enthalten Fortschritt und Zustand für die Fortsetzung. Für einen OL/MPC-Vergleich Fälle nach Szenario, Datum, Startzeit und Kennzahl zuordnen. Die genauen Ergebnispfade stehen in der Fallkonfiguration oder in der Ausgabe von `run.py --experiment <Name>`.
