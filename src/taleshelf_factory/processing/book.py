import re

DIGITS = "零一二三四五六七八九"

END = set("。？！；!?;…")
SOFT = set("，：、,:")
CLOSE = set('」』】）》”’）"')
ARABIC = re.compile(r"(?<=第)[0-9]{1,4}(?=[章节回卷部篇])")


def integer(n):
    if not 0 <= n < 10000:
        raise ValueError("Only 4-digit chapter numbers are supported")
    if n == 0:
        return DIGITS[0]
    s = ""
    gap = False
    for unit, k in zip(("千", "百", "十", ""), (1000, 100, 10, 1), strict=True):
        d = n // k % 10
        if not d:
            gap = bool(s)
            continue
        if gap:
            s += "零"
        if not (d == 1 and k == 10 and not s):
            s += DIGITS[d]
        s += unit
        gap = False
    return s
