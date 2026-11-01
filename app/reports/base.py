import datetime
import io
import logging
from abc import ABC, abstractmethod

from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.platypus import Flowable, Paragraph, SimpleDocTemplate

from app.reports import theme

logger = logging.getLogger("attendance-api")


class PdfReport(ABC):
    """
    The page frame every attendance report shares: A4, a logo and footer on every page, a title
    block. A subclass says what goes in the report (``title`` / ``subtitle`` / ``content``); this
    class decides how it is laid out and rendered (template method).
    """

    TOP_MARGIN = 39 * mm  # leaves room for the logo
    BOTTOM_MARGIN = 18 * mm
    SIDE_MARGIN = 20 * mm

    def __init__(self, generated_at: datetime.datetime) -> None:
        self._generated = generated_at.strftime("%d %b %Y, %H:%M")

    @property
    def generated(self) -> str:
        return self._generated

    @abstractmethod
    def title(self) -> str:
        """The (already escaped) heading."""

    @abstractmethod
    def subtitle(self) -> str:
        """The (already escaped) line under the heading."""

    @abstractmethod
    def content(self) -> list[Flowable]:
        """Everything after the title block."""

    def render(self) -> bytes:
        buffer = io.BytesIO()
        document = SimpleDocTemplate(
            buffer,
            pagesize=A4,
            topMargin=self.TOP_MARGIN,
            bottomMargin=self.BOTTOM_MARGIN,
            leftMargin=self.SIDE_MARGIN,
            rightMargin=self.SIDE_MARGIN,
        )
        story = [Paragraph(self.title(), theme.TITLE), Paragraph(self.subtitle(), theme.SUBTITLE), *self.content()]
        document.build(story, onFirstPage=self._decorate_page, onLaterPages=self._decorate_page)
        return buffer.getvalue()

    # -- page furniture (drawn on the canvas, so it repeats identically on every page) -----------

    def _decorate_page(self, canvas, document) -> None:
        canvas.saveState()
        self._draw_logo(canvas)
        canvas.restoreState()
        self._draw_footer(canvas, document)

    @staticmethod
    def _draw_logo(canvas) -> None:
        if not theme.LOGO_PATH.exists():
            return
        try:
            x = (A4[0] - theme.LOGO_SIZE) / 2
            y = A4[1] - theme.LOGO_SIZE - 10 * mm
            canvas.drawImage(
                str(theme.LOGO_PATH), x, y, width=theme.LOGO_SIZE, height=theme.LOGO_SIZE,
                preserveAspectRatio=True, mask="auto",
            )
        except Exception:
            # A missing or unreadable logo must never break report generation.
            logger.warning("Could not draw the report logo", exc_info=True)

    @staticmethod
    def _draw_footer(canvas, document) -> None:
        canvas.saveState()
        canvas.setFont("Helvetica", 7.5)
        canvas.setFillColor(theme.MUTED)
        canvas.drawString(20 * mm, 12 * mm, theme.FOOTER_TEXT)
        canvas.drawRightString(190 * mm, 12 * mm, f"Page {document.page}")
        canvas.restoreState()
