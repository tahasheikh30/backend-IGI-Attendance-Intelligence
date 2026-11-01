from enum import StrEnum


class Role(StrEnum):
    """
    What an account may see.

    ADMIN    HR staff: every company and department, uploads, account management.
    HOD      Head of department of whole companies: every department within them.
    MANAGER  Read-only, limited to explicitly granted (company, department) pairs.
    """

    ADMIN = "admin"
    HOD = "hod"
    MANAGER = "manager"
