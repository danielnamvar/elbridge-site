#!/usr/bin/env python3
"""Render rates.json into the footer block of every built page.

    python3 apply_rates.py <site-dir>

The built pages carry a pair of markers:

    <!--RATES:START--> ... <!--RATES:END-->

and everything between them is replaced. One renderer serves both the local
build (build.py calls this after writing the files) and CI (the scheduled
workflow calls it after fetching), so the markup can never drift between the
two. The values are written into the HTML rather than fetched by the page:
the numbers are then in the document a crawler sees, they cost no request,
and they cannot reflow the footer after paint.
"""
import glob
import html
import json
import os
import re
import sys

MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
          "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

# label, json key, decimal places, which date applies to it
# Overnight SOFR is fetched and kept in rates.json, but not shown. It is a
# single day's print -- noisy, and it spikes on quarter-end repo mechanics --
# and essentially nothing is priced off it. Floating CRE debt prices off Term
# SOFR, which is licensed and cannot be published here, so the 30-day average
# is the closest free stand-in and the only SOFR worth a slot.
CELLS = [
    ("SOFR 30-Day Avg", "sofr_30d_avg", 3, "sofr_avg_date"),
    ("Prime",       "prime",        2, None),
    ("UST 2Y",      "ust_2y",       2, "ust_date"),
    ("UST 5Y",      "ust_5y",       2, "ust_date"),
    ("UST 7Y",      "ust_7y",       2, "ust_date"),
    ("UST 10Y",     "ust_10y",      2, "ust_date"),
    ("UST 30Y",     "ust_30y",      2, "ust_date"),
]


def pretty(iso):
    """2026-12-03 -> 3 Dec 2026."""
    try:
        y, m, d = iso.split("-")
        return "%d %s %s" % (int(d), MONTHS[int(m) - 1], y)
    except Exception:
        return iso or ""


def render(data):
    cells = []
    dates = []
    for label, key, dp, datekey in CELLS:
        val = data.get(key)
        if not isinstance(val, (int, float)):
            continue
        when = data.get(datekey) if datekey else None
        if when:
            dates.append(when)
        # The per-series date rides on the cell's title rather than the face
        # of the strip: the series publish on different schedules, so one
        # headline date would be wrong for some of them, but eight dates on
        # screen would be noise.
        t = ' title="%s as of %s"' % (html.escape(label), pretty(when)) if when else ""
        cells.append(
            '<div class="rt"%s><dt>%s</dt>'
            '<dd>%.*f<span class="pc">%%</span></dd></div>'
            % (t, html.escape(label), dp, val)
        )

    if not cells:
        return ('<!--RATES:START--><!-- no rates available --><!--RATES:END-->')

    asof = pretty(max(dates)) if dates else ""
    asof_html = ('<span class="rates-as">Latest published &middot; %s</span>'
                 % html.escape(asof)) if asof else ""

    return (
        '<!--RATES:START-->'
        '<section class="rates" aria-labelledby="rates-t">'
        '<div class="rates-head">'
        '<h2 class="rates-t" id="rates-t">Reference Rates</h2>'
        + asof_html +
        '</div>'
        '<dl class="rates-row">' + "".join(cells) + '</dl>'
        '<p class="rates-note">Official published rates, not live quotes, and '
        'not an offer or quote of terms. Sources and the full note are on the '
        '<a href="/legal" data-go="legal">Legal</a> page.</p>'
        '</section>'
        '<!--RATES:END-->'
    )


def main():
    site = sys.argv[1] if len(sys.argv) > 1 else "."
    data_path = os.path.join(site, "rates.json")
    if not os.path.exists(data_path):
        print("apply_rates: no rates.json at %s -- leaving pages untouched" % data_path)
        return 0
    data = json.load(open(data_path, encoding="utf-8"))

    block = render(data)
    pat = re.compile(r"<!--RATES:START-->.*?<!--RATES:END-->", re.S)

    targets = [os.path.join(site, "index.html")]
    targets += sorted(glob.glob(os.path.join(site, "*", "index.html")))

    changed = 0
    for path in targets:
        if not os.path.exists(path):
            continue
        src = open(path, encoding="utf-8").read()
        if not pat.search(src):
            print("apply_rates: no marker in %s -- skipped" % path)
            continue
        new = pat.sub(lambda _m: block, src, count=1)
        if new != src:
            open(path, "w", encoding="utf-8").write(new)
            changed += 1
    print("apply_rates: updated %d of %d pages" % (changed, len(targets)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
