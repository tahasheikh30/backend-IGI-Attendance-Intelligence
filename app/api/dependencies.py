"""
FastAPI dependencies: how a route gets its services and the signed-in user.

Services come from the application's ``Container`` (see ``app.container``), so a route never
builds or imports one directly, and tests can swap the whole container.
"""

from typing import Annotated

from fastapi import Depends, Header, Request

from app.container import Container
from app.domain.access import CurrentUser
from app.exceptions import PermissionDeniedError
from app.reports.service import ReportService
from app.services.analytics import AnalyticsService
from app.services.audit import AuditService
from app.services.auth import AuthService
from app.services.directory import DirectoryService
from app.services.periods import PeriodService
from app.services.preferences import PreferenceService
from app.services.uploads import UploadService
from app.services.users import UserService


def get_container(request: Request) -> Container:
    return request.app.state.container


ContainerDep = Annotated[Container, Depends(get_container)]


def get_auth_service(c: ContainerDep) -> AuthService:
    return c.auth


def get_user_service(c: ContainerDep) -> UserService:
    return c.users


def get_audit_service(c: ContainerDep) -> AuditService:
    return c.audit


def get_preference_service(c: ContainerDep) -> PreferenceService:
    return c.preferences


def get_directory_service(c: ContainerDep) -> DirectoryService:
    return c.directory


def get_analytics_service(c: ContainerDep) -> AnalyticsService:
    return c.analytics


def get_period_service(c: ContainerDep) -> PeriodService:
    return c.periods


def get_report_service(c: ContainerDep) -> ReportService:
    return c.reports


def get_upload_service(c: ContainerDep) -> UploadService:
    return c.uploads


def get_current_user(auth: Annotated[AuthService, Depends(get_auth_service)], authorization: str = Header(None)) -> CurrentUser:
    """The signed-in account (role and grants read fresh from the database on every request)."""
    return auth.authenticate(authorization)


def require_admin(user: Annotated[CurrentUser, Depends(get_current_user)]) -> CurrentUser:
    """For admin-only routes: uploads and account management."""
    if not user.is_admin:
        raise PermissionDeniedError("This action requires HR admin access.")
    return user


# Annotated aliases keep route signatures short: `user: AnyUser`, `admin: Admin`, `analytics: Analytics`.
AnyUser = Annotated[CurrentUser, Depends(get_current_user)]
Admin = Annotated[CurrentUser, Depends(require_admin)]
Auth = Annotated[AuthService, Depends(get_auth_service)]
Audit = Annotated[AuditService, Depends(get_audit_service)]
Users = Annotated[UserService, Depends(get_user_service)]
Preferences = Annotated[PreferenceService, Depends(get_preference_service)]
Directory = Annotated[DirectoryService, Depends(get_directory_service)]
Analytics = Annotated[AnalyticsService, Depends(get_analytics_service)]
Periods = Annotated[PeriodService, Depends(get_period_service)]
Reports = Annotated[ReportService, Depends(get_report_service)]
Uploads = Annotated[UploadService, Depends(get_upload_service)]
