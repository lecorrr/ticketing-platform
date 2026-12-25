"""Reading a PDF of tickets the way a phone's camera would."""

import pypdfium2
import zxingcpp


def codes_in(pdf: bytes) -> list[str]:
    """What the QR code on each page says."""
    document = pypdfium2.PdfDocument(pdf)
    try:
        found = []
        for page in document:
            image = page.render(scale=2).to_pil()
            codes = zxingcpp.read_barcodes(image)
            assert len(codes) == 1, "a page should have one code"
            found.append(codes[0].text)
        return found
    finally:
        document.close()


def text_of(pdf: bytes) -> str:
    document = pypdfium2.PdfDocument(pdf)
    try:
        return "\n".join(page.get_textpage().get_text_bounded() for page in document)
    finally:
        document.close()
