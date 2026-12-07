"""Solar Hijri (Jalali) calendar conversions for MailDaan.

One canonical implementation shared by the two layers that need it: the
storage layer (Jalali activity buckets of the analytics aggregates) and the
Excel reports (localized Jalali labels). Both must agree exactly, so the
conversion lives here once instead of being duplicated.

The base algorithm is the classic 979/12053 day count (Pournader/Toossi):
days are counted from 1600-01-01 (Gregorian) == 979-01-01 (Jalali), with a
33-year cycle of 12053 days (8 leap years). Month-finding is fixed so the
30th day of Esfand in a leap year maps to (12, 30): the unfixed classic
loop falls through and reports an invalid "month 1, day 366".

jalali_to_gregorian is the exact inverse; every day of 1900-2100 round-trips
(verified in development, no calendar library shipped).
"""

# Jalali month lengths: 31,31,31,31,31,31,30,30,30,30,30,(29|30).
_J_DAYS_IN_MONTH = (31, 31, 31, 31, 31, 31, 30, 30, 30, 30, 30, 29)
_G_DAYS_IN_MONTH = (31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)

# Persian (Jalali) month names, in calendar order.
JALALI_MONTHS = ("فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور",
                 "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند")


def _gregorian_leap(gy: int) -> bool:
    return (gy % 4 == 0 and gy % 100 != 0) or gy % 400 == 0


def jalali_leap(jy: int) -> bool:
    """True when the Jalali year has 366 days (Esfand 30 exists).

    The 33-year cycle starting at 979 carries its 8 leap years at positions
    0, 4, …, 28; position 32 is the short closing year of the cycle.
    """
    r = (jy - 979) % 33
    return r % 4 == 0 and r != 32


def jalali_month_length(jy: int, jm: int) -> int:
    if jm == 12:
        return 30 if jalali_leap(jy) else 29
    return _J_DAYS_IN_MONTH[jm - 1]


def gregorian_to_jalali(gy: int, gm: int, gd: int):
    """Gregorian date -> Jalali date as (year, month, day)."""
    gy2 = gy - 1600
    g_day_no = (365 * gy2 + (gy2 + 3) // 4 - (gy2 + 99) // 100
                + (gy2 + 399) // 400)
    for i in range(gm - 1):
        g_day_no += _G_DAYS_IN_MONTH[i]
    if gm > 2 and _gregorian_leap(gy):
        g_day_no += 1
    g_day_no += gd - 1

    j_day_no = g_day_no - 79
    j_np = j_day_no // 12053
    j_day_no %= 12053
    jy = 979 + 33 * j_np + 4 * (j_day_no // 1461)
    j_day_no %= 1461
    if j_day_no >= 366:
        jy += (j_day_no - 1) // 365
        j_day_no = (j_day_no - 1) % 365
    jm, jd = 1, j_day_no + 1
    for i in range(12):
        if j_day_no < _J_DAYS_IN_MONTH[i] or i == 11:
            jm, jd = i + 1, j_day_no + 1
            break
        j_day_no -= _J_DAYS_IN_MONTH[i]
    return jy, jm, jd


def jalali_to_gregorian(jy: int, jm: int, jd: int):
    """Jalali date -> Gregorian date as (year, month, day).

    The inverse of gregorian_to_jalali: the forward year count runs
    4-year blocks of 1461 days inside each 33-year cycle of 12053 days,
    the first year of a block being its leap year.
    """
    jdoy = sum(_J_DAYS_IN_MONTH[:jm - 1]) + jd - 1      # 0-based day of year
    n = jy - 979
    j_np, rem = divmod(n, 33)
    k, rr = divmod(rem, 4)
    d = k * 1461 + jdoy if rr == 0 else k * 1461 + 366 + (rr - 1) * 365 + jdoy
    j_day_no = j_np * 12053 + d

    g_day_no = j_day_no + 79
    gy = 1600 + 400 * (g_day_no // 146097)
    r = g_day_no % 146097
    if r > 36524:                        # 100-year block with its leap day
        r -= 1
        gy += 100 * (r // 36524)
        r %= 36524
        if r >= 365:
            r += 1
    gy += 4 * (r // 1461)
    r %= 1461
    if r > 365:                          # leap year of the 4-year block
        gy += (r - 1) // 365
        r = (r - 1) % 365
    # r is the 0-based day of the forward year (a Mar..Feb accumulation).
    mar1 = 31 + 28 + (1 if _gregorian_leap(gy) else 0)
    if r >= mar1:
        doy = r - mar1
        acc = 0
        for offset, mth in enumerate((3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 1, 2)):
            length = _G_DAYS_IN_MONTH[mth - 1]
            if mth == 2 and _gregorian_leap(gy + (1 if offset >= 10 else 0)):
                length += 1
            if doy < acc + length:
                return gy + (1 if offset >= 10 else 0), mth, doy - acc + 1
            acc += length
        return gy + 1, 2, doy - acc + 1
    if r < 31:
        return gy, 1, r + 1
    return gy, 2, r - 31 + 1


def jalali_month_key(day: str) -> str:
    """Local 'YYYY-MM-DD' -> Jalali day key 'jYYYY-MM-DD' (chronological)."""
    try:
        jy, jm, jd = gregorian_to_jalali(int(day[:4]), int(day[5:7]),
                                         int(day[8:10]))
    except (ValueError, IndexError):
        return ""
    return "j%04d-%02d-%02d" % (jy, jm, jd)


def jalali_bucket(day: str, granularity: str) -> str:
    """Local 'YYYY-MM-DD' -> Jalali bucket key.

    'jYYYY' (year), 'jYYYY-MM' (month), 'jYYYY-MM-DD' (day). The Jalali keys
    are zero-padded so chronological and lexicographic order agree, exactly
    like the Gregorian 'YYYY…' keys they replace in Persian mode.
    """
    key = jalali_month_key(day)
    if not key:
        return ""
    if granularity == "year":
        return key[:5]
    if granularity == "month":
        return key[:8]
    return key
