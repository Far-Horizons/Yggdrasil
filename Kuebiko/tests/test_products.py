import pytest
from Kuebiko.KuebikoConfig import KuebikoConfig
from Kuebiko.KuebikoMatching import Hit
from Kuebiko.KuebikoOwn import OwnList
from Kuebiko.KuebikoProducts import MOST_SIGNS, Catalogue, best_versions, plainly
from Kuebiko.KuebikoResults import Sign
from Kuebiko.KuebikoSignatures import Clue, Implied, Signature

WA, RECOG, ICONS, OWN = "webappanalyzer", "recog", "nuclei icons", "own"


def signature(product, source=WA, cpe=None, clues=("title",), **more):
    return Signature(product, source, tuple(Clue(where, None, product) for where in clues), f"cpe:2.3:a:{cpe}" if cpe else None, **more)


def seen(catalogue, *hits):
    # hits: (place in the catalogue, certainty, version); each a different sign
    return catalogue.products([Hit(place, Sign("title", None, f"{place} {number}", "made up", certainty), version) for number, (place, certainty, version) in enumerate(hits)])


def by_name(products):
    return {product.name: product for product in products}


def everywhere(catalogue, certainty=100):
    return by_name(seen(catalogue, *((place, certainty, "") for place in range(len(catalogue.signatures)))))


def catalogue(*signatures, own=None, hidden=(), least=1):
    return Catalogue(list(signatures), own or OwnList(), list(hidden), least)


# --- one name ---

@pytest.mark.parametrize("name, plain", [("Node.js", "nodejs"), ("node-js", "nodejs"), ("C++", "c++"), ("C#", "c#"), ("F5 BIG-IP", "f5bigip"), ("企業", "企業")])
def test_a_plain_name(name, plain):
    assert plainly(name) == plain


def test_the_same_product_in_several_lists_is_one():
    found = catalogue(signature("swifty", ICONS), signature("Swifty Inc HTTPD", RECOG, "swifty:swifty"), signature("Swifty", WA, "swifty:swifty", kinds=("Web servers",)), signature("Box", RECOG), signature("box", ICONS))
    assert sorted({one.product for one in found.signatures}) == ["Box", "Swifty"]
    products = everywhere(found)
    assert set(products) == {"Box", "Swifty"} and (products["Swifty"].cpe, products["Swifty"].kinds) == ("cpe:2.3:a:swifty:swifty", ["Web servers"])


def test_a_product_only_the_others_know_keeps_what_they_say():
    products = everywhere(catalogue(signature("Gate", RECOG, "acme:gate", kinds=("Firewall",)), signature("gate", ICONS)))
    assert (products["Gate"].cpe, products["Gate"].kinds) == ("cpe:2.3:a:acme:gate", ["Firewall"])


@pytest.mark.parametrize("names, best", [(["Pages Cloud", "Pages"], "Pages"), (["Pg", "Acme Pages"], "Acme Pages"), (["Xx Pages", "Cloud"], "Cloud"), (["Bb", "Aa"], "Aa")])
def test_a_cpe_that_several_products_have(names, best):
    # within webappanalyzer they stay apart; another list that only has the CPE means the one that is called like it
    found = catalogue(*(signature(name, WA, "acme:pages") for name in names), signature("Something", RECOG, "acme:pages"))
    assert [one.product for one in found.signatures] == [*names, best]


def test_a_name_goes_before_a_cpe():
    found = catalogue(signature("Pages", WA, "acme:pages"), signature("Pages Cloud", WA, "acme:pages"), signature("pages-cloud", RECOG, "acme:pages"))
    assert found.signatures[2].product == "Pages Cloud"


def test_our_own_list_wins():
    own = OwnList([signature("Swifty", OWN, "ours:swifty", clues=("html",), kinds=("CMS",))], same={"swifty httpd": "Swifty", "cpe:2.3:a:odd:one": "Odd"})
    found = catalogue(signature("swifty", WA, "theirs:swifty", kinds=("Analytics",)), signature("Swifty-HTTPD", RECOG), signature("Whatever", RECOG, "odd:one"), own=own)
    assert [(one.product, one.source) for one in found.signatures] == [("Swifty", OWN), ("Swifty", WA), ("Swifty", RECOG), ("Odd", RECOG)]
    product = everywhere(found)["Swifty"]
    assert (product.cpe, product.kinds) == ("cpe:2.3:a:ours:swifty", ["CMS"]) and found.name("SWIFTY httpd") == "Swifty" and found.name("Unknown") == "Unknown"


def test_clues_that_are_left_out():
    own = OwnList([signature("Bad", OWN, clues=("html",))], leave_out=[("bad", "title"), ("Worse", None), ("Bad", "html")])
    found = catalogue(signature("Bad", WA, clues=("title", "script", "html")), signature("worse", RECOG, clues=("title", "html")), signature("Good"), own=own)
    # never our own
    assert [(one.product, [clue.where for clue in one.clues]) for one in found.signatures] == [("Bad", ["html"]), ("Bad", ["script"]), ("Good", ["title"]), ("worse", [])]


# --- what is there ---

def test_signs_add_up_and_the_same_one_counts_once():
    found = catalogue(signature("A"), signature("a", RECOG))
    assert seen(found, (0, 30, ""), (1, 40, ""))[0].certainty == 70 and seen(found, (0, 80, ""), (1, 90, ""))[0].certainty == 100
    twice = Hit(0, Sign("title", None, "x", WA, 30))
    product = found.products([twice, twice, Hit(0, Sign("title", None, "x", WA, 30), "2")])[0]
    assert (product.certainty, len(product.signs), product.versions) == (30, 1, ["2"])


def test_what_isnt_certain_enough_is_left_out():
    assert [one.name for one in seen(catalogue(signature("A"), signature("B"), least=50), (0, 50, ""), (1, 49, ""))] == ["A"]


def test_a_clue_that_only_knows_the_version():
    found = catalogue(signature("A"), signature("B", implies=(Implied("C"),), excludes=("A",)))
    assert seen(found, (0, 0, "1.2")) == [] and seen(found, (0, 100, ""), (0, 0, "1.2"))[0].versions == ["1.2"]
    assert [one.name for one in seen(found, (0, 100, ""), (1, 0, "3"))] == ["A"]        # what isn't there implies and excludes nothing


def test_the_strongest_signs_are_kept():
    product = seen(catalogue(signature("A")), *((0, certainty, "") for certainty in range(1, 30)))[0]
    assert [sign.certainty for sign in product.signs] == list(range(29, 29 - MOST_SIGNS, -1))


@pytest.mark.parametrize("versions, best", [(["3", "3.7.1"], ["3.7.1"]), (["1.2", "1.3", "1.3"], ["1.3", "1.2"]), (["1.1", "1.10"], ["1.1", "1.10"]), ([], []), (["2", "2"], ["2"])])
def test_the_versions(versions, best):
    assert best_versions(versions) == best


# --- what implies, needs and excludes ---

def test_what_is_implied_and_what_that_implies():
    found = catalogue(signature("Press", implies=(Implied("Hyper", 100, "7"), Implied("SQL", 50))), signature("Hyper", implies=(Implied("Machine"),)), signature("SQL"), signature("Shop", implies=(Implied("press"),)))
    products = by_name(seen(found, (0, 80, ""), (3, 100, "")))
    assert {name: (one.certainty, one.implied_by, one.versions) for name, one in products.items()} == {
        "Press": (100, ["Shop"], []), "Shop": (100, [], []), "Hyper": (100, ["Press"], ["7"]), "SQL": (50, ["Press"], []), "Machine": (100, ["Hyper"], [])}
    assert products["Hyper"].signs == []
    # as certain as what implies it, at most
    assert {name: one.certainty for name, one in by_name(seen(found, (0, 30, ""))).items()} == {"Press": 30, "Hyper": 30, "SQL": 30, "Machine": 30}


def test_a_circle_ends():
    products = by_name(seen(catalogue(signature("A", implies=(Implied("B"), Implied("A"))), signature("B", implies=(Implied("A"),))), (0, 60, "")))
    assert (products["A"].implied_by, products["B"].implied_by, products["A"].certainty) == (["B"], ["A"], 60)


def test_what_needs_other_software():
    found = catalogue(signature("Theme", needs=("Press", "Other"), implies=(Implied("Style"),)), signature("Press"), signature("Shop", implies=(Implied("Press"),)), signature("Plugin", needs_kinds=("CMS",)),
                      signature("Any", kinds=("CMS",)), signature("Deep", needs=("Style",)))
    assert seen(found, (0, 100, "")) == [] and seen(found, (3, 100, "")) == []
    assert set(by_name(seen(found, (0, 100, ""), (1, 100, "")))) == {"Theme", "Press", "Style"}
    assert set(by_name(seen(found, (5, 100, ""), (0, 100, ""), (2, 100, "")))) == {"Theme", "Press", "Shop", "Style", "Deep"}       # through what is implied
    assert set(by_name(seen(found, (3, 100, ""), (4, 100, "")))) == {"Plugin", "Any"}
    assert set(by_name(seen(found, (0, 100, ""), (1, 0, "2")))) == set()        # a version alone isn't software that is there


def test_what_excludes_other_software_also_ends_what_that_implied():
    found = catalogue(signature("Franklin", excludes=("Manager",)), signature("Manager", implies=(Implied("Java"),)), signature("Java"), signature("Portal", implies=(Implied("Manager"),)))
    assert [one.name for one in seen(found, (0, 100, ""), (1, 100, ""))] == ["Franklin"]
    assert [one.name for one in seen(found, (0, 100, ""), (3, 100, ""))] == ["Franklin", "Portal"]
    assert [one.name for one in seen(found, (1, 100, ""))] == ["Java", "Manager"]


# --- what is shown ---

def test_what_is_hidden():
    # decision TC2, and a product with a CPE is always shown
    found = catalogue(signature("Counter", kinds=("Analytics",)), signature("Both", kinds=("Analytics", "CMS")), signature("Known", cpe="a:known", kinds=("Analytics",)), signature("Kindless"), signature("another", kinds=("CMS",)), hidden=["Analytics"])
    assert [(name, one.shown) for name, one in everywhere(found).items()] == [("another", True), ("Both", True), ("Kindless", True), ("Known", True), ("Counter", False)]


def test_software_only_implied_by_a_name_nobody_has():
    assert [(one.name, one.cpe, one.kinds, one.shown) for one in seen(catalogue(signature("A", implies=(Implied("Nobody"),))), (0, 100, ""))] == [("A", None, [], True), ("Nobody", None, [], True)]


def test_what_our_own_list_says_is_about_real_places():
    # its reasons are in the file; that every name in it exists in the public lists can only be seen with those (scratch/tools)
    from Kuebiko.KuebikoOwn import read
    own = read(KuebikoConfig().own_list)
    assert own.same and all(plainly(other) != plainly(name) for other, name in own.same.items()) and own.leave_out
