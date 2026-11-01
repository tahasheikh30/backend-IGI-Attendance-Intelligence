"""
The numbers behind every dashboard page and PDF report.

One ``AnalyticsService`` method per page. Each resolves the date window, applies the
caller's access scope, loads data through repositories, and shapes the JSON the frontend
reads. Calculations live in ``app.domain`` and SQL in ``app.repositories``.
"""

from collections.abc import Sequence

from app.core.cache import ResultCache
from app.domain.access import CurrentUser
from app.domain.scoring import AnomalyScorer
from app.domain.stats import Cohort, EmployeeStats, WeeklyHours, totals_by_department
from app.domain.trends import AttendanceTrends
from app.domain.window import TimeWindow, WindowResolver
from app.exceptions import BadRequestError, NotFoundError
from app.repositories.filters import EmployeeScope
from app.repositories.unit_of_work import UnitOfWork, UnitOfWorkFactory
from app.services.data_version import DataVersion

CHRONIC_LATE_PCT = 60
ANALYTICS_MIN_SCHEDULED_DAYS = 10  # a rate over fewer days is too noisy to rank anyone by
ANALYTICS_TOP_N = 5
DEPARTMENT_COMPARISON_LIMIT = 6


class AnalyticsService:
    def __init__(
        self,
        uow_factory: UnitOfWorkFactory,
        windows: WindowResolver,
        scorer: AnomalyScorer,
        cache: ResultCache | None = None,
        data_version: DataVersion | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._windows = windows
        self._scorer = scorer
        # Without a cache every call recomputes (what the unit tests of the maths want).
        self._cache = cache
        self._data_version = data_version

    # -- shared steps -----------------------------------------------------------------------

    def resolve_window(self, days: int | None, period: str | None) -> TimeWindow:
        try:
            return self._windows.resolve(days, period)
        except ValueError as exc:
            raise BadRequestError(str(exc)) from None

    def _cached(self, key: tuple, compute):
        """Answers are shared between users, so the key must hold everything the answer depends on:
        the data version, the window and the access scope. Access is checked BEFORE calling this."""
        if self._cache is None or self._data_version is None:
            return compute()
        return self._cache.get_or_compute((self._data_version.current(), *key), compute)

    def _scored_stats(
        self, window: TimeWindow, scope: EmployeeScope, uow: UnitOfWork | None = None
    ) -> list[EmployeeStats]:
        """Scored stats for ``scope``, worst first. Read-only: the list is shared between requests."""

        def compute() -> list[EmployeeStats]:
            if uow is not None:
                return self._scorer.score(uow.attendance.employee_stats(window.start, window.end, scope))
            with self._uow_factory() as own:
                return self._scorer.score(own.attendance.employee_stats(window.start, window.end, scope))

        return self._cached(("scored", window, scope), compute)

    def _peer_stats(self, uow: UnitOfWork, employee: dict, window: TimeWindow) -> list[EmployeeStats]:
        """Scores for the employee's own department IN THEIR OWN COMPANY: the population the
        department page ranks them against (department names repeat across companies)."""
        if employee["company"]:
            scope = EmployeeScope.of(dept=employee["dept"], company=employee["company"])
        else:
            scope = EmployeeScope.of(dept_scope=[("", employee["dept"])])
        return self._scored_stats(window, scope, uow)

    @staticmethod
    def _weekly_hours(uow: UnitOfWork, emp_no: str, window: TimeWindow) -> list[WeeklyHours]:
        """Fixed 7-day chunks from the period's start inside a pay period, ISO weeks otherwise."""
        return uow.attendance.weekly_hours(
            emp_no, window.start, window.end, period_anchor=window.start if window.period else None
        )

    # -- overview ---------------------------------------------------------------------------

    def overview(self, user: CurrentUser, days: int, period: str | None, company: str | None) -> dict:
        """
        Admins may filter by ``company``. Managers are always scoped to exactly their granted
        departments and ``company`` is ignored. HODs are scoped to their companies; a
        ``company`` narrows that to one of their own.
        """
        window = self.resolve_window(days, period)
        dept_scope = user.dept_scope()
        company_scope = user.narrow_company_scope(company)
        unrestricted = dept_scope is None and company_scope is None
        scope = EmployeeScope.of(
            company=company if unrestricted else None, dept_scope=dept_scope, company_scope=company_scope
        )

        employees = self._scored_stats(window, scope)

        cohort = Cohort(employees)
        departments = [
            {
                "dept": d.dept,
                "employees": d.employees,
                "latePct": d.pct(d.late),
                "earlyPct": d.pct(d.early),
                "anomalyPct": d.pct(d.missing),
                "avgOtHrs": round(d.ot_hours / d.employees, 1),
            }
            for d in totals_by_department(employees)
        ]
        departments.sort(key=lambda d: -d["latePct"])

        kpis = {
            "totalEmployees": len(cohort),
            "avgLatePct": cohort.mean("latePct"),
            "chronicLate": cohort.count(lambda e: e["latePct"] >= CHRONIC_LATE_PCT),
            "avgOtHours": cohort.mean("otHours"),
            "totalMissing": cohort.total("missing"),
            "flagged": cohort.count_true("flagged"),
            "punctual": cohort.count_true("punctual"),
            "totalEarly": cohort.total("early"),
            "shortShiftTotal": cohort.total("shortShift"),
            "lateWithOtTotal": cohort.total("lateWithOt"),
        }
        # Every flagged and every punctual employee, not a top-N slice: these are the lists HR
        # acts on, and the frontend tables scroll. `employees` is already worst first.
        return {
            "kpis": kpis,
            "departments": departments,
            "flaggedEmployees": [e for e in employees if e["flagged"]],
            "topPunctual": sorted((e for e in employees if e["punctual"]), key=lambda e: -e["scheduled"]),
            **window.to_payload(),
            "company": company,
        }

    # -- department -------------------------------------------------------------------------

    def department_employees(
        self, user: CurrentUser, dept: str, days: int, period: str | None, company: str | None
    ) -> tuple[str | None, TimeWindow, list[EmployeeStats]]:
        """The scored employees of one department, after checking the user may open it.
        Returns ``(effective_company, window, employees)``; 404 when there is no data."""
        company = user.effective_company(company)
        user.assert_department_access(dept, company)
        window = self.resolve_window(days, period)
        employees = self._scored_stats(window, EmployeeScope.of(dept=dept, company=company))
        if not employees:
            raise NotFoundError(f"No data for department '{dept}' in this window")
        return company, window, employees

    def department_detail(
        self, user: CurrentUser, dept: str, days: int, period: str | None, company: str | None
    ) -> dict:
        company, window, employees = self.department_employees(user, dept, days, period, company)
        cohort = Cohort(employees)
        kpis = {
            "employees": len(cohort),
            "avgLatePct": cohort.mean("latePct"),
            "avgEarlyPct": cohort.mean("earlyPct"),
            "avgOtHours": cohort.mean("otHours"),
            "totalMissing": cohort.total("missing"),
            "flagged": cohort.count_true("flagged"),
            "punctual": cohort.count_true("punctual"),
            "shortShiftTotal": cohort.total("shortShift"),
            "lateWithOtTotal": cohort.total("lateWithOt"),
        }
        return {"dept": dept, "company": company, "kpis": kpis, "employees": employees, **window.to_payload()}

    # -- one employee -----------------------------------------------------------------------

    def _load_employee(self, uow: UnitOfWork, user: CurrentUser, emp_no: str, window: TimeWindow):
        """The employee row, their day log and their peer-group stats, after the access check.
        Access is judged on the employee's OWN department and company, never on anything the
        caller passed in, so a manager cannot open someone outside their grants by editing a URL."""
        employee = uow.employees.get(emp_no)
        if not employee:
            raise NotFoundError("Employee not found")
        user.assert_department_access(employee["dept"], employee["company"] or "")
        daily = uow.attendance.daily_rows(emp_no, window.start, window.end)
        peers = self._peer_stats(uow, employee, window)
        mine = next((e for e in peers if e["empNo"] == emp_no), None)
        return employee, daily, mine

    def employee_detail(self, user: CurrentUser, emp_no: str, days: int, period: str | None) -> dict:
        window = self.resolve_window(days, period)
        with self._uow_factory() as uow:
            employee, daily, stats = self._load_employee(uow, user, emp_no, window)
            weekly_hours = self._weekly_hours(uow, emp_no, window)
        return {
            "empNo": emp_no,
            "name": employee["name"],
            "dept": employee["dept"],
            "grade": employee["grade"],
            "status": employee["status"],
            "stats": stats,
            "days": [dict(d) for d in daily],
            "weeklyHours": weekly_hours,
            **window.to_payload(),
        }

    def employee_report_data(
        self, user: CurrentUser, emp_no: str, days: int, period: str | None
    ) -> tuple[dict, EmployeeStats, list[dict], TimeWindow, list[dict]]:
        """Everything the employee PDF is built from: ``(employee, stats, daily rows, window, weekly hours)``."""
        window = self.resolve_window(days, period)
        with self._uow_factory() as uow:
            employee, daily, stats = self._load_employee(uow, user, emp_no, window)
            if not stats:
                raise NotFoundError("No attendance data for this employee in this window")
            weekly_hours = self._weekly_hours(uow, emp_no, window)
        return dict(employee), stats, [dict(d) for d in daily], window, weekly_hours

    # -- analytics page ---------------------------------------------------------------------

    def analytics(
        self, user: CurrentUser, days: int, period: str | None, dept: str | None, company: str | None
    ) -> dict:
        window = self.resolve_window(days, period)

        # Managers: scoped to their grants. Asking for one department (drilling into one of their
        # own) is validated and narrows to just that. HODs: scoped to their companies, narrowed by
        # `company`. Admins: the plain dept/company filters.
        dept_scope: Sequence[tuple[str, str]] | None = user.dept_scope()
        if dept_scope is not None and dept:
            user.assert_department_access(dept, company)
            dept_scope = [(company or "", dept)]
        company_scope = user.narrow_company_scope(company)
        scope = EmployeeScope.of(dept, company, dept_scope, company_scope)

        return self._cached(
            ("analytics", window, scope, company), lambda: self._build_analytics(window, scope, company)
        )

    def _build_analytics(self, window: TimeWindow, scope: EmployeeScope, company: str | None) -> dict:
        with self._uow_factory() as uow:
            # Two scans of the attendance table in total, however many charts the page shows:
            # per-day totals (charts) and per-employee totals (rankings).
            day_rows = uow.attendance.daily_summary(window.start, window.end, scope)
            employees = uow.attendance.employee_stats(window.start, window.end, scope)

        trends = AttendanceTrends(day_rows)

        departments = sorted(totals_by_department(employees), key=lambda d: -d.employees)
        department_comparison = [
            {
                "dept": d.dept,
                "Late %": d.pct(d.late),
                "Early leave %": d.pct(d.early),
                "Late hours %": d.pct(d.ot_days),
                "Anomaly %": d.pct(d.missing),
            }
            for d in departments[:DEPARTMENT_COMPARISON_LIMIT]
        ]

        eligible = [e for e in employees if e["scheduled"] >= ANALYTICS_MIN_SCHEDULED_DAYS]
        return {
            **window.to_payload(),
            "company": company,
            "weeklyTrend": trends.weekly(period_anchor=window.start if window.period else None),
            "dayOfWeek": trends.day_of_week(),
            "lateDistribution": trends.late_distribution(),
            "dailyHeatmap": trends.daily_heatmap(),
            "deptComparison": department_comparison,
            "mostPunctual": sorted(eligible, key=lambda e: (e["latePct"], e["missing"]))[:ANALYTICS_TOP_N],
            "needsAttention": sorted(eligible, key=lambda e: (-e["latePct"], -e["missing"]))[:ANALYTICS_TOP_N],
        }
