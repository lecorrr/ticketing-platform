"""The shop's pages, as far as reading them goes. `make pages` uses them in a browser."""

import re
from pathlib import Path

WEB = Path(__file__).parents[2] / "web"
TEXTS = (WEB / "js" / "text.js").read_text()
SCRIPTS = "\n".join(path.read_text() for path in (WEB / "js").glob("*.js") if path.stem != "text")


def names_in(language: str) -> set[str]:
    block = TEXTS.partition(f"const {language} = {{\n")[2].partition("\n};")[0]
    return set(re.findall(r"^  (\w+):", block, re.MULTILINE)) - {"locale"}


def test_every_text_is_there_in_both_languages_and_is_used() -> None:
    assert names_in("uk") == names_in("en")
    assert set(re.findall(r'say\("(\w+)"', SCRIPTS)) <= names_in("uk")
    assert names_in("uk") <= set(re.findall(r'"(\w+)"', SCRIPTS)) | {"brand"}


def test_the_pages_have_nothing_that_the_security_policy_would_stop() -> None:
    for page in WEB.glob("*.html"):
        source = page.read_text()
        assert not re.search(r"<style|\sstyle=|\son\w+=|javascript:", source), page.name
        assert not re.search(r"<script(?![^>]*\ssrc=)", source), page.name
        assert "//" not in re.sub(r"<!--.*?-->", "", source, flags=re.DOTALL), page.name
    assert "innerHTML" not in SCRIPTS + TEXTS


def test_the_crowd_of_the_load_test_is_as_patient_as_the_page() -> None:
    crowd = (WEB.parent / "load" / "rush.js").read_text()
    tries = re.compile(r"^const TRIES = (\d+);", re.MULTILINE)
    assert tries.findall(crowd) == tries.findall(SCRIPTS) != []
