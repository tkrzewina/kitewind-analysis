# Analysis scripts

Round 1: pure Python (no numpy). Run from the `kitewind` folder.

| Script | Question | Run |
|---|---|---|
| `analyse.py` | Forecast vs station by model and lead time; does a per-spot linear correction help the category call? (fit on first half, test on second half) | `python3 scripts/analysis/analyse.py kitewind.db settings.json out.json` |
| `patterns.py` | Camber: does anything beyond the scaled latest forecast predict the category (persistence across runs, model spread, spells, gusts, direction, season, rain, air-sea temperature, tides)? Leave-one-month-out logistic regression, Brier skill, week-block bootstrap. | `python3 scripts/analysis/patterns.py kitewind.db settings.json out.json` |
| `confound.py` | Rain / stability / time of day within each direction sector | `python3 scripts/analysis/confound.py kitewind.db settings.json /dev/null scripts/analysis/patterns.py` |
| `tables.py` | Readable outcome tables by forecast score, direction and persistence | same arguments as `confound.py` |
| `dircheck.py` | Station vs forecast direction and speed by direction bin (wind vane check) | same arguments as `confound.py` |
| `dirratio.py` | Station / forecast speed ratio by direction for all three stations (where land shelters each station) | `python3 scripts/analysis/dirratio.py kitewind.db` |
| `exposure.py`, `snap.py` | Upwind land along each bearing from a point, using the OSM coastline (`natural=coastline` from Overpass) | `python3 scripts/analysis/snap.py scripts/analysis coast.json '{"name":[lat,lon]}'` |

Findings are written up in the GitHub issues labelled `finding`.

## Round 2, run in `.venv/`

| Script | What |
|---|---|
| `r2_data.py` | Spot-day table for Camber/Greatstone/Minnis, leads 1-7: station truth, forecast score features, run history, model spread, geostrophic wind, IFS extras, oracle weather; plus the hourly lead-1 table for H5 |
| `r2_models.py` | Sections: `ladder` (baselines), `addone` (each feature, linear and nonlinear, FDR), `combos` (conjunction scan + nested search), `ml` (elastic net with all pairwise interactions + stability selection, LightGBM + SHAP), `bayes` (hierarchical ordinal, Bambi/PyMC), `h2`, `h5`, `h6` |
| `r2_replicate.py` | Year replication of the flagged combinations, and the strict discover-on-2025 / confirm-on-2026 test |

Write-up: README Finding 5 and the hypothesis tracker.
