# Mutual Fund NAV vs Price Monitor

A free, auto-updating web dashboard for NEPSE-listed closed-end mutual funds. It compares each fund's market price (LTP) with its latest weekly and monthly NAV and shows the premium or discount.

* **Hosting:** GitHub Pages (free, public link, works on phone and desktop)
* **Data updates:** GitHub Actions runs `scraper/fetch_data.py` on a schedule and commits fresh data
* **No server, no database, no cost**

---

## 1. What is in this folder

```
mf-dashboard/
  index.html                        the dashboard page
  data/latest.json                  current snapshot (written by the scraper)
  data/history.csv                  one row per fund per trading day (builds discount history)
  data/run_log.txt                  recent scraper log, useful when something breaks
  scraper/fetch_data.py             downloads data, applies source fallbacks, writes data/
  scraper/parsers.py                all page parsing and calculations (the file to fix if a site changes)
  config/fund_managers.json         fund manager for each symbol (edit by hand)
  .github/workflows/update-data.yml the schedule
  tests/                            tests and saved page snapshots
  requirements.txt                  Python packages
```

## 2. Data sources and fallbacks

| What | First choice | If that fails |
|---|---|---|
| Weekly and monthly NAV | NepseAlpha `/mutual-fund-navs` | ShareSansar NAV table. For each fund the **newer** weekly NAV of the two is used. |
| Price, market hours (Sun to Thu, 11:00 to 15:00 NPT) | nepalstock.com live market | ShareSansar live trading, then NepseAlpha live prices |
| Price, outside market hours | ShareSansar live trading (last session's LTP) | NepseAlpha live prices, then the LTP on NepseAlpha's NAV page |

Fallbacks work fund by fund. If one source is missing a symbol, the next source fills it in. The source used for each fund's price shows when you hover over its LTP, and the footer shows the counts.

If every NAV source fails, the run stops **without overwriting** the previous data, so the page keeps showing the last good snapshot.

## 3. Setup (about 15 minutes, no coding needed)

### Step 1: Create a GitHub account
Go to https://github.com and sign up (free). Skip this if you already have one.

### Step 2: Create a repository
1. Click the **+** at the top right, then **New repository**.
2. Name it, for example `mf-nav-monitor`.
3. Choose **Public**. GitHub Pages is free only for public repositories. The data is public market data, so nothing confidential is exposed.
4. Leave everything else unticked and click **Create repository**.

### Step 3: Upload the files
1. On the new repository page, click **uploading an existing file**.
2. Unzip `mf-dashboard.zip` on your computer, open the `mf-dashboard` folder, select **everything inside it** (including the `.github` folder) and drag it into the browser.
   * On Mac, `.github` is hidden in Finder. Press **Cmd + Shift + .** to show hidden files.
   * On Windows, enable **View > Hidden items** in File Explorer.
3. Click **Commit changes**.
4. Check that you can see a `.github/workflows/update-data.yml` file in the repository. If it is missing, click **Add file > Create new file**, type `.github/workflows/update-data.yml` as the name, paste the contents of that file, and commit.

### Step 4: Allow the workflow to save data
1. Go to **Settings > Actions > General**.
2. Under **Workflow permissions**, select **Read and write permissions** and click **Save**.

### Step 5: Run the first update by hand
1. Open the **Actions** tab. If GitHub asks, click **I understand my workflows, go ahead and enable them**.
2. Click **Update mutual fund data** on the left, then **Run workflow > Run workflow**.
3. After about a minute it should show a green tick. Open the run and click **Fetch data** to read the log: it lists which sources worked.

### Step 6: Turn on GitHub Pages
1. Go to **Settings > Pages**.
2. Under **Build and deployment**, set Source to **Deploy from a branch**, Branch to **main** and folder to **/ (root)**. Click **Save**.
3. After a minute or two, the page shows your link, for example
   `https://YOUR-USERNAME.github.io/mf-nav-monitor/`
4. Share that link. Anyone can open it; no login needed.

That is all. From now on the workflow runs by itself.

## 4. Update schedule

| When (NPT) | Cron (UTC) | Why |
|---|---|---|
| Every 10 min, 10:45 to 15:35, Sun to Thu | `*/10 5-9 * * 0-4` | Live prices during the session |
| 17:15, Sun to Thu | `30 11 * * 0-4` | Final closing prices and any NAVs published in the day |
| 08:15 every day | `30 2 * * *` | Picks up weekly NAVs released on Friday or Saturday |

Things to know about GitHub's scheduler:
* Scheduled runs can start a few minutes late, sometimes 10 to 15 minutes at busy times. 10 minutes is a sensible interval; going below 5 is not allowed.
* The page itself reloads its data every 5 minutes, and whenever you come back to the tab.
* GitHub pauses schedules in a repository with no activity for 60 days. The data commits count as activity, so this should not happen while the scraper works. If it does, the Actions tab shows a button to re-enable.
* To change the timing, edit `.github/workflows/update-data.yml`. NPT is UTC plus 5:45.

## 5. Everyday maintenance

* **New fund listed:** it appears automatically once NepseAlpha or ShareSansar list it. Add its fund manager to `config/fund_managers.json`.
* **Fund manager names:** none of the sources publish these, so they live in `config/fund_managers.json`. Entries marked `"verify": true` (HLICF, MBLEF, NSY, RSY, RSY2) are best guesses and should be checked against the offer document.
* **Matured fund:** dropped automatically once its maturity date passes.
* **Stale NAV threshold:** `STALE_NAV_DAYS = 10` in `scraper/parsers.py`.
* **Outlier sensitivity:** `flag_outliers(..., z=1.5)` in `scraper/parsers.py`. A fund is flagged when its discount sits more than 1.5 standard deviations from the discount vs years-to-maturity trend line.

## 6. When a website changes (scraper fragility)

Scrapers depend on how each website builds its pages. When a site is redesigned, that source stops working. Thanks to the fallbacks, the dashboard usually keeps running on the other sources, and the yellow **Data notes** box on the page says which source failed.

**How to tell what broke:** open `data/run_log.txt` in the repository, or the latest run in the Actions tab. Lines with `ERROR` name the source and the reason.

**Where each source is read** (all in `scraper/parsers.py`):

| Source | Function | What it relies on |
|---|---|---|
| NepseAlpha NAVs | `parse_nepsealpha_navs` | `<div id="nepse_app_content" data-page="...">` containing JSON with `props.navs_trends`, and fields `weekly_nav`, `created_at` (weekly NAV date), `monthly_nav`, `monthly_nav_date`, `date_of_maturity`, `total_paid_up`, `type` = "Close End" |
| ShareSansar NAVs | `parse_sharesansar_navs` | JSON from `/mutual-fund-navs?draw=1&start=0&length=50&type=-1` with header `X-Requested-With: XMLHttpRequest`; fields `weekly_nav_price`, `weekly_date`, `monthly_nav_price`, `monthly_date`, `maturity_date`, `fund_size` |
| ShareSansar prices | `parse_sharesansar_live` | `/live-trading`, table `id="headFixed"`, columns found **by header name** (Symbol, LTP, % Change, Prev. Close...), time in `id="dDate"` |
| NepseAlpha prices | `parse_nepsealpha_live` | `/live-prices?symbols=A,B` JSON: `prices.SYMBOL.ltp`, `percent_change`, `time` |
| nepalstock.com | `fetch_nepse_live` (in `fetch_data.py`) and `parse_nepse_live` | The open-source `nepse` package (github.com/basic-bgnr/NepseUnofficialApi), method `getLiveMarket()` |

**Fixing one:**
1. Open the site in Chrome, right-click > **Inspect**, and look at the **Network** tab (filter by Fetch/XHR) to find where the numbers now come from, or at the **Elements** tab for the new table or attribute name.
2. Update the matching function in `scraper/parsers.py` (usually a field name, a table id, or a URL in `fetch_data.py`).
3. Save a fresh copy of the page into `tests/fixtures/`, run `python -m pytest -q`, then commit.

**nepalstock.com specifically:** NEPSE's website uses a rotating security token, and it sometimes blocks requests from servers outside Nepal (GitHub's servers are in the US). The `nepse` package handles the token. If NEPSE blocks GitHub entirely, the log shows `nepalstock.com live failed` every run and prices simply come from ShareSansar and NepseAlpha instead, which also update live. If the package itself stops installing, the workflow carries on without it.

**Cloudflare:** NepseAlpha and ShareSansar sit behind Cloudflare. The scraper uses `curl_cffi`, which presents itself like a normal Chrome browser and passes the standard checks. If Cloudflare starts showing a challenge page to GitHub's servers, the log says `Cloudflare challenge page`; the other sources then take over.

## 7. Running it on your own computer (optional)

```bash
pip install -r requirements.txt
pip install git+https://github.com/basic-bgnr/NepseUnofficialApi   # optional
python scraper/fetch_data.py                 # live data
python -m pytest -q                          # tests against saved snapshots
python -m http.server 8000                   # then open http://localhost:8000
```

Opening `index.html` by double-clicking will not load data (browsers block local file reads); use the local server above or the GitHub Pages link.

Test without internet, using the saved snapshots from 10 Dec 2026:

```bash
python scraper/fetch_data.py --offline tests/fixtures --now 2026-12-10T15:30
```

## 8. Calculations

* Premium/(Discount) vs weekly NAV % = (LTP minus Weekly NAV) / Weekly NAV x 100
* Premium/(Discount) vs monthly NAV % = (LTP minus Monthly NAV) / Monthly NAV x 100
* Years to maturity = (maturity date minus today) / 365.25
* Maturity buckets: under 2 years, 2 to 5 years, over 5 years
* NAV staleness: weekly NAV dated more than 10 days ago
* Average discount: simple average across funds with a price. Size-weighted: weighted by fund size.
* Fund size units = paid-up fund size / NRs. 10 face value
* History: one row per fund per trading day. Runs during the day overwrite that day's row, so after the close it holds the closing figures.

## 9. A note on data use

The dashboard reads public pages from NepseAlpha, ShareSansar and nepalstock.com at a low rate (a handful of requests every 10 minutes). Check each site's terms of use before using it for a commercial or client-facing service. If you need guaranteed uptime, a paid data feed is the more reliable long-term option.
