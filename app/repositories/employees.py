from collections.abc import Sequence

from app.core.database import Connection
from app.repositories.filters import EmployeeScope


class EmployeeRepository:
    def __init__(self, conn: Connection) -> None:
        self._conn = conn

    def get(self, emp_no: str) -> dict | None:
        return self._conn.query_one("SELECT * FROM employees WHERE emp_no = %s", (emp_no,))

    def search(self, text: str, scope: EmployeeScope, limit: int = 15) -> list[dict]:
        """Employees whose name or number contains ``text`` (case-insensitive), within ``scope``."""
        if scope.matches_nothing:
            return []
        like = f"%{text}%"
        clause, params = scope.clause(alias="")
        return self._conn.query(
            f"SELECT emp_no, name, dept, company FROM employees "  # nosec B608 -- scope.clause() builds fixed fragments with %s placeholders; limit is int()-coerced
            f"WHERE (name ILIKE %s OR emp_no ILIKE %s) {clause} ORDER BY name LIMIT {int(limit)}",
            [like, like, *params],
        )

    def company_headcounts(self, companies: Sequence[str] | None = None) -> list[dict]:
        """``{company, employees}`` per company: every named company, or just ``companies`` if given."""
        if companies is None:
            return self._conn.query(
                "SELECT company, COUNT(*) AS employees FROM employees "
                "WHERE company IS NOT NULL AND company != '' GROUP BY company ORDER BY company"
            )
        if not companies:
            return []
        placeholders = ",".join(["%s"] * len(companies))
        return self._conn.query(
            f"SELECT company, COUNT(*) AS employees FROM employees "  # nosec B608 -- only %s placeholders are interpolated; values are bound parameters
            f"WHERE company IN ({placeholders}) GROUP BY company ORDER BY company",
            list(companies),
        )

    def department_headcounts(self, company: str | None = None) -> list[dict]:
        """``{dept, employees}`` per department name, pooled across companies unless one is given."""
        if company:
            return self._conn.query(
                "SELECT dept, COUNT(*) AS employees FROM employees "
                "WHERE company = %s GROUP BY dept ORDER BY dept",
                (company,),
            )
        return self._conn.query("SELECT dept, COUNT(*) AS employees FROM employees GROUP BY dept ORDER BY dept")

    def company_department_headcounts(self, companies: Sequence[str] | None = None) -> list[dict]:
        """
        ``{company, dept, employees}`` grouped by company AND department together, because the
        same department name can exist in several companies and must not be merged.
        """
        if companies is None:
            return self._conn.query(
                "SELECT company, dept, COUNT(*) AS employees FROM employees "
                "GROUP BY company, dept ORDER BY company, dept"
            )
        if not companies:
            return []
        placeholders = ",".join(["%s"] * len(companies))
        return self._conn.query(
            f"SELECT company, dept, COUNT(*) AS employees FROM employees "  # nosec B608 -- only %s placeholders are interpolated; values are bound parameters
            f"WHERE company IN ({placeholders}) GROUP BY company, dept ORDER BY company, dept",
            list(companies),
        )

    def upsert_many(self, employees: Sequence[Sequence]) -> None:
        """Insert or update employees given as ``(emp_no, name, dept, grade, status, company)`` tuples."""
        self._conn.execute_values(
            "INSERT INTO employees (emp_no, name, dept, grade, status, company) VALUES %s "
            "ON CONFLICT (emp_no) DO UPDATE SET name=EXCLUDED.name, dept=EXCLUDED.dept, "
            "grade=EXCLUDED.grade, status=EXCLUDED.status, company=EXCLUDED.company",
            employees,
        )
