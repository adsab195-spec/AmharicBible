"""
reading_plans.py
-----------------
Built-in daily reading plans. Each plan is generated programmatically from
the canonical chapter counts in reference_versification.REFERENCE, then
split evenly across a target number of days, so there is nothing to keep in
sync by hand when a plan's shape changes.

A plan is:
    {
      "id": "bible365", "name": "...", "description": "...", "days": N,
      "readings": [ [ {"book_id": 1, "chapter": 1}, ... ],   # day 1
                     [ ... ],                                 # day 2
                     ... ]
    }

This module has no GUI or database dependency.
"""
from reference_versification import REFERENCE

OT_BOOKS = range(1, 40)     # book_id 1..39
NT_BOOKS = range(40, 67)    # book_id 40..66
GOSPELS = (40, 41, 42, 43)  # Matthew, Mark, Luke, John


def _all_chapters(book_ids):
    """[(book_id, chapter), ...] in canonical reading order."""
    out = []
    for book_id in book_ids:
        n_chapters = len(REFERENCE[book_id - 1])
        for ch in range(1, n_chapters + 1):
            out.append((book_id, ch))
    return out


def _verse_count(book_id, chapter):
    return REFERENCE[book_id - 1][chapter - 1]


def _split_smart(chapters, days):
    """Smart split: balance the total number of VERSES assigned to each
    day (using each chapter's real verse count), not just the chapter
    count. A plain "N chapters per day" split can put a 176-verse chapter
    (Psalm 119) on the same day as several other long chapters while
    another day gets three 5-verse chapters — same chapter count, very
    different amount of actual reading. This walks the chapters in
    canonical order and closes out a day once its running verse total
    reaches that day's share of the whole plan's verses, while always
    reserving at least one chapter for every day that's still left so
    the plan still finishes in exactly `days` days.
    """
    n = len(chapters)
    if n == 0 or days <= 0:
        return []
    if n <= days:
        # Fewer chapters than days (a short book on a long plan) — one
        # chapter per day for as many days as there are chapters, the
        # rest are left as rest days.
        readings = [[{"book_id": b, "chapter": c}] for b, c in chapters]
        readings += [[] for _ in range(days - n)]
        return readings

    verse_counts = [_verse_count(b, c) for b, c in chapters]
    total_verses = sum(verse_counts)
    # Ideal cumulative verse count at the END of each day, evenly spaced
    # across the whole plan.
    targets = [total_verses * (d + 1) / days for d in range(days)]

    readings = []
    idx = 0
    cum = 0
    for d in range(days):
        remaining_days = days - d
        # Never take so many chapters today that a later day would be
        # left with none — always leave at least one chapter per
        # remaining day after today.
        max_take_idx = n - (remaining_days - 1)

        # Every day gets at least one chapter.
        cum += verse_counts[idx]
        day_chapters = [chapters[idx]]
        idx += 1

        # Keep adding chapters while doing so still keeps today's
        # running total under (or close to) today's target share.
        while idx < max_take_idx and cum + verse_counts[idx] <= targets[d]:
            cum += verse_counts[idx]
            day_chapters.append(chapters[idx])
            idx += 1

        readings.append([{"book_id": b, "chapter": c} for b, c in day_chapters])
    return readings


def _build_plans():
    plans = []

    whole = _all_chapters(list(OT_BOOKS) + list(NT_BOOKS))
    plans.append({
        "id": "bible365",
        "name": "መጽሐፍ ቅዱስ በዓመት",
        "description": "Whole Bible in a year — Genesis to Revelation, "
                        "a few chapters a day.",
        "days": 365,
        "readings": _split_smart(whole, 365),
    })

    nt = _all_chapters(list(NT_BOOKS))
    plans.append({
        "id": "nt90",
        "name": "አዲስ ኪዳን በ90 ቀናት",
        "description": "The New Testament in 90 days.",
        "days": 90,
        "readings": _split_smart(nt, 90),
    })

    gospels = _all_chapters(list(GOSPELS))
    plans.append({
        "id": "gospels30",
        "name": "አራቱ ወንጌላት በ30 ቀናት",
        "description": "Matthew, Mark, Luke & John in 30 days.",
        "days": 30,
        "readings": _split_smart(gospels, 30),
    })

    psalms = _all_chapters([19])
    plans.append({
        "id": "psalms31",
        "name": "መዝሙረ ዳዊት በ31 ቀናት",
        "description": "The Psalms in 31 days — roughly 5 a day.",
        "days": 31,
        "readings": _split_smart(psalms, 31),
    })

    proverbs = _all_chapters([20])
    plans.append({
        "id": "proverbs31",
        "name": "የምሳሌ መጽሐፍ በ31 ቀናት",
        "description": "One chapter of Proverbs a day for a month — "
                        "Proverbs has 31 chapters.",
        "days": 31,
        "readings": _split_smart(proverbs, 31),
    })

    return plans


PLANS = _build_plans()
PLANS_BY_ID = {p["id"]: p for p in PLANS}


def list_plans():
    """Summaries only (no day-by-day readings) — cheap to send to the UI."""
    return [
        {"id": p["id"], "name": p["name"], "description": p["description"],
         "days": p["days"]}
        for p in PLANS
    ]


def get_plan(plan_id):
    return PLANS_BY_ID.get(plan_id)
