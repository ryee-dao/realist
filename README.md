# Realist

Home-sale analytics for Philadelphia, New York City and Chicago, built from public records and refreshed every day by an automated pipeline.

**Live site: https://ryandao.dev/realist/**

Realist shows what homes actually sold for, and helps turn that into a shortlist:

- **Find areas**: set a budget and weight what matters (yield, growth, entry price, market activity, reported incidents) to get a ranked list with the reasons for each rank.
- **Areas**: every neighbourhood ranked and mapped by price, growth, rent and gross rental yield, with police-reported incidents shown beside the rank (not in it).
- **Market**: median prices, price per square foot and sales volume over time, by home type.
- **Price drivers** (Philadelphia): what moves recorded sale prices, and how close a model gets compared with the assessor's value.
- **Crime**: police-reported incidents by neighbourhood, next to sale prices.
- **Recent sales**: individual sales compared with what is typical nearby.
- **Explore**: every recorded sale, queried in the browser with DuckDB: a filter-and-group builder, one-click questions, a SQL editor, charts and CSV download, with the query kept in a shareable link.

No demographic data is used anywhere; areas are compared only on prices, rents, sales and reported incidents. The public [Data Engine page](https://ryandao.dev/realist/#/engine) replays the newest records the engine read on its latest run, with the verdict each got, and reports what each run read, kept and rejected and which quality checks it passed. Its intake panel also shows the newest homes for sale the listing harvest took in, at their asking prices, with what it did with each (new, merged across listing sites, price changed, not seen lately, or taken off as no longer for sale). That feed comes from `<city>/listings-intake.json`, which `engine/listings_intake.py` writes next to the listing cards with only addresses, dates, asking prices, home types and a count of the sites listing each home. It never names a listing site or links to one.

It runs with no server and no database bill. A scheduled GitHub Actions job runs the engine, stores the results in this repository, and publishes a static site to GitHub Pages.

## How it works

```
 open-data APIs ──▶ engine (Python) ──▶ store (data branch) ──▶ analytics JSON ──▶ static site (GitHub Pages)
   3 cities          harvest, validate     one CSV per city        quality gate       React + TypeScript
                                           per month
```

1. **Harvest.** One adapter per city pulls from the official open-data API. Requests are paced, retried with backoff, and skipped when the source has not changed since the last run. In Philadelphia, sales newer than the latest published deeds come from the city's property records, matched by deed document number.
2. **Validate.** Every record is mapped to one schema. A record is kept only if it has a valid sale date, a price of at least $10,000, a residential home type, and covers a single property. Every rejection is counted by reason.
3. **Store.** Sales are upserted into one gzipped CSV per city per month on the `data` branch. Files are written deterministically, so a month with no upstream change produces no diff.
4. **Analyse.** Monthly and quarterly statistics are rebuilt for each city, home type and area. The most recent months are left out until they hold at least 90% of the sales of the same month a year earlier.
5. **Context.** Police-reported incidents are counted per 500 m grid cell by the source APIs, residents come from Census block groups, and rents from three public sources (see Methods). Residents and incidents are counted in the same catchments, so rates and populations line up: the official outlines where the project holds them (Philadelphia neighbourhoods, Chicago community areas; a point outside every outline, such as a suburb across the Chicago city limit, counts nowhere), otherwise (New York) everything nearer to an area's centre than to any other area's.
6. **Quality gate.** The run fails, and the site is not updated, if records were lost, the data is stale, a median is implausible, or location coverage drops.

The Explore page loads DuckDB-WASM (self-hosted, only on that page) and queries `<city>/sales.parquet` over HTTP range requests when the engine wrote it, otherwise the gzipped CSV of the same sales (the last three years by default on small screens).

### Methods

The pure statistics live in `engine/stats.py` (standard library only).

- **Price growth.** Where an area has at least 100 usable repeat sales (and 25 sales at each end of the comparison), growth comes from a Bailey-Muth-Nourse repeat-sales index on 12-month periods: pairs of sales of the same home, at least a year apart, with co-ops, multi-unit parcels and changes beyond about 40% a year left out. Otherwise it falls back to the change in median. A citywide index is published too.
- **Median range.** Each area's 12-month median comes with a distribution-free 95% range from order statistics. The one-year change in median needs at least 20 sales in both years.
- **Incident rates.** Rates are shrunk toward the city rate with global empirical Bayes (Marshall 1991), so a small catchment does not swing on a few incidents. The unadjusted rate and the count behind it are kept alongside; a violent grade resting on under 50 incidents is greyed. Property incidents are shown as a count (thefts are counted where they happen, so shopping streets and downtowns read high per resident) and get no grade. Incidents are not part of the Areas tier; Find areas weights the violent rate only, at the visitor's choice. Rates are never compared across cities, which classify offences differently.
- **Incident change.** A year-on-year change is shown only when it is bigger than an ordinary year's swing for an area of that size: |ln(now / before)| > 1.96 × sqrt(swing × (1/now + 1/before)), with 10+ incidents each side. The swing (each city's over-dispersion, 6.4 to 9.1 times what chance alone gives) was measured once on the three year pairs before the latest change (`tools/incident_swing.py`) and is fixed in `engine/context.py`. New York's comparison ends three months before the latest data, as complaints filed late leave the newest months short.
- **Why a 1-year price change moved.** `engine/price_why.py` splits each area's change in median into a like-for-like part (sale prices against the citywide median of similar homes: type, size band, age band and, in Philadelphia, bedrooms) and a mix part (which homes happened to sell). The site says "too few comparable sales" when the change's likely range includes no change, "mostly different kinds of homes" when the mix part is 60% or more, and otherwise that similar homes sold for more (or less). It describes the past year only.
- **Rent.** Each area's rent combines two figures that measure different things. *Asking rent* is Zillow's Observed Rent Index for the area's ZIP codes (weighted by where its sales are), this month; its one-year change is the rent trend. *Rent paid* is the Census Bureau's American Community Survey 5-year median gross rent (B25064, rent plus utilities; by bedrooms from B25031), by tract. Each tract counts with its renter-occupied homes (B25003) times the share of its residents in the area's catchment, and the margin of error is carried through approximately; a figure is left out when its margin exceeds 25% of the estimate, fewer than 300 renter homes or 60% coverage stand behind it, or a quarter of the weight sits in tracts capped at $3,500+. The survey's dollars are already those of its last year, so the figure is brought to today by the area's asking-rent change since that year's average. The headline is the midpoint of the two where they roughly agree. Where they differ by over 25%, and always in New York (asking rents there run about 1.45 times what tenants report), the headline is the asking rent for new leases and the tenant figure is shown beside it, never averaged; both ends are kept as a range (and a yield range). Rents are ZIP-wide: an area holding under a quarter of its ZIP codes' sales has its rent shown muted. Where only one exists it is used and named. HUD's Small Area Fair Market Rents (a 40th percentile of what recent movers pay, by ZIP and bedrooms, read with a HUD USER token in `HUD_CENSUS_API_KEY`) give the by-bedroom line and a cross-check but do not move the headline; New York has only a metro-wide figure. Without a `CENSUS_API_KEY` the Census API refuses data queries, so the engine reads the Bureau's ACS Summary File instead; both are re-checked at most monthly.
- **Net yield.** A rule of thumb: half the gross yield (the investors' "50% rule" for taxes, insurance, repairs, vacancy and management).
- **Price drivers.** A hedonic regression on log price (`engine/model.py`): floor and lot area, age, rooms, condition and quality ratings, building form and fittings from the city's property records, plus neighbourhood and sale-quarter fixed effects and the typical gap of the 15 nearest sales in the two years before. Missing values get their own level; extreme residuals are trimmed and the model refitted once; intervals use standard errors clustered by neighbourhood (CR1), since sales in one neighbourhood are not independent, and an effect whose interval crosses zero is shown as "not clear". It is fitted on sales through 2024 and scored on later sales against the assessor's value certified before each sale and an area price-per-square-foot rule; the error-by-price table groups sales by each estimate's own price band, not the sale price. Characteristics are the current record, not the record at the time of sale, so a sale whose parcel sold again within three years (possibly bought before a renovation, and rated as the renovated home) is left out of every fit; the rule does not look at either price; the backtest's fits only see resales up to their training end. Sales from the last three years cannot be flagged yet, so `currentRecord.preRenovation.oldEnough` repeats the condition effects on sales old enough to be.

### Data sources

| City | Source | Publisher |
| --- | --- | --- |
| Philadelphia | Real estate transfers, joined to property assessments | City of Philadelphia (OpenDataPhilly) |
| Philadelphia | Neighborhood boundaries | OpenDataPhilly |
| New York City | Citywide annualized and rolling calendar sales | NYC Department of Finance (NYC Open Data) |
| New York City | Recent deeds from the city register (ACRIS), classified with PLUTO, until Finance publishes them | NYC Department of Finance, Department of City Planning |
| Chicago | Assessor parcel sales, parcel universe, addresses, characteristics | Cook County Assessor's Office |
| All | Reported crime incidents | Philadelphia, New York City and Chicago police departments |
| All | Residents per block group (2020 Census) | U.S. Census Bureau |
| All | Observed Rent Index by ZIP code (asking rents) | Zillow Research |
| All | Median gross rent by tract, overall and by bedrooms; renter-occupied homes (American Community Survey 5-year) | U.S. Census Bureau |
| Philadelphia, Chicago | Small Area Fair Market Rents by ZIP code and bedrooms (New York: metro-wide only) | U.S. Department of Housing and Urban Development |
| All | For-sale listings by ZIP code: inventory, new listings, median list price, share with a price cut (asking-side, shown apart from recorded sales) | Zillow Research |

## Run it yourself

The engine needs Python 3.11+ and no other packages; `duckdb` (Parquet export for the Explore page) and `pillow` (listing photo crops) are optional. The site needs Node 20+.

```bash
# 1. Harvest and build the site's data (the first run pulls the full history and takes a while)
python -m engine run
python -m engine run --city philadelphia   # one city only
python -m engine run --full                # re-pull the whole history
python -m engine run --rebuild --city philadelphia   # wipe one city's stored sales and pull it again
python -m engine build                     # rebuild the site data from the store, no network

# 2. Run the site
cd web
npm install
npm run dev        # http://localhost:3000
npm run build      # static files in web/dist

# Tests
python -m unittest discover -s engine/tests
```

The store is written to `store/` and the site's data to `web/public/data/`. Both are git-ignored on `main`; the pipeline keeps the store on the `data` branch.

## Deployment

`.github/workflows/pipeline.yml` runs daily, on pushes to `main`, and on demand (with an optional full re-pull). It restores the store from the `data` branch, runs the tests and the engine, commits any new data, builds the site and deploys it to GitHub Pages.

One-time setup: in the repository settings, set **Pages → Build and deployment → Source** to **GitHub Actions**. Optionally add a `SOCRATA_APP_TOKEN` secret to raise API rate limits.

**Security setup.** Add a `REALIST_CACHE_KEY` secret (a long random string, for example `openssl rand -base64 48 | gh secret set REALIST_CACHE_KEY`). The listing snapshots and the photo hold travel between runs in the Actions cache, and in a public repository a pull-request workflow can restore the default branch's caches; `.github/scripts/sealed-cache.sh` encrypts them with this key, which pull requests from forks never receive. Without it the caches are stored unencrypted and each run warns. Also set **Settings → Actions → General → Fork pull request workflows** to require approval for all outside collaborators.

### Newly listed homes

The listing harvester reads public, server-rendered pages without API keys, identifying itself as `Realist/2.0 (public housing data research)`. It fetches only paths that the publisher's robots.txt allows for a generic crawler, waits at least one second between requests, and stops at small page budgets. When a publisher answers HTTP 403 or 429, or serves a bot-check page, the harvester backs off. It does not retry around a refusal, switch user agents, or use proxies. The harvester records photo URLs and does not download images. The one exception is listings queued for photo analysis. Their photos are fetched under the same rules, shrunk to at most 1024 px and held privately for a short time. They are never published and are deleted once the listing has been analysed. Only tight defect crops are published.

| Publisher | Philadelphia | NYC | Chicago | List date from |
|---|:-:|:-:|:-:|---|
| Movoto | ✓ | ✓ | ✓ | search results (up to 8 pages) |
| Weichert | ✓ | ✓ | ✓ | each property page's listing history (up to 16) |
| Coldwell Banker Realty | ✓ | ✓ | ✓ | each property page's `datePosted` (up to 16) |
| EveryHome | ✓ | | | search cards |
| @properties | | | ✓ | the Chicagoland just-listed search (one page) |
| OneKey MLS | | ✓ | | five borough/area result pages, 30 listings each |
| Northrop Realty | ✓ | | | Philadelphia property pages, with a five-second interval |
| Corcoran Urban Real Estate | | | ✓ | published listing history on Chicago property pages |
| Trulia | ✓ | ✓ | ✓ | Patchright search pages on the hosted scout; paused for local HTTP rotation |

GitHub uses Patchright with the Ubuntu runner’s Google Chrome for all publisher search, detail and gallery pages, including a site build that needs to refill a missing snapshot. Both transports use the same publisher cooldowns. Local harvesting defaults to HTTP. With Google Chrome installed, run `python -m pip install -r engine/listing_sources/requirements-browser.txt` and set `REALIST_LISTING_TRANSPORT=patchright` to reproduce the hosted reader.

Each run reads one publisher per city: the eligible publisher that was tried longest ago. It moves on to the next publisher only when that read fails or finds no listings. Every publisher therefore gets a turn before any publisher repeats. A refusal (403/429 or a bot-check page) puts that publisher on a cool-down of 1 day, then 3 days, then 7 days for each further consecutive refusal. A success clears the cool-down. Each city's `harvest-state.json` keeps, for each publisher, the last attempt, the last success, the consecutive failures, any cool-down, and the last error. A city snapshot's `attention` list names publishers that are paused, cooling down, or have failed three runs in a row. In Actions, these show up as warnings.

```bash
python3 -m engine.live_listings                               # one publisher per city, by rotation
python3 -m engine.live_listings --city chicago --source atproperties --details 40
python3 -m engine.live_listings --source everyhome --output /tmp/realist-listings
```

`--source` reads that publisher immediately, ignoring the rotation and any cool-down. It still records the outcome.

Under the output directory (default `web/public/data`):

- `<city>/new-listings.json` holds the snapshot from the publisher read in this run. The New listings page shows it. Read `source`, `asOf`, `partial` and `stale` before comparing snapshots. If a refresh fails, the file keeps the last successful snapshot with its original timestamp, marked stale.
- `sources/<provider>/<city>/new-listings.json` holds each publisher's last successful snapshot. These snapshots can have different ages.
- `<city>/listings.json` is the merged view. It is rebuilt every run from the latest snapshot of every publisher that was read in the last seven days. It has one row per home, keyed by a normalised street address with unit and ZIP code (`key`). Each row keeps the earliest list date, the most recently read price, the largest photo gallery, the longest description and any home facts. Its `sources` list has one entry per publisher, with that publisher's `url`, `source`, `date`, `price`, `photos` and `description`. Two URLs from the same publisher are one home only when they share an address and a price. The key joins a Queens-style house number ("84-27", in a Queens, Brooklyn or western Nassau ZIP code) but keeps the first number of a range elsewhere ("743-747", "2429-31"), and drops a stray "00" after the number and a trailing direction that repeats the leading one. Publishers that disagree only on the street suffix or trailing direction ("5502 Belmar Ter" and "5502 Belmar Street") are merged into one home when the number, ZIP code, unit and price match, no publisher lists the two under different links at different prices, and their coordinates, when both have them, are within 150 m; stored rows split earlier are folded the same way. Homes accumulate: every run starts from the previous file, so a home stays after its publisher's read stops listing it (each read covers only the newest pages). `firstSeen` and `lastSeen` record when a publisher's read first and last listed it; the New listings page marks a home not seen for 14 days as possibly off the market. A home is dropped once its list date is over 180 days old, or when its property page says it is no longer for sale (that URL is kept in `offMarket` so an older snapshot cannot bring it back). Homes listed over 30 days ago lose their photo URLs and per-publisher descriptions. The file lives in the same Actions cache as the harvest state, so the history is lost if that cache expires (7 days without a run).
- `<city>/harvest-state.json` holds the rotation and back-off state.

Listings are dated within seven city-local calendar days. Rows include the original property URL, address, list date, asking price, and a `photos` array of publisher-hosted image URLs. `description` holds text from the property page when available, and `summary` can hold a search-card summary. Where the publisher's page data includes them, rows also have `beds`, `baths`, `sqft`, `type` (the publisher's own label), `lat`, `lon` and `zip`. `detailAt` records when the property page was read. By default, each run reads up to 20 additional property pages per city for descriptions and full galleries (`--details`). Details already fetched for the same list date and price are reused, and refreshed after 12 hours.


The **Harvest live listings** Actions workflow runs on demand and on three schedules a day: 00:23 and 12:23 UTC read homes for sale, 16:23 UTC reads sold homes. Rentals are not harvested; the rental watch below reads them. GitHub can delay or skip scheduled runs, so the **Schedule watchdog** workflow (`.github/workflows/watchdog.yml`) checks several times an hour that the harvest, the photo tagging and the daily pipeline ran for their latest slot, and starts any that were skipped or failed (30 minutes' grace, at most 3 runs per slot). The Actions cache carries the output directory between runs, encrypted with `REALIST_CACHE_KEY`. There is no downloadable artifact: the snapshots hold publishers' photo links and every publisher's copy of each description. The daily site build copies the latest city snapshots. If the cache is empty, the build reads one publisher per city itself. A city that still has no snapshot shows the unavailable state.

#### Listing tags

```bash
python3 -m engine.listing_analysis --no-photos     # text signals for every city, no model
python3 -m engine.listing_analysis --dry-run       # the Philadelphia photo-tagging order, with reasons
python3 -m engine.listing_analysis --limit 10      # tag photos for up to 10 Philadelphia listings
```

`engine/listing_analysis.py` writes `<city>/listing-tags.json`. Text signals are phrase matches in the publisher’s description, such as “as-is”, “cash only”, “needs TLC”, “new roof 2024”, tenant-occupied, estate sale or “virtually staged”. Only the tag names are kept (in this file, the photo-tag store and the listing seed); the words that matched are never written. The file also records how unusual a description is among the city’s other descriptions, and compares the asking price with the area’s recorded 12-month median.

Photo analysis covers Philadelphia only for now. It runs `claude -p` (Claude Code in print mode) on the CLI’s login, so it uses a Claude subscription and needs no API key. Up to 24 gallery photos per listing are read by the model with only the Read tool. The photos come from a private holding area (`engine/photo_hold.py`, default `photo-hold/`). A fetch step fills it ahead of tagging, in the tagging queue’s order. Interrupted downloads resume on the next run, and a 403 or 429 pauses that image host. Each listing’s held photos are deleted once it has been tagged, after 14 days untagged, 30 days after the list date, or when the listing disappears. The holding area is capped in size. In Actions it lives only in the `photo-hold-v1-` cache. A publish guard (`python -m engine.photo_hold --check`) fails the build if a held photo, or a publisher photo URL in the analysis store, could be published or committed. The model returns schema-checked tags: condition, finishes, room types, visible defects with photo, evidence and confidence, and possible editing. Python then works out which expected spaces for the home type are not shown, and rates coverage as good, partial or thin.

Photos can show a problem, but they cannot rule one out. A home counts as “no problems seen” only when the photos cover it well, and a thin gallery cannot score above 60. A label from the publisher, in a photo or in the description (“Virtually staged”), is shown as the listing’s own statement. Anything else about the photos is shown only as a plain physical difference between two photos of the same room or the same side of the home (“Room is empty in one photo and furnished in the other”), always with a small crop from each of the two photos (a difference without its checked crop pair is not shown), under “Photo inconsistencies”, with a purple mark, as a finding like any other (clear ones counted, low-confidence ones behind the toggle). A line that names or implies editing, is only about how a photo was taken or treated (sky, time of day, lighting, colour, greyscale, blur), or is about a neighbouring building is dropped (`listing_cards.photo_inconsistencies`), and the model’s own judgement about a photo is never written to the site’s files. A building the reader cannot tell is the listed home (attached and row homes) is reported at low confidence (at most 0.4, behind the toggle) and never moves the condition score.

Repeat detections are grouped into findings, one defect type in one room. Several photos of the same stained ceiling count once, and the number of rooms is capped by the listing’s bedroom and bathroom counts. The grouping is approximate. The condition score subtracts up to 40 points from the model’s overall rating, using `1 − Π(1 − severity)` over findings, so each additional room adds less than the one before. The severity weights rank structural and water damage above surface damage, and surface damage above cosmetic issues and debris. They are priors, to be re-estimated once tags can be tested against sale-price residuals from `engine/model.py`.

Only small crops of detected defects are kept, at most 320 px, credited and linked to the publisher’s listing. Crops and photo tags are deleted 30 days after the list date. A text-only summary of the derived tags is kept longer in `tag-history/<city>.jsonl` for the sale-price backtest. It holds no images and no photo URLs, and `--no-tag-history` turns it off. EveryHome galleries were excluded at first and are now analysed like the others: its robots.txt signals `ai-train=no` and sets no restriction on model input, and photos are only read at analysis time, never used for training. A home listed there is analysed with another publisher’s gallery when one exists. Its description still feeds the text signals. `--remove-crops-source` and `--remove-crops-url` delete crops at once for a removal request. Crops need Pillow or ImageMagick.

The boxes the model draws on a full photo are loose, so each new crop gets a second, cheap look: one `claude -p` call per ten crops, Read tool only, on the Sonnet model (Haiku put about half its points beside the damage in a first trial), asks for the single point at the centre of the damage. The point (`points` beside `crops` in `listing-tags.json`, `point` on each card crop) is where the site's arrow lands; it is null when the model cannot pinpoint the damage or has not been asked yet. Crops made before this pass are filled in with `python3 -m engine.listing_analysis --city philadelphia --locate-points` (ten calls at a time; `--limit N` caps the crops asked), which resumes where it stopped, and the published files are then rebuilt with `--no-photos`.

**Right photo, or no finding.** The model sees each photo under a random four-letter label (photo-KQTW.jpg), never a number, and must name photos by those labels; each defect also repeats the room of its photo. A label that is not one of the call's photos, or a room that disagrees with what the model said about that photo, means the photo is not confirmed, and nothing is cut from it. The same Sonnet look at each crop also answers whether the crop shows the reported defect at all. A finding that fails either check gets one more targeted call while the photos are still there: Sonnet sees the likely photos under fresh labels and names the one that shows it, with a box, or none. A finding is published only with a checked crop; otherwise it is withheld, counted by reason in the run log and in `summary.withheldFindings` of `listing-tags.json`, and its listing is re-tagged once later. Each tagging run first checks up to 700 stored crops that no check has confirmed; until then they are not shown. Codex listings are checked by the Claude backend.

**Schedule.** The **Photo tags** workflow (`.github/workflows/photo-tags.yml`) runs every two hours, at :41 past each even hour UTC, and right after every listings harvest. The site is rebuilt when a run finishes. Each run tags Philadelphia listings for up to 75 minutes, newest first, and slows or stops when plan usage passes its marks, using the `CLAUDE_CODE_OAUTH_TOKEN` secret from `claude setup-token`. Plan usage counts against the same limits as your own Claude use. The workflow skips itself with a notice when the secret is missing. The analysis store, crops, usage ledger and tag history are kept under `listing-analysis/` on the `data` branch, and the daily **Data pipeline** publishes `listing-tags.json` and the crops with the site.

**Slow-down.** A run switches to slow mode at 60% of the 5-hour limit or 75% of the weekly limit. A normal run has no listing cap: it stops when the plan usage it reads crosses those marks mid-run, or after 75 minutes, and the next run carries on. Slow mode tags at most 5 listings, chosen by `slow_mode_priority`: homes asking furthest below their estimate on the listing cards, then homes with distress wording and no estimate. `claude -p` does not document a way to read plan usage. The tagger reads rate-limit events from `--output-format stream-json` when the CLI emits them. Otherwise it uses its own ledger of the cost the CLI reports for each call, measured against stand-in budgets (`--budget-5h-usd`, `--budget-7d-usd`). That ledger counts only this tagger’s usage, not your own Claude use. When a limit is hit, the run stops, keeps its results and waits until the reported reset time (5 hours if none is given) before tagging again.

**Codex comparison.** With `--codex-share 0.2`, a fixed 20% of listings, chosen by a hash of the listing URL, are tagged by `codex exec` instead of Claude. Codex gets the same prompt, the same JSON schema and the same validation. Every stored result records its backend, model and prompt version. `--compare N` also tags N already-tagged listings with the other backend and keeps both results in `listing-analysis/comparisons/`, which is never published. `--compare-report` prints how often the two agree on condition, which defect types only one of them found, the score difference, and the time and failures for each backend. In Actions, Codex runs when a `CODEX_AUTH_JSON` secret or a `CODEX_API_KEY` secret is set. `CODEX_AUTH_JSON` holds the contents of `~/.codex/auth.json` from a ChatGPT-plan login made with `cli_auth_credentials_store = "file"`, and is used in preference. `CODEX_API_KEY` is an OpenAI API key, billed to the API. The login file exists only in a temporary `CODEX_HOME` during the run and is never cached, committed or printed. Codex may refresh its tokens during a run. The refreshed file is written back to the secret with `CODEX_SECRET_WRITER`, a fine-grained token with this repository’s “Secrets: read and write” permission. Without that token, the run warns that the refresh could not be saved. If the login stops working, the run continues on Claude alone and asks you to reseed `CODEX_AUTH_JSON`. OpenAI’s docs advise against this login mode in CI for public repositories. The workflow reduces the risk by running only on schedule, manual dispatch or after the listings harvest on the main branch, never on pull requests, and one run at a time.

#### Listing cards

`engine/listing_cards.py` writes `<city>/listing-cards.json` for the New listings page: one card per home with the asking price, list date, publisher links, facts, map coordinates where the publisher gave them, its area (the boundary file's point-in-polygon lookup, else the recorded-sales placement used for tags), the area's recorded $/sq ft and median from 12 complete months, a headline comparison, plus and minus items (price-model drivers, area price trend and incidents against the city figure, asking $/sq ft against recorded sales, description signals, photo findings) and defect-crop paths. No description text is published: each card shows a short summary and each detail file (`<city>/listing-detail/`) a fact list, both written by an AI reader from the listing text (`engine/listing_summary.py`), credited and linked to the listing, for 30 days after the list date; `python -m engine.listing_cards --remove-description URL_OR_PUBLISHER` removes them at once for a removal request. In Philadelphia a listing is priced by the price model from its parcel's property record, using the coefficients `engine/model.py` saves in `model-predictor.json` (no estimate when the record lacks floor area or year built), with an "8 in 10 similar homes sold between" range for the estimate's price band. `model.py` re-derives the ranges on every build: fits as of the quarter ends 9 and 6 months before the latest quarter end with six months of later sales, the middle 8 in 10 of sale / estimate on the later sales, checked once on the sales after that latest quarter end. The asking price is called in line, under or over only against that range, and the card gives the reason instead when the estimate is under $100k, the area is pooled, the listing and the city record disagree on beds, size or type, or the range held for under 75% of the confirmation sales with the home's interior rating. Area $/sq ft and median figures are context only, never a percentage gap. The model's factors are listed under the estimate, not as plus or minus items. A home that has not sold within the recorded sales is found by its street address in the city's property records (one batched query per ~100 new addresses, cached in the store for 30 days; `--offline` skips it) and is priced only when the address names exactly one single or multi family parcel; condos are left out because the model is fitted without them. A card's "Last sold" line is the latest recorded sale of the same address in the store (any year it holds; same house number, street, ZIP code and unit, one home only, near the publisher's pin), never a price inferred from a tax roll, so San Francisco shows none. In Philadelphia a listing whose publisher gave no coordinates (Trulia gives none) is pinned at its matched recorded sale's position, else at its parcel's position from the same property-records lookup (any category, condos included, since a pin is not an estimate), and that position also places it in its area; the card then carries `pinFrom` (`"sale"` or `"parcel"`). A position outside the city's extent, in another ZIP code than the listing's, or shared by parcels more than 150 m apart is not used. Other listings are compared with the area's $/sq ft (not condos or co-ops) or, for the area's main home type, its median. When the asking price is more than twice the estimate, no estimate is shown ("Likely renovated or atypical"): the estimate is describing a different home. Asking prices are only compared with recorded sales, never added to them. The area tier on each card is the Areas page's own (`web/src/lib/grades.ts` `areaStandings`). The file is rebuilt by `python -m engine build`/`run`, after each listings harvest and listing-tag run, and by the pipeline before each deploy (`python -m engine.listing_cards --listings harvested-listings`).

#### Rental watch

`engine/listing_watch.py` records every Philadelphia rental listing's asking rent over time, its days listed and its removal, plus a per-source health log. It is off until the repository variable `REALIST_RENT_WATCH` is `"on"`. The scheduled workflow is `.github/workflows/rent-watch.yml`; a manual run can read one source with `--source` and a small page cap for diagnosis.

The watch reads these sources:

| Source | Read as | Notes |
|---|---|---|
| Coldwell Banker Realty | full | The large Bright MLS rental index; plain HTTP. |
| OCF Realty | full | The small brokerage index; plain HTTP. |
| RE/MAX | full | The city rental search, read page by page from its Schema.org cards, with MLS numbers; Patchright headful Chrome. |
| Zillow | sample | The 24 accessible pages of the city rental search, one page every 60–120 seconds, from the page's own `__NEXT_DATA__`; no MLS number. Its public list hides rows past a small page cap, so it adds coverage and price history but never proves absence. |
| Compass | sample | Its rental JSON search, called from inside the Patchright session (the page's WAF cookie is the UI token). The public list stops at nine pages, so it adds price history and cross-checks but never proves absence. |
| Trulia | sample | 12 pages of the city rental search, one page every 90 s ±25%, from the page's own `__NEXT_DATA__`; Patchright only (plain HTTP was refused, so without the browser it is not read). No list date is needed (the watch dates sightings itself); a rent shown as a range is kept as low/high. Each read logs how many cards it left out and why. Adds price history and cross-checks, never proves absence. |

Coldwell Banker and OCF stay on plain HTTP, but use a per-source HTTP session: a cookie jar (Coldwell Banker sets F5/TS cookies), a referer, and normal `Accept`/`Accept-Language` headers. The User-Agent stays the honest `Realist/2.0` by default. Set `REALIST_RENT_HTTP_UA=rotate` for a browser-like UA rotated per source and day, or give a specific string. `REALIST_RENT_HTTP_TLS=chrome` (or `edge`, `safari`) opts into a `curl_cffi` TLS/HTTP2 fingerprint with one fixed, matching browser identity for the whole run; TLS off keeps the honest UA. The plain sources are throttled: Coldwell Banker waits 12 s ±30% between pages and rests 60 s every 25 pages; OCF waits 8 s ±30% and rests 30 s every 2 pages. Compass, RE/MAX, Trulia and Zillow share the Patchright session and keep Chrome's real UA; they are read one request at a time, honour robots.txt and its Crawl-delay, and stop on a refusal. Pauses are jittered, and a page turn moves the pointer to the control and scrolls a little first, so a read does not look like a tight loop. A source that only publishes a sample sets `absentReads` to 0, so it never blocks another source's removal.

`REALIST_RENT_WATCH_BROWSER_SOURCES` defaults to `compass,remax,trulia,zillow` (unset or empty means the default); add `coldwell_banker` or `ocf` only for a deliberate browser-from-the-start experiment. `REALIST_RENT_WATCH_FALLBACK` defaults to `technical`: a plain source is retried with the browser after a timeout, network or parse failure, but a 403/429/bot-check is left refused and cools down. Set it to `always` to also retry after a refusal, or `off` to disable fallback. Set `REALIST_RENT_WATCH_SOURCES` (for example `coldwell_banker,ocf,remax,compass`) to leave a flaky source out without editing code; leave it unset to read every source. Each source is committed on its own, so a later browser fault cannot lose the plain sweep. The public health file is `listing-watch/health/rent.json`; it names sources only by keyed codes.

A temporary manual-only workflow, `.github/workflows/rent-watch-spike.yml`, probes the browser/API sources from a GitHub runner and prints aggregate diagnostics (rows, reported total, pages, status, error class) without listing data. Delete it once the source mix is settled.

## Adding a city

Add a module in `engine/sources/` with a `harvest(ctx)` function that feeds `Normalizer.sale(...)` rows to a `SourceRun`, then register it in `engine/cities.py`. The store, analytics, quality checks and every page of the site pick it up from there.

## Project layout

```
engine/            harvest, validation, store and analytics (Python standard library only)
  sources/         one adapter per city
  tests/
web/               the static site (React, TypeScript, Vite, Leaflet; charts are hand-built SVG)
.github/workflows  the daily pipeline
```

## History

Version 1 was a Flask, Postgres, Celery and Redis application that scraped listing data and ran on a rented server. It is preserved at the [`v1-flask-app`](https://github.com/ryee-dao/realist/tree/v1-flask-app) tag. Version 2 replaces the scraper with open public records and the server with a scheduled pipeline.

## Notes

Figures are for research. They are not appraisals or financial advice. Public records lag the market by several weeks, and a median describes the homes that happened to sell in a period.

Copyright 2026 Ryan Dao. The code is under the [PolyForm Noncommercial License 1.0.0](https://polyformproject.org/licenses/noncommercial/1.0.0) (see `LICENSE`): you may read, run and adapt it for noncommercial purposes. Commercial use needs written permission: ryan@ryandao.dev. The data belongs to its publishers.
