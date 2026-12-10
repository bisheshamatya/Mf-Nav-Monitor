"""Run with:  python -m pytest -q
Fixtures in tests/fixtures are real snapshots taken on 10 Dec 2026 (24 Mangsir 2083) after the close."""
import json
import sys
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scraper"))
import parsers as P  # noqa: E402

FX = ROOT / "tests" / "fixtures"


def read(name):
    return (FX / name).read_text(encoding="utf-8")


def test_nepsealpha_navs():
    navs = P.parse_nepsealpha_navs(read("nepsealpha_mutual_fund_navs.html"))
    assert len(navs) == 47                       # closed-end only (open-end schemes dropped)
    c = navs["C30MF"]
    assert c["weekly_nav"] == 9.95
    assert c["weekly_nav_date"] == "2026-11-27"  # 11 Mangsir 2083, converted from UTC timestamp
    assert c["monthly_nav"] == 10.07
    assert c["monthly_nav_label"] == "Kartik 2083"
    assert c["maturity_date"] == "2033-05-14"
    assert c["fund_size_npr"] == 750723900


def test_sharesansar_navs():
    navs = P.parse_sharesansar_navs(read("sharesansar_mf_navs.json"))
    assert len(navs) == 47
    assert navs["SEF"]["weekly_nav"] == 10.87
    assert navs["SEF"]["monthly_nav_label"] == "Kartik 2083"
    assert navs["MNMF2"]["weekly_nav"] is None   # blank value handled


def test_merge_prefers_newer_weekly_nav():
    na = {"X": {"symbol": "X", "weekly_nav": 10.0, "weekly_nav_date": "2026-11-27", "monthly_nav": 10.1}}
    ss = {"X": {"symbol": "X", "weekly_nav": 10.5, "weekly_nav_date": "2026-12-04", "monthly_nav": 9.0,
                "name": "Fund X"}}
    m = P.merge_navs(na, ss)["X"]
    assert m["weekly_nav"] == 10.5 and m["weekly_nav_source"] == "ShareSansar"
    assert m["monthly_nav"] == 10.1 and m["monthly_nav_source"] == "NepseAlpha"
    assert m["name"] == "Fund X"                 # blank filled from fallback
    ss["X"]["weekly_nav_date"] = "2026-10-02"    # older -> primary kept
    assert P.merge_navs(na, ss)["X"]["weekly_nav"] == 10.0


def test_sharesansar_live():
    live = P.parse_sharesansar_live(read("sharesansar_live_trading.html"))
    c = live["prices"]["C30MF"]
    assert (c["ltp"], c["prev_close"], c["change_pct"]) == (9.40, 9.16, 2.62)
    assert live["as_of"] == "2026-12-10 15:00:00"
    assert live["is_open"] is False


def test_nepsealpha_live():
    live = P.parse_nepsealpha_live(read("nepsealpha_live_prices.json"))
    assert live["prices"]["C30MF"]["ltp"] == 9.4
    assert "MSIP" not in live["prices"]          # null entries skipped


def test_nepse_library_rows():
    rows = [{"symbol": "C30MF", "lastTradedPrice": 9.4, "previousClose": 9.16, "percentageChange": 2.62,
             "openPrice": 9.2, "highPrice": 9.4, "lowPrice": 9.2, "totalTradeQuantity": 3000,
             "lastUpdatedDateTime": "2026-12-10T14:03:34"},
            {"symbol": "SEF", "lastTradedPrice": 10.06, "previousClose": 10.0}]
    live = P.parse_nepse_live(rows)
    assert live["prices"]["C30MF"]["ltp"] == 9.4
    assert live["prices"]["SEF"]["change_pct"] == 0.6  # derived from previous close


def test_price_priority():
    a = {"prices": {"A": {"ltp": 1.0}}}
    b = {"prices": {"A": {"ltp": 2.0}, "B": {"ltp": 3.0}}}
    chosen, used = P.combine_prices([("first", a), ("second", b), ("dead", None)], ["A", "B", "C"])
    assert chosen["A"]["ltp"] == 1.0 and chosen["A"]["source"] == "first"
    assert chosen["B"]["source"] == "second"
    assert "C" not in chosen and used == {"first": 1, "second": 1}


def test_premium_discount_formula():
    assert P.premium_discount(9.40, 9.95) == -5.53   # matches NepseAlpha's own figure
    assert P.premium_discount(11.45, 11.05) == 3.62  # premium
    assert P.premium_discount(None, 10) is None and P.premium_discount(9, 0) is None


def test_trading_window():
    npt = P.NPT
    assert P.is_trading_window(datetime(2026, 12, 10, 12, 0, tzinfo=npt))      # Thursday noon
    assert not P.is_trading_window(datetime(2026, 12, 10, 15, 30, tzinfo=npt))  # after close
    assert not P.is_trading_window(datetime(2026, 12, 11, 12, 0, tzinfo=npt))   # Friday
    assert P.is_trading_window(datetime(2026, 12, 13, 11, 0, tzinfo=npt))       # Sunday open


def test_build_and_summary():
    navs = P.merge_navs(P.parse_nepsealpha_navs(read("nepsealpha_mutual_fund_navs.html")),
                        P.parse_sharesansar_navs(read("sharesansar_mf_navs.json")))
    live = P.parse_sharesansar_live(read("sharesansar_live_trading.html"))
    prices, _ = P.combine_prices([("ShareSansar", live)], navs)
    funds = P.build_funds(navs, prices, {"C30MF": {"manager": "M"}}, date(2026, 12, 10))
    by = {f["symbol"]: f for f in funds}
    c = by["C30MF"]
    assert c["disc_weekly"] == -5.53 and c["disc_monthly"] == -6.65
    assert c["manager"] == "M" and c["fund_size_units"] == 75072390
    assert c["weekly_nav_age_days"] == 13 and c["weekly_nav_stale"] is True
    assert c["maturity_bucket"] == ">5y"
    # default order: deepest discount first
    discs = [f["disc_weekly"] for f in funds if f["disc_weekly"] is not None]
    assert discs == sorted(discs)
    P.flag_outliers(funds)
    s = P.summarise(funds)
    assert s["widest"]["disc"] == min(discs) and s["narrowest"]["disc"] == max(discs)
    assert s["count_premium"] == sum(1 for d in discs if d > 0)


def test_history_upsert():
    f = [{"symbol": "A", "ltp": 9.0, "weekly_nav": 10.0, "disc_weekly": -10.0}]
    rows = P.upsert_history([], f, "2026-12-10")
    rows = P.upsert_history(rows, [dict(f[0], ltp=9.5, disc_weekly=-5.0)], "2026-12-10")
    assert len(rows) == 1 and rows[0]["ltp"] == 9.5      # same day overwritten
    rows = P.upsert_history(rows, f, "2026-12-13")
    assert [r["date"] for r in rows] == ["2026-12-10", "2026-12-13"]


def test_full_offline_run(tmp_path, monkeypatch):
    import fetch_data as F
    monkeypatch.setattr(F, "DATA", tmp_path)
    out = F.run(FX, datetime(2026, 12, 10, 15, 30, tzinfo=P.NPT))
    assert out["summary"]["count"] == 47
    assert out["market"]["open"] is False
    assert json.loads((tmp_path / "latest.json").read_text())["funds"]
    assert (tmp_path / "history.csv").read_text().count("\n") == 48
