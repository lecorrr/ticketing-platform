"""What a buyer sees at a simulated provider, and what their browser sends back."""

from collections.abc import Mapping
from html import escape
from typing import Annotated
from urllib.parse import parse_qsl

from fastapi import Depends, Request

_PAGE = """<!doctype html><html lang="uk"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{provider}: симулятор</title>
<style>
body {{ font: 16px/1.5 system-ui, sans-serif; background: #eceae4; color: #1d1d1b; margin: 0;
  display: grid; place-items: center; min-height: 100vh }}
main {{ background: #fff; border-radius: 16px; padding: 32px; width: min(360px, 90vw) }}
.note {{ background: #fff3d1; border-radius: 8px; padding: 8px 12px; font-size: 14px }}
strong {{ font-size: 32px; display: block; margin: 8px 0 }}
button {{ font: inherit; padding: 12px 16px; border-radius: 8px; border: 0; width: 100%;
  margin-top: 8px; cursor: pointer; background: #1d1d1b; color: #fff }}
button.quiet {{ background: #eceae4; color: #1d1d1b }}
</style>
<main><p class="note">Симулятор. Справжні гроші не списуються.</p>
<p>{provider}</p><strong>{amount}</strong><p>{description}</p>
<form method="post" action="{action}">{fields}
<button name="outcome" value="success">Оплатити</button>
<button name="outcome" value="failure" class="quiet">Картку відхилено</button></form></main></html>
"""


def pay_page(
    provider: str, *, amount_kop: int, description: str, action: str, fields: Mapping[str, str]
) -> str:
    return _PAGE.format(
        provider=escape(provider),
        amount=f"{amount_kop // 100},{amount_kop % 100:02d} ₴",
        description=escape(description),
        action=escape(action),
        fields="".join(
            f'<input type="hidden" name="{escape(name)}" value="{escape(value)}">'
            for name, value in fields.items()
        ),
    )


async def _read_form(request: Request) -> dict[str, str]:
    """FastAPI's own `Form` needs one more package, which the program has no use for."""
    body = (await request.body()).decode("ascii", errors="replace")
    return dict(parse_qsl(body, keep_blank_values=True, max_num_fields=10))


SentForm = Annotated[dict[str, str], Depends(_read_form)]
