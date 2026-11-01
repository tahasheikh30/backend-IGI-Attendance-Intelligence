"""
The company attendance policy, as AttendanceClassifier applies it to one row of the export: the 09:15 grace period, the
17:30 end of day, the early bird flexibility, overtime, and the remark words that make a day a rest day,
holiday, leave or missing punch. Everything here is pure logic: no spreadsheet and no database.
"""
import datetime

import pytest

from app.domain.attendance import AttendanceClassifier, AttendanceCode, AttendancePolicy, to_minutes
from app.services.ingest import clean_text

POLICY = AttendancePolicy()
CLASSIFIER = AttendanceClassifier(POLICY)
_t2min = to_minutes
_late_cutoff = POLICY.late_cutoff
_early_cutoff = POLICY.early_cutoff
_is_standard_shift = POLICY.is_standard_shift
_clean_text = clean_text
_classify = CLASSIFIER.classify


def T(h, m=0, s=0):
    return datetime.time(h, m, s)


def classify(tin=None, tout=None, *, start=T(9), end=T(17, 30), shift="DAY", remarks=""):
    return _classify(shift, start, end, tin, tout, remarks)


class TestConstants:
    def test_the_policy_times(self):
        assert POLICY.late_grace_time == T(9, 15)
        assert POLICY.official_end_time == T(17, 30)
        assert POLICY.early_bird_time == T(9, 10)
        assert POLICY.early_bird_flex_leave_time == T(17, 15)

    def test_the_standard_shift_ranges(self):
        assert POLICY.standard_start_range == (T(6), T(11))
        assert POLICY.standard_end_range == (T(14), T(21))


class TestMinutes:
    def test_hours_minutes_and_seconds_become_fractional_minutes(self):
        assert _t2min(T(9, 15)) == 555
        assert _t2min(T(9, 15, 30)) == 555.5
        assert _t2min(T(0, 0)) == 0
        assert _t2min(T(23, 59)) == 1439

    @pytest.mark.parametrize("not_a_time", [None, "09:15", 915, datetime.datetime(2026, 8, 20, 9, 15), 9.25])
    def test_anything_that_is_not_a_time_is_no_punch(self, not_a_time):
        assert _t2min(not_a_time) is None


class TestCutoffs:
    def test_a_day_shift_is_judged_against_the_grace_time_when_it_starts_earlier(self):
        assert _late_cutoff(T(9)) == T(9, 15)
        assert _late_cutoff(T(8)) == T(9, 15)
        assert _late_cutoff(T(6)) == T(9, 15)

    def test_a_day_shift_that_starts_after_the_grace_time_keeps_its_own_start(self):
        assert _late_cutoff(T(10)) == T(10)
        assert _late_cutoff(T(11)) == T(11)

    def test_a_shift_outside_the_day_shift_range_keeps_its_own_start(self):
        assert _late_cutoff(T(5, 59)) == T(5, 59)
        assert _late_cutoff(T(11, 1)) == T(11, 1)
        assert _late_cutoff(T(14)) == T(14)
        assert _late_cutoff(T(0)) == T(0)

    def test_no_shift_start_means_the_grace_time(self):
        assert _late_cutoff(None) == T(9, 15)

    def test_a_day_shift_end_is_capped_at_half_past_five(self):
        assert _early_cutoff(T(17, 30), False) == T(17, 30)
        assert _early_cutoff(T(18, 30), False) == T(17, 30)
        assert _early_cutoff(T(16), False) == T(16)
        assert _early_cutoff(T(14), False) == T(14)
        assert _early_cutoff(T(21), False) == T(17, 30)

    def test_a_shift_end_outside_the_day_range_keeps_its_own_end(self):
        assert _early_cutoff(T(13, 59), False) == T(13, 59)
        assert _early_cutoff(T(21, 1), False) == T(21, 1)
        assert _early_cutoff(T(22), False) == T(22)
        assert _early_cutoff(T(8), False) == T(8)

    def test_no_shift_end_means_half_past_five(self):
        assert _early_cutoff(None, False) == T(17, 30)

    def test_an_early_bird_may_leave_at_a_quarter_past_five(self):
        assert _early_cutoff(T(17, 30), True) == T(17, 15)
        assert _early_cutoff(None, True) == T(17, 15)

    @pytest.mark.parametrize("start, standard", [
        (None, True), (T(6), True), (T(9), True), (T(11), True),
        (T(5, 59), False), (T(11, 1), False), (T(14), False), (T(0), False), (T(22), False),
    ])
    def test_which_start_times_count_as_a_standard_day_shift(self, start, standard):
        assert _is_standard_shift(start) is standard


class TestLateness:
    @pytest.mark.parametrize("tin, late", [
        (T(8, 0), 0), (T(9, 0), 0), (T(9, 14), 0),
        (T(9, 15), 0),               # the grace time itself is on time
        (T(9, 16), 1), (T(9, 20), 5), (T(9, 45), 30), (T(10, 0), 45), (T(12, 0), 165),
    ])
    def test_late_minutes_are_counted_past_the_grace_time_not_past_the_shift_start(self, tin, late):
        code, late_min, _, _ = classify(tin, T(17, 30))
        assert late_min == late
        assert code == ("L" if late else "P")

    def test_seconds_are_rounded_to_the_nearest_minute(self):
        assert classify(T(9, 15, 20), T(17, 30))[1] == 0       # 20 seconds past: not late
        assert classify(T(9, 15, 40), T(17, 30))[1] == 1       # 40 seconds past: one minute late

    def test_a_later_standard_shift_keeps_its_own_start_time(self):
        assert classify(T(10, 0), T(18), start=T(10), end=T(18))[:2] == ("P", 0)
        assert classify(T(10, 5), T(18), start=T(10), end=T(18))[:2] == ("L", 5)

    def test_an_early_start_still_gets_the_grace_time(self):
        assert classify(T(9, 15), T(16), start=T(8), end=T(16), )[1] == 0
        assert classify(T(9, 16), T(16), start=T(8), end=T(16))[1] == 1

    def test_no_shift_start_is_judged_against_the_grace_time(self):
        assert classify(T(9, 20), T(17, 30), start=None)[1] == 5

    def test_an_evening_shift_is_judged_against_its_own_start(self):
        assert classify(T(14, 0), T(22), start=T(14), end=T(22))[:2] == ("P", 0)
        assert classify(T(14, 10), T(22), start=T(14), end=T(22))[:2] == ("L", 10)

    def test_a_shift_that_starts_before_the_day_shift_range_is_judged_against_its_own_start(self):
        code, late, _, _ = classify(T(5, 10), T(14), start=T(5), end=T(14))
        assert (code, late) == ("L", 10)

    def test_a_midnight_shift_is_late_from_its_own_start_and_is_never_an_early_bird(self):
        code, late, early, ot = classify(T(0, 1), T(8), start=T(0), end=T(8))
        assert (code, late, early, ot) == ("L", 1, 0, 0)

    def test_a_missing_clock_in_is_not_late(self):
        assert classify(None, T(17, 30)) == ("P", 0, 0, 0)

    def test_a_clock_in_that_is_not_a_time_is_not_late(self):
        assert classify("09:45", T(17, 30)) == ("P", 0, 0, 0)


class TestEarlyLeave:
    @pytest.mark.parametrize("tout, early", [
        (T(17, 30), 0), (T(17, 31), 0), (T(19, 0), 0),
        (T(17, 29), 1), (T(17, 0), 30), (T(16, 30), 60), (T(13, 0), 270),
    ])
    def test_early_minutes_are_counted_before_half_past_five(self, tout, early):
        # a clock in just after the early bird time, so the normal 17:30 applies
        code, _, early_min, _ = classify(T(9, 12), tout)
        assert early_min == early
        assert code == ("E" if early else "P")

    def test_a_day_shift_ending_before_half_past_five_is_judged_against_its_own_end(self):
        assert classify(T(9, 12), T(16, 0), start=T(9), end=T(16))[:3] == ("P", 0, 0)
        assert classify(T(9, 12), T(15, 50), start=T(9), end=T(16))[:3] == ("E", 0, 10)

    def test_a_shift_end_outside_the_day_range_is_judged_against_its_own_end(self):
        assert classify(T(9, 12), T(12, 50), start=T(9), end=T(13))[:3] == ("E", 0, 10)
        assert classify(T(14, 0), T(21, 30), start=T(14), end=T(22))[:3] == ("E", 0, 30)

    def test_no_shift_end_is_judged_against_half_past_five(self):
        assert classify(T(9, 12), T(17, 0), end=None)[2] == 30

    def test_a_midnight_clock_out_is_treated_as_no_punch(self):
        assert classify(T(9, 0), T(0, 0)) == ("P", 0, 0, 0)

    def test_a_missing_clock_out_is_not_an_early_leave(self):
        assert classify(T(9, 0), None) == ("P", 0, 0, 0)

    def test_a_late_arrival_that_also_leaves_early_is_coded_late_but_keeps_its_early_minutes(self):
        assert classify(T(9, 30), T(16, 30)) == ("L", 15, 60, 0)

    def test_leaving_early_without_being_late_is_coded_e(self):
        assert classify(T(9, 12), T(17, 0)) == ("E", 0, 30, 0)


class TestEarlyBird:
    def test_arriving_by_ten_past_nine_allows_leaving_from_a_quarter_past_five(self):
        assert classify(T(9, 10), T(17, 15)) == ("P", 0, 0, 0)
        assert classify(T(9, 5), T(17, 20)) == ("P", 0, 0, 0)
        assert classify(T(8, 30), T(17, 15)) == ("P", 0, 0, 0)

    def test_but_not_before_a_quarter_past_five(self):
        assert classify(T(9, 10), T(17, 14)) == ("E", 0, 1, 0)
        assert classify(T(9, 5), T(17, 0)) == ("E", 0, 15, 0)

    def test_one_minute_after_ten_past_nine_the_flexibility_is_gone(self):
        assert classify(T(9, 11), T(17, 15)) == ("E", 0, 15, 0)

    def test_the_flexibility_never_changes_whether_someone_is_late(self):
        assert classify(T(9, 10), T(17, 30))[1] == 0
        assert classify(T(9, 16), T(17, 15))[1] == 1

    def test_a_midnight_shift_employee_is_not_an_early_bird(self):
        # 00:01 is numerically before 09:10 but this person is on a different shift altogether
        _, _, early, _ = classify(T(0, 1), T(8, 0), start=T(0), end=T(8))
        assert early == 0
        # and an evening shift clocking in at 01:00 for a 14:00 start would not get the 17:15 rule either
        assert classify(T(1, 0), T(21, 30), start=T(14), end=T(22))[2] == 30


class TestOvertime:
    @pytest.mark.parametrize("tout, ot", [
        (T(17, 30), 0), (T(17, 45), 0), (T(18, 0), 0),    # up to and including half an hour is not overtime
        (T(18, 1), 31), (T(18, 30), 60), (T(20, 0), 150), (T(23, 30), 360),
    ])
    def test_overtime_starts_after_thirty_minutes_past_the_shift_end(self, tout, ot):
        assert classify(T(9, 0), tout)[3] == ot

    def test_overtime_is_measured_against_the_shifts_own_end_not_half_past_five(self):
        assert classify(T(9, 0), T(17, 0), end=T(16))[3] == 60
        assert classify(T(9, 0), T(16, 30), end=T(16))[3] == 0

    def test_a_late_arrival_can_still_stay_into_overtime(self):
        assert classify(T(10, 0), T(19, 0)) == ("L", 45, 0, 90)

    def test_no_shift_end_means_no_overtime(self):
        assert classify(T(9, 0), T(20, 0), end=None)[3] == 0

    def test_no_clock_out_means_no_overtime(self):
        assert classify(T(9, 0), None)[3] == 0

    def test_a_midnight_clock_out_is_not_overtime(self):
        assert classify(T(9, 0), T(0, 0))[3] == 0


class TestRemarks:
    def test_an_off_shift_is_a_rest_day(self):
        assert classify(T(9), T(17, 30), shift="OFF") == ("R", 0, 0, 0)

    def test_the_words_rest_day_make_a_rest_day(self):
        assert classify(remarks="Rest Day") == ("R", 0, 0, 0)
        assert classify(T(10), T(12), remarks="Worked on Rest Day") == ("R", 0, 0, 0)

    def test_the_word_holiday_makes_a_holiday(self):
        assert classify(remarks="Public Holiday") == ("H", 0, 0, 0)

    def test_a_holiday_that_is_also_a_missing_punch_is_a_missing_punch(self):
        assert classify(remarks="Holiday Missing Punch")[0] == "M"

    @pytest.mark.parametrize("remarks", ["Leave", "Annual Leave", "Sick Leave (approved)"])
    def test_the_word_leave_makes_a_leave_day(self, remarks):
        assert classify(remarks=remarks) == ("V", 0, 0, 0)

    @pytest.mark.parametrize("remarks", ["Missing", "Missing In Punch", "Missing Out Punch"])
    def test_the_word_missing_makes_a_missing_punch(self, remarks):
        assert classify(remarks=remarks) == ("M", 0, 0, 0)

    def test_these_days_ignore_whatever_the_clock_says(self):
        assert classify(T(10, 30), T(12, 0), remarks="Missing") == ("M", 0, 0, 0)
        assert classify(T(10, 30), T(12, 0), remarks="Leave") == ("V", 0, 0, 0)
        assert classify(T(10, 30), T(19, 0), remarks="Holiday") == ("H", 0, 0, 0)

    def test_rest_day_beats_holiday_and_leave(self):
        assert classify(shift="OFF", remarks="Holiday")[0] == "R"
        assert classify(remarks="Rest Day Leave")[0] == "R"
        assert classify(remarks="Rest Day Holiday")[0] == "R"

    def test_holiday_beats_leave_and_leave_beats_missing(self):
        assert classify(remarks="Holiday Leave")[0] == "H"
        assert classify(remarks="Leave Missing")[0] == "V"

    def test_the_words_are_matched_exactly_as_the_source_system_writes_them(self):
        assert classify(T(9), T(17, 30), remarks="holiday")[0] == "P"
        assert classify(T(9), T(17, 30), remarks="rest day")[0] == "P"
        assert classify(T(9), T(17, 30), remarks="on leave")[0] == "P"
        assert classify(T(9), T(17, 30), remarks="missing")[0] == "P"

    @pytest.mark.parametrize("remarks", [None, "", "   ", "\t"])
    def test_blank_remarks_change_nothing(self, remarks):
        assert classify(T(9), T(17, 30), remarks=remarks) == ("P", 0, 0, 0)

    def test_other_remarks_such_as_the_source_systems_own_late_flag_are_ignored(self):
        assert classify(T(9, 0), T(17, 30), remarks="Late") == ("P", 0, 0, 0)
        assert classify(T(9, 0), T(17, 30), remarks="Early Going") == ("P", 0, 0, 0)


class TestNoPunchesAtAll:
    def test_a_working_day_with_no_clock_data_and_no_remark_counts_as_on_time(self):
        assert classify(None, None) == ("P", 0, 0, 0)


class TestInvariants:
    """Properties that must hold for every combination, checked over a sweep of clock times."""

    def test_over_every_five_minutes_of_the_morning_and_evening(self):
        ins = [datetime.time(h, m) for h in range(7, 12) for m in range(0, 60, 5)]
        outs = [datetime.time(h, m) for h in range(14, 22) for m in range(0, 60, 5)]
        for tin in ins:
            for tout in outs:
                code, late, early, ot = classify(tin, tout)
                assert code in ("P", "L", "E")
                assert late >= 0 and early >= 0 and ot >= 0
                assert (code == "L") == (late > 0)                    # late always wins the code
                assert (code == "E") == (late == 0 and early > 0)
                assert (code == "P") == (late == 0 and early == 0)
                if ot:
                    assert ot > 30
                    assert _t2min(tout) - _t2min(T(17, 30)) == ot
                if late:
                    assert _t2min(tin) > _t2min(T(9, 15))
                assert not (ot and early)                             # you cannot leave early and stay late

    def test_late_minutes_never_depend_on_when_the_person_left(self):
        base = classify(T(9, 40), T(17, 30))[1]
        for tout in (T(12), T(17, 30), T(21)):
            assert classify(T(9, 40), tout)[1] == base


class TestCleanText:
    def test_trailing_and_doubled_whitespace_is_collapsed(self):
        assert _clean_text("  Finance  ") == "Finance"
        assert _clean_text("Human   Resources") == "Human Resources"
        assert _clean_text("Sales\tand\nMarketing") == "Sales and Marketing"

    def test_a_whitespace_only_cell_becomes_none(self):
        assert _clean_text("   ") is None
        assert _clean_text("") is None
        assert _clean_text("\t\n") is None

    def test_none_and_non_text_values_are_left_alone(self):
        assert _clean_text(None) is None
        assert _clean_text(1001) == 1001
        assert _clean_text(12.5) == 12.5
        d = datetime.date(2026, 8, 20)
        assert _clean_text(d) is d

    def test_two_spellings_of_the_same_department_become_one_value(self):
        assert _clean_text("IGI  General ") == _clean_text(" IGI General")

    def test_case_is_preserved(self):
        assert _clean_text("it") != _clean_text("IT")


class TestPolicyIsData:
    def test_the_classifier_applies_whatever_policy_it_is_given(self):
        lenient = AttendanceClassifier(AttendancePolicy(late_grace_time=T(10, 0)))
        args = ("DAY", T(9), T(17, 30), T(9, 45), T(17, 30), "")
        assert CLASSIFIER.classify(*args).code == AttendanceCode.LATE
        assert lenient.classify(*args).code == AttendanceCode.ON_TIME

    def test_the_overtime_threshold_is_part_of_the_policy(self):
        strict = AttendanceClassifier(AttendancePolicy(overtime_threshold_minutes=10))
        args = ("DAY", T(9), T(17, 30), T(9), T(17, 45), "")
        assert CLASSIFIER.classify(*args).ot_min == 0
        assert strict.classify(*args).ot_min == 15

    def test_a_policy_cannot_be_changed_after_it_is_built(self):
        with pytest.raises(AttributeError):
            POLICY.late_grace_time = T(10)

    def test_the_result_unpacks_like_a_tuple_and_has_names(self):
        result = CLASSIFIER.classify("DAY", T(9), T(17, 30), T(9, 30), T(17, 30), "")
        code, late, early, ot = result
        assert (code, late, early, ot) == (result.code, result.late_min, result.early_min, result.ot_min)
        assert code is AttendanceCode.LATE
