# Stackelberg-Experimente zur Stromsystemoptimierung

Einstiegspunkte, Konfigurationen und die wichtigsten Codemodule sind im [Entwicklungsleitfaden](docs/DEVELOPMENT_GUIDE.md) beschrieben.

## Schnellstart unter Windows

Windows PowerShell im Wurzelverzeichnis des geklonten Projekts öffnen. Python 3.11 muss installiert sein. Für die Optimierungsfälle S2–S4 und weitere Gurobi-Modelle wird außerdem eine gültige Gurobi-Lizenz benötigt.

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -B run.py --list
```

Ein kurzer Simulationstest berechnet S1 für einen Tag aus dem konfigurierten Stichprobenplan. S1 ist die physikalische Basislinie ohne Optimierung:

```powershell
.\.venv\Scripts\python.exe -B run.py --experiment reference_modes --workspace .runs/s1_smoke --execute -- --scenarios s1 --max-days 1
```

Die Tageskennzahlen stehen anschließend in `.runs/s1_smoke/stackelberg_scenario_analysis/phase4/results/physical_daily_performance.csv`. `--scenarios` und `--max-days` gelten nur für diesen Aufruf; die gespeicherte Experimentkonfiguration bleibt unverändert. Das zusätzliche `--` leitet Parameter an das Experiment weiter.

Für jeden neuen Versuch einen eigenen `--workspace`-Pfad wählen. Ein neuer Arbeitsbereich enthält nur das gewählte Experiment und die dafür benötigten gemeinsamen Dateien; vorhandene Ergebnisse in älteren Arbeitsbereichen bleiben erhalten.

Eine kurze Prüfung der Gurobi-Installation und -Lizenz:

```powershell
.\.venv\Scripts\python.exe -c "import gurobipy as gp; m=gp.Model(); x=m.addVar(lb=0); m.setObjective(x); m.optimize(); print('Gurobi OK' if m.Status == gp.GRB.OPTIMAL else 'Gurobi status:', m.Status)"
```

Die vollständige S1–S4-Berechnung startet mit:

```powershell
.\.venv\Scripts\python.exe -B run.py --experiment reference_modes --workspace .runs/reference_modes --execute
```

`--list` zeigt die weiteren Experimente und Fälle an. `run.py --experiment <Name>` zeigt den jeweiligen Einstiegspunkt. Die Parameter für andere Szenarien und die Reihenfolge von Experimenten mit Vorbedingungen sind im Entwicklungsleitfaden erläutert.

## Experimentreihen

| Verzeichnis | Inhalt |
|---|---|
| `experiments/reference_modes/` | S1 ohne Optimierung, S2 mit festem Tarif und Marktreaktion, S3 mit Stackelberg-Preisbildung, S4 mit zentraler Optimierung. |
| `experiments/forecast_comparison/` | Dreitägige Prognose sowie Vergleich von OL, MPC und Reaktionen der nachgelagerten Akteure. |
| `experiments/four_hour_p2v/` | Vierstündiger Horizont mit Zielfunktion für Peak-to-Valley-Differenz und Leistungsrampen. |
| `experiments/four_hour_peak/` | Vierstündiger Horizont mit Zielfunktion für Spitzenleistung und Leistungsrampen. |
| `experiments/horizon/` | Einfluss verschiedener MPC-Prognosehorizonte. |
| `experiments/monte_carlo/` | Vergleich verschiedener Zufalls-Seed-Werte. |
| `experiments/correlation/` | Vergleich der Korrelationskoeffizienten einer AR(1)-Störung. |
| `experiments/update_interval/` | Vergleich von Neuplanungsintervallen von 15, 60 und 120 Minuten. |
| `experiments/fixed_endpoint/` | OL/MPC-Vergleich mit festem Tagesendpunkt für Jahreszeiten, Szenarien, Seeds und Zielstrategien. |

Die Konfigurationen liegen in den jeweiligen Verzeichnissen unter `experiments/`. Die Fälle mit festem Endpunkt sind in `experiments/fixed_endpoint/config/cases.json` aufgeführt; die Parameter stehen in `configs.json` im selben Verzeichnis.

Die Ergebnisse werden im gewählten Arbeitsverzeichnis gespeichert. Die wichtigsten Ausgabedateien sind im Entwicklungsleitfaden beschrieben.
