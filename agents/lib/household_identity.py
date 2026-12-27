"""Take who the household is out of the papers that a checking agent reads.

Two rules, in this order. What a check needs is never taken away: amounts, box labels, states, dates, and first names, because
the agent must know whose Form W-2 it reads. The rest is best effort: a rare spelling, an earlier address or a name in another
alphabet stays visible, and the skills say so.
"""

import calendar
import re
import unicodedata

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[A-Za-z]{2,}\b")
_PHONE = re.compile(r"(?<![\w.-])(?:\+1[ .-]?\(?\d{3}\)?[ .-]?\d{3}[ .-]?|(?:1-)?(?:\(\d{3}\)[ -]?|\d{3}[-.])\d{3}[-.])\d{4}(?!\w|[.-]\d)")
# With spaces only, "(408) 555 1200" can also be a loss and two amounts, so it needs "phone no." or "phone:" before it.
_PHONE_LABEL = r"(?:phone|mobile|cell|fax|\btel)"
_LABELLED_PHONE = re.compile(rf"({_PHONE_LABEL}(?: ?(?:no|num|number)\b\.?| ?[:#]|(?<=tel)\.)[ :.]*)\(?\d{{3}}\)?[ .-]?\d{{3}}[ .-]?\d{{4}}(?!\d)"
                             rf"|({_PHONE_LABEL} ?)\d{{10}}(?!\d)", re.IGNORECASE)
_IDENTITY_PAPER = re.compile(r"((?:passport|паспорт|driver.?s?\s+licen[cs]e)\w*)([^\n]*)", re.IGNORECASE)
_PAPER_NUMBER = re.compile(r"(?<![\w.,/-])(?:\d\d ?\d\d (?:№ ?)?\d{6}|(?=(?:[A-Z]*\d){2})[A-Z\d]{6,14})(?![\w/-]|[.,]\d)", re.IGNORECASE)

_STREET_KIND = ("st|street|ave|avenue|blvd|boulevard|dr|drive|rd|road|ln|lane|ct|court|cir|circle|pl|place|way|ter|terrace|pkwy|parkway|"
                "hwy|highway|sq|square|trl|trail")
_DIRECTION = "n|s|e|w|ne|nw|se|sw|north|south|east|west"
_UNIT = "apt|apartment|unit|ste|suite|fl|floor|rm|room|no"

_PLAIN_LETTERS = str.maketrans({"đ": "d", "ł": "l", "ø": "o", "ß": "ss", "æ": "ae", "ı": "i"})
_NAME_SUFFIXES = {"jr", "sr", "ii", "iii", "iv"}
# Words that a form prints with a capital letter only, so that no small letters show that they are words. A bond of Virginia
# and a Roth IRA are not a person's.
_CAPITAL_WORDS = {name.casefold() for name in (*calendar.month_name, *calendar.month_abbr) if name} | set((
    "roth keogh coverdell cash sales local bill case alabama alaska arizona arkansas california colorado connecticut delaware florida georgia hawaii idaho illinois "
    "indiana iowa kansas kentucky louisiana maine maryland massachusetts michigan minnesota mississippi missouri montana nebraska nevada "
    "new hampshire jersey mexico york north south west carolina dakota ohio oklahoma oregon pennsylvania rhode island tennessee texas utah "
    "vermont virginia washington wisconsin wyoming columbia").split())
_TYPED_BY_A_PERSON = re.compile(r"(?ms)^File(?: \d+)?: [^\n]*|^=== answers\.md ===.*?(?=^=== BEGIN |\Z)")
_NOTHING = r"(?!)"


def without_identity(text: str, profile: dict) -> str:
    """The papers without last names, the home address, contacts and passport numbers, which no line of a return needs."""
    text = _EMAIL.sub("[e-mail]", text)
    text = _PHONE.sub("[phone]", text)
    text = _LABELLED_PHONE.sub(lambda found: (found[1] or found[2]) + "[phone]", text)
    text = _IDENTITY_PAPER.sub(lambda found: found[1] + _PAPER_NUMBER.sub("X", found[2]), text)
    return _without_names(_without_address(text, profile.get("address")), profile)


def _without_address(text: str, address: object) -> str:
    """The home only: the street of a rental tells which interest belongs on Schedule E."""
    if not isinstance(address, dict):
        return text
    text = re.sub(_street_pattern(str(address.get("street") or "")), "[street]", text, flags=re.IGNORECASE)
    code = re.fullmatch(r"\s*(\d{5})(?:-?\d{4})?\s*", str(address.get("zip") or ""))
    return re.sub(rf"(?<=\b[A-Z]{{2}})([ ,]+){code[1]}(?:-?\d{{4}})?(?![\d.,-]*\d)", r"\1[ZIP]", text) if code else text


def _street_pattern(street: str) -> str:
    """The number and the name of a street. An apartment alone identifies nobody, and "16 State" alone is a box of Form W-2."""
    if box := re.match(r"\W*p\W*o\W*box\W*(\w+)", street, re.IGNORECASE):
        return rf"\bP\W{{0,2}}O\W{{0,2}}BOX\W{{0,3}}{re.escape(box[1])}\b"
    parts = re.match(r"\s*(\d+[a-z]?(?:[ -]\d+(?:/\d+)?)?)[\s,]+(.*)", street, re.IGNORECASE | re.DOTALL)
    words = re.findall(r"[^\W_]+(?:['’][^\W_]+)*", parts[2]) if parts else []
    named = [word for word in words if not re.fullmatch(_DIRECTION, word, re.IGNORECASE)] or words
    end = next((place for place, word in enumerate(named) if place and re.fullmatch(rf"{_UNIT}|\d+", word, re.IGNORECASE)), len(named))
    if not parts or not named or not re.search(r"[^\W\d_]", named[0]):
        return _NOTHING
    first, *others = [_STREET_KIND if re.fullmatch(_STREET_KIND, word, re.IGNORECASE)
                      else "['’ ]?".join(map(re.escape, re.split("['’]", word))) for word in named[:end]]
    number = "[ /-]*".join(re.findall(r"\w+", parts[1]))
    return (rf"(?<![\w.,-]){number}(?:[ ,]+(?:{_DIRECTION})\b)?[ ,.-]+(?:{first})\b"
            + (rf"(?=[ .-]+(?:{'|'.join(others)})\b)" if others else "") + "".join(rf"(?:[ .-]+(?:{word})\b)?" for word in others))


def _without_names(text: str, profile: dict) -> str:
    """The last names, each with its own mark, and the middle names beside a first name."""
    first, middle = (_any_of([_printed(name) for name in _names(profile, key)]) for key in ("first_name", "middle_name"))
    calls = {name.casefold() for name in _names(profile, "first_name")}
    text = re.sub(rf"({first})[ \t]+(?!{first}){middle}", r"\1", text, flags=re.IGNORECASE)
    # A form prints a word in small letters too: Price, Long, May. What a person typed shows nothing, because an answer or a file
    # name can have the name itself in small letters.
    printed = _TYPED_BY_A_PERSON.sub("", text)
    for last, mark in _last_names(profile):
        text = re.sub(rf"({first})(?:[ \t,.\"]{{1,3}}[A-Z]\b)?[ \t,.\"]{{1,3}}{last}", rf"\1 {mark}", text, flags=re.IGNORECASE)
        text = re.sub(rf"{last}([ \t,]+)(?={first})", rf"{mark}\1", text, flags=re.IGNORECASE)
        words = {found.casefold() for found in re.findall(last, printed, re.IGNORECASE) if found.islower() or len(found) < 3}
        text = re.sub(last, _mark_unless(words | calls | _CAPITAL_WORDS, mark), text, flags=re.IGNORECASE)
    return text


def _mark_unless(words: set[str], mark: str):
    return lambda found: found[0] if found[0].casefold() in words else mark


def _names(profile: dict, key: str) -> list[str]:
    """This name of each person of the household, once."""
    dependents = profile.get("dependents")
    people = [profile.get("primary"), profile.get("spouse"), *(dependents if isinstance(dependents, list) else [])]
    names = [person.get(key) for person in people if isinstance(person, dict)]
    return list(dict.fromkeys(name.strip() for name in names if isinstance(name, str) and re.search(r"[^\W\d_]{2}", name)))


def _last_names(profile: dict) -> list[tuple[str, str]]:
    """A pattern and a mark for each last name, the longest first, and then for each main part of a double one."""
    names = _names(profile, "last_name")
    marks = {name.casefold(): "[name]" if number == 1 else f"[name {number}]" for number, name in enumerate(names, 1)}
    whole = [(_any_of([_printed(name)]), marks[name.casefold()]) for name in sorted(names, key=len, reverse=True)]
    parts = [(_any_of([_printed(part)]), marks[name.casefold()]) for name in names for part in re.findall(r"[^\W\d_]{4,}", name)
             if part.casefold() not in marks]
    return whole + parts


def _printed(name: str) -> str:
    """A pattern for a name as a form prints it: also without accents, with a space for a hyphen, and without "Jr."."""
    plain = "".join(ch for ch in unicodedata.normalize("NFKD", name.lower().translate(_PLAIN_LETTERS)) if not unicodedata.combining(ch))
    spellings = []
    for spelling in dict.fromkeys((unicodedata.normalize("NFC", name.lower()), plain)):
        words = re.findall(r"[^\W\d_]+", spelling)
        spellings.append(r"[ \t'’-]*".join(re.escape(word) for word in words if word not in _NAME_SUFFIXES or len(words) == 1))
    return "|".join(filter(None, spellings))


def _any_of(patterns: list[str]) -> str:
    """A pattern for one of these names. A digit can stand beside it, as in W2Rivera2025.pdf, and a letter cannot."""
    given = [pattern for pattern in patterns if pattern]
    return rf"(?<![^\W\d_])(?:{'|'.join(given)})(?![^\W\d_])" if given else _NOTHING
