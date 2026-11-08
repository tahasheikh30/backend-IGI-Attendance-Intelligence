"""
The composition root: the one place that decides which concrete object satisfies each dependency.

Everything below is built once per application and handed to the objects that need it
(constructor injection). Nothing else in the code base creates a service, reads the environment,
or reaches for a global, so a test can build a ``Container`` with a fixed clock, a cheap password
hasher or a different database and get a fully working, isolated app.
"""

from app.config import Settings
from app.core.clock import Clock, SystemClock
from app.core.cache import ResultCache
from app.core.database import Database
from app.domain.pay_period import PayPeriodCalendar
from app.domain.scoring import AnomalyScorer
from app.domain.window import WindowResolver
from app.middleware.rate_limit import SlidingWindowLimiter
from app.repositories.unit_of_work import UnitOfWork, UnitOfWorkFactory
from app.reports.service import ReportService
from app.services.analytics import AnalyticsService
from app.services.audit import AuditService
from app.services.audit_anchor import AuditAnchor
from app.services.auth import AuthService, LoginThrottle, PasswordHasher, TokenService
from app.services.data_version import DataVersion
from app.services.directory import DirectoryService
from app.services.ingest import AttendanceExportParser, IngestService
from app.services.periods import PeriodService
from app.services.preferences import PreferenceService
from app.services.uploads import UploadService
from app.services.users import UserService


class Container:
    def __init__(
        self,
        settings: Settings,
        *,
        clock: Clock | None = None,
        hasher: PasswordHasher | None = None,
        database: Database | None = None,
    ) -> None:
        self.settings = settings
        self.clock: Clock = clock or SystemClock()

        self.database = database or Database(
            settings.database_url,
            min_connections=settings.db_pool_min,
            max_connections=settings.db_pool_max,
            acquire_timeout=settings.db_acquire_timeout,
        )
        self.uow_factory: UnitOfWorkFactory = lambda: UnitOfWork(self.database)

        # Security building blocks (in-memory state lives here, one instance per app).
        self.hasher = hasher or PasswordHasher()
        self.tokens = TokenService(settings.jwt_secret, settings.token_expire_hours)
        self.login_throttle = LoginThrottle(settings.max_failed_logins, settings.lockout_seconds)
        self.account_throttle = LoginThrottle(settings.max_failed_logins * 2, settings.lockout_seconds)
        self.rate_limiter = SlidingWindowLimiter(settings.rate_limit_ip_requests, settings.rate_limit_window_seconds)
        self.session_limiter = SlidingWindowLimiter(settings.rate_limit_requests, settings.rate_limit_window_seconds)
        self.cache = ResultCache(settings.cache_max_entries, settings.cache_ttl_seconds)
        self.data_version = DataVersion(self.uow_factory, settings.data_version_refresh_seconds)

        # Domain objects.
        windows = WindowResolver(self.clock, settings.retention_days)
        scorer = AnomalyScorer()
        calendar = PayPeriodCalendar(self.clock)

        # Application services.
        self.audit = AuditService(self.uow_factory, self.clock)
        self.audit_anchor = AuditAnchor(
            self.audit, self.clock, settings.audit_anchor_path, settings.audit_anchor_interval_minutes
        )
        self.auth = AuthService(
            self.uow_factory, self.hasher, self.tokens, self.login_throttle, self.account_throttle, self.audit
        )
        self.users = UserService(self.uow_factory, self.hasher, self.clock, self.audit)
        self.preferences = PreferenceService(self.uow_factory, self.clock)
        self.directory = DirectoryService(self.uow_factory)
        self.analytics = AnalyticsService(self.uow_factory, windows, scorer, self.cache, self.data_version)
        self.periods = PeriodService(calendar)
        self.reports = ReportService(self.clock)
        ingest = IngestService(self.uow_factory, AttendanceExportParser(), self.clock)
        self.uploads = UploadService(
            self.uow_factory, ingest, settings.max_upload_bytes, self.audit, self.data_version
        )

    def close(self) -> None:
        self.audit_anchor.stop()
        self.database.close()
