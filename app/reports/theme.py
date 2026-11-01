"""Colours, paragraph styles and fixed layout values shared by every PDF report."""

from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm

ACCENT = colors.HexColor("#1C74B8")
ACCENT_DARK = colors.HexColor("#12507F")
DANGER = colors.HexColor("#C0432A")
SUCCESS = colors.HexColor("#0F6E56")
MUTED = colors.HexColor("#6E7480")
BORDER = colors.HexColor("#DCE3EC")
ROW_ALT = colors.HexColor("#F5F7FA")

# Row highlights in the daily log, applied in the priority order of ``row_highlight``.
LATE_BG = colors.HexColor("#FBD7D3")  # red: late arrival
EARLY_BG = colors.HexColor("#FFF1B8")  # yellow: left early
SHORT_SHIFT_BG = colors.HexColor("#FBE2BE")  # orange: late AND left early
MISSING_BG = colors.HexColor("#E5DFF0")  # light purple: missing punch

# The logo lives in this backend's own assets/ folder (backend and frontend deploy separately).
LOGO_PATH = Path(__file__).resolve().parents[2] / "assets" / "igi-logo.png"
LOGO_SIZE = 26 * mm  # square, drawn centred near the top of every page

FOOTER_TEXT = "IGI Holdings - Attendance Intelligence · Part of Packages Group"

_base = getSampleStyleSheet()
TITLE = ParagraphStyle("ReportTitle", parent=_base["Title"], fontSize=18, textColor=ACCENT_DARK, spaceAfter=2)
SUBTITLE = ParagraphStyle(
    "ReportSub", parent=_base["Normal"], fontSize=10, textColor=MUTED, spaceAfter=14, alignment=1
)
HEADING = ParagraphStyle(
    "H2", parent=_base["Heading2"], fontSize=12.5, textColor=ACCENT_DARK, spaceBefore=16, spaceAfter=6
)
BODY = ParagraphStyle(
    "Body", parent=_base["Normal"], fontSize=9.5, textColor=colors.HexColor("#22221F"), leading=13
)
NOTE = ParagraphStyle("Note", parent=_base["Normal"], fontSize=8, textColor=MUTED, leading=11)
# Plain strings never wrap inside a Table cell, so a long header would spill into the next column.
# A Paragraph wraps cleanly within its own column.
TABLE_HEADER = ParagraphStyle(
    "TableHeader", parent=_base["Normal"], fontSize=8, leading=9.5, textColor=colors.white, fontName="Helvetica-Bold"
)
