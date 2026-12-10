"""
Pure parsing and calculation functions.

Nothing in this file touches the network, so every function can be tested
against saved page snapshots (see tests/fixtures). If a source website changes
its layout, this is the file to fix.
"""
from __future__ import annotations

import html as html_lib
import json
import math
import re
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

NPT = ZoneInfo("Asia/Kathmandu")

# Market session (Nepal time). Python weekday(): Mon=0 ... Sun=6.
TRADING_WEEKDAYS = {6, 0, 1, 2, 3}  # Sunday to Thursday
MARKET_OPEN = time(11, 0)
MARKET_CLOSE = time(15, 0)

STALE_NAV_DAYS = 10


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #
def to_float(value):
    """Turn '1,234.50', ' 9.4 ', 9.4, None, '--' into a float or None."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return None if (isinstance(value, float) and math.isnan(value)) else float(value)
    text = str(value).replace(",", "").replace("%", "").strip()
    if text in {"", "-", "--", "N/A", "null"}:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def utc_iso_to_npt_date(value: str | None) -> str | None:
    """NepseAlpha stores dates as e.g. '2026-11-26T18:15:00.000000Z' (midnight NPT).
    Return the Nepal calendar date as 'YYYY-MM-DD'."""
    if not value:
        return None
    try:
        text = value.replace("Z", "+00:00")
        text = re.sub(r"\.(\d{6})\d*", r".\1", text)
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(NPT).date().isoformat()
    except ValueError:
        return value[:10]


def bs_month_label(ad_date: str | None) -> str | None:
    """'2026-11-16' -> 'Kartik 2083' (Bikram Sambat month of the NAV date)."""
    if not ad_date:
        return None
    try:
        import nepali_datetime  # optional dependency

        d = nepali_datetime.date.from_datetime_date(date.fromisoformat(ad_date[:10]))
        return d.strftime("%B %Y")
    except Exception:
        return None


def is_trading_window(now_npt: datetime) -> bool:
    """True if `now_npt` falls inside the regular session (Sun to Thu, 11:00 to 15:00)."""
    return now_npt.weekday() in TRADING_WEEKDAYS and MARKET_OPEN <= now_npt.time() <= MARKET_CLOSE


# --------------------------------------------------------------------------- #
# NAV sources
# --------------------------------------------------------------------------- #
def parse_nepsealpha_navs(page_html: str) -> dict[str, dict]:
    """NepseAlpha /mutual-fund-navs is an Inertia.js page: all data sits as JSON in
    <div id="nepse_app_content" data-page="...">. We read props.navs_trends."""
    soup = BeautifulSoup(page_html, "lxml")
    node = soup.find(id="nepse_app_content") or soup.find(attrs={"data-page": True})
    if node is None or not node.get("data-page"):
        raise ValueError("NepseAlpha: data-page attribute not found (layout changed?)")
    page = json.loads(html_lib.unescape(node["data-page"]))
    props = page.get("props", {})
    rows = props.get("navs_trends")
    if not isinstance(rows, list):
        # fall back to any list of dicts that carries weekly_nav
        rows = next((v for v in props.values()
                     if isinstance(v, list) and v and isinstance(v[0], dict) and "weekly_nav" in v[0]), None)
    if not rows:
        raise ValueError("NepseAlpha: navs_trends list not found")

    pe = props.get("pe_ratios") or {}
    out: dict[str, dict] = {}
    for r in rows:
        if str(r.get("type", "")).lower().replace("-", " ") not in {"close end", "closed end"}:
            continue
        sym = (r.get("symbol") or "").strip().upper()
        if not sym:
            continue
        monthly_date = utc_iso_to_npt_date(r.get("monthly_nav_date"))
        pe_val = pe.get(sym)
        if isinstance(pe_val, dict):
            pe_val = pe_val.get("pe") or pe_val.get("value")
        out[sym] = {
            "symbol": sym,
            "name": (r.get("name") or "").strip(),
            "fund_size_npr": to_float(r.get("total_paid_up")),
            "maturity_date": utc_iso_to_npt_date(r.get("date_of_maturity")),
            "weekly_nav": to_float(r.get("weekly_nav")),
            "weekly_nav_date": utc_iso_to_npt_date(r.get("created_at")),
            "monthly_nav": to_float(r.get("monthly_nav")),
            "monthly_nav_date": monthly_date,
            "monthly_nav_label": bs_month_label(monthly_date),
            "asset_equity_pct": to_float(r.get("asset_stock_market")),
            "asset_cash_pct": to_float(r.get("asset_cash")),
            "asset_fixed_income_pct": to_float(r.get("asset_fixed_income")),
            "expense_ratio_pct": to_float(r.get("expense_ratio")),
            "pe_ratio": to_float(pe_val),
            "ltp_hint": to_float((r.get("latest_todayprice") or {}).get("today_price")),
            "nav_source": "NepseAlpha",
        }
    if not out:
        raise ValueError("NepseAlpha: no closed-end funds parsed")
    return out


def parse_sharesansar_navs(json_text: str) -> dict[str, dict]:
    """ShareSansar /mutual-fund-navs?draw=1&start=0&length=50&type=-1 (DataTables JSON,
    needs header X-Requested-With: XMLHttpRequest). type=-1 means closed-end."""
    payload = json.loads(json_text)
    rows = payload.get("data") if isinstance(payload, dict) else payload
    if not rows:
        raise ValueError("ShareSansar NAV: empty data")
    out: dict[str, dict] = {}
    for r in rows:
        sym = (r.get("symbol") or "").strip().upper()
        if not sym:
            continue
        out[sym] = {
            "symbol": sym,
            "name": (r.get("companyname") or "").strip(),
            "fund_size_npr": to_float(r.get("fund_size")),
            "maturity_date": (r.get("maturity_date") or None),
            "weekly_nav": to_float(r.get("weekly_nav_price")),
            "weekly_nav_date": (r.get("weekly_date") or None),
            "monthly_nav": to_float(r.get("monthly_nav_price")),
            "monthly_nav_date": None,  # ShareSansar gives a BS month label, not a date
            "monthly_nav_label": (r.get("monthly_date") or None),
            "ltp_hint": to_float(r.get("close")),
            "nav_source": "ShareSansar",
        }
    return out


def merge_navs(primary: dict[str, dict], fallback: dict[str, dict]) -> dict[str, dict]:
    """Primary (NepseAlpha) wins, but for each fund the more recent weekly NAV is used,
    and any blank field is filled from the fallback (ShareSansar)."""
    merged: dict[str, dict] = {}
    for sym in sorted(set(primary) | set(fallback)):
        p, f = primary.get(sym), fallback.get(sym)
        if p is None:
            merged[sym] = dict(f)
            merged[sym]["weekly_nav_source"] = merged[sym]["monthly_nav_source"] = "ShareSansar"
            continue
        row = dict(p)
        row["weekly_nav_source"] = row["monthly_nav_source"] = "NepseAlpha"
        if f:
            if f.get("name"):
                row["name"] = f["name"]  # ShareSansar's names are properly capitalised
            for k, v in f.items():
                if row.get(k) in (None, "") and v not in (None, ""):
                    row[k] = v
            # weekly NAV: keep whichever is newer
            if f.get("weekly_nav") is not None and f.get("weekly_nav_date") and (
                p.get("weekly_nav") is None or not p.get("weekly_nav_date")
                or f["weekly_nav_date"] > p["weekly_nav_date"]
            ):
                row["weekly_nav"], row["weekly_nav_date"] = f["weekly_nav"], f["weekly_nav_date"]
                row["weekly_nav_source"] = "ShareSansar"
            if p.get("monthly_nav") is None and f.get("monthly_nav") is not None:
                row["monthly_nav"], row["monthly_nav_label"] = f["monthly_nav"], f.get("monthly_nav_label")
                row["monthly_nav_date"] = None
                row["monthly_nav_source"] = "ShareSansar"
        merged[sym] = row
    return merged


# --------------------------------------------------------------------------- #
# Price sources
# --------------------------------------------------------------------------- #
def parse_sharesansar_live(page_html: str) -> dict:
    """ShareSansar /live-trading. Table #headFixed with columns:
    S.No | Symbol | LTP | Point Change | % Change | Open | High | Low | Volume | Prev. Close.
    After the close it keeps showing the last session, with 'As of' time in #dDate."""
    soup = BeautifulSoup(page_html, "lxml")
    table = soup.find("table", id="headFixed")
    if table is None:
        raise ValueError("ShareSansar live: table#headFixed not found (layout changed?)")
    headers = [th.get_text(strip=True).lower() for th in table.select("thead th")]

    def col(*names):
        for n in names:
            for i, h in enumerate(headers):
                if h == n:
                    return i
        return None

    idx = {
        "symbol": col("symbol"), "ltp": col("ltp"), "change_pct": col("% change"),
        "open": col("open"), "high": col("high"), "low": col("low"),
        "volume": col("volume", "vol"), "prev_close": col("prev. close", "prev close"),
    }
    if idx["symbol"] is None or idx["ltp"] is None:
        raise ValueError(f"ShareSansar live: unexpected headers {headers}")

    prices = {}
    for tr in table.select("tbody tr"):
        cells = [td.get_text(strip=True) for td in tr.find_all("td")]
        if len(cells) <= idx["ltp"]:
            continue
        sym = cells[idx["symbol"]].upper()
        rec = {k: to_float(cells[i]) for k, i in idx.items() if i is not None and k != "symbol" and i < len(cells)}
        if rec.get("ltp") is None:
            continue
        prices[sym] = rec

    as_of = None
    d = soup.find(id="dDate")
    if d:
        as_of = d.get_text(strip=True) or None
    status = None
    for b in soup.find_all("button"):
        t = b.get_text(" ", strip=True)
        if "market" in t.lower():
            status = t
            break
    return {"prices": prices, "as_of": as_of, "status_text": status,
            "is_open": (status or "").lower().startswith("market open") if status else None}


def parse_nepsealpha_live(json_text: str) -> dict:
    """NepseAlpha /live-prices?symbols=A,B -> {"is_live": bool, "prices": {SYM: {...}|null}}"""
    payload = json.loads(json_text)
    prices = {}
    times = []
    for sym, rec in (payload.get("prices") or {}).items():
        if not rec or rec.get("ltp") is None:
            continue
        ltp = to_float(rec.get("ltp"))
        pct = to_float(rec.get("percent_change"))
        prev = None
        if ltp is not None and pct is not None and pct != -100:
            prev = round(ltp / (1 + pct / 100), 2)
        prices[sym.upper()] = {
            "ltp": ltp, "change_pct": pct, "open": to_float(rec.get("open")),
            "high": to_float(rec.get("high")), "low": to_float(rec.get("low")),
            "volume": to_float(rec.get("volume")), "prev_close": prev,
            "time": rec.get("time"),
        }
        if rec.get("time"):
            times.append(rec["time"])
    return {"prices": prices, "as_of": max(times) if times else None,
            "is_open": bool(payload.get("is_live")), "status_text": None}


def parse_nepse_live(rows) -> dict:
    """Output of the `nepse` library's Nepse().getLiveMarket() (nepalstock.com).
    Field names are read defensively because the library mirrors NEPSE's API."""
    prices = {}
    times = []
    for r in rows or []:
        sym = (r.get("symbol") or "").strip().upper()
        ltp = to_float(r.get("lastTradedPrice") or r.get("ltp"))
        if not sym or ltp is None:
            continue
        prev = to_float(r.get("previousClose") or r.get("previousDayClosePrice"))
        pct = to_float(r.get("percentageChange"))
        if pct is None and prev:
            pct = round((ltp - prev) / prev * 100, 2)
        t = r.get("lastUpdatedDateTime") or r.get("lastTradedTime")
        prices[sym] = {
            "ltp": ltp, "change_pct": pct, "prev_close": prev,
            "open": to_float(r.get("openPrice")), "high": to_float(r.get("highPrice")),
            "low": to_float(r.get("lowPrice")),
            "volume": to_float(r.get("totalTradeQuantity") or r.get("lastTradedVolume")),
            "time": t,
        }
        if t:
            times.append(str(t))
    return {"prices": prices, "as_of": max(times) if times else None, "is_open": None, "status_text": None}


def nepsealpha_page_prices(navs: dict[str, dict]) -> dict:
    """Last-resort prices: the LTP embedded in the NepseAlpha NAV page."""
    return {"prices": {s: {"ltp": r["ltp_hint"]} for s, r in navs.items() if r.get("ltp_hint") is not None},
            "as_of": None, "is_open": None, "status_text": None}


def combine_prices(results: list[tuple[str, dict]], symbols) -> tuple[dict, dict]:
    """Take each symbol's price from the first source (in priority order) that has it."""
    chosen, used = {}, {}
    for sym in symbols:
        for name, res in results:
            rec = (res or {}).get("prices", {}).get(sym)
            if rec and rec.get("ltp") is not None:
                chosen[sym] = dict(rec, source=name)
                used[name] = used.get(name, 0) + 1
                break
    return chosen, used


# --------------------------------------------------------------------------- #
# Calculations
# --------------------------------------------------------------------------- #
def premium_discount(ltp, nav):
    """(LTP - NAV) / NAV x 100. Negative = discount, positive = premium."""
    if ltp is None or nav in (None, 0):
        return None
    return round((ltp - nav) / nav * 100, 2)


def years_between(start: date, end_iso: str | None):
    if not end_iso:
        return None
    try:
        end = date.fromisoformat(end_iso[:10])
    except ValueError:
        return None
    return round((end - start).days / 365.25, 2)


def maturity_bucket(years):
    if years is None:
        return "Unknown"
    if years < 2:
        return "<2y"
    if years <= 5:
        return "2-5y"
    return ">5y"


def flag_outliers(funds: list[dict], key="disc_weekly", z=1.5):
    """Fit discount = a + b * years_to_maturity (least squares). Funds whose residual is
    more than `z` standard deviations from the line are flagged as outliers."""
    pts = [(f["years_to_maturity"], f[key]) for f in funds
           if f.get("years_to_maturity") is not None and f.get(key) is not None]
    for f in funds:
        f["outlier"] = False
        f["fit_residual"] = None
    if len(pts) < 5:
        return None
    n = len(pts)
    mx = sum(p[0] for p in pts) / n
    my = sum(p[1] for p in pts) / n
    sxx = sum((p[0] - mx) ** 2 for p in pts)
    b = sum((p[0] - mx) * (p[1] - my) for p in pts) / sxx if sxx else 0.0
    a = my - b * mx
    res = [p[1] - (a + b * p[0]) for p in pts]
    sd = math.sqrt(sum(r * r for r in res) / (n - 2)) if n > 2 else 0.0
    for f in funds:
        if f.get("years_to_maturity") is None or f.get(key) is None:
            continue
        r = f[key] - (a + b * f["years_to_maturity"])
        f["fit_residual"] = round(r, 2)
        f["outlier"] = bool(sd and abs(r) > z * sd)
    return {"intercept": round(a, 4), "slope": round(b, 4), "resid_sd": round(sd, 4), "z": z}


def build_funds(navs: dict[str, dict], prices: dict[str, dict], managers: dict, today: date) -> list[dict]:
    funds = []
    for sym, n in navs.items():
        p = prices.get(sym, {})
        ltp = p.get("ltp")
        ytm = years_between(today, n.get("maturity_date"))
        if ytm is not None and ytm < 0:
            continue  # matured scheme, no longer trades
        wk_date = n.get("weekly_nav_date")
        age = (today - date.fromisoformat(wk_date[:10])).days if wk_date else None
        mgr = managers.get(sym, {})
        size = n.get("fund_size_npr")
        funds.append({
            "symbol": sym,
            "name": n.get("name"),
            "manager": mgr.get("manager") if isinstance(mgr, dict) else mgr,
            "fund_size_npr": size,
            "fund_size_units": round(size / 10) if size else None,  # face value NRs. 10
            "maturity_date": n.get("maturity_date"),
            "years_to_maturity": ytm,
            "maturity_bucket": maturity_bucket(ytm),
            "ltp": ltp,
            "prev_close": p.get("prev_close"),
            "change_pct": p.get("change_pct"),
            "volume": p.get("volume"),
            "price_time": p.get("time"),
            "price_source": p.get("source"),
            "weekly_nav": n.get("weekly_nav"),
            "weekly_nav_date": wk_date,
            "weekly_nav_age_days": age,
            "weekly_nav_stale": bool(age is None or age > STALE_NAV_DAYS),
            "weekly_nav_source": n.get("weekly_nav_source"),
            "monthly_nav": n.get("monthly_nav"),
            "monthly_nav_date": n.get("monthly_nav_date"),
            "monthly_nav_label": n.get("monthly_nav_label"),
            "monthly_nav_source": n.get("monthly_nav_source"),
            "disc_weekly": premium_discount(ltp, n.get("weekly_nav")),
            "disc_monthly": premium_discount(ltp, n.get("monthly_nav")),
            "asset_equity_pct": n.get("asset_equity_pct"),
            "asset_cash_pct": n.get("asset_cash_pct"),
            "asset_fixed_income_pct": n.get("asset_fixed_income_pct"),
            "expense_ratio_pct": n.get("expense_ratio_pct"),
            "pe_ratio": n.get("pe_ratio"),
        })
    funds.sort(key=lambda f: (f["disc_weekly"] is None, f["disc_weekly"] if f["disc_weekly"] is not None else 0))
    return funds


def summarise(funds: list[dict]) -> dict:
    with_d = [f for f in funds if f.get("disc_weekly") is not None]
    if not with_d:
        return {"count": len(funds)}
    vals = sorted(f["disc_weekly"] for f in with_d)
    mid = len(vals) // 2
    median = vals[mid] if len(vals) % 2 else (vals[mid - 1] + vals[mid]) / 2
    widest = min(with_d, key=lambda f: f["disc_weekly"])
    narrowest = max(with_d, key=lambda f: f["disc_weekly"])
    size_w = [(f["disc_weekly"], f["fund_size_npr"]) for f in with_d if f.get("fund_size_npr")]
    wavg = sum(d * s for d, s in size_w) / sum(s for _, s in size_w) if size_w else None
    mon = [f["disc_monthly"] for f in funds if f.get("disc_monthly") is not None]
    return {
        "count": len(funds),
        "count_priced": len(with_d),
        "avg_disc_weekly": round(sum(vals) / len(vals), 2),
        "median_disc_weekly": round(median, 2),
        "size_weighted_disc_weekly": round(wavg, 2) if wavg is not None else None,
        "avg_disc_monthly": round(sum(mon) / len(mon), 2) if mon else None,
        "widest": {"symbol": widest["symbol"], "disc": widest["disc_weekly"]},
        "narrowest": {"symbol": narrowest["symbol"], "disc": narrowest["disc_weekly"]},
        "count_premium": sum(1 for v in vals if v > 0),
        "count_stale_nav": sum(1 for f in funds if f.get("weekly_nav_stale")),
    }


HISTORY_FIELDS = ["date", "symbol", "ltp", "weekly_nav", "weekly_nav_date",
                  "monthly_nav", "disc_weekly", "disc_monthly"]


def upsert_history(existing_rows: list[dict], funds: list[dict], trade_date: str) -> list[dict]:
    """One row per (trade_date, symbol). Re-running during the day overwrites that
    day's row, so the last run after the close leaves the closing figures."""
    keep = [r for r in existing_rows if r.get("date") != trade_date]
    for f in funds:
        if f.get("ltp") is None:
            continue
        keep.append({k: ("" if f.get(k) is None else f.get(k)) for k in HISTORY_FIELDS if k not in ("date",)}
                    | {"date": trade_date})
    keep.sort(key=lambda r: (r["date"], r["symbol"]))
    return keep
