from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class EmployeeScope:
    """
    Which employees a query may touch. Exactly one of three modes, checked in this order:

    1. ``dept_grants``    a manager's exact (company, dept) pairs.
    2. ``company_grants`` an HOD's companies: every department within them, present and future.
    3. neither            an unrestricted caller, optionally narrowed by ``dept`` / ``company``.

    An *empty* grant list means "nothing", never "everything": a manager or HOD without grants
    is signed in but sees no data. Callers build this from a ``CurrentUser``; this class only
    knows how to express it as SQL, so that logic lives in exactly one place.
    """

    dept: str | None = None
    company: str | None = None
    dept_grants: tuple[tuple[str, str], ...] | None = None
    company_grants: tuple[str, ...] | None = None

    @classmethod
    def of(
        cls,
        dept: str | None = None,
        company: str | None = None,
        dept_scope: Sequence[tuple[str, str]] | None = None,
        company_scope: Sequence[str] | None = None,
    ) -> "EmployeeScope":
        return cls(
            dept=dept,
            company=company,
            dept_grants=None if dept_scope is None else tuple(dept_scope),
            company_grants=None if company_scope is None else tuple(company_scope),
        )

    @property
    def matches_nothing(self) -> bool:
        if self.dept_grants is not None:
            return not self.dept_grants
        if self.company_grants is not None:
            return not self.company_grants
        return False

    def clause(self, alias: str = "e") -> tuple[str, list[str]]:
        """
        ``("AND ...", params)`` to append to a WHERE clause; ``("", [])`` when nothing is restricted.
        ``alias`` is the table alias the employee columns are reached through ("" for none).
        """
        prefix = f"{alias}." if alias else ""

        if self.dept_grants is not None:
            if not self.dept_grants:
                return "AND 1=0", []
            terms = " OR ".join([f"(COALESCE({prefix}company, '') = %s AND {prefix}dept = %s)"] * len(self.dept_grants))
            return f"AND ({terms})", [value for company, dept in self.dept_grants for value in (company or "", dept)]

        if self.company_grants is not None:
            if not self.company_grants:
                return "AND 1=0", []
            placeholders = ", ".join(["%s"] * len(self.company_grants))
            return f"AND {prefix}company IN ({placeholders})", list(self.company_grants)

        parts: list[str] = []
        params: list[str] = []
        if self.dept:
            parts.append(f"AND {prefix}dept = %s")
            params.append(self.dept)
        if self.company:
            parts.append(f"AND {prefix}company = %s")
            params.append(self.company)
        return " ".join(parts), params
