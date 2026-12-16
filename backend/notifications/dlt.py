"""Helpers for sending DLT-registered SMS (no Django imports, so they are
easy to test on their own).

A DLT template is a fixed sentence with variable slots. Telecom scrubbing
checks that what is sent fits the type the slot was registered with, so
anything put into a slot is cleaned first.
"""

import re

# The {#alphanumeric#} slot of a Jio DLT template holds at most 40 characters.
ALPHANUMERIC_MAX_LENGTH = 40

_NOT_ALLOWED = re.compile(r"[^A-Za-z0-9 ]+")
_SPACES = re.compile(r"\s+")


def dlt_alphanumeric(value, max_length: int = ALPHANUMERIC_MAX_LENGTH, fallback: str = "") -> str:
    """Clean a name for an {#alphanumeric#} slot.

    * Apostrophes are dropped ("Meera's" -> "Meeras"); any other character
      that is not a letter, digit or space becomes a space, and runs of
      spaces collapse to one.
    * Longer text is cut at a word boundary where possible, never over
      `max_length`.
    * If nothing is left (for example a name written only in Malayalam,
      which an English template cannot carry) `fallback` is returned.
    """

    text = str(value or "")
    text = text.replace("'", "").replace("’", "")
    text = _NOT_ALLOWED.sub(" ", text)
    text = _SPACES.sub(" ", text).strip()

    if len(text) > max_length:
        cut = text[:max_length]
        # Prefer to end on a whole word, but not at the cost of most of the text.
        if " " in cut and text[max_length] != " ":
            shorter = cut.rsplit(" ", 1)[0]
            if len(shorter) >= max_length // 2:
                cut = shorter
        text = cut.strip()

    return text or fallback


def join_variable_values(values) -> str:
    """Fast2SMS wants the slot values in template order, separated by "|".
    A "|" inside a value would shift every later slot, so it is removed."""

    return "|".join(str(value).replace("|", " ") for value in values)