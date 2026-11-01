"""
How one employee-day is judged: on time, late, left early, overtime, or not scheduled.

The company policy lives in ``AttendancePolicy`` (data), and ``AttendanceClassifier``
applies it (behaviour), so a policy change is a constructor argument, not an edit
scattered through a parser.

Company attendance policy (2026)
--------------------------------
Lateness and early leave are judged against fixed company standards, not whatever the
source biometric system's own Remarks column says (that system flags "Late" one minute
past the exact shift start, with no grace period):

* ``late_grace_time`` (09:15): arriving at or before it is on time even if the shift
  starts earlier. Only arriving AFTER it is late.
* ``official_end_time`` (17:30): leaving at or after it is a full day even if the shift
  ends earlier. Leaving BEFORE it is an early departure.
* ``early_bird_time`` (09:10) / ``early_bird_flex_leave_time`` (17:15): arriving by 09:10
  earns the right to leave from 17:15 without being flagged. It only loosens the
  early-leave threshold and never affects lateness.

The 09:15 / 17:30 standards only override a row's own shift times when that shift looks
like a normal day shift (``standard_start_range`` / ``standard_end_range``). Someone on a
genuinely different shift (say 14:00 start) is judged against their own shift.

Overtime is separate from "left late": it is measured against the person's own scheduled
shift end, not the 17:30 standard, so it reflects genuinely extra hours.
"""

import datetime
from dataclasses import dataclass
from enum import StrEnum
from typing import NamedTuple


class AttendanceCode(StrEnum):
    """The single code stored for each (employee, date)."""

    ON_TIME = "P"
    LATE = "L"
    LEFT_EARLY = "E"
    MISSING_PUNCH = "M"
    ON_LEAVE = "V"
    REST_DAY = "R"
    HOLIDAY = "H"


def to_minutes(t: object) -> float | None:
    """A ``datetime.time`` as minutes since midnight (seconds as a fraction); None for anything else."""
    if isinstance(t, datetime.time):
        return t.hour * 60 + t.minute + t.second / 60
    return None


@dataclass(frozen=True)
class AttendancePolicy:
    late_grace_time: datetime.time = datetime.time(9, 15)
    official_end_time: datetime.time = datetime.time(17, 30)
    early_bird_time: datetime.time = datetime.time(9, 10)
    early_bird_flex_leave_time: datetime.time = datetime.time(17, 15)
    # Only a shift that already looks like a normal day shift gets the flat standard;
    # this guards against misjudging night or split shifts.
    standard_start_range: tuple[datetime.time, datetime.time] = (datetime.time(6, 0), datetime.time(11, 0))
    standard_end_range: tuple[datetime.time, datetime.time] = (datetime.time(14, 0), datetime.time(21, 0))
    overtime_threshold_minutes: int = 30  # past the shift end by more than this counts as overtime

    def is_standard_shift(self, shift_start: datetime.time | None) -> bool:
        return shift_start is None or (self.standard_start_range[0] <= shift_start <= self.standard_start_range[1])

    def late_cutoff(self, shift_start: datetime.time | None) -> datetime.time:
        """The latest clock-in time that still counts as on time."""
        if shift_start is None:
            return self.late_grace_time
        if self.standard_start_range[0] <= shift_start <= self.standard_start_range[1]:
            return max(shift_start, self.late_grace_time)
        return shift_start

    def early_cutoff(self, shift_end: datetime.time | None, arrived_early: bool) -> datetime.time:
        """The earliest clock-out time that does not count as leaving early."""
        if shift_end is None:
            normal = self.official_end_time
        elif self.standard_end_range[0] <= shift_end <= self.standard_end_range[1]:
            normal = min(shift_end, self.official_end_time)
        else:
            normal = shift_end
        # An early bird earns a looser threshold, but never a stricter one: a shift that
        # already ends before the flex time keeps its own end.
        if arrived_early:
            return min(self.early_bird_flex_leave_time, normal)
        return normal

    def is_early_bird(self, clock_in_minutes: float | None, shift_start: datetime.time | None) -> bool:
        # Guarded by is_standard_shift: a midnight-shift employee clocking in at 00:01 is not
        # an "early bird" for a 09:00 schedule just because 00:01 is before 09:10.
        return (
            clock_in_minutes is not None
            and clock_in_minutes <= to_minutes(self.early_bird_time)
            and self.is_standard_shift(shift_start)
        )


class Classification(NamedTuple):
    code: AttendanceCode
    late_min: int
    early_min: int
    ot_min: int


class AttendanceClassifier:
    """Turns one raw row (shift, punches, remarks) into a code plus late/early/overtime minutes."""

    def __init__(self, policy: AttendancePolicy | None = None) -> None:
        self.policy = policy or AttendancePolicy()

    @staticmethod
    def _unworked_code(shift: str | None, remarks: str) -> AttendanceCode | None:
        """The code for a day with nothing to measure (rest, holiday, leave, missing punch), by
        what the source system wrote in Remarks. Checked in this order; the first match wins."""
        if shift == "OFF" or "Rest Day" in remarks:
            return AttendanceCode.REST_DAY
        if "Holiday" in remarks and "Missing" not in remarks:
            return AttendanceCode.HOLIDAY
        if "Leave" in remarks:
            return AttendanceCode.ON_LEAVE
        if "Missing" in remarks:
            return AttendanceCode.MISSING_PUNCH
        return None

    def classify(
        self,
        shift: str | None,
        shift_start: datetime.time | None,
        shift_end: datetime.time | None,
        time_in: datetime.time | None,
        time_out: datetime.time | None,
        remarks: str | None,
    ) -> Classification:
        remarks = (remarks or "").strip()

        unworked = self._unworked_code(shift, remarks)
        if unworked is not None:
            return Classification(unworked, 0, 0, 0)

        policy = self.policy
        clock_in = to_minutes(time_in)
        clock_out = to_minutes(time_out)

        late_min = 0
        if clock_in is not None:
            late_min = max(0, round(clock_in - to_minutes(policy.late_cutoff(shift_start))))

        arrived_early = policy.is_early_bird(clock_in, shift_start)

        early_min = 0
        if clock_out is not None and clock_out > 0:
            early_min = max(0, round(to_minutes(policy.early_cutoff(shift_end, arrived_early)) - clock_out))

        ot_min = 0
        scheduled_end = to_minutes(shift_end)
        if (
            scheduled_end is not None
            and clock_out is not None
            and clock_out > 0
            and (clock_out - scheduled_end) > policy.overtime_threshold_minutes
        ):
            ot_min = round(clock_out - scheduled_end)

        # A day that is both late and early gets "late" as its primary label (the source
        # system's own convention), but early_min is stored either way so "came late AND left
        # early" stays queryable as its own pattern.
        if late_min > 0:
            code = AttendanceCode.LATE
        elif early_min > 0:
            code = AttendanceCode.LEFT_EARLY
        else:
            code = AttendanceCode.ON_TIME

        return Classification(code, late_min, early_min, ot_min)
