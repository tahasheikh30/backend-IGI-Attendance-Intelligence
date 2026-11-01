"""Ranking employees against their own group and labelling who is flagged and who is punctual."""
import datetime

import pytest

from app.domain.scoring import AnomalyScorer
from app.repositories.attendance import AttendanceRepository
from app.repositories.filters import EmployeeScope
from tests.conftest import FROZEN_TODAY

TODAY = datetime.date.fromisoformat(FROZEN_TODAY)


def iso(offset):
    return (TODAY - datetime.timedelta(days=offset)).isoformat()


def by_emp(rows):
    return {r["empNo"]: r for r in rows}


def score(employees):
    return AnomalyScorer().score(employees)


@pytest.fixture
def employee_rows(storage):
    def load(start, end):
        with storage.connection() as conn:
            return AttendanceRepository(conn).employee_stats(start, end, EmployeeScope())
    return load


def emp(**kw):
    base = {"empNo": "x", "latePct": 0.0, "late": 0, "missing": 0, "shortShift": 0, "avgLateMin": 0.0, "scheduled": 10}
    base.update(kw)
    return base


class TestScoreAnomalies:
    def test_an_empty_list_comes_back_empty(self):
        assert score([]) == []

    def test_the_score_is_the_gap_to_the_group_average_plus_penalties(self):
        a = emp(empNo="a", latePct=60.0, late=6, avgLateMin=30.0)
        b = emp(empNo="b", latePct=0.0)
        out = score([b, a])
        assert [e["empNo"] for e in out] == ["a", "b"]
        assert by_emp(out)["a"]["anomalyScore"] == 33.0       # (60 - 30) + avgLateMin/10 because late > 5
        assert by_emp(out)["b"]["anomalyScore"] == -30.0

    def test_missing_punches_cost_ten_points_each_and_short_shifts_five(self):
        (e,) = score([emp(missing=2, shortShift=3)])
        assert e["anomalyScore"] == 35.0

    def test_the_average_late_minutes_only_count_after_more_than_five_late_days(self):
        (five,) = score([emp(late=5, avgLateMin=50.0)])
        (six,) = score([emp(late=6, avgLateMin=50.0)])
        assert five["anomalyScore"] == 0.0 and six["anomalyScore"] == 5.0

    def test_the_score_is_rounded_to_one_decimal(self):
        (e,) = score([emp(late=6, avgLateMin=12.34)])
        assert e["anomalyScore"] == 1.2

    def test_the_worst_score_comes_first(self):
        out = score([emp(empNo="ok"), emp(empNo="bad", missing=3), emp(empNo="worse", missing=5)])
        assert [e["empNo"] for e in out] == ["worse", "bad", "ok"]

    @pytest.mark.parametrize("pct, flagged", [(49.9, False), (50.0, True), (100.0, True)])
    def test_flagged_at_half_of_scheduled_days_late(self, pct, flagged):
        assert score([emp(latePct=pct)])[0]["flagged"] is flagged

    @pytest.mark.parametrize("missing, flagged", [(0, False), (3, False), (4, True), (9, True)])
    def test_flagged_at_four_missing_punches(self, missing, flagged):
        assert score([emp(missing=missing)])[0]["flagged"] is flagged

    @pytest.mark.parametrize("short, flagged", [(0, False), (2, False), (3, True), (8, True)])
    def test_flagged_at_three_short_shifts(self, short, flagged):
        assert score([emp(shortShift=short)])[0]["flagged"] is flagged

    @pytest.mark.parametrize("kw, punctual", [
        ({"scheduled": 5}, True),
        ({"scheduled": 4}, False),                    # too few days to earn the badge
        ({"scheduled": 30}, True),
        ({"scheduled": 10, "late": 1, "latePct": 10.0}, False),
        ({"scheduled": 10, "missing": 1}, False),
        ({"scheduled": 0}, False),
    ])
    def test_punctual_needs_five_scheduled_days_no_late_and_no_missing_punches(self, kw, punctual):
        assert score([emp(**kw)])[0]["punctual"] is punctual

    def test_a_person_cannot_be_both_flagged_and_punctual(self, dataset, employee_rows):
        rows = score(employee_rows(iso(10), iso(1)))
        for r in rows:
            assert not (r["flagged"] and r["punctual"])

    def test_the_seeded_company_is_classified_as_expected(self, dataset, employee_rows):
        rows = by_emp(score(employee_rows(iso(10), iso(1))))
        assert {k for k, r in rows.items() if r["flagged"]} == {"G1", "L1"}
        assert {k for k, r in rows.items() if r["punctual"]} == {"G2", "L2", "N1"}

    def test_the_dicts_are_scored_in_place_with_three_new_keys(self):
        e = emp()
        score([e])
        assert {"anomalyScore", "flagged", "punctual"} <= set(e)


class TestScorerTuning:
    def test_the_thresholds_are_the_documented_ones(self):
        s = AnomalyScorer()
        assert (s.FLAG_LATE_PCT, s.FLAG_MISSING_DAYS, s.FLAG_SHORT_SHIFTS) == (50, 4, 3)
        assert (s.MISSING_WEIGHT, s.SHORT_SHIFT_WEIGHT, s.PUNCTUAL_MIN_SCHEDULED_DAYS) == (10, 5, 5)

    def test_a_subclass_can_change_a_threshold_without_touching_the_algorithm(self):
        class Strict(AnomalyScorer):
            FLAG_MISSING_DAYS = 1
        assert Strict().score([emp(missing=1)])[0]["flagged"] is True
        assert AnomalyScorer().score([emp(missing=1)])[0]["flagged"] is False
