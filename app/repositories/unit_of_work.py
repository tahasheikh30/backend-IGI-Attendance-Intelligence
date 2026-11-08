from collections.abc import Callable

from app.core.database import Database
from app.repositories.attendance import AttendanceRepository
from app.repositories.audit import AuditRepository
from app.repositories.employees import EmployeeRepository
from app.repositories.preferences import PreferenceRepository
from app.repositories.uploads import UploadBatchRepository
from app.repositories.users import UserRepository


class UnitOfWork:
    """
    One database transaction with every repository bound to it.

        with uow_factory() as uow:
            uow.users.insert(...)
            uow.users.replace_department_grants(...)
        # committed together here, or rolled back together if anything raised

    Services depend on a ``UnitOfWorkFactory`` rather than on a database, so each unit of
    business logic gets one connection and one atomic transaction, and tests can substitute
    a fake.
    """

    def __init__(self, database: Database) -> None:
        self._database = database
        self._context = None

    def __enter__(self) -> "UnitOfWork":
        self._context = self._database.connection()
        conn = self._context.__enter__()
        self.employees = EmployeeRepository(conn)
        self.attendance = AttendanceRepository(conn)
        self.users = UserRepository(conn)
        self.preferences = PreferenceRepository(conn)
        self.uploads = UploadBatchRepository(conn)
        self.audit = AuditRepository(conn)
        return self

    def __exit__(self, exc_type, exc, traceback) -> bool | None:
        return self._context.__exit__(exc_type, exc, traceback)


UnitOfWorkFactory = Callable[[], UnitOfWork]
