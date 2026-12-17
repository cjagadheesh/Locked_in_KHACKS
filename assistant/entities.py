"""What the question names, found by code and compared with the model's tool call (plan §10.6)."""
import calendar
import re

_TAMIL_MONTHS = ["ஜனவரி", "பிப்ரவரி", "மார்ச்", "ஏப்ரல்", "மே மாத", "ஜூன்", "ஜூலை", "ஆகஸ்ட்", "செப்டம்பர்",
                 "அக்டோபர்", "நவம்பர்", "டிசம்பர்"]  # input matching only; needs a native check
_TYPES = {"credit": r"loan|declin|approv|credit (decision|application|result|outcome)|கடன்",
          "risk": r"\brisk|\btier\b|expected loss|ஆபத்து",
          "fraud": r"fraud|\bhold\b|\bheld\b|blocked|identity check|prove (my identity|it was me)|\bit was me\b",
          "recs": r"recommend|suggest|improve|what (can|should) i do|approv\w* (next time|in (the )?future)"}
_FIELDS = {"paid": r"\b(pay|paid|payment|payments|repay|repaid)\b", "bill": r"\b(bill|bills|billed|balance)\b",
           "status": r"\b(late|overdue|delay|delayed|status|missed)\b"}
_ACT = (r"^\W*(please\s+|kindly\s+|can you\s+|could you\s+|will you\s+)?"
        r"(approve|delete|remove|change|update|correct|fix|erase|cancel|override|release)\b")


def months(question):
    """Month numbers named in the question."""
    q, found = question.lower(), set()
    for n in range(1, 13):
        name, short = calendar.month_name[n].lower(), calendar.month_abbr[n].lower()
        if n == 5:  # "may" is usually a verb
            hit = re.search(r"\b(in|for|of|about) may\b|\bmay (payment|record|bill|month|2005)\b", q)
        else:
            hit = re.search(rf"\b({name}|{short}|sept)\b" if n == 9 else rf"\b({name}|{short})\b", q)
        if hit or _TAMIL_MONTHS[n - 1] in question:
            found.add(n)
    return found


def decision_types(question):
    return {kind for kind, pattern in _TYPES.items() if re.search(pattern, question.lower())}


def fields(question):
    """Record fields named in the question."""
    return {field for field, pattern in _FIELDS.items() if re.search(pattern, question.lower())}


def asks_to_act(question):
    return bool(re.search(_ACT, question.lower()))
