"""Letters, from templates that hold the words and nothing else.

A template has three blocks: the subject, the text in paragraphs, and what the button says. Both
the plain and the HTML version are made from them here, and everything is escaped here, so a name
or a title that contains HTML or a link stays text.
"""

from dataclasses import dataclass
from functools import cache
from html import escape
from typing import Any, Literal

from jinja2 import Environment, PackageLoader, StrictUndefined

from ticketing.documents.words import Language

Kind = Literal["tickets", "refunded", "event_cancelled", "invitation"]

_PAGE = """<!doctype html>
<html lang="{language}"><body style="margin:0;padding:24px;background:#f4f3ef">
<div style="max-width:560px;margin:auto;padding:32px;background:#fff;border-radius:12px;\
font:16px/1.5 -apple-system,'Segoe UI',Roboto,sans-serif;color:#1d1d1b">
<h1 style="margin:0 0 16px;font-size:20px">{subject}</h1>
{paragraphs}
<p style="margin:24px 0"><a href="{link}" style="display:inline-block;padding:12px 20px;\
background:#1d1d1b;color:#fff;border-radius:8px;text-decoration:none">{button}</a></p>
<p style="margin:0;font-size:13px;color:#6b6a65">{sender}</p>
</div></body></html>
"""


@dataclass(frozen=True, slots=True)
class Composed:
    subject: str
    text: str
    html: str


@cache
def _environment() -> Environment:
    # Nothing is escaped by Jinja: the result is plain text, and _PAGE gets it through escape().
    return Environment(  # noqa: S701
        loader=PackageLoader("ticketing.documents"), undefined=StrictUndefined, trim_blocks=True
    )


def compose(
    kind: Kind, language: Language, *, link: str, sender: str, about: dict[str, Any]
) -> Composed:
    template = _environment().get_template(f"{language}/{kind}.txt")
    context = template.new_context(about)
    subject, text, button = (
        "".join(template.blocks[name](context)).strip() for name in ("subject", "text", "button")
    )
    # One line, whatever a title contains.
    subject = " ".join(subject.split())
    paragraphs = [part.strip() for part in text.split("\n\n") if part.strip()]
    return Composed(
        subject=subject,
        text="\n\n".join([*paragraphs, f"{button}:\n{link}", f"-- \n{sender}"]) + "\n",
        html=_PAGE.format(
            language=language,
            subject=escape(subject),
            paragraphs="\n".join(
                f'<p style="margin:0 0 12px">{escape(part).replace(chr(10), "<br>")}</p>'
                for part in paragraphs
            ),
            link=escape(link),
            button=escape(button),
            sender=escape(sender),
        ),
    )
