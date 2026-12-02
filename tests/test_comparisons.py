"""Comparisons: hospital observed vs expected, and hip vs knee odds ratios (unadjusted and age-adjusted)."""

import numpy as np
import pytest

from helpers import complication_stay, load_rows, stay
from outcomes import synthetic
from outcomes.load import load
from outcomes.metrics import build_stays, funnel, hip_vs_knee_odds, hospital_table


def test_oe_ratio_removes_a_difference_that_is_only_patient_mix(tmp_path):
    # Same within-group rates, different age mix. Reference: age 80-84 knee 2/4 = 50%, age 65-69 knee 0/2.
    # A: two 80-year-olds, one complication -> observed 50%, expected 1.0, O/E 1.0
    # B: two 80-year-olds (one complication) and two 66-year-olds -> observed 25%, expected 1.0, O/E 1.0
    stays, _ = load_rows(tmp_path, [
        complication_stay(hospital="A", dob="01/01/1940"), stay(hospital="A", dob="01/02/1940"),
        complication_stay(hospital="B", dob="01/01/1940"), stay(hospital="B", dob="01/02/1940"),
        stay(hospital="B", dob="01/01/1954"), stay(hospital="B", dob="01/02/1954"),
    ])
    rows = {r["hospital"]: r for r in hospital_table(stays)}
    assert rows["A"]["complication_rate"] == pytest.approx(0.5)
    assert rows["B"]["complication_rate"] == pytest.approx(0.25)
    for h in ("A", "B"):
        assert rows[h]["expected"] == pytest.approx(1.0)
        assert rows[h]["oe_ratio"] == pytest.approx(1.0)
        assert rows[h]["adjusted_rate"] == pytest.approx(2 / 6)


def test_oe_ratio_shows_a_difference_within_the_same_patient_mix(tmp_path):
    # Four 66-year-old knee patients; A has two complications, B none. Reference rate 50%.
    stays, _ = load_rows(tmp_path, [
        complication_stay(hospital="A", dob="01/01/1954"), complication_stay(hospital="A", dob="01/02/1954"),
        stay(hospital="B", dob="01/01/1954"), stay(hospital="B", dob="01/02/1954"),
    ])
    rows = {r["hospital"]: r for r in hospital_table(stays)}
    assert rows["A"]["oe_ratio"] == pytest.approx(2.0)
    assert rows["B"]["oe_ratio"] == pytest.approx(0.0)
    assert rows["B"]["oe_ci"][0] == 0.0


def test_hip_vs_knee_leaves_out_stays_with_both_procedures(tmp_path):
    # Hips: 2 (one infection). Knees: 2 (none). One stay with both procedures and an infection is left out.
    # 2x2 = 1, 1, 0, 2 -> zero cell -> (1.5*2.5)/(1.5*0.5) = 5.0
    stays, comps = load_rows(tmp_path, [
        complication_stay(dob="01/01/1950", tka=0, tha=1), stay(dob="02/02/1950", tka=0, tha=1),
        stay(dob="03/03/1950"), stay(dob="04/04/1950"),
        complication_stay(dob="05/05/1950", tka=1, tha=1),
    ])
    rows = {r["type"]: r for r in hip_vs_knee_odds(stays, comps)}
    anyc = rows["Any complication"]
    assert (anyc["hip"], anyc["hip_n"], anyc["knee"], anyc["knee_n"]) == (1, 2, 0, 2)
    assert anyc["odds_ratio"] == pytest.approx(5.0)
    assert rows["Infection"]["odds_ratio"] == pytest.approx(5.0)


def test_hip_vs_knee_age_adjusted(tmp_path):
    # Hips: two 80-year-olds, one complication. Knees: two 80-year-olds (one complication), two 66-year-olds (none).
    # Crude 2x2 = 1, 1, 1, 3 -> OR 3.0. Within the 80-84 group hips and knees are both 1 of 2 -> age-adjusted OR 1.0.
    stays, comps = load_rows(tmp_path, [
        complication_stay(dob="01/01/1940", tka=0, tha=1), stay(dob="01/02/1940", tka=0, tha=1),
        complication_stay(dob="01/03/1940"), stay(dob="01/04/1940"),
        stay(dob="01/01/1954"), stay(dob="01/02/1954"),
    ])
    anyc = {r["type"]: r for r in hip_vs_knee_odds(stays, comps)}["Any complication"]
    assert anyc["odds_ratio"] == pytest.approx(3.0)
    assert anyc["age_adjusted_odds_ratio"] == pytest.approx(1.0)


def test_funnel_centre_line_and_exact_limits(tmp_path):
    # 20 knee surgeries, 2 with a complication -> centre rate 10%.
    rows = ([complication_stay(dob=f"01/{d:02d}/1950") for d in (1, 2)]
            + [stay(dob=f"02/{d:02d}/1950") for d in range(1, 19)])
    stays, _ = load_rows(tmp_path, rows)
    f = funnel(stays)
    assert f["rate"] == pytest.approx(0.1)
    assert f["n"][0] == 10          # a fifth of the smallest hospital, but at least 10
    # Binomial(10, 0.1): the 97.5% quantile is 3 (P(X <= 2) = 0.930, P(X <= 3) = 0.987)
    assert f["high_95"][0] == pytest.approx(3 / 10)
    assert f["low_95"][0] == 0.0
    # Limits narrow as volume grows
    assert f["high_95"][-1] < f["high_95"][0]
    assert f["high_99.8"][0] >= f["high_95"][0]


def test_funnel_grid_reaches_down_to_the_smallest_hospital(tmp_path):
    # A: 6 knee surgeries, 2 with a complication (33%); B: 54 with none -> centre rate 2/60.
    # The page judges A against the limits at its own 6 surgeries. The grid used to start at 10, so A
    # was judged by the narrower limit for 10 and wrongly shown above the 99.8% limit.
    rows = ([complication_stay(hospital="A", dob=f"01/{d:02d}/1950") for d in (1, 2)]
            + [stay(hospital="A", dob=f"02/{d:02d}/1950") for d in range(1, 5)]
            + [stay(hospital="B", dob=f"{m:02d}/{d:02d}/1951") for m in (1, 2) for d in range(1, 28)])
    stays, _ = load_rows(tmp_path, rows)
    f = funnel(stays)
    assert f["n"][0] == 6
    # Binomial(6, 1/30): P(X <= 1) = 0.985, P(X <= 2) = 0.9993, so the 99.9% quantile is 2 -> limit 2/6.
    # Binomial(10, 1/30)'s is 3 -> 3/10 = 30%, below A's 33%: the old, wrong "above the limit".
    assert f["high_99.8"][0] == pytest.approx(2 / 6)
    assert not 2 / 6 > f["high_99.8"][0]   # the page's test for "above": A is within its own limit


@pytest.mark.slow
def test_oe_interval_coverage_across_synthetic_datasets(tmp_path):
    """End to end: across 30 generated datasets, the O/E interval should contain each hospital's
    true relative risk (set in the generator) at least 95% of the time. It's conservative
    (wider than nominal) because each hospital is part of its own reference group."""
    from outcomes.synthetic import HOSPITALS
    mean_risk = sum(share * risk for share, risk in HOSPITALS.values())
    truth = {h: risk / mean_risk for h, (_, risk) in HOSPITALS.items()}
    hits = []
    for seed in range(1000, 1030):
        path = tmp_path / f"s{seed}.csv"
        synthetic.generate(seed=seed).to_csv(path, index=False)
        stays, _ = build_stays(load(path))
        for row in hospital_table(stays):
            low, high = row["oe_ci"]
            hits.append(low <= truth[row["hospital"]] <= high)
    assert np.mean(hits) >= 0.95
