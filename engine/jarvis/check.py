"""Checks each sentence from the model against the evidence it names, with plain rules.

The model is not trusted to be right. A sentence is thrown away if it names no evidence, or has a
number, time, date or name that its evidence does not have. These rules cannot understand meaning,
so a second question to the model does that afterwards.
"""

import calendar
import json
import re
from collections.abc import Callable, Sequence
from typing import Any

from engine.jarvis.evidence import Evidence

WORDS = "two three four five six seven eight nine ten eleven twelve"
NUMBER_WORDS = {word: n for n, word in enumerate(WORDS.split(), start=2)}
MONTHS = list(calendar.month_name)[1:]
MONTH = "|".join(MONTHS)
ZONED = re.compile(r"\b(\d{1,2}:\d{2})(?::\d{2})? ([A-Z]{3,4})\b")
TIME = re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\b")
DATE = re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)? ({MONTH})\b|\b({MONTH}) (\d{{1,2}})\b")
ISO = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})(?:T(\d{2}:\d{2}))?")
YEAR = re.compile(rf"\b({MONTH}),? (?:\d{{1,2}},? )?(\d{{4}})\b")
# Letters and digits together, such as M2.1, G1, NGC7000 or GLASGOW_01.
CODE = re.compile(r"\b(?=\w*[A-Za-z])(?=\w*\d)[A-Za-z\d]+(?:[._]\d+)*(?![\w])")
UNIT = re.compile(r"(\d)(km|m|am|pm|h|nm|x|th|st|nd|rd|s)\b")
NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
ROUGH = re.compile(
    r"\b(about|around|roughly|nearly|almost|approximately|just (?:over|under))\b", re.I
)
HEDGED = re.compile(
    r"\b(candidates?|possible|possibly|may|might|could|unconfirmed|chance|probable|probably"
    r"|not (?:yet )?(?:been )?confirmed)\b", re.I,
)  # fmt: skip
SURE = re.compile(r"\b(?<!not )(?<!not yet )(?<!not been )(?<!yet been )(?<!un)confirmed\b", re.I)
WITHDRAWN = re.compile(r"\b(withdrawn|withdrew|retracted|false alarm|cancelled)\b", re.I)
NEGATIVE = re.compile(
    r"\b(not?|none|never|below|without|zero|neither|nor|\w+n't)\b|(?<![\d.,:])0(?![\d.,:])", re.I
)
DOING = re.compile(r"\bI\b|\b(?i:we|my|our)\b")
MOST_CITED = 6
# Kinds of event. One can only be spoken of if the evidence mentions it.
KINDS = re.compile(
    r"\b(flare|storm|aurora|radio|burst|fireball|meteor|asteroid|comet|eclipse|supernova|explo[ds]"
    r"|black hole|neutrino|gravitational|merge|collision|occultation|conjunction|transit|alien)",
    re.I,
)
COMMON = set(["UTC", "GMT", "BST", "Sun", "Moon", "Earth"])
# A sentence starts with a capital, so its first word could hide a name that the evidence lacks.
# It has to be one of these, or in the evidence.
OPENERS = set(
    re.findall(
        r"\w+",
        """
        been were will than very
        a about after all also an and another any around as at because before below
        between both but by clouds current currently data during each early earlier either
        every few for from had has have here however if in into it its just last later many
        more most neither next no none nor not nothing now of on one only other over several
        since so some that the their then there these they this those today tomorrow tonight
        two three four five six seven eight nine ten under until up when where whether which
        while with within yesterday you your zero
        """,
    )
)

Named = Callable[[str], bool]


def reason_to_drop(text: str, cited: Sequence[Evidence], is_name: Named = lambda _: False) -> str:
    """Why this sentence cannot be used, or nothing if the rules find no problem."""
    if not text.strip() or len(text) > 500:
        return "it is empty or too long"
    if not cited:
        return "it names no evidence"
    if len(cited) > MOST_CITED:
        return "it names too much evidence for one sentence"
    if re.search(r"https?:|www\.|\]\(", text):
        return "it has a link of its own"
    if DOING.search(text.replace("’", "'")):
        return "it speaks about doing something"
    live = re.search(r"\blive\b", text, re.I) and not NEGATIVE.search(text)
    if live and any(e.past_picture for e in cited):
        return "it calls a past picture live"
    states = {e.status for e in cited}
    if "confirmed" not in states and "candidate" in states and SURE.search(text):
        return "it calls a candidate confirmed"
    if not NEGATIVE.search(text):
        for e in cited:
            said = re.search(rf"\b({e.rules_out})\b", text, re.I) if e.rules_out else None
            others = " ".join(o.text for o in cited if not o.rules_out)
            if said and said[0].casefold() not in others.casefold():
                return f"its evidence rules out {said[0]!r}"
    known = " ".join(e.text for e in cited)
    for problem in (_times(text, known), _numbers(text, known, len(cited)),
                    _names(text, known, is_name)):  # fmt: skip
        if problem:
            return problem
    for kind in KINDS.findall(text):
        if kind.casefold() not in known.casefold():
            return f"its evidence does not mention {kind!r}"
    words = {w for w in re.findall(r"[a-z]{4,}", text.lower()) if w not in OPENERS}
    if words and not any(w[:4] in known.lower() for w in words):
        return "it shares no word with its evidence"
    return ""


def _dates(text: str) -> set[tuple[int, int]]:
    found = set()
    for day, month, month2, day2 in DATE.findall(text):
        found.add((int(day or day2), MONTHS.index(month or month2) + 1))
    return found | {(int(d), int(mo)) for _, mo, d, _ in ISO.findall(text)}


def _times(text: str, known: str) -> str:
    have = {t[:5].zfill(5) for t in TIME.findall(known)}
    for time in TIME.findall(text):
        if time[:5].zfill(5) not in have:
            return f"its evidence does not have the time {time}"
    # In summer the evidence has both UTC and UK time, which must not be swapped.
    for time, zone in ZONED.findall(text):
        zones = {z for t, z in ZONED.findall(known) if t.zfill(5) == time.zfill(5)}
        if zones and zone not in zones:
            return f"its evidence does not have {time} {zone}"
    for day, month in _dates(text) - _dates(known):
        return f"its evidence does not have the date {day} {MONTHS[month - 1]}"
    for _, year in YEAR.findall(text):
        if year not in known:
            return f"its evidence does not have the year {year}"
    return ""


def _plain(text: str) -> str:
    """Without times and dates, so that the 5 in '5 flares' is not found in '20:05'."""
    text = YEAR.sub(r"\1 ", text)
    for pattern in (ISO, DATE, TIME):
        text = pattern.sub(" ", text)
    return UNIT.sub(r"\1 \2", text)


def _values(text: str) -> list[float]:
    text = CODE.sub(" ", text)
    return [float(n.replace(",", "")) for n in NUMBER.findall(text)]


def _numbers(text: str, known: str, pieces: int) -> str:
    said, held = _plain(text), _plain(known)
    codes = {c.casefold() for c in CODE.findall(held)}
    joined = re.sub(r"\s", "", held).casefold()
    for code in CODE.findall(said):
        if code.casefold() not in codes and code.casefold() not in joined:
            return f"its evidence does not have {code}"
    have = [*_values(held), *([float(pieces)] if pieces > 1 else [])]
    said = CODE.sub(" ", said)
    for match in NUMBER.finditer(said):
        value = float(match[0].replace(",", ""))
        step = 10.0 ** -len(match[0].partition(".")[2])
        after = said[match.end() :].lstrip()
        for word, size in (("thousand", 1e3), ("million", 1e6), ("billion", 1e9)):
            if after.startswith(word):
                value, step = value * size, step * size
        rough = ROUGH.search(said[: match.start()][-25:])
        # "1 moon" must not pass because of a brightness of 0.9.
        exact = value < 100 and step == 1 and not rough
        slack = 1e-9 if exact else step / 2 + 1e-9
        if rough:
            slack = max(slack, abs(value) * 0.05)
        if not any(abs(h - value) <= slack for h in have):
            return f"its evidence does not have the number {match[0]}"
    for word in re.findall(r"[a-z]+", said.lower()):
        if word in NUMBER_WORDS and NUMBER_WORDS[word] not in have and word not in known.lower():
            return f"its evidence does not have the number {word}"
    return ""


def _names(text: str, known: str, is_name: Named) -> str:
    have = {w.casefold() for w in re.findall(r"[^\W\d_]+", known)}
    for sentence in re.split(r"(?<=[.!?:]) +", text):
        for place, word in enumerate(re.findall(r"[^\W\d_]+(?:['’][^\W\d_]+)?", sentence)):
            bare = re.sub(r"['’]s?$", "", word)
            if len(bare) < 2 or not bare[0].isupper() or bare in COMMON or bare.casefold() in have:
                continue
            if place == 0 and bare.casefold() in OPENERS and not is_name(bare):
                continue
            return f"its evidence does not mention {bare}"
    return ""


def with_status(text: str, cited: Sequence[Evidence]) -> str:
    """Makes sure that something unconfirmed is never told as if it were certain."""
    text = text.strip()
    states = {e.status for e in cited}
    if "candidate" in states and not HEDGED.search(text):
        text += " (This is a candidate, not confirmed.)"
    if "retracted" in states and not WITHDRAWN.search(text):
        text += " (The source has withdrawn this.)"
    return text


def review_question(claims: Sequence[tuple[str, Sequence[Evidence]]]) -> str:
    """The second look: only the sentences and their own evidence."""
    items: list[dict[str, Any]] = [
        {"number": n, "sentence": text, "evidence": [e.shown() for e in cited]}
        for n, (text, cited) in enumerate(claims, start=1)
    ]
    return "CHECK THESE SENTENCES\n" + json.dumps(items, ensure_ascii=False, indent=1)
