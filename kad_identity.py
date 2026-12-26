"""Conservative debtor checks on the validated text of one fresh batch only.

A docket number establishes provenance, not that the court used the right
template. Count distinct acts describing a company as the bankrupt debtor,
never the number of times a company or a creditor is mentioned in one PDF.
"""
from collections import Counter
from hashlib import sha256
import os
from pathlib import Path
import re
import stat
import unicodedata

from kad_archive import _directory
from kad_types import KadError

# Limit the heuristic to explicitly named corporations. Personal names,
# unsigned forms and ordinary litigation may have no useful debtor signal.
_COMPANY = re.compile(
    r'(?<!\w)(?P<form>[ОO]{3}|ПАО|ОАО|ЗАО|АО|общество с ограниченной ответственностью)'
    r'\s*[«„“"]\s*(?P<name>[^«»„“”"]{1,160})[»“”"]',
    re.I,
)
_PREFIX = re.compile(
    r"(?:\bбанкротстве|\bнесостоятельности\s*\(банкротстве\)|"
    r"\bпризнать|\bпризнании|\bконкурсного производства в отношении)\s*$",
    re.I,
)
_SUFFIX = re.compile(
    r"^\s*(?:\([^()]{0,160}\)\s*)?(?:"
    r"(?:признан[оа]?\s+)?(?:несостоятельн(?:ым|ой)|банкротом)\b|"
    r"(?:введено|ввести) наблюдение\b|(?:открыто|открыть) конкурсное производство\b)",
    re.I,
)
_FORMS = {"ООО": "ООО", "ОБЩЕСТВО С ОГРАНИЧЕННОЙ ОТВЕТСТВЕННОСТЬЮ": "ООО"}


def _names(text, labels):
    """Return all corporate names and those explicitly in a debtor role."""
    text = " ".join(unicodedata.normalize("NFKC", text).split())
    seen, debtors = set(), set()
    for occurrence in _COMPANY.finditer(text):
        form = occurrence["form"].upper().replace("O", "О")
        form = _FORMS.get(form, form)
        name = occurrence["name"].strip()
        key = form, re.sub(r"\W+", "", name.casefold().replace("ё", "е"))
        if not key[1]:
            continue
        seen.add(key)
        before = text[max(0, occurrence.start() - 100):occurrence.start()]
        after = text[occurrence.end():occurrence.end() + 250]
        prefix = _PREFIX.search(before)
        # "Признать ООО ... кредитором" is not a bankruptcy declaration.
        if _SUFFIX.match(after) or (prefix and not prefix[0].lower().startswith("призна")):
            debtors.add(key)
            labels.setdefault(key, Counter())[f"{form} «{name}»"] += 1
    return seen, debtors


def _evidence(out, doc, labels):
    """Read exactly the verified TXT for this index, with no path from the manifest."""
    n = doc["index"]
    if type(n) is not int or n < 1 or doc.get("txt") != f"Тексты/{n:04d}.txt":
        raise KadError("invalid_local_copy", "Не подтверждено имя файла судебного акта.")
    folder = _directory(out / "Тексты")
    try:
        fd = os.open(f"{n:04d}.txt", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    finally:
        os.close(folder)
    with os.fdopen(fd, "rb") as fp:
        st = os.fstat(fd)
        if (not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_uid != os.getuid()
                or not 0 < st.st_size <= 128 * 1024**2):
            raise KadError("invalid_local_copy", "Не подтверждён файл судебного акта.")
        data = fp.read(st.st_size + 1)
    if len(data) != st.st_size or sha256(data).hexdigest() != doc.get("txt_sha256"):
        raise KadError("invalid_local_copy", "Изменился текст судебного акта.")
    return _names(data.decode("utf-8"), labels)


def annotate_identity(out: Path, documents: list[dict]) -> dict:
    """Label suspect texts separately without changing download completeness."""
    evidence, labels, votes = {}, {}, Counter()
    for doc in documents:
        if not doc.get("read_complete"):
            continue
        try:
            seen, debtors = _evidence(out, doc, labels)
        except (OSError, UnicodeError):
            raise KadError("invalid_local_copy", "Не удалось сверить текст судебного акта.") from None
        evidence[doc["index"]] = seen, debtors
        if len(debtors) == 1:
            votes.update(debtors)
    expected = None
    if votes:
        best, count = votes.most_common(1)[0]
        if count >= 2 and 2 * count > votes.total():
            expected = best

    counts = Counter()
    review, excluded = [], []
    for doc in documents:
        seen, debtors = evidence.get(doc["index"], (set(), set()))
        state = "unknown"
        if expected is not None:
            if debtors - {expected}:
                state = "mixed" if expected in seen else "mismatch"
            elif expected in seen:
                state = "match"
        flagged = state in {"mismatch", "mixed"}
        doc.update(identity=state, review_required=flagged, exclude_from_findings=flagged)
        if flagged:
            review.append(doc["index"])
            excluded.append(doc["index"])
        counts[state] += 1
    return dict(
        debtor=labels[expected].most_common(1)[0][0] if expected else None,
        review_indices=review, excluded_indices=excluded, counts=dict(counts),
    )
