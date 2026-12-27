import pytest
from Huginn.HuginnBranches import Branches, denied_above, names_above
from Huginn.HuginnResults import NameSource

# The rules for skipping guesses below names that don't exist. No DNS here: a test says what the answers were.

GUESS, KNOWN, INFERRED, COLLECTED = NameSource.GENERATED, NameSource.INPUT, NameSource.INFERRED, NameSource.COLLECTED
APEX = "example.com"


def branches(guesses, known=(), source=KNOWN):
    sources = {name: GUESS for name in guesses} | {name: source for name in known}
    parents = {name.partition(".")[2] for name in sources if name != APEX}
    return Branches(sources, parents)


# --- how the names are divided ---

def test_guesses_below_a_guess_wait_for_it_and_the_rest_goes_first():
    made = branches(["dev.example.com", "api.dev.example.com", "x.api.dev.example.com", "www.example.com"], known=["mail.example.com"])
    assert made.known == ["mail.example.com"]
    assert made.first_level == ["dev.example.com", "www.example.com"]
    assert dict(made.waiting) == {"dev.example.com": ["api.dev.example.com"], "api.dev.example.com": ["x.api.dev.example.com"]}
    assert made.first_parents == [APEX]


@pytest.mark.parametrize("source", [KNOWN, INFERRED, COLLECTED])
def test_below_a_name_somebody_knows_nothing_waits(source):
    made = branches(["a.dev.example.com"], known=["dev.example.com"], source=source)
    assert made.first_level == ["a.dev.example.com"] and not made.waiting
    assert set(made.first_parents) == {"dev.example.com", APEX}


def test_a_parent_that_isnt_in_the_list_makes_nothing_wait():
    # nobody would ask it, so nobody would know whether it exists
    made = branches(["a.dev.example.com"])
    assert made.first_level == ["a.dev.example.com"] and not made.waiting and made.first_parents == ["dev.example.com"]


def test_a_parent_that_isnt_checked_for_wildcards_makes_nothing_wait():
    # an exact host of the scope: the names next to it aren't in scope, so no wildcard check may ever go out for its parent
    sources = {"www.example.com": GUESS, "api.www.example.com": GUESS}
    made = Branches(sources, parents={APEX})
    assert set(made.first_level) == set(sources) and not made.waiting and made.next_level(made.first_level).parents == []


def test_the_domain_itself_never_makes_anything_wait():
    made = branches([APEX, "dev.example.com", "a.dev.example.com"])
    assert set(made.first_level) == {APEX, "dev.example.com"} and list(made.waiting) == ["dev.example.com"]


def test_a_guess_above_a_known_name_makes_nothing_wait():
    # the known name says dev exists (or did): the guesses below it are asked whatever is said about dev
    made = branches(["dev.example.com", "b.example.com", "x.dev.example.com", "x.b.example.com"], known=["a.api.dev.example.com"])
    assert set(made.first_level) == {"dev.example.com", "b.example.com", "x.dev.example.com"}
    assert list(made.waiting) == ["b.example.com"] and "dev.example.com" in made.first_parents


# --- level by level ---

NAMES = ["dev.example.com", "a.dev.example.com", "b.dev.example.com", "x.a.dev.example.com", "one.example.com", "only.one.example.com", "leaf.example.com"]


def test_how_many_depend_on_a_name_counts_every_depth():
    made = branches(NAMES)
    assert [made.below(name) for name in ("dev.example.com", "a.dev.example.com", "one.example.com", "leaf.example.com")] == [3, 1, 1, 0]
    assert [made.needs_double_check(name) for name in ("dev.example.com", "one.example.com", "leaf.example.com")] == [True, False, False]


def test_two_in_a_chain_need_a_double_check():
    assert branches(["a.example.com", "b.a.example.com", "c.b.a.example.com"]).needs_double_check("a.example.com")


def test_everything_below_a_missing_name_is_skipped_at_every_depth():
    made = branches(NAMES)
    made.doesnt_exist("dev.example.com")
    level = made.next_level(made.first_level)
    assert (made.skipped, made.skipped_below) == (3, 1)
    assert not any(name.endswith(".dev.example.com") for name in level.names) and "dev.example.com" not in level.parents
    assert made.next_level(level.names).names == []
    deep = branches(["d." * depth + APEX for depth in range(1, 6)])
    deep.doesnt_exist("d.example.com")
    deep.next_level(deep.first_level)
    assert deep.skipped == 4 and not deep.waiting
    # nor does it come back when skipping is switched off later on
    assert list(made.waiting) == [] and made.everything_left().names == []


def test_a_single_guess_below_a_missing_name_is_asked_without_a_wildcard_check():
    made = branches(NAMES)
    made.doesnt_exist("one.example.com")
    level = made.next_level(["one.example.com"])
    assert (level.names, level.parents, made.skipped, made.skipped_below) == (["only.one.example.com"], [], 0, 0)
    assert made.unchecked == {"one.example.com"}


def test_below_any_other_name_everything_goes_on():
    # it exists, or nobody answered for it: only "doesn't exist" stops anything
    made = branches(NAMES)
    level = made.next_level(made.first_level)
    assert (level.names, level.parents) == (["a.dev.example.com", "b.dev.example.com", "only.one.example.com"], ["dev.example.com", "one.example.com"])
    deeper = made.next_level(level.names)
    assert (deeper.names, deeper.parents) == (["x.a.dev.example.com"], ["a.dev.example.com"])
    assert made.next_level(deeper.names).names == [] and made.skipped == 0


def test_only_names_something_waits_for_are_remembered_as_missing():
    made = branches(NAMES)
    made.doesnt_exist("leaf.example.com")
    assert made.missing == set()        # a million guesses that don't exist would be a million names to keep


def test_without_skipping_everything_is_left_at_once():
    made = branches(NAMES)
    made.doesnt_exist("dev.example.com")
    level = made.everything_left()
    assert set(level.names) | set(made.first_level) == set(NAMES) and set(level.parents) == {"dev.example.com", "a.dev.example.com", "one.example.com"}
    assert made.next_level(made.first_level).names == [] and made.skipped == 0


def test_a_name_that_exists_proves_the_answer_about_its_parent_wrong_once():
    made = branches(NAMES)
    made.doesnt_exist("one.example.com")
    made.next_level(["one.example.com"])
    assert made.proved_wrong("a.dev.example.com") is None
    assert made.proved_wrong("only.one.example.com") == "one.example.com"
    assert made.proved_wrong("only.one.example.com") is None


def test_no_name_is_lost_or_asked_twice():
    # whatever is missing: every name is asked once, or skipped
    import random
    rng = random.Random(1)
    for _ in range(200):
        names = {APEX if rng.random() < 0.05 else ".".join(rng.choice("abc") for _ in range(rng.randint(1, 4))) + "." + APEX for _ in range(30)}
        known = {name for name in names if rng.random() < 0.1}
        made = branches(sorted(names - known), known=sorted(known))
        asked, level = list(made.known) + list(made.first_level), made.first_level
        while level:
            for name in level:
                if rng.random() < 0.5:
                    made.doesnt_exist(name)
            level = made.next_level(level).names
            asked += level
        assert len(asked) == len(set(asked)) and len(asked) + made.skipped == len(names)


# --- does the target follow the rule? (decision HF3) ---

def test_names_above_goes_all_the_way_up():
    assert names_above("a.b.example.com") == ["b.example.com", "example.com", "com"]


def test_a_denied_name_with_something_below_it_is_found_at_any_height():
    existing = ["a.b.c.example.com", "www.example.com"]
    assert denied_above(existing, {"c.example.com", "gone.example.com", "www.example.com"}) == {"c.example.com"}
    assert denied_above(existing, set()) == set()
