import re
import pytest
from Eidolon.EidolonResults import EidolonResult, Input
from Eidolon.EidolonSheet import page, sheet_path, write_sheet
from Eidolon.tests.helpers import look
from common.fingerprints import packed

A, B = packed([1.0, 0.0]), packed([0.0, 1.0])


def sheet(*looks, **more):
    return page(EidolonResult(**({"input": Input("w", []), "looks": list(looks), "pictures_folder": "looks.pictures", "model": "m", "same_look": 0.05} | more)), "*.example.com, as it looks", (1280, 800))


def test_lookalikes_are_together_and_large_groups_are_folded():
    many = [look(f"n{n}", picture=f"{n}.webp", fingerprint=A) for n in range(9)]
    html = sheet(look("one", picture="one.webp", fingerprint=B), *many, look("gone", error="timeout"))
    assert html.index("Like no other (1)") < html.index("one.webp") < html.index("9 that look alike") < html.index("n5.example.com") < html.index("and 3 more") < html.index("n6.example.com") < html.index("Without a picture (1)")
    assert "10 websites with a picture, 1 group that looks alike" in html and html.count("<img") == 10 and html.count("<figure") == html.count("</figure>") == 10 and "timeout" in html
    assert "looks.pictures/one.webp" in html and "--shape: 1280 / 800" in html


def test_what_is_worth_knowing_is_with_the_picture():
    html = sheet(look(picture="a.webp", status=403, taken_at="2026-12-20T10:00:00Z", final_url="https://www.example.com/home", marks=["wants to send data"], finished=False,
                      seen={"status": 200, "title": "Home", "firewall": "Akamai"}))
    for words in ("403, Home", "sends on to https://www.example.com/home", "picture of 2026-12-20", "may be incomplete: wants to send data", "it wasn&#x27;t finished", "Akamai refused Muninn here"):
        assert words in html, words
    calm = sheet(look(picture="a.webp", final_url="https://www.example.com/"))
    assert "incomplete" not in calm and "sends on" not in calm and "refused" not in calm and "finished" not in calm


def test_the_targets_words_cant_do_anything():
    bad = "<script>alert(1)</script>\"'><img src=x onerror=alert(1)>\x1b[2J"
    html = sheet(look(url="javascript:alert(1)", name=bad, picture="a.webp", marks=[bad], final_url=bad, error=bad, seen={"status": 200, "title": bad, "firewall": bad}), look("b", url=f"https://b.example.com/{bad}", error=bad))
    assert "<script" not in html and "<img src=x" not in html and "\x1b" not in html and "javascript:alert(1)\"" not in html and "href=\"javascript" not in html
    # every tag that is there is one of ours
    assert set(re.findall(r"<([a-z0-9]+)", html)) <= {"html", "head", "meta", "title", "style", "body", "h1", "h2", "p", "div", "figure", "a", "img", "figcaption", "b", "span", "ul", "li", "code", "details", "summary"}
    assert "default-src 'none'" in html and "script-src" not in html and "no-referrer" in html and html.count("noreferrer") == 1


def test_a_run_that_isnt_whole_or_didnt_compare_says_so():
    assert "The run was stalled" in sheet(stop_reason="stalled") and "The run was" not in sheet()
    assert "eidolon update" in sheet(look(picture="a.webp"), model=None) and "eidolon update" not in sheet(look(picture="a.webp")) and "eidolon update" not in sheet(model=None)


def test_where_it_goes(tmp_path):
    assert sheet_path(tmp_path / "looks.json") == tmp_path / "looks.html" and sheet_path(None) is None
    result = EidolonResult(Input("w", []), [])
    write_sheet(result, tmp_path / "looks.html", "t", (1, 1))
    write_sheet(result, None, "t", (1, 1))
    assert [path.name for path in tmp_path.iterdir()] == ["looks.html"] and (tmp_path / "looks.html").read_text().startswith("<!DOCTYPE html>")
