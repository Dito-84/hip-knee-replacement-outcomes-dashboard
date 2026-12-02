"""Measures for the THA/TKA outcomes dashboard.

Two corrections compared with the original Qlik version:

1. **Rates are per surgery, not per row.** A patient with two complications
   appears on two rows (the second flagged as an additional record), and the
   Qlik measures counted rows. For complication and readmission rates the
   extra rows add to both numerator and denominator, which overstates the
   rate; for rates like mortality they add only to the denominator, which
   understates it. Here rows are first collapsed to one row per index stay.
2. **"Readmissions" are complication readmissions.** The only readmission
   date in the file is the admit date for a complication, so the measure is
   labelled "30-day complication readmission", not all-cause readmission.

Exclusion-adjusted views drop stays excluded from the CMS measure, and
complications flagged as excluded due to COVID-19.

Rates are observed, not the CMS risk-standardized rate. The hospital table
adds an observed/expected ratio adjusted only for age group and procedure.
"""

import numpy as np
import pandas as pd

from .schema import COMPLICATION_TYPES
from .stats import binomial_quantile, mantel_haenszel, odds_ratio, poisson_ratio_interval, wilson_interval

AGE_BINS = [0, 65, 70, 75, 80, 85, 200]
AGE_LABELS = ["Under 65", "65–69", "70–74", "75–79", "80–84", "85+"]
LOS_LABELS = ["0", "1", "2", "3", "4", "5+"]
READMIT_BINS = [-1, 7, 14, 30, 60, 90, 10_000]
READMIT_LABELS = ["0–7", "8–14", "15–30", "31–60", "61–90", "90+"]

PROCEDURES = ["All", "THA", "TKA"]
POPULATIONS = ["all", "adjusted"]


def _key(df):
    """One key per index stay: same hospital, patient birth date and stay dates."""
    parts = [df["hospital"].astype(str)]
    for col in ("beneficiary_dob", "admission_date", "discharge_date"):
        parts.append(df[col].dt.strftime("%Y-%m-%d").fillna("?"))
    key = parts[0]
    for p in parts[1:]:
        key = key + "|" + p
    return key


def build_stays(records):
    """Collapse complication records into one row per index stay.

    Returns (stays, complications):
      stays: one row per surgery with outcome flags for both populations
      complications: one row per counted complication record
    """
    df = records.copy()
    df["stay_key"] = _key(df)

    is_comp = df["had_complication"] & df["complication"].notna() & (df["complication"] != "")
    comps = df.loc[is_comp, ["stay_key", "complication", "during_index_stay",
                             "complication_admit_date", "discharge_date", "covid_excluded"]].copy()
    comps["readmit_days"] = (comps["complication_admit_date"] - comps["discharge_date"]).dt.days
    comps.loc[comps["during_index_stay"], "readmit_days"] = np.nan
    # A readmission dated before discharge is a data error (outcomes/quality.py flags it),
    # not a readmission on day 0 or earlier, so it never counts toward the 30-day rate.
    comps.loc[comps["readmit_days"] < 0, "readmit_days"] = np.nan

    stays = df.groupby("stay_key", sort=False).agg(
        hospital=("hospital", "first"),
        admission_date=("admission_date", "first"),
        discharge_date=("discharge_date", "first"),
        beneficiary_dob=("beneficiary_dob", "first"),
        n_tha=("n_tha", "max"),
        n_tka=("n_tka", "max"),
        excluded=("excluded", "max"),
    )
    stays["has_tha"] = stays["n_tha"] > 0
    stays["has_tka"] = stays["n_tka"] > 0
    stays["year"] = stays["admission_date"].dt.year
    stays["los_days"] = (stays["discharge_date"] - stays["admission_date"]).dt.days
    age = stays["admission_date"].dt.year - stays["beneficiary_dob"].dt.year
    had_birthday = (stays["admission_date"].dt.month > stays["beneficiary_dob"].dt.month) | (
        (stays["admission_date"].dt.month == stays["beneficiary_dob"].dt.month)
        & (stays["admission_date"].dt.day >= stays["beneficiary_dob"].dt.day))
    stays["age"] = age - (~had_birthday).astype(int)
    stays["age_group"] = pd.cut(stays["age"], AGE_BINS, right=False, labels=AGE_LABELS)

    # Outcome flags, computed twice: all complications, and excluding COVID-flagged ones
    for suffix, subset in (("all", comps), ("adjusted", comps[~comps["covid_excluded"]])):
        grouped = subset.groupby("stay_key")
        stays[f"complication_{suffix}"] = stays.index.isin(subset["stay_key"])
        stays[f"death_{suffix}"] = stays.index.isin(subset.loc[subset["complication"] == "Death", "stay_key"])
        first_readmit = grouped["readmit_days"].min()
        stays[f"readmit_days_{suffix}"] = first_readmit.reindex(stays.index)

    return stays.reset_index(), comps


def filter_stays(stays, hospital="All", procedure="All", population="all"):
    s = stays
    if hospital != "All":
        s = s[s["hospital"] == hospital]
    if procedure == "THA":
        s = s[s["has_tha"]]
    elif procedure == "TKA":
        s = s[s["has_tka"]]
    if population == "adjusted":
        s = s[~s["excluded"]]
    return s


def _rate(numerator, denominator):
    return None if denominator == 0 else float(numerator) / float(denominator)


def _mean(series):
    series = series.dropna()
    return None if series.empty else float(series.mean())


def kpis(s, population):
    n = len(s)
    readmit = s[f"readmit_days_{population}"]
    return {
        "stays": n,
        "complications": int(s[f"complication_{population}"].sum()),
        "complication_rate": _rate(s[f"complication_{population}"].sum(), n),
        "readmit30": int((readmit <= 30).sum()),
        "readmit30_rate": _rate((readmit <= 30).sum(), n),
        "deaths": int(s[f"death_{population}"].sum()),
        "mortality_rate": _rate(s[f"death_{population}"].sum(), n),
        "avg_los": _mean(s["los_days"]),
        "avg_age": _mean(s["age"]),
    }


def _types_present(c):
    """Measure complication types first (CMS order), then any others in the data."""
    others = sorted(set(c["complication"].dropna()) - set(COMPLICATION_TYPES))
    return COMPLICATION_TYPES + others


def rates_by_type(s, c):
    """Share of surgeries with at least one complication of each type, with 95% CI.

    Per surgery, like every other rate: a stay with two infection records counts once.
    """
    n = len(s)
    stays_with = c.groupby("complication")["stay_key"].nunique()
    rows = []
    for t in _types_present(c):
        k = int(stays_with.get(t, 0))
        low, high = wilson_interval(k, n)
        rows.append({"type": t, "stays": k, "rate": _rate(k, n), "ci": [low, high]})
    return rows


def timing_by_type(c):
    """Complication records by type, split into during the index stay and after discharge."""
    types = _types_present(c)
    during = c[c["during_index_stay"]].groupby("complication").size()
    after = c[~c["during_index_stay"]].groupby("complication").size()
    return {"type": types,
            "during": [int(during.get(t, 0)) for t in types],
            "after": [int(after.get(t, 0)) for t in types]}


LOS_STATUS = ["No complication", "Complication during stay", "Complication after discharge only"]


def los_by_status(s, c):
    """Average length of stay for surgeries with no complication, a complication during
    the index stay, or complications only after discharge."""
    during_keys = set(c.loc[c["during_index_stay"], "stay_key"])
    any_keys = set(c["stay_key"])
    status = np.where(s["stay_key"].isin(during_keys), LOS_STATUS[1],
                      np.where(s["stay_key"].isin(any_keys), LOS_STATUS[2], LOS_STATUS[0]))
    grouped = s.groupby(status)["los_days"]
    means, counts = grouped.mean(), grouped.size()
    return {"status": LOS_STATUS,
            "stays": [int(counts.get(k, 0)) for k in LOS_STATUS],
            "avg_los": [None if k not in means else float(means[k]) for k in LOS_STATUS]}


def hip_vs_knee_odds(stays, comps, hospital="All", population="all"):
    """Odds of each complication after a hip (THA) vs a knee (TKA) replacement.

    Two estimates: unadjusted (odds_ratio), and adjusted for age group
    (mantel_haenszel, one 2x2 table per age group). Stays with both procedures
    are left out, since they belong to neither group. Ignores the procedure
    filter by design.
    """
    s = filter_stays(stays, hospital, "All", population)
    s = s[s["has_tha"] != s["has_tka"]]
    c = comps[comps["stay_key"].isin(s["stay_key"])]
    if population == "adjusted":
        c = c[~c["covid_excluded"]]
    hip = set(s.loc[s["has_tha"], "stay_key"])
    n_hip, n_knee = len(hip), len(s) - len(hip)
    rows = []
    for t in ["Any complication"] + _types_present(c):
        keys = set(c["stay_key"]) if t == "Any complication" else set(c.loc[c["complication"] == t, "stay_key"])
        a = len(keys & hip)
        k = len(keys) - a
        ratio, low, high = odds_ratio(a, n_hip - a, k, n_knee - k)
        tables = []
        for _, g in s.groupby("age_group", observed=True):
            g_hip = g["has_tha"]
            g_comp = g["stay_key"].isin(keys)
            ga, gb = int((g_hip & g_comp).sum()), int((g_hip & ~g_comp).sum())
            gc, gd = int((~g_hip & g_comp).sum()), int((~g_hip & ~g_comp).sum())
            tables.append((ga, gb, gc, gd))
        mh, mh_low, mh_high = mantel_haenszel(tables)
        rows.append({"type": t, "hip": a, "hip_n": n_hip, "knee": k, "knee_n": n_knee,
                     "odds_ratio": ratio, "ci": [low, high],
                     "age_adjusted_odds_ratio": mh, "age_adjusted_ci": [mh_low, mh_high]})
    return rows


def summarize(stays, comps, hospital="All", procedure="All", population="all"):
    """Everything the dashboard shows for one combination of filters."""
    s = filter_stays(stays, hospital, procedure, population)
    c = comps[comps["stay_key"].isin(s["stay_key"])]
    if population == "adjusted":
        c = c[~c["covid_excluded"]]
    flag = f"complication_{population}"

    by_year = s.groupby("year").agg(stays=("stay_key", "size"), complications=(flag, "sum"))
    by_age = s.groupby("age_group", observed=False).agg(stays=("stay_key", "size"), complications=(flag, "sum"))
    type_counts = c["complication"].value_counts().reindex(COMPLICATION_TYPES, fill_value=0)
    other = c.loc[~c["complication"].isin(COMPLICATION_TYPES), "complication"].value_counts()
    type_counts = pd.concat([type_counts, other]).sort_values(ascending=False)
    timing = timing_by_type(c)
    order = [timing["type"].index(t) for t in type_counts.index]
    timing = {key: [vals[i] for i in order] for key, vals in timing.items()}

    los = s["los_days"].clip(upper=5).value_counts().reindex(range(6), fill_value=0)
    readmit_days = s[f"readmit_days_{population}"].dropna()
    readmit_hist = pd.cut(readmit_days, READMIT_BINS, labels=READMIT_LABELS).value_counts().reindex(READMIT_LABELS)

    return {
        "kpis": kpis(s, population),
        "by_year": {
            "year": [int(y) for y in by_year.index],
            "stays": by_year["stays"].astype(int).tolist(),
            "complications": by_year["complications"].astype(int).tolist(),
            "complication_rate": [_rate(c_, n) for c_, n in zip(by_year["complications"], by_year["stays"])],
            "complication_ci": [list(wilson_interval(int(c_), int(n))) for c_, n in
                                zip(by_year["complications"], by_year["stays"])],
        },
        "by_type": {"type": type_counts.index.tolist(), "count": type_counts.astype(int).tolist()},
        "timing_by_type": timing,
        "rate_by_type": rates_by_type(s, c),
        "los_by_status": los_by_status(s, c),
        "hip_vs_knee": hip_vs_knee_odds(stays, comps, hospital, population),
        "los": {"days": LOS_LABELS, "stays": los.astype(int).tolist()},
        "readmit_days": {"bucket": READMIT_LABELS, "stays": readmit_hist.fillna(0).astype(int).tolist()},
        "by_age": {
            "group": AGE_LABELS,
            "stays": by_age["stays"].astype(int).tolist(),
            "complication_rate": [_rate(c_, n) for c_, n in zip(by_age["complications"], by_age["stays"])],
        },
    }


def _procedure_group(stays):
    return np.select([stays["has_tha"] & stays["has_tka"], stays["has_tha"]], ["Both", "THA"], "TKA")


def expected_complications(reference, target, population):
    """Indirect standardization by age group and procedure.

    Each stratum's complication rate in `reference` is applied to the stays in
    `target`; the sum is the number of complications `target` would have had
    at the reference rates, given its own patient mix.
    """
    flag = f"complication_{population}"

    def strata(s):
        return s["age_group"].astype(str) + "|" + pd.Series(_procedure_group(s), index=s.index)

    rates = reference.groupby(strata(reference))[flag].mean()
    return float(strata(target).map(rates).fillna(reference[flag].mean()).sum())


def hospital_table(stays, procedure="All", population="all"):
    """Side-by-side comparison of hospitals (ignores the hospital filter).

    Besides observed rates, each hospital gets an observed/expected (O/E) ratio
    adjusted for age group and procedure, against all hospitals combined.
    This is not the CMS risk-standardized rate (see docs/measure-crosswalk.md).
    """
    reference = filter_stays(stays, "All", procedure, population)
    ref_rate = _rate(reference[f"complication_{population}"].sum(), len(reference))
    rows = []
    for hospital in sorted(stays["hospital"].dropna().unique()):
        s = filter_stays(stays, hospital, procedure, population)
        k = kpis(s, population)
        low, high = wilson_interval(k["complications"], k["stays"])
        expected = expected_complications(reference, s, population) if len(s) else 0.0
        oe = _rate(k["complications"], expected)
        oe_low, oe_high = poisson_ratio_interval(k["complications"], expected)
        rows.append({"hospital": hospital, **k, "complication_ci": [low, high],
                     "expected": expected, "oe_ratio": oe, "oe_ci": [oe_low, oe_high],
                     "adjusted_rate": None if oe is None or ref_rate is None else oe * ref_rate})
    return rows


FUNNEL_LIMITS = {"95": (0.025, 0.975), "99.8": (0.001, 0.999)}


def funnel(stays, procedure="All", population="all", points=80):
    """Funnel plot of complication rate against number of surgeries.

    The centre line is the rate across all hospitals. The control limits show
    where a hospital's observed rate would fall 95% and 99.8% of the time if
    its true rate were the centre rate, given its number of surgeries. They're
    exact binomial limits, so they narrow as volume grows. A hospital outside
    the 99.8% limits is unlikely to differ by chance alone.
    """
    s = filter_stays(stays, "All", procedure, population)
    n_total = len(s)
    complications = int(s[f"complication_{population}"].sum())
    p0 = _rate(complications, n_total)
    sizes = s.groupby("hospital").size()
    smallest, largest = (int(sizes.min()), int(sizes.max())) if n_total else (0, 0)
    # From a fifth of the smallest hospital to a quarter beyond the largest, so the hospitals fill the plot.
    # Never above the smallest hospital: the page judges each hospital against the limits at its own
    # number of surgeries, and a grid starting at 10 judged a 6-surgery hospital by the narrower limits for 10.
    bottom = min(max(10, smallest // 5), max(1, smallest))
    top = max(bottom * 5, int(largest * 1.25))
    grid = sorted({round(x) for x in np.geomspace(bottom, top, points)})
    out = {"stays": n_total, "complications": complications, "rate": p0, "n": grid}
    for name, (low_q, high_q) in FUNNEL_LIMITS.items():
        if p0 is None:
            out[f"low_{name}"] = out[f"high_{name}"] = [None] * len(grid)
            continue
        out[f"low_{name}"] = [binomial_quantile(n, p0, low_q) / n for n in grid]
        out[f"high_{name}"] = [binomial_quantile(n, p0, high_q) / n for n in grid]
    return out


def build_dashboard_data(records, source_label):
    stays, comps = build_stays(records)
    hospitals = ["All"] + sorted(stays["hospital"].dropna().unique().tolist())
    views = {}
    for population in POPULATIONS:
        for procedure in PROCEDURES:
            for hospital in hospitals:
                views[f"{hospital}|{procedure}|{population}"] = summarize(stays, comps, hospital, procedure, population)
            views[f"__hospitals__|{procedure}|{population}"] = hospital_table(stays, procedure, population)
            views[f"__funnel__|{procedure}|{population}"] = funnel(stays, procedure, population)
    return {
        "source": source_label,
        "hospitals": hospitals,
        "date_range": [stays["admission_date"].min().strftime("%b %Y"),
                       stays["admission_date"].max().strftime("%b %Y")],
        "records": len(records),
        "views": views,
    }
