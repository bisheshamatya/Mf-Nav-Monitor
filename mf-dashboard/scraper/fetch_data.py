"""
Fetch NAVs and prices for NEPSE closed-end mutual funds and write:
  data/latest.json   current snapshot read by the dashboard
  data/history.csv   one row per fund per trading day (builds discount history)
  data/run_log.txt   last 200 lines of run logs

Source priority
  NAVs:   NepseAlpha (/mutual-fund-navs)  ->  ShareSansar NAV table (fallback / fill gaps)
  Prices, market hours:     nepalstock.com (via `nepse` library) -> ShareSansar live -> NepseAlpha live
  Prices, outside hours:    ShareSansar live (last session)       -> NepseAlpha live -> NepseAlpha NAV page

Usage
  python scraper/fetch_data.py                      # live run (what GitHub Actions does)
  python scraper/fetch_data.py --offline tests/fixtures --now "2026-12-10T15:30"
"""
from __future__ import annotations

import argparse
import csv
import json
import logging
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import parsers as P  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
CONFIG = ROOT / "config"

NEPSEALPHA_NAV_URL = "https://nepsealpha.com/mutual-fund-navs"
NEPSEALPHA_LIVE_URL = "https://nepsealpha.com/live-prices?symbols={symbols}"
SHARESANSAR_NAV_URL = "https://www.sharesansar.com/mutual-fund-navs?draw=1&start=0&length=50&type=-1"
SHARESANSAR_LIVE_URL = "https://www.sharesansar.com/live-trading"

log = logging.getLogger("mf")


# --------------------------------------------------------------------------- #
# HTTP
# --------------------------------------------------------------------------- #
class Http:
    """curl_cffi impersonates a real Chrome TLS fingerprint, which gets past the basic
    Cloudflare checks these sites use. Falls back to plain requests if unavailable."""

    def __init__(self):
        try:
            from curl_cffi import requests as cr
            self.s = cr.Session(impersonate="chrome")
            self.kind = "curl_cffi"
        except Exception:  # pragma: no cover
            import requests
            self.s = requests.Session()
            self.kind = "requests"
        self.s.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/131.0 Safari/537.36",
            "Accept-Language": "en-US,en;q=0.9",
        })

    def get(self, url, *, headers=None, referer=None, tries=3, timeout=30) -> str:
        h = dict(headers or {})
        if referer:
            h["Referer"] = referer
        last = None
        for attempt in range(1, tries + 1):
            try:
                r = self.s.get(url, headers=h, timeout=timeout)
                if r.status_code == 200 and r.text:
                    if "Just a moment" in r.text[:2000] and "cf-" in r.text[:5000]:
                        raise RuntimeError("Cloudflare challenge page")
                    return r.text
                raise RuntimeError(f"HTTP {r.status_code}")
            except Exception as e:  # noqa: BLE001
                last = e
                log.warning("GET %s failed (attempt %d/%d): %s", url, attempt, tries, e)
                time.sleep(2 * attempt)
        raise RuntimeError(f"{url}: {last}")


class OfflineHttp:
    """Serves saved snapshots instead of the network (for tests and demos)."""

    def __init__(self, folder: Path):
        self.f = Path(folder)
        self.kind = "offline"

    def get(self, url, **_):
        mapping = {
            "nepsealpha.com/mutual-fund-navs": "nepsealpha_mutual_fund_navs.html",
            "nepsealpha.com/live-prices": "nepsealpha_live_prices.json",
            "sharesansar.com/mutual-fund-navs": "sharesansar_mf_navs.json",
            "sharesansar.com/live-trading": "sharesansar_live_trading.html",
        }
        for key, name in mapping.items():
            if key in url:
                p = self.f / name
                if p.exists():
                    return p.read_text(encoding="utf-8")
        raise RuntimeError(f"offline: no fixture for {url}")


# --------------------------------------------------------------------------- #
# Source wrappers (each returns None on failure and logs why)
# --------------------------------------------------------------------------- #
def try_source(name, fn, warnings):
    t0 = time.time()
    try:
        out = fn()
        log.info("%-26s ok (%.1fs)", name, time.time() - t0)
        return out
    except Exception as e:  # noqa: BLE001
        msg = f"{name} failed: {e}"
        log.error(msg)
        warnings.append(msg)
        return None


def fetch_nepse_live(offline_dir: Path | None):
    """nepalstock.com live market through the open-source `nepse` package
    (github.com/basic-bgnr/NepseUnofficialApi), which handles NEPSE's token handshake."""
    if offline_dir is not None:
        p = offline_dir / "nepse_live_market.json"
        if not p.exists():
            raise RuntimeError("offline: no nepse fixture")
        return P.parse_nepse_live(json.loads(p.read_text()))
    from nepse import Nepse  # imported lazily so other sources still work if it is missing

    n = Nepse()
    n.setTLSVerification(False)  # nepalstock.com serves an incomplete certificate chain
    rows = n.getLiveMarket()
    res = P.parse_nepse_live(rows)
    try:
        st = n.isNepseOpen()
        if isinstance(st, dict):
            res["is_open"] = str(st.get("isOpen", "")).upper() == "OPEN"
    except Exception:  # noqa: BLE001
        pass
    if not res["prices"]:
        raise RuntimeError("empty live market (market may be closed)")
    return res


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
def load_managers():
    p = CONFIG / "fund_managers.json"
    if not p.exists():
        return {}
    data = json.loads(p.read_text(encoding="utf-8"))
    return {k: v for k, v in data.items() if not k.startswith("_")}


def read_history():
    p = DATA / "history.csv"
    if not p.exists():
        return []
    with p.open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def write_history(rows):
    p = DATA / "history.csv"
    with p.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=P.HISTORY_FIELDS)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in P.HISTORY_FIELDS})


def run(offline_dir: Path | None = None, now_npt: datetime | None = None) -> dict:
    DATA.mkdir(exist_ok=True)
    now_npt = now_npt or datetime.now(P.NPT)
    if now_npt.tzinfo is None:
        now_npt = now_npt.replace(tzinfo=P.NPT)
    http = OfflineHttp(offline_dir) if offline_dir else Http()
    warnings: list[str] = []
    log.info("Run at %s NPT using %s", now_npt.isoformat(timespec="minutes"), http.kind)

    # ---- NAVs ---------------------------------------------------------------
    na = try_source("NepseAlpha NAV", lambda: P.parse_nepsealpha_navs(
        http.get(NEPSEALPHA_NAV_URL)), warnings)
    ss = try_source("ShareSansar NAV", lambda: P.parse_sharesansar_navs(
        http.get(SHARESANSAR_NAV_URL, headers={"X-Requested-With": "XMLHttpRequest",
                                               "Accept": "application/json"},
                 referer="https://www.sharesansar.com/mutual-fund-navs")), warnings)
    if not na and not ss:
        raise SystemExit("No NAV source worked; keeping previous data/latest.json")
    navs = P.merge_navs(na or {}, ss or {}) if na else P.merge_navs(ss, {})
    symbols = sorted(navs)

    # ---- Prices -------------------------------------------------------------
    in_window = P.is_trading_window(now_npt)
    ss_live = try_source("ShareSansar live", lambda: P.parse_sharesansar_live(
        http.get(SHARESANSAR_LIVE_URL)), warnings)
    na_live = try_source("NepseAlpha live", lambda: P.parse_nepsealpha_live(
        http.get(NEPSEALPHA_LIVE_URL.format(symbols=",".join(symbols)),
                 headers={"X-Requested-With": "XMLHttpRequest"},
                 referer=NEPSEALPHA_NAV_URL)), warnings)

    order: list[tuple[str, dict | None]] = []
    if in_window:
        nepse_live = try_source("nepalstock.com live", lambda: fetch_nepse_live(offline_dir), warnings)
        order = [("nepalstock.com", nepse_live), ("ShareSansar", ss_live), ("NepseAlpha", na_live)]
    else:
        order = [("ShareSansar", ss_live), ("NepseAlpha", na_live)]
    if na:
        order.append(("NepseAlpha (NAV page)", P.nepsealpha_page_prices(na)))
    prices, used = P.combine_prices(order, symbols)
    primary_price_source = next((n for n, r in order if r and r.get("prices")), None)

    # Is the market actually open? Window check, refined by what the sources report
    reported = [r.get("is_open") for _, r in order if r and r.get("is_open") is not None]
    market_open = in_window and (reported[0] if reported else True)
    status_text = (ss_live or {}).get("status_text") or ("Market Open" if market_open else "Market Closed")
    if not in_window:
        status_text = "Market Closed"
    price_as_of = next((r.get("as_of") for _, r in order if r and r.get("as_of")), None)

    # ---- Build output --------------------------------------------------------
    today = now_npt.date()
    funds = P.build_funds(navs, prices, load_managers(), today)
    fit = P.flag_outliers(funds)
    summary = P.summarise(funds)

    missing_price = [f["symbol"] for f in funds if f["ltp"] is None]
    if missing_price:
        warnings.append("No price for: " + ", ".join(missing_price))

    latest = {
        "generated_at_npt": now_npt.strftime("%Y-%m-%d %H:%M"),
        "generated_at_utc": now_npt.astimezone(P.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "market": {"open": bool(market_open), "status_text": status_text, "price_as_of": price_as_of},
        "sources": {
            "nav_primary": "NepseAlpha" if na else "ShareSansar",
            "nav_fallback_used": bool(na and ss),
            "price_primary": primary_price_source,
            "price_counts": used,
        },
        "stale_nav_days": P.STALE_NAV_DAYS,
        "fit": fit,
        "summary": summary,
        "warnings": warnings,
        "funds": funds,
    }
    (DATA / "latest.json").write_text(json.dumps(latest, indent=1, ensure_ascii=False), encoding="utf-8")

    # history: keyed by the trading date of the prices
    trade_date = (price_as_of or "")[:10] or today.isoformat()
    try:
        datetime.fromisoformat(trade_date)
    except ValueError:
        trade_date = today.isoformat()
    write_history(P.upsert_history(read_history(), funds, trade_date))

    log.info("Wrote %d funds | market %s | prices: %s | warnings: %d",
             len(funds), "OPEN" if market_open else "closed", used, len(warnings))
    return latest


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline", help="folder of saved snapshots to use instead of the network")
    ap.add_argument("--now", help="pretend current Nepal time, e.g. 2026-12-10T12:00")
    a = ap.parse_args()

    DATA.mkdir(exist_ok=True)
    logfile = DATA / "run_log.txt"
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.StreamHandler(sys.stdout)])
    old = logfile.read_text(encoding="utf-8").splitlines()[-150:] if logfile.exists() else []
    buf = []

    class _Keep(logging.Handler):
        def emit(self, record):
            buf.append(self.format(record))

    h = _Keep()
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logging.getLogger().addHandler(h)
    try:
        now = datetime.fromisoformat(a.now).replace(tzinfo=P.NPT) if a.now else None
        run(Path(a.offline) if a.offline else None, now)
    finally:
        logfile.write_text("\n".join(old + buf)[-60000:] + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
