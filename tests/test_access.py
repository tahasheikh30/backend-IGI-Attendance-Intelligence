"""
What a signed-in user may see: the scope lists a role produces and the rule that decides who may open which
department. These are pure rules on CurrentUser, so no test here needs a database.
"""
import pytest

from app.domain.access import CurrentUser, DepartmentGrant
from app.domain.roles import Role
from app.exceptions import AppError


def mgr(*pairs):
    return CurrentUser(1, "m", "M", Role.MANAGER, departments=tuple(DepartmentGrant(c, d) for c, d in pairs))


def hod(*companies):
    return CurrentUser(2, "h", "H", Role.HOD, companies=tuple(companies))


ADMIN = CurrentUser(3, "a", "A", Role.ADMIN)


class TestScopes:
    manager = mgr(("A", "x"), ("", "y"))
    head = hod("A", "B")

    def test_a_manager_is_scoped_by_department_pairs_only(self):
        assert self.manager.dept_scope() == [("A", "x"), ("", "y")]
        assert self.manager.company_scope() is None

    def test_an_hod_is_scoped_by_company_only(self):
        assert self.head.company_scope() == ["A", "B"]
        assert self.head.dept_scope() is None

    def test_an_admin_is_not_scoped(self):
        assert ADMIN.dept_scope() is None and ADMIN.company_scope() is None

    def test_a_manager_without_grants_gets_an_empty_scope_not_none(self):
        assert mgr().dept_scope() == []

    def test_an_hod_without_grants_gets_an_empty_scope_not_none(self):
        assert hod().company_scope() == []

    def test_the_scope_list_is_a_copy(self):
        scope = self.head.company_scope()
        scope.append("C")
        assert self.head.companies == ("A", "B")

    def test_exactly_one_scope_applies_to_each_role(self):
        for u in (self.manager, self.head, ADMIN):
            applied = [s for s in (u.dept_scope(), u.company_scope()) if s is not None]
            assert len(applied) == (0 if u.is_admin else 1)

    def test_a_user_cannot_be_changed_after_it_is_built(self):
        with pytest.raises(AttributeError):
            self.manager.role = Role.ADMIN


class TestNarrowCompanyScope:
    def test_an_hod_is_narrowed_to_a_company_they_hold(self):
        assert hod("A", "B").narrow_company_scope("B") == ["B"]

    def test_without_a_company_the_whole_scope_is_kept(self):
        assert hod("A", "B").narrow_company_scope(None) == ["A", "B"]
        assert hod("A", "B").narrow_company_scope("") == ["A", "B"]

    def test_a_company_they_do_not_hold_is_refused(self):
        with pytest.raises(AppError) as e:
            hod("A").narrow_company_scope("B")
        assert (e.value.status_code, e.value.detail) == (403, "You don't have access to that company.")

    def test_an_hod_without_grants_cannot_widen_it(self):
        with pytest.raises(AppError):
            hod().narrow_company_scope("A")

    def test_other_roles_are_unaffected(self):
        assert ADMIN.narrow_company_scope("anything") is None
        assert mgr(("A", "x")).narrow_company_scope("anything") is None


class TestDepartmentAccess:
    def check(self, user, dept, company):
        try:
            user.assert_department_access(dept, company)
            return None
        except AppError as e:
            return e

    def test_an_admin_may_open_anything(self):
        assert self.check(ADMIN, "Finance", "IGI General") is None
        assert self.check(ADMIN, "Whatever", None) is None
        assert self.check(ADMIN, "", "") is None

    def test_a_manager_may_open_exactly_the_pairs_granted(self):
        assert self.check(mgr(("IGI General", "Finance")), "Finance", "IGI General") is None

    def test_a_manager_may_not_open_the_same_department_name_in_another_company(self):
        e = self.check(mgr(("IGI General", "Finance")), "Finance", "IGI Life")
        assert (e.status_code, e.detail) == (403, "You don't have access to this department.")

    def test_a_manager_may_not_open_another_department_in_a_granted_company(self):
        assert self.check(mgr(("IGI General", "Finance")), "IT", "IGI General").status_code == 403

    def test_a_manager_who_leaves_the_company_out_matches_only_a_grant_with_no_company(self):
        assert self.check(mgr(("", "Ops")), "Ops", None) is None
        assert self.check(mgr(("", "Ops")), "Ops", "") is None
        assert self.check(mgr(("IGI General", "Ops")), "Ops", None).status_code == 403

    def test_a_manager_with_no_grants_may_open_nothing(self):
        assert self.check(mgr(), "Finance", "IGI General").status_code == 403

    def test_a_manager_with_several_grants_may_open_each(self):
        m = mgr(("A", "x"), ("B", "y"))
        assert self.check(m, "x", "A") is None and self.check(m, "y", "B") is None
        assert self.check(m, "x", "B").status_code == 403

    def test_department_names_are_compared_exactly(self):
        m = mgr(("A", "Finance"))
        assert self.check(m, "finance", "A").status_code == 403
        assert self.check(m, "Finance ", "A").status_code == 403

    def test_an_hod_may_open_any_department_of_a_granted_company(self):
        assert self.check(hod("IGI Life"), "Anything", "IGI Life") is None

    def test_an_hod_may_not_open_another_company(self):
        e = self.check(hod("IGI Life"), "Finance", "IGI General")
        assert (e.status_code, e.detail) == (403, "You don't have access to that company.")

    def test_an_hod_with_one_company_may_leave_the_company_out(self):
        assert self.check(hod("IGI Life"), "Finance", None) is None

    def test_an_hod_is_not_let_in_to_a_record_that_has_a_blank_company(self):
        """"" means a real record with no company (not "unspecified"), which no company grant covers."""
        assert self.check(hod("IGI Life"), "Finance", "").status_code == 403

    def test_effective_company_fills_in_the_single_company_only_when_none_was_given(self):
        assert hod("IGI Life").effective_company(None) == "IGI Life"
        assert hod("IGI Life").effective_company("X") == "X"
        assert hod("A", "B").effective_company(None) is None
        assert hod().effective_company(None) is None
        assert mgr(("A", "x")).effective_company(None) is None

    def test_an_hod_with_two_companies_must_say_which(self):
        e = self.check(hod("A", "B"), "Finance", None)
        assert (e.status_code, e.detail) == (400, "Please specify a company - you have access to more than one.")

    def test_an_hod_with_two_companies_may_open_either_when_named(self):
        h = hod("A", "B")
        assert self.check(h, "x", "A") is None and self.check(h, "x", "B") is None
        assert self.check(h, "x", "C").status_code == 403

    def test_an_hod_with_no_grants_may_open_nothing(self):
        assert self.check(hod(), "x", "A").status_code == 403
        assert self.check(hod(), "x", None).status_code == 400

    def test_company_names_are_compared_exactly(self):
        assert self.check(hod("IGI Life"), "x", "igi life").status_code == 403
