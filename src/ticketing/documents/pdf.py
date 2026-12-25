"""Tickets as a PDF, one a page. The page has the shape of a phone's screen, since that is where
most of them are shown; printed, four fit on a sheet."""

import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import cast

import segno
from fpdf import FPDF
from fpdf.enums import Align, WrapMode, XPos, YPos

from ticketing.documents.words import Language

# Fixel without its tables for kerning and ligatures. fpdf2 does not use them, but would unpack them
# for every document. Made from the fonts at github.com/MacPaw/Fixel with
#   python -m fontTools.subset FixelText-Bold.ttf --glyphs='*' --unicodes='*' --name-IDs='*' \
#       --glyph-names --notdef-outline --drop-tables+=GPOS,GSUB,GDEF,DSIG
_FONTS = Path(__file__).parent / "fonts"
_WIDTH, _HEIGHT, _MARGIN = 100.0, 178.0, 9.0
_INNER = _WIDTH - 2 * _MARGIN
_QR = 62.0
# A QR code can be drawn with one of eight patterns. Trying which is best takes longer than drawing
# the ticket's text, and for a code that is mostly a signature it makes no difference: under
# conditions so bad that half of 6,000 codes could not be read, every choice failed equally often.
_PATTERN = 3
_INK, _GREY, _LINE = (29, 29, 27), (107, 106, 101), (222, 220, 212)
_WORDS: dict[Language, dict[str, str]] = {
    "uk": {
        "section": "Сектор",
        "row": "Ряд",
        "seat": "Місце",
        "order": "Замовлення",
        "once": "За цим кодом впускають один раз",
    },
    "en": {
        "section": "Section",
        "row": "Row",
        "seat": "Seat",
        "order": "Order",
        "once": "This code lets one person in once",
    },
}


@dataclass(frozen=True, slots=True)
class TicketPage:
    title: str
    when: str
    where: str
    organiser: str
    section: str
    row: str | None
    seat: str | None
    price: str
    order_number: str
    code: str


def tickets_pdf(pages: Sequence[TicketPage], *, language: Language, made_at: datetime) -> bytes:
    pdf = FPDF(unit="mm", format=(_WIDTH, _HEIGHT))
    pdf.set_auto_page_break(auto=False)
    pdf.set_margin(_MARGIN)
    pdf.set_creation_date(made_at)
    pdf.set_title(_plain(pages[0].title) if pages else "")
    pdf.set_lang(language)
    pdf.add_font("Fixel", "", _FONTS / "FixelText-Regular.ttf")
    pdf.add_font("Fixel", "B", _FONTS / "FixelText-Bold.ttf")
    for page in pages:
        pdf.add_page()
        _draw(pdf, page, _WORDS[language])
    return bytes(pdf.output())


def _draw(pdf: FPDF, page: TicketPage, words: dict[str, str]) -> None:
    pdf.set_text_color(*_GREY)
    _text(pdf, page.organiser, size=8, lines=1)
    pdf.set_text_color(*_INK)
    pdf.ln(1)
    _text(pdf, page.title, size=17, bold=True, lines=3)
    pdf.ln(2)
    _text(pdf, page.when, size=11, bold=True, lines=1)
    _text(pdf, page.where, size=9, lines=2)
    _seat(pdf, page, words, top=61)
    _qr(pdf, page.code, top=84)
    pdf.set_y(84 + _QR + 3)
    pdf.set_text_color(*_GREY)
    _text(pdf, words["once"], size=8, lines=1, align=Align.C)
    pdf.set_draw_color(*_LINE)
    pdf.line(_MARGIN, 160, _WIDTH - _MARGIN, 160)
    pdf.set_xy(_MARGIN, 163)
    pdf.set_text_color(*_INK)
    pdf.set_font("Fixel", "", 9)
    pdf.cell(_INNER / 2, 5, _plain(f"{words['order']} {page.order_number}"))
    pdf.cell(_INNER / 2, 5, _plain(page.price), align=Align.R)


def _seat(pdf: FPDF, page: TicketPage, words: dict[str, str], *, top: float) -> None:
    """What somebody looks for in a dark hall, in the largest letters on the page."""
    columns = [(words["section"], page.section, 0.5)]
    if page.row is not None and page.seat is not None:
        columns += [(words["row"], page.row, 0.25), (words["seat"], page.seat, 0.25)]
    else:
        columns = [(words["section"], page.section, 1.0)]
    left = _MARGIN
    for label, value, share in columns:
        width = _INNER * share
        pdf.set_xy(left, top)
        pdf.set_text_color(*_GREY)
        pdf.set_font("Fixel", "", 8)
        pdf.cell(width, 4, label)
        pdf.set_xy(left, top + 5)
        pdf.set_text_color(*_INK)
        _shrink(pdf, _plain(value), width - 2, largest=20)
        pdf.cell(width, 9, _plain(value))
        left += width


def _shrink(pdf: FPDF, text: str, width: float, *, largest: int) -> None:
    for size in range(largest, 6, -1):
        pdf.set_font("Fixel", "B", size)
        if pdf.get_string_width(text) <= width:
            return


def _qr(pdf: FPDF, code: str, *, top: float) -> None:
    """Drawn as shapes and not as a picture: sharp at every size and a tenth of the bytes."""
    made = segno.make(code, error="m", micro=False, mask=_PATTERN)
    rows = [bytes(row) for row in made.matrix]
    size = _QR / len(rows)
    left = (_WIDTH - _QR) / 2
    pdf.set_fill_color(0, 0, 0)
    for y, row in enumerate(rows):
        x = 0
        while x < len(row):
            run = x
            while run < len(row) and row[run]:
                run += 1
            if run > x:
                # A hair taller than it should be, or viewers show white lines between the rows.
                pdf.rect(left + x * size, top + y * size, (run - x) * size, size * 1.04, "F")
            x = run + 1


def _text(
    pdf: FPDF,
    text: str,
    *,
    size: int,
    lines: int,
    bold: bool = False,
    align: Align = Align.L,
) -> None:
    pdf.set_font("Fixel", "B" if bold else "", size)
    height = size * 0.45
    # With output="LINES" it returns the lines, which its type does not say.
    wrapped = cast(
        list[str],
        pdf.multi_cell(
            _INNER, height, _plain(text), dry_run=True, output="LINES", wrapmode=WrapMode.WORD
        ),
    )
    if len(wrapped) > lines:
        wrapped = [*wrapped[: lines - 1], wrapped[lines - 1].rstrip()[:-1] + "…"]
    for line in wrapped:
        pdf.cell(_INNER, height, line, align=align, new_x=XPos.LMARGIN, new_y=YPos.NEXT)


def _plain(text: str) -> str:
    """What the font can draw: ordinary spaces and apostrophes, and no pictures or control marks."""
    known = "".join(
        character
        for character in text.replace("ʼ", "’")
        if unicodedata.category(character)[0] in "LNPZ" or character in "₴№+=<>|~$€"
    )
    return " ".join(known.split())
