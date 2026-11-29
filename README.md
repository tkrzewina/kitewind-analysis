# kitewind

Can we predict a good kitesurfing day on the Kent / East Sussex coast better than
"read the forecast and hope"? This repo holds the data collection, the analysis scripts
and, most importantly, **a record of every pattern we have tested, how we tested it and
what came out**, including the ideas that didn't hold up.

> **Summary**
> 1. The beach stations read about **1.5x the model 10 m wind when the wind comes off the sea**,
>    and 0.6-0.8x when land is upwind. **Direction-aware scaling** of the forecast does most of the work.
>    A plain threshold rule on the raw forecast scores *worse than climatology*.
> 2. Round 2 (1,701 spot-days, 3 spots, multivariate / nonlinear / interaction / hierarchical models)
>    found things round 1 couldn't:
>    - **Confirmed:** the morning nowcast (H5), long-range escalation within ±2 days (H2), model
>      disagreement widening the uncertainty (H6), and two new predictors: the **Channel pressure
>      gradient (geostrophic wind)**, especially in easterlies, and **wind just outside the spot's direction range**.
>    - **Combinations that held up when found on 2025 and tested on 2026:** models disagree + stable
>      air → comes in **below**; windy spell + summer → **above**; rising forecast + winter → **above**.
>    - **Still nothing:** tides, gust factor, and pressure-fall "fronts" on their own.
> 3. Models with all the features and their pairwise interactions beat direction-aware scaling by
>    about 5% (RPS skill) out-of-sample. That's real, but modest.

---

## Contents

1. [The spots](#1-the-spots)
2. [What counts as a good day (categories and ground truth)](#2-what-counts-as-a-good-day)
3. [The data](#3-the-data)
4. [Data quality problems to know about](#4-data-quality-problems)
5. [Statistical methods: round 1, its limits, round 2](#5-statistical-methods)
6. [Findings](#6-findings)
7. [Hypothesis tracker](#7-hypothesis-tracker)
8. [Open directions](#8-open-directions)
9. [Repo layout and how to reproduce](#9-repo-layout-and-how-to-reproduce)

---

## 1. The spots

| Spot | Wind directions it works in | Ground-truth station |
|---|---|---|
| **Camber Sands** | SE → S → SW → W (135-270°) | Windguru 53, "Camber Sands, Red House" |
| **Greatstone** | NNE → NE → E → SE (20-165°), not bang-on N | Windguru 2353 |
| **Minnis Bay** | NW → N → NE (292-68°) | Windguru 5866, Sheerness (about 20 km away, a proxy) |
| Littlehampton *(analysis only)* | E → S → WSW (95-255°) | Windguru 15219 |

The direction ranges come from the rider's experience, checked against the coastline
(see [Finding 3](#finding-3-where-each-station-is-sheltered-by-land)). Between 20° and 68°
both Greatstone and Minnis qualify, and Greatstone is listed first. From 0° to 20° it's Minnis only.

Littlehampton is about 80 km west of Camber and works in similar winds. It is only used to
add more windy days to the analysis. It is never scored or alerted.

## 2. What counts as a good day

Every day gets one category per spot:

| Category | Sustained wind (10-minute average) |
|---|---|
| Not kitable | under 12 kn |
| Foilable | 12-18 kn |
| Kitable | 18-22 kn |
| Great | 22-27 kn |
| Awesome | 27 kn and over |

**Ground truth** (what actually happened) for a spot on a day: the highest category whose
threshold the station's 10-minute average reached for **at least 2 hours in daylight**
(the hours don't have to be in a row), **with the wind inside the spot's direction range**.
Gustiness doesn't count against the day.

Most analyses use two yes/no targets: **kitable+** (18 kn or more) and **great+** (22 kn or more).

## 3. The data

Everything is collected 24/7 and never thrown away. Raw files live in `logs/` (not in git
because of size) and are loaded into a SQLite database `kitewind.db` by `scripts/db_load.py`.

### Ground truth: what the wind actually did

| Source | What | Span | Notes |
|---|---|---|---|
| Windguru station history (53, 2353, 5866, 15219) | 10-minute average, gust and direction | Jan-Feb 2025 onwards (Littlehampton from Jun 2025) | Unofficial endpoint, downloaded gently (one request per hour) |
| **Lydd airport METAR (EGMD)** | Wind, gust, direction, pressure, temperature, dew point every 30 min | 2015 onwards, ~195,000 reports | Iowa Environmental Mesonet archive. About 3 km from Greatstone and 9 km from Camber. Reliable: 99% of days since 2018 have at least 22 of 24 hours. |
| Dengemarsh weather station | Live wind, direction, gust, pressure, temperature | Nov 2026 onwards | A private station between Camber and Dungeness with no archive online, so we record it every 10 minutes ourselves |

### Forecasts: what the models said, and when

| Source | What | Span |
|---|---|---|
| Open-Meteo **previous runs** | What each model forecast 0-7 days ahead, for every hour. This lets us score a "5 days out" forecast after the fact. | 2024 onwards (AIFS from Feb 2025) |
| Open-Meteo historical forecast archive | Short-range model output | 2024 onwards |
| Live hourly collector | Every new run of 13 models (IFS, AIFS, GFS, ICON, ICON-EU, ICON-D2, UKMO global and 2 km, AROME, AROME HD, DMI HARMONIE and others), 9 ensembles summarised as percentiles and the chance of each category, plus marine data | Nov 2026 onwards |
| Extra long-range variables | IFS, AIFS and GFS pressure, rain, temperature and 100 m wind, 1-7 days ahead, at the spots and three points around the eastern Channel (for the pressure gradient) | Nov 2024 onwards |


## 4. Data quality problems

Read this before analysing anything.

- **The Camber station (53, Red House) sometimes switches off and stops logging.** For example,
  Nov 2026 has about half the readings of Greatstone. Treat gaps as **missing data**, never as calm.
  Correct for them (Lydd can fill in, see Finding 4).
- **The Camber sensor was dead from 1 Dec 2025 to about mid-Feb 2026.** It reported exactly 0.0 kn
  the whole time. Drop all-zero days before any analysis.
- **Station positions aren't published.** Settings coordinates are best guesses. Testing positions
  up to 500 m along each beach moves the exposure edges by 5-15°.
- **Sheerness isn't Minnis Bay.** It's about 20 km away and only a proxy.
- **Finding 1 uses an earlier, wrong Camber direction range** (202-338° instead of 135-270°).
  Findings 2 and 5 use the correct one.
- **Model name trap:** Open-Meteo's `ecmwf_ifs` reads well below Windguru's IFS. `ecmwf_ifs025` matches,
  so we use that.

## 5. Statistical methods

### 5.1 Notation

- *d*: a spot-day; *L*: lead time in days (forecast issued *L* days before *d*).
- *Y_d*: observed category (ordinal, 0-4); binary targets *Y¹⁸ = 1[Y ≥ kitable]*, *Y²² = 1[Y ≥ great]*.
- *x_d(L)*: the **forecast score**, the second-highest daylight hourly 10 m wind inside the spot's
  direction range, averaged over IFS (`ecmwf_ifs025`), AIFS and GFS, from the run issued *L* days ahead.
  The second-highest hour, not the maximum, roughly matches the 2-hour ground-truth rule.
- Hourly pairs (*f_h*, *o_h*) = forecast and observed 10-minute-mean wind in daylight hour *h*.

### 5.2 Round-1 methods (Findings 1-4)

| Analysis | Exact method | Script |
|---|---|---|
| Model accuracy (F1) | Bias = mean(*f − o*), MAE = mean\|*f − o*\| over daylight hours per model × lead × station, also conditional on *o ≥ 12 kn*. Pearson *r*. | `analyse.py` |
| Speed correction (F1) | **Univariate OLS** *o = a·f + b* on hourly pairs, one per model × lead × spot. Fitted on the chronologically first 50% of days, evaluated on the last 50% (single split, no tuning). Scored on exact-category accuracy, ±1 category, and hits/false alarms for kitable+. No uncertainty estimate. | `analyse.py` |
| Scaling factor by direction (F2, F3) | Ratio of sums Σ*o* / Σ*f* over hours with multi-model *f ≥ 8 kn*, binned by forecast direction (10° or 30°). 95% CI by **day-block bootstrap** (resampling whole days, percentile interval). | `confound.py`, `dirratio.py` |
| Pattern tests (F2) | **L2-penalised logistic regression** (ridge, fixed λ = 1, not tuned; Newton-Raphson; intercept unpenalised; predictors z-scored with training-fold mean/SD). Baseline model: logit P(*Y¹⁸*=1) = β₀ + β₁·*x(L)*. Each candidate feature *z* tested as a **second covariate**: β₀ + β₁·*x* + β₂·*z*, so every effect is estimated *conditional on the forecast*, not as a bivariate regression of *Y* on *z*. Then **all 13 long-range features jointly** (and all 18 including day-of weather). Separately for *Y¹⁸* and *Y²²*, *L* = 3, 5, 7. | `patterns.py` |
| Out-of-sample evaluation (F2) | **Leave-one-month-out cross-validation** (each calendar month held out in turn; standardisation and fit on the other months only). | `patterns.py` |
| Scoring (F2) | **Brier score** BS = mean(*p − y*)². **Brier skill score** BSS = 1 − BS/BS_clim, where climatology is the leave-one-month-out base rate. | `patterns.py` |
| Significance (F2) | Paired per-day loss difference Δ_d = (*p*_model − *y*)² − (*p*_baseline − *y*)². 95% CI for mean Δ by **ISO-week block bootstrap** (1,000 resamples, percentile). A feature counts only if the CI excludes 0. **No multiple-comparison correction** was applied across the ~20 features × 2 targets × 3 leads. | `patterns.py` |
| Conditional tables (F2) | Empirical P(*Y¹⁸*), P(*Y²²*) within forecast bands (10-14, 14-18, 18+ kn), split at the feature's median. Descriptive only, no test. | `tables.py` |
| Confounding checks (F2) | Ratio Σ*o*/Σ*f* stratified by 45° direction sector for rain/dry, stability class and time of day: a stratified (Mantel-Haenszel-style) comparison, no model. | `confound.py` |
| Exposure (F3) | Ray-casting on the OSM `natural=coastline` polygon: land length within 5 km upwind for each whole-degree bearing, 500 m setback allowance, sensitivity to station position ±500 m. | `exposure.py`, `snap.py` |
| Lydd proxy (F4) | Pearson *r* on hourly pairs; ratio of sums by 30° Lydd direction bin (Lydd ≥ 8 kn). | `lydd_vs_stations.py` |
| Tide phase (F2) | Least-squares fit of low-water time residuals to M2 period + a semi-monthly (springs-neaps) sinusoid, fitted to 2 weeks of modelled low waters (RMS 0.56 h; springs index vs low-water height *r* = −0.92). | `patterns.py` |

### 5.3 Limitations of round 1

Be honest about what these tests can and can't show:

1. **Linear and additive only.** Every feature enters linearly on the logit scale. There are no
   interaction terms (e.g. trend × direction, season × direction), no splines, and direction is
   handled only by binning or dummies. A pattern that only works in some directions, or only
   above some speed, could be missed.
2. **Binary targets only.** Collapsing five ordinal categories into two yes/no targets throws away information.
3. **Fixed regularisation.** λ = 1 wasn't chosen by cross-validation. With 2 predictors this barely
   matters; with 18 jointly it does.
4. **Small sample.** 242 days, of which ~75 were kitable+ and ~49 great+. At 10-20 events per
   parameter, the joint 18-feature model was over-parameterised for great+.
5. **No multiple-testing control.** With about 120 feature × target × lead comparisons, a
   handful of nominal "wins" would be expected by chance. As it happens, none appeared.
6. **One station.** Camber only, and each spot was analysed separately. Nothing shares strength
   across stations.
7. **"Day-of" weather features used observed values** (an oracle upper bound), not forecasts.

### 5.4 Round-2 methods

Scripts: `scripts/analysis/r2_data.py` (dataset), `r2_models.py` (sections `ladder addone combos ml bayes h2 h5 h6`),
`r2_replicate.py` (year replication). They run in the separate environment `.venv/`
(numpy, pandas, scipy, statsmodels, scikit-learn, LightGBM, SHAP, mord, PyMC, Bambi, ArviZ, nutpie/numba,
scoringrules; exact versions in `requirements-analysis.txt`). Outputs go to `logs/analysis/round2/*.json` (not in git).

**Data.** One row per spot-day per lead (*L* = 1, 3, 5) for Camber, Greatstone and Minnis/Sheerness,
Feb 2025 to Nov 2026 (the start is set by AIFS, which is needed for the 3-model score). At *L* = 3:
1,701 spot-days (Camber 458, Greatstone 601, Minnis 642), of which 307 were kitable+ and 156 great+.
Ground truth and the forecast score are as in §5.1. A day needs ≥ 75% of daylight hours from the station.
Camber's switched-off periods and dead-sensor days are missing data, never zeros. Continuous features were
winsorised at the 0.5/99.5 percentiles. Littlehampton and Lydd are **not** used: Littlehampton has
no local extra forecast variables, and Lydd needs a per-beach calibration first.

**New forecast features** (all available in advance, IFS at the same lead): **geostrophic wind** from a
plane fitted to MSLP at three points around the eastern Channel (51.7N 0.6E, 50.9N 2.3E, 50.4N 0.0E;
ρ = 1.25 kg m⁻³, *f* at 51°N), daylight mean; **100 m / 10 m wind ratio**; **12 h MSLP tendency** and daylight
minimum MSLP (H7 as defined); forecast daylight rain; forecast stability = SST climatology − forecast 2 m temperature.

| Model | Exact specification |
|---|---|
| **M0 climatology** | Per-spot category frequencies from the training months |
| **Raw threshold rule** | Category = highest threshold the unscaled multi-model score clears (probability 1) |
| **M1** | Ordinal cumulative-logit (all-threshold, `mord.LogisticAT`, L2 α = 1) on spot dummies + spot × score |
| **M2 direction-aware** | M1 + spot × score × {sin θ, cos θ, sin 2θ, cos 2θ} and spot × the same harmonics (θ = forecast direction); α tuned in an inner loop |
| **M3 GAM-type** | M2 + per-spot cubic regression spline of the score (truncated-power basis, knots 6/10/14/18 kn) + annual harmonic; ridge α tuned in the inner loop (a single penalty, not REML) |
| **M4 EMOS** | Left-censored-at-0 normal: μ = M2 design, log σ = spot + score (+ candidate features); maximum likelihood with a small L2 penalty; category probabilities from the predictive CDF; CRPS by the closed form (`scoringrules.crps_cnormal`) |
| **Add-one tests** | Each feature added to M2 in two forms: (a) linear; (b) **nonlinear + conditional**: cubic spline of the feature + feature × score + feature × spot, with α tuned in the inner loop. Plus all forecastable features jointly. 117 tests, BH-FDR |
| **Elastic net with pairwise interactions** | M2 design + all 22 continuous features + **all 231 pairwise products** (240 terms); cumulative binary logistics P(Y ≥ k) for k = 1..4 (monotonicity enforced); C and l1-ratio tuned by nested CV on kitable+ Brier. **Stability selection**: 200 fits on random halves of the ISO weeks, selection frequency per term |
| **LightGBM** | Cumulative binaries P(Y ≥ k), 300 trees, learning rate 0.03, **monotone increasing in the forecast score**, num_leaves {4, 8} × min_child {20, 60} tuned by nested CV. **SHAP** main and interaction values from a full-data fit |
| **Hierarchical Bayesian ordinal** (Bambi/PyMC, cumulative logit) | Spot-specific scaling and direction as **fixed** effects (well identified with 450-640 days per spot); 16 standardised hypothesis features as pooled effects with **spot random slopes** (partial pooling) for 8 of them; Normal(0, 1) priors on fixed effects, HalfNormal(0.5) on group SDs; a third model adds 23 pre-specified interactions. NUTS, 4 × 1000 draws after 1000 tuning, target_accept 0.95; r-hat ≤ 1.004, bulk ESS ≥ 1,500, 2 divergences. Compared by PSIS-LOO |
| **Conjunction scan** | 21 binary flags (rising/falling 3 kn, persistent ≥ 12 kn, spell, spike, models agree/disagree, front, wet, stable/unstable, summer/winter, springs/neaps, strong gradient, gusty, long duration, jumpy runs, high shear). On days with score ≥ 8 kn, every single flag, pair and triple with n ≥ 20 is tested against the **out-of-fold residual** of the baseline (station − EMOS mean, in kn; and kitable+ outcome − M2 probability). OLS with week-clustered SEs; interaction contrast A + B + A∧B for pairs and triples; BH-FDR within and across orders |
| **Combination validation** | (1) **Nested**: inside each outer fold, scan the training months and add the 5 best conjunctions to M2, then score the held-out month. (2) **Year replication**: effect estimated separately in 2025 and 2026. (3) **Strict**: discover on 2025 only (FDR q < 0.1), confirm on 2026 (one-sided in the discovered direction, BH across the discovered set) |
| **H2 event verification** | Event = IFS in-range score ≥ 15/18/20 kn at *L* = 4-7. Hit = kitable+ at the spot on the day, within ±1, or within ±2 days. Reference = the same window rate on all days. Week-block bootstrap CI |
| **H5 nowcast** | Hourly, day-ahead (*L* = 1) forecasts: mean of UKMO 2 km, ICON-D2, DMI and KNMI HARMONIE; AROME HD (Aug 2026 onwards) and IFS separately. Morning error = mean(station − forecast) 03-07 UTC; afternoon error = daylight hours from 09 UTC. OLS of afternoon on morning error + spot (week-clustered SEs); LOMO-CV MAE of the afternoon forecast with vs without the morning correction |
| **H6 scale test** | EMOS with model spread and/or run-to-run SD in **log σ** (and in μ); CRPS paired comparison |

**Evaluation for every comparison:** leave-one-month-out outer CV (21 months, all spots of a month held out
together); scores RPS (5 categories), Brier for kitable+ and great+, CRPS; per-row loss differences vs the
reference with an ISO-week block-bootstrap 95% CI (2,000 resamples) and a Diebold-Mariano-type p-value
(daily mean difference, Newey-West HAC, lag 7).

**Not included:** rolling-origin evaluation, reliability diagrams, permutation tests, a
Brant test of proportional odds, cyclic/tensor-product GAM smooths with REML, Littlehampton and calibrated
Lydd days in the hierarchical model, and leave-one-*month*-out LOO for the Bayesian models (PSIS-LOO is
leave-one-day-out, so it's optimistic with autocorrelated days).

## 6. Findings


### Finding 1: forecast vs station accuracy

*Data:* every archived model forecast 1-7 days ahead vs station history, daylight hours.
Camber 237 usable days, Greatstone and Sheerness about 116 days each (a shorter history than Finding 5).
*Methods:* MAE, bias, simple linear regression with a split in time.

- **Best day-ahead models (MAE):** Camber: AROME HD 3.0 kn, ICON-EU 3.25, ICON-D2 3.3.
  Greatstone: DMI HARMONIE 2.3, UKMO 2 km 2.6. Minnis/Sheerness: UKMO global 2.5, DMI HARMONIE 2.7, AROME HD 2.7.
- **Models under-forecast the windy hours.** When the station showed 12 kn or more, the day-ahead
  forecast was too low by: Camber IFS −6.8 kn, AIFS −6.3, ICON-EU −4.4, AROME HD −2.5 (AROME FR +0.3);
  Greatstone DMI −1.9; Minnis UKMO global −2.3.
- **Error grows with lead time**, e.g. IFS at Greatstone 3.0 kn MAE at 1 day out, 4.5 kn at 7 days out.
- **A linear correction helps at Camber** (tested on the held-out second half). For example,
  ICON-D2 exact category 59% → 72%, kitable days caught 13 → 25 of 38, and still no false alarms.
- **The same correction made Greatstone and Minnis worse.** With about 2 months to fit on, it
  pulled high forecasts towards the average. It needs a longer history to fit.
- ⚠️ Uses the earlier, wrong Camber direction range.

### Finding 2: Camber, do patterns beat simple scaling? Mostly no

*Data:* 242 labelled Camber days (dead-sensor days removed): 130 not kitable, 37 foilable,
26 kitable, 31 great, 18 awesome. Correct direction range.
*Forecast score:* the second-windiest daylight hour inside Camber's directions, averaged over IFS, AIFS and GFS.
*Methods:* logistic regression, leave-one-month-out cross-validation, Brier skill vs
climatology, week-block bootstrap. Each feature was added to the scaled-forecast baseline one at a time,
then all together.

**Scaling does most of the work.** Across SE to W, the station reads a steady 1.5-1.65x the 10 m
forecast (150-180° 1.65x, 180-240° 1.57x, 240-270° 1.47x), the same at 1, 3 and 5 days out.

Skill of the scaled forecast alone (Brier skill vs climatology):

| Days out | Kitable+ | Great+ |
|---|---|---|
| 3 | 0.67 | 0.59 |
| 5 | 0.54 | 0.39 |
| 7 | 0.31 | 0.18 |

What a forecast score has meant in practice (% of days that turned out kitable+ / great+):

| Forecast score | 3 days out | 5 days out | 7 days out |
|---|---|---|---|
| 10-14 kn | 60% / 26% | 66% / 38% | 53% / 32% |
| 14-18 kn | 94% / 79% | 82% / 61% | 67% / 48% |
| 18-22 kn | 89% / 78% | 83% / 83% | 100% / 67% |

**Nothing else added skill that held up on unseen data.** Every bootstrap confidence interval
for the improvement included zero. The individual results are in the [hypothesis tracker](#7-hypothesis-tracker).

### Finding 3: where each station is sheltered by land

*Methods:* coastline ray-casting, plus station ÷ forecast speed ratio in 10° bins.

**Every station reads about 1.5x the forecast with the wind off the sea, and 0.6-0.8x with land upwind.**
The model's 10 m wind at a coastal grid point is a blend of land and sea.

| Station | Map: no land upwind | Data: reads 1.3x+ forecast |
|---|---|---|
| Camber (53) | 105-240° (to 255° at the east end) | 145-260° |
| Greatstone (2353) | 60-167° | 60-170° |
| Sheerness (5866) | 300-85° | 290-100° |

At 20-50°, Greatstone has the Dymchurch-Hythe coast 6-15 km upwind and reads only 0.85-1.1x.
At due north the wind crosses Romney Marsh and it reads about 0.7x. This, together with the rider's
experience, set Greatstone's range to 20-165°.

### Finding 4: Lydd airport can stand in for the beach stations

*Methods:* Pearson correlation of hourly wind, speed ratio by Lydd's wind direction (Lydd 8 kn or more).

- Hourly correlation with Lydd: **Camber 0.88, Greatstone 0.82**, Sheerness 0.61 (50 km away, too far to use).
- In each spot's own directions, the beach reads about **1.1-1.4x Lydd**:

| Lydd direction | 000 | 030 | 060 | 090 | 120 | 150 | 180 | 210 | 240 | 270 | 300 | 330 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Camber ÷ Lydd | 0.58 | 0.77 | 0.71 | 0.62 | 0.78 | 1.07 | 1.23 | 1.17 | 1.14 | 0.98 | 0.61 | 0.59 |
| Greatstone ÷ Lydd | 0.71 | 1.06 | 1.03 | 1.20 | 1.29 | 1.41 | 1.03 | 0.68 | 0.67 | 0.70 | 0.63 | 0.62 |

With a direction-based factor, Lydd can give about 2 years of labelled days per spot across the
forecast-archive era, instead of a few months. That directly attacks the limit found in Finding 2.

### Finding 5: round 2, multivariate, nonlinear, interaction and hierarchical models

*Data:* 1,701 spot-days at 3 days out (Camber, Greatstone, Minnis/Sheerness, Feb 2025 to Nov 2026),
seven times round 1. *Methods:* §5.4. "Skill" is relative to climatology unless stated. A gain of
"+x% vs M2" means RPS reduced by x% relative to direction-aware scaling.

#### 5a. Baselines: how much do scaling and direction give?

| Model | RPSS 1 day | RPSS 3 days | RPSS 5 days | BSS kitable+ (3 d) | BSS great+ (3 d) |
|---|---|---|---|---|---|
| Raw threshold rule (unscaled) | −0.01 | −0.01 | −0.07 | −0.14 | −0.11 |
| M1 scaled per spot | 0.56 | 0.51 | 0.40 | 0.52 | 0.46 |
| **M2 direction-aware scaling** | **0.60** | **0.55** | **0.41** | 0.57 | 0.50 |
| M3 GAM-type (splines + season) | 0.61 | 0.55 | 0.41 | 0.58 | 0.52 |
| M4 EMOS (censored normal) | 0.57 | 0.52 | 0.39 | 0.52 | 0.47 |

- The **raw threshold rule is no better than climatology**: the unscaled score under-calls the stations, and a
  deterministic call gets no credit for "nearly".
- **Direction-aware scaling beats plain scaling** at every lead (3 days: ΔRPS −0.0044, CI [−0.0063, −0.0024],
  p < 0.001; 5 days: p = 0.03). Most of the gain is at **Greatstone** (RPSS 0.30 → 0.39), where N/NNE winds
  cross land (Finding 3). Camber 0.64 → 0.66; Minnis unchanged at 0.55.
- Station/forecast ratio (forecast ≥ 8 kn): Camber 1.51, Minnis 1.38, Greatstone 1.23. Greatstone also tracks
  the forecast least well (r = 0.66 vs 0.90 at Camber).

#### 5b. One feature at a time, but nonlinear and conditional (117 tests, FDR)

Each feature added to M2, both linearly and as spline + × forecast level + × spot:

| Feature | Gain vs M2 (3 days) | q (FDR) | Verdict |
|---|---|---|---|
| **Score in any direction** (wind just outside the spot's range) | +5.5% linear, +6.5% nonlinear | 0.003 / 0.002 | 🟢 Significant at 1, 3 and 5 days. The hard direction cut-off throws information away (direction forecast error). |
| **Geostrophic wind** (new) | +3.8% / +4.8% | 0.025 / 0.015 | 🟢 Significant at 1 and 3 days |
| All forecastable features jointly (linear) | +4.2% | 0.016 | 🟢 |
| Forecast rain | +2.0% / +2.5% | 0.20 | 🟡 p ≈ 0.03-0.04 |
| Persistence, spell, trend, model spread, run jumpiness, fronts/lows, stability, gust factor, 100 m ratio, season, tides, duration | −0.9% to +1.0% | ≥ 0.3 | No gain *on their own* |

#### 5c. Everything at once, with interactions

| Model | Gain vs M2 (3 days) | 95% CI of ΔRPS | p |
|---|---|---|---|
| **Elastic net, 240 terms (all pairwise interactions)** | **+5.7%** | [−0.0055, −0.0008] | 0.006 |
| LightGBM (monotone in score) | +4.8% | [−0.0055, +0.0001] | 0.034 |

Both improve kitable+ (Brier p = 0.014 and 0.011) but **not great+** (p > 0.6): there are too few great+ days to learn extra structure.

**Terms the elastic net keeps in ≥ 80% of 200 half-samples** (sign from the full fit):
spell × trend (+, 100%), geostrophic wind × easterly component (+, 99%), persistence × forecast level (95%),
persistence × season (persistence counts more in summer, 93%), **forecast level × instability (+, 89%)**,
pressure tendency × 100 m ratio (84%), any-direction × direction (82-84%). Main effects kept: persistence,
any-direction, geostrophic wind, spell, trend, rain.
**SHAP** (LightGBM) ranks the same things after the forecast score: any-direction, direction, spell, rain,
geostrophic wind, gust factor, persistence. Its top interactions are score × direction and score × spot
(the scaling), then rain × shear, score × geostrophic, and trend × model spread.

**Hierarchical Bayesian ordinal model** (log-odds per SD, 94% interval, P(effect > 0); spot-specific scaling as fixed effects):

| Effect | Main-effects model | With interactions | By spot |
|---|---|---|---|
| **Geostrophic wind** | +0.70 [+0.26, +1.08], P = 0.99 | +0.89; **× easterly +1.05 [+0.75, +1.35]**; × southerly-vs-northerly −0.79 | All three positive (P ≈ 1) |
| **Forecast rain** | +0.31 [+0.03, +0.59], P = 0.98 | +0.32 [+0.15, +0.49], P = 1.00 | All three positive |
| **Persistence across runs (H1)** | +0.47 [−0.05, +0.94], P = 0.96 | +0.65 [+0.14, +1.15], P = 0.99; × winter −0.27 (P = 0.96 for "stronger in summer") | Camber/Minnis P ≥ 0.99, Greatstone 0.92 |
| Run trend (H3) | +0.17, P = 0.92 | **× spell +0.19 [+0.04, +0.34], P = 0.99** | Similar at all spots |
| **Instability × forecast level** | — | +0.23 [+0.02, +0.44], P = 0.98; × spring season +0.37 | Strongest at Greatstone |
| **Model spread × forecast level (H6)** | spread alone −0.05 | **−0.17 [−0.32, −0.01], P = 0.98**: high forecasts with disagreement come in lower | — |
| Pressure fall (H7) | −0.01 pooled | — | **Opposite by spot:** Camber +0.23 (P = 0.95), Greatstone −0.31 (P = 0.99) |
| Spell | +0.12 | — | Minnis/Greatstone positive, Camber not |
| Season | Summer higher (−0.41 on the winter harmonic, P = 0.99) | | |
| Tides, gust factor, min MSLP, 100 m ratio | All intervals span 0 | | |

PSIS-LOO: main effects beat the baseline by **70 ± 16 ELPD**; adding the interactions gains a further **20 ± 12**.
Caution: persistence, trend, run jumpiness and score all come from the same runs, so their individual
coefficients are correlated. Read them together, not one by one.

#### 5d. Combinations: "does more than one thing have to happen at once?"

Scan of 251 single flags, pairs and triples against the baseline's out-of-fold error (days with score ≥ 8 kn):
22 had p < 0.05 for the kn error (12.5 expected by chance) and 51 for the kitable+ error. 2 and 23
respectively survived FDR q < 0.1. But:

- **Blind combination search doesn't generalise.** Picking the 5 best combinations inside each training
  fold and adding them to the model made held-out predictions slightly *worse* (−1.2% at 3 days, p = 0.10).
- **Strict test** (discover on 2025, confirm on 2026): 20 combinations discovered → **3 confirmed**:

| Combination | Lead | 2025 | 2026 (confirmation) | More than the sum of its parts? |
|---|---|---|---|---|
| **Models disagree (SD ≥ 3 kn) + stable air (air ≥ 3 °C warmer than sea)** → comes in **below** | 3 d | −26 pts P(kitable+) | −30 pts (q < 0.001) | **Yes**: each alone ≈ 0 (−1 to −3 pts); interaction −18 pts, p = 0.007 |
| **Windy spell (both neighbours ≥ 10 kn) + summer** → **above** | 3 d | +12 pts | +14 pts (q = 0.005) | Mostly additive (+1.7 kn; interaction p = 0.12) |
| **Rising ≥ 3 kn over 72 h + winter** → **above** | 5 d | +33 pts | +21 pts (q = 0.08) | **Yes**: rising in summer −4 pts; in winter +24 pts / **+3.0 kn**; interaction p = 0.007 |

  Failed confirmation: every tide combination, persistence + strong gradient, rising + spell, and spell + neaps.
- These replicated in both years but weren't discovered by the strict 2025 scan: **falling ≥ 3 kn → below**
  (−19 pts; 2025 −14, 2026 −26), and at 5 days models disagree + front → −3.3 kn.

#### 5e. Hypotheses that needed their own test design

- **H2 long-range escalation** (event verification): IFS in-range score ≥ 20 kn at 4-7 days out → kitable+
  within ±2 days **92-100%** (n = 12-17 per lead; 7 days: 94%, CI [80, 100]). A random 5-day window has 45%.
  Same day only: 65-92%. A lower bar of ≥ 15 kn still gives 83-95% within ±2 days (n ≈ 100 per lead), but only
  49% on the exact day at 7 days out. The window matters.
- **H5 live nowcast** (1,793 spot-days): afternoon error = 0.59 × morning error (CI 0.50-0.67, r = 0.63).
  When the station runs ≥ 2 kn above the day-ahead hi-res forecast between 03:00 and 07:00 UTC, **88%** of afternoons
  are also above (vs 51%); on windy days (forecast ≥ 10 kn) it's 91% vs 44%. Correcting the afternoon forecast by the morning error cuts held-out MAE from
  **2.30 to 1.81 kn (−21%)**; for AROME HD (Aug-Nov 2026) 2.36 to 1.87. Caveat: tested against the *day-ahead* run;
  a same-morning run already contains part of this information.
- **H6 model disagreement → uncertainty** (EMOS): spread in log σ has a positive coefficient and
  improves CRPS at every lead (1/3/5 days: −0.9/−1.0/−1.5%, p ≤ 0.003); with run-to-run SD too, −2.6/−1.8/−1.8% (p ≤ 0.001).
  High-spread days are harder (RPS 0.087 vs 0.045 at 3 days). Disagreement mostly widens the range; it only
  lowers the expected wind at high forecast speeds (5c).

## 7. Hypothesis tracker

**Status key** (after round 2)
- ⬜ **Untested**
- 🟡 **Hint / conditional**: credible in one analysis (e.g. Bayesian P > 0.95, or replicated in both years)
  but no out-of-sample gain on its own, or not confirmed in the strict 2025 → 2026 test
- 🟢 **Supported**: improves a proper score out-of-sample with a CI excluding 0 and FDR q < 0.1, *or*
  discovered on 2025 and confirmed on 2026, *or* (for H2/H5) a large effect in a dedicated test
- 🔴 **Not supported**: no effect in any round-2 analysis

**Round 1** = Camber only, n = 242, linear L2 logistic with forecast + feature, LOMO-CV (Finding 2).
**Round 2** = 3 spots, n = 1,701, the model suite in §5.4 (Finding 5). Feature definitions for H1-H7 are in
`settings.json` → `pattern_hypotheses`.

### The rider's field instincts (H1-H7)

| # | Hypothesis | Round 1 | Round 2 | Status |
|---|---|---|---|---|
| H1 | **Persistence:** 15 kn+ that holds across days/runs strengthens; one-day spikes don't happen | 🔴 no gain (84% vs 88%) | No gain on its own (add-one q ≥ 0.5), but in the joint Bayesian model persistence across runs is +0.47 to +0.65 log-odds/SD (P = 0.96-0.99), **stronger in summer** (P = 0.96), and kept by stability selection (100%). The spike flag never mattered. "Persistent + spell + summer" replicated loosely (2026 q = 0.10, not confirmed). | 🟡 conditional |
| H2 | **Long-range escalation:** 20 kn+ at 4-7 days → windy day within ±1-2 days | ⬜ | Event verification: **92-100% within ±2 days** vs 45% reference (n = 12-17 per lead); the ±2-day window clearly matters (exact day 65-92%) | 🟢 |
| H3 | **Run trend:** rising → comes in at/above, falling → below | 🟡 | Linear trend: no gain on its own. **Rising + winter confirmed on 2026** (+21-33 pts, +3 kn, a real interaction); rising in summer does nothing. **Trend × spell** +0.19 (P = 0.99, stability selection 100%). **Falling ≥ 3 kn → −19 pts**, replicated in both years. Trend matters less when models disagree. | 🟢 conditional (winter / within spells / falling) |
| H4 | **Models under-read** at the beach | 🟢 descriptive | Station/forecast ratio 1.51 Camber, 1.38 Minnis, 1.23 Greatstone; direction-aware scaling is the single biggest improvement | 🟢 (a scaling issue) |
| H5 | **Live nowcast:** station ≥ 2 kn above the morning run early → rest of the day above | 🟡 anecdotes | **88% vs 51%**; afternoon MAE −21% out-of-sample (n = 1,793) | 🟢 |
| H6 | **Model disagreement** makes the day harder to call | 🔴 as mean predictor | **Widens the uncertainty** (EMOS σ, CRPS p ≤ 0.003 at all leads); lowers outcomes at high forecasts (P = 0.98); **disagree + stable air → −26/−30 pts, confirmed on 2026** | 🟢 |
| H7 | **Fronts/lows** bring more wind than models show | 🔴 partial | Pooled effect zero; **opposite by spot** (Camber +, P = 0.95; Greatstone −, P = 0.99). Disagree + front → −3.3 kn at 5 days (both years, not strict-confirmed). Min MSLP: nothing. | 🟡 spot-specific |

### Other patterns

| Pattern | Round 1 | Round 2 | Status |
|---|---|---|---|
| **Geostrophic wind / Channel pressure gradient** (new) | — | Add-one +3.8-4.8% (q ≤ 0.025); Bayesian +0.70 (P = 0.99), **much stronger in easterlies** (× E +1.05) | 🟢 |
| **Wind just outside the direction range** (new) | 🔴 | Add-one +5.5-6.5% (q ≤ 0.003) at all leads | 🟢 (use soft direction weighting) |
| **Stability (sea − air temperature)** | 🔴 confounded | Not on its own, but **unstable air × forecast level** +0.23 (P = 0.98, stability selection 89%), and the confirmed disagree + stable combination | 🟢 in combination |
| **Rain (forecast)** | 🔴 (direction effect) | +2.0-2.5% (p ≈ 0.03, q = 0.2); Bayesian +0.31 at all three spots (P ≥ 0.98) | 🟡 likely |
| Spell (windy days either side) | 🔴 | **Spell + summer confirmed on 2026** (+12/+14 pts); Minnis/Greatstone positive, Camber not | 🟢 in summer |
| Season | 🟡 | Summer slightly higher (Bayesian P = 0.99); mainly works through interactions (persistence, rising, spell) | 🟡 |
| Run-to-run jumpiness | 🔴 | Widens uncertainty (EMOS σ, p ≤ 0.01); positive in Bayes but collinear with persistence | 🟡 |
| Hours ≥ 15 kn (duration) | 🔴 | Bayesian +0.19 (P = 0.99), no out-of-sample gain | 🟡 |
| Springs / neaps, tide | 🔴 | Nothing; every tide combination failed the 2026 confirmation | 🔴 |
| Gust factor | 🔴 | Nothing (SHAP ranks it mid, no gain) | 🔴 |
| 100 m / 10 m ratio (new) | — | Nothing on its own; appears only in unstable interaction terms | 🔴 / ⬜ |
| Time of day / sea breeze | 🟡 | Not retested (needs an hourly model) | 🟡 |
| Cloud (day-of) | 🔴 | Nothing | 🔴 |

### Ideas queued for testing

| Idea | Why |
|---|---|
| Probabilistic forecast built from M2 + any-direction + geostrophic + rain, with spread in σ | The combination of everything that held up |
| Morning nowcast correction in daily forecasts | H5 effect is large |
| Re-confirm the 3 combinations on a further independent year | Replication |
| Littlehampton + calibrated Lydd days in the hierarchical model | More days, more stations |
| Hourly model for sea breeze (hour × season × direction) | Not testable with daily scores |
| Measured sea temperature (lightships) | Better stability feature |

## 8. Open directions

1. **Use what held up:** calibrated category probabilities from direction-aware scaling + wind just outside
   the range + geostrophic wind (+ rain), with model spread widening the uncertainty, plus the morning nowcast
   correction; the 3 confirmed combinations as notes ("models disagree in stable air: expect less").
2. **More ground truth:** a longer station history, Lydd calibrated per beach, and Littlehampton in the
   hierarchical model.
3. **Prospective test:** score the fixed models and findings on data from after the analysis period, plus the
   items listed as not included in §5.4.

## 9. Repo layout and how to reproduce

This is the public, analysis-only part of a personal project. The data itself isn't included (about 1 GB);
the collectors below rebuild it from public sources.

| Path | What |
|---|---|
| `settings.json` | Spots, direction ranges, station IDs, categories, hypothesis definitions |
| `scripts/station_history.py` | Windguru 10-min station history, deliberately one request per hour |
| `scripts/backfill_forecasts.py` | Open-Meteo previous-runs / historical-forecast archives, incl. extra variables at the pressure-gradient points |
| `scripts/collect_forecasts.py` | Every new run of 13 models, 9 ensembles and marine data, hourly |
| `scripts/metar_history.py` | Lydd (EGMD) METAR history from the Iowa Environmental Mesonet archive |
| `scripts/dengemarsh_poll.py` | Dengemarsh weather station, every 10 minutes (no archive on the site) |
| `scripts/db_load.py` | Loads the raw files in `logs/` into `kitewind.db` (SQLite) |
| `scripts/analysis/` | Round 1 (pure Python) and round 2 (`r2_*.py`, needs the `.venv`) analyses; see its README |
| `requirements-analysis.txt` | Exact package versions for round 2 |

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-analysis.txt   # once
python3 scripts/db_load.py                                         # build kitewind.db from logs/
python3 scripts/analysis/patterns.py kitewind.db settings.json out.json   # Finding 2
python3 scripts/analysis/dirratio.py kitewind.db                   # Finding 3 (data side)
python3 scripts/analysis/lydd_vs_stations.py kitewind.db           # Finding 4
# Finding 5 (round 2): about 1.5 h on 16 cores
.venv/bin/python -I scripts/analysis/r2_data.py kitewind.db settings.json logs/analysis/round2
OMP_NUM_THREADS=1 .venv/bin/python -I scripts/analysis/r2_models.py logs/analysis/round2 ladder addone combos ml bayes h2 h5 h6
.venv/bin/python -I scripts/analysis/r2_replicate.py logs/analysis/round2
```

Notes: PyMC needs `PYTENSOR_FLAGS='mode=NUMBA,cxx='` on machines without Python headers (the script sets it).
The round-1 tide test (`patterns.py`) also uses a `tide_lows` table that isn't built by this loader.
Please keep the Windguru request pace gentle (one request per hour) if you rerun the history download.
