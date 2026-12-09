#!/usr/bin/env python3
"""Fetch the reference rates shown in the site footer and write rates.json.

Why this exists
---------------
Commercial feeds (theFinancials and the like) charge a subscription for a
strip of rates that is mostly free government data. Everything published here
comes from the body that actually administers or publishes the rate, at no
cost and with no API key:

  SOFR, 30-Day Average SOFR  Federal Reserve Bank of New York (administrator)
  Prime (bank prime loan)    Federal Reserve Board, H.15 release
  Treasury CMT yields        U.S. Department of the Treasury

Deliberately NOT fetched: CME Term SOFR and SOFR swap rates. Those are the
two lines on a competitor's strip that are not free, and the reason the
subscription exists. CME's Term SOFR data licence states that website use is
not included and requires a separate negotiated licence; the ICE Swap Rate is
likewise licensed. Scraping them would not make publishing them lawful, so
the strip omits them rather than infringing.

This runs in CI, not in the browser: home.treasury.gov and federalreserve.gov
both refuse cross-origin requests, so a client-side version of this is
impossible without a paid proxy. Running it server-side also keeps the page
free of fetch-on-load jitter and leaves the numbers visible to crawlers.

Failure policy: a source that fails or returns an implausible value is
skipped, and the previous value for that rate is carried forward from the
existing rates.json. A bad fetch must never blank the strip or publish a
zero. Every outcome is recorded in rates.json under "status" so a failure is
visible in the committed file without reading CI logs.
"""
import datetime as dt
import json
import os
import re
import sys
import urllib.request

UA = "Mozilla/5.0 (compatible; ElbridgeRates/1.0; +https://elbridge.com/)"
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "..", "..", "rates.json")

# A rate outside its band is treated as a parse failure rather than a real
# move. These are deliberately wide -- they are here to catch "we parsed the
# footnote number by mistake", not to second-guess the market.
BANDS = {
    "sofr": (0.0, 12.0),
    "sofr_30d_avg": (0.0, 12.0),
    "prime": (2.0, 15.0),
    "ust_2y": (0.0, 15.0), "ust_5y": (0.0, 15.0), "ust_7y": (0.0, 15.0),
    "ust_10y": (0.0, 15.0), "ust_30y": (0.0, 15.0),
}


def get(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def plausible(key, val):
    lo, hi = BANDS[key]
    return isinstance(val, float) and lo <= val <= hi


# --------------------------------------------------------------------------
# SOFR and 30-Day Average SOFR -- New York Fed markets API.
#
# Two separate endpoints: the overnight rate and the "SOFR Averages and
# Index" series. They are published on different schedules (the averages lag
# the overnight rate by a day), so each carries its own effective date and
# they are not forced to agree.
# --------------------------------------------------------------------------
def fetch_sofr(out, status):
    try:
        d = json.loads(get("https://markets.newyorkfed.org/api/rates/secured/sofr/last/1.json"))
        row = d["refRates"][0]
        v = float(row["percentRate"])
        if plausible("sofr", v):
            out["sofr"] = v
            out["sofr_date"] = row["effectiveDate"][:10]
            status["sofr"] = "ok"
        else:
            status["sofr"] = "rejected: %r" % v
    except Exception as e:
        status["sofr"] = "error: %s" % e

    try:
        d = json.loads(get("https://markets.newyorkfed.org/api/rates/secured/sofrai/last/1.json"))
        row = d["refRates"][0]
        v = round(float(row["average30day"]), 3)
        if plausible("sofr_30d_avg", v):
            out["sofr_30d_avg"] = v
            out["sofr_avg_date"] = row["effectiveDate"][:10]
            status["sofr_30d_avg"] = "ok"
        else:
            status["sofr_30d_avg"] = "rejected: %r" % v
    except Exception as e:
        status["sofr_30d_avg"] = "error: %s" % e


# --------------------------------------------------------------------------
# Treasury par yield curve (CMT) -- Treasury's own XML feed.
#
# The feed is one month per request, so on the first business days of a month
# the current month can be empty or not yet posted; fall back to the previous
# month in that case. The last <entry> is the most recent business day.
#
# These are the official end-of-day constant maturity yields, NOT live
# intraday quotes. A subscription feed shows the latter, which is why our
# numbers will differ from a competitor's strip during the trading day. The
# footer says which it is rather than implying the data is live.
# --------------------------------------------------------------------------
TENORS = {"ust_2y": "BC_2YEAR", "ust_5y": "BC_5YEAR", "ust_7y": "BC_7YEAR",
          "ust_10y": "BC_10YEAR", "ust_30y": "BC_30YEAR"}


def fetch_treasury(out, status):
    base = ("https://home.treasury.gov/resource-center/data-chart-center/"
            "interest-rates/pages/xml?data=daily_treasury_yield_curve"
            "&field_tdr_date_value_month=%s")
    today = dt.date.today()
    months = [today.strftime("%Y%m"),
              (today.replace(day=1) - dt.timedelta(days=1)).strftime("%Y%m")]
    for ym in months:
        try:
            xml = get(base % ym)
        except Exception as e:
            status["treasury"] = "error: %s" % e
            continue
        entries = xml.split("<entry>")[1:]
        if not entries:
            continue
        last = entries[-1]

        def field(tag):
            m = re.search(r"<d:%s[^>]*>([^<]*)</d:%s>" % (tag, tag), last)
            return m.group(1).strip() if m else ""

        date = field("NEW_DATE")[:10]
        got = {}
        for key, tag in TENORS.items():
            raw = field(tag)
            try:
                v = float(raw)
            except ValueError:
                continue
            if plausible(key, v):
                got[key] = v
        if len(got) == len(TENORS) and date:
            out.update(got)
            out["ust_date"] = date
            status["treasury"] = "ok"
            return
        status["treasury"] = "incomplete for %s (%d/%d tenors)" % (ym, len(got), len(TENORS))
    status.setdefault("treasury", "no data")


# --------------------------------------------------------------------------
# Prime -- Federal Reserve Board H.15.
#
# H.15 is the published "bank prime loan" rate, which is what a loan document
# means by Prime. It is not derived here from the fed funds target: the
# +300bp relationship has held since 2008 but is a convention, not a rule,
# and a derived number would be wrong the day it stops holding.
#
# The release is an HTML table, one column per business day, most recent
# last. Parsing HTML is brittle, so the result is range-checked and, failing
# that, the previous value is carried forward -- Prime moves only when the
# FOMC moves, so a stale value is nearly always still correct, and a wrong
# one would not be.
# --------------------------------------------------------------------------
def fetch_prime(out, status):
    try:
        html = get("https://www.federalreserve.gov/releases/h15/")
    except Exception as e:
        status["prime"] = "error: %s" % e
        return
    # Work row by row rather than line by line. H.15 puts newlines *inside*
    # a <tr>, between its cells, so a line-bounded match finds the label and
    # stops before any of the numbers. The first CI run failed exactly here.
    rows = re.findall(r"<tr[^>]*>.*?</tr>", html, re.S | re.I)
    row = next((r for r in rows if "bank prime loan" in
                re.sub(r"<[^>]+>", " ", r).lower()), None)
    if row is None:
        status["prime"] = "row not found"
        return
    cells = re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.S | re.I)
    # Read the cells from the right: the most recent business day is the
    # last column, but it can be "n.a." before the day's figure is posted,
    # in which case the next column back is the right answer.
    v = None
    for cell in reversed(cells):
        txt = re.sub(r"<[^>]+>", " ", cell).replace("&nbsp;", " ")
        nums = re.findall(r"\d+\.\d+", txt)
        if nums:
            v = float(nums[-1])
            break
    if v is None:
        status["prime"] = "no numbers in row"
        return
    if plausible("prime", v):
        out["prime"] = v
        status["prime"] = "ok"
    else:
        status["prime"] = "rejected: %r" % v


def main():
    prev = {}
    if os.path.exists(OUT):
        try:
            prev = json.load(open(OUT, encoding="utf-8"))
        except Exception:
            prev = {}

    out, status = {}, {}
    fetch_sofr(out, status)
    fetch_treasury(out, status)
    fetch_prime(out, status)

    # Carry forward anything this run could not establish, so a single bad
    # fetch degrades to yesterday's number rather than to a hole in the page.
    carried = []
    for key in list(BANDS) + ["sofr_date", "sofr_avg_date", "ust_date"]:
        if key not in out and key in prev:
            out[key] = prev[key]
            carried.append(key)
    if carried:
        status["carried_forward"] = carried

    missing = [k for k in BANDS if k not in out]
    if missing:
        status["missing"] = missing

    out["status"] = status
    out["fetched_at"] = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2, sort_keys=True)
        f.write("\n")
    print(json.dumps(out, indent=2, sort_keys=True))

    # Exit non-zero only if nothing at all could be shown; a partial result
    # has already been carried forward and is safe to publish.
    return 1 if len(missing) == len(BANDS) else 0


if __name__ == "__main__":
    sys.exit(main())
