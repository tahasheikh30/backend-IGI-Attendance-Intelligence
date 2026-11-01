from collections.abc import Sequence

from app.domain.stats import EmployeeStats


class AnomalyScorer:
    """
    Ranks employees by how far their attendance deviates from their own group, and labels
    the ones HR should look at (``flagged``) and the ones who need no attention (``punctual``).

    The score is relative: lateness above the group's average, plus a heavy penalty for each
    missing punch and each short shift (late arrival AND early departure the same day).
    """

    FLAG_LATE_PCT = 50
    FLAG_MISSING_DAYS = 4
    FLAG_SHORT_SHIFTS = 3

    MISSING_WEIGHT = 10
    SHORT_SHIFT_WEIGHT = 5
    # Habitual lateness (more than this many late days) also counts how late, not only how often.
    HABITUAL_LATE_DAYS = 5
    AVG_LATE_MINUTES_DIVISOR = 10

    # A real sample behind the "punctual" badge, so one lucky week does not earn it.
    PUNCTUAL_MIN_SCHEDULED_DAYS = 5

    def score(self, employees: Sequence[EmployeeStats]) -> list[EmployeeStats]:
        """Adds ``anomalyScore``, ``flagged`` and ``punctual`` to each employee (in place) and
        returns them ordered worst first."""
        if not employees:
            return list(employees)

        average_late_pct = sum(e["latePct"] for e in employees) / len(employees)
        for e in employees:
            score = (e["latePct"] - average_late_pct) + e["missing"] * self.MISSING_WEIGHT
            score += e["shortShift"] * self.SHORT_SHIFT_WEIGHT
            if e["late"] > self.HABITUAL_LATE_DAYS:
                score += e["avgLateMin"] / self.AVG_LATE_MINUTES_DIVISOR
            e["anomalyScore"] = round(score, 1)
            e["flagged"] = (
                e["latePct"] >= self.FLAG_LATE_PCT
                or e["missing"] >= self.FLAG_MISSING_DAYS
                or e["shortShift"] >= self.FLAG_SHORT_SHIFTS
            )
            # Never late and no missing punches. late == 0 already implies no short shift,
            # since a short shift requires a late arrival.
            e["punctual"] = (
                e["scheduled"] >= self.PUNCTUAL_MIN_SCHEDULED_DAYS and e["late"] == 0 and e["missing"] == 0
            )
        return sorted(employees, key=lambda e: -e["anomalyScore"])
