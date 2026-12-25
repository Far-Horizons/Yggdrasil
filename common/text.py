# Text that comes from outside, made fit for a screen. A website, a DNS record or a list by a stranger can hold characters that
# move the cursor, change colours or the window's title, or turn the reading direction around, and so make a terminal show
# something that isn't there.
#
# It is cleaned where it is shown, not where it is found: the files and the store keep what was really sent. Everything that
# shows text does it (common.console, common.display, common.exit_codes, Skuld's messages, Mimir's answers), so a module that
# uses those doesn't have to think of it.


def plain(text: str) -> str:
    """On one line: for a cell, a title, a name."""
    return "".join(character for character in " ".join(text.split()) if character.isprintable())


def safe(text: str) -> str:
    """As it is, lines and all, without anything a terminal would act on."""
    return "".join(character if character == "\n" or character.isprintable() else " " if character.isspace() else "" for character in text)
