"""The cities the engine covers and where each one's data comes from."""
from . import context
from .sources import alameda, chicago, norfolk, nyc, philadelphia, san_francisco, sf_newer_roll

CITIES = {
    "philadelphia": {
        "name": "Philadelphia", "state": "PA", "center": [39.99, -75.13], "zoom": 11, "timezone": "America/New_York",
        "area_noun": "Neighborhood", "area_by": "area",
        # area_names: display-name overrides. With area_by "area" they map the boundary file's name to the label
        # shown on the site; the area key (and so every id and link) keeps the boundary name.
        # The boundary file calls Port Richmond just "Richmond".
        "area_names": {"Richmond": "Port Richmond"},
        # the sales files carry no neighbourhood, so each sale is placed by its coordinates in the city's boundaries
        "boundaries": {"url": "https://raw.githubusercontent.com/opendataphilly/open-geo-data/master/philadelphia-neighborhoods/philadelphia-neighborhoods.geojson",
                       "name": "MAPNAME"},
        "harvest": philadelphia.harvest,
        "sources": [
            {"name": "Real estate transfers", "publisher": "City of Philadelphia, Department of Records",
             "url": "https://opendataphilly.org/datasets/real-estate-transfers/"},
            {"name": "Property assessments", "publisher": "City of Philadelphia, Office of Property Assessment",
             "url": "https://opendataphilly.org/datasets/philadelphia-properties-and-assessment-history/"},
            {"name": "Neighborhood boundaries", "publisher": "OpenDataPhilly",
             "url": "https://opendataphilly.org/datasets/philadelphia-neighborhoods/"},
        ],
        "notes": "Sale prices are the recorded deed consideration. Size, type, and assessed value come from the "
                 "city's current property record for the parcel. Sales newer than the latest published deeds come "
                 "from property records. Condos are left out: the city's files do not identify condo sales "
                 "consistently enough to chart them.",
    },
    "nyc": {
        "name": "New York City", "state": "NY", "center": [40.71, -73.95], "zoom": 10, "timezone": "America/New_York",
        "area_noun": "Neighborhood", "area_by": "area", "area_names": {},
        # asking rents here run about 1.45 times what tenants report paying (context audit, 2026-11-26), so the two
        # are never averaged: the headline is the asking rent (new leases), the survey figure is shown beside it
        "average_rents": False,
        "harvest": nyc.harvest, "prepare": nyc.prepare_rows,
        "sources": [
            {"name": "Citywide annualized calendar sales", "publisher": "NYC Department of Finance",
             "url": "https://data.cityofnewyork.us/d/w2pb-icbu"},
            {"name": "Citywide rolling calendar sales", "publisher": "NYC Department of Finance",
             "url": "https://data.cityofnewyork.us/d/usep-8jbt"},
            {"name": "Recent deeds (ACRIS)", "publisher": "NYC Department of Finance",
             "url": "https://data.cityofnewyork.us/d/bnx9-e6tj"},
            {"name": "Tax lot building classes and locations (PLUTO)", "publisher": "NYC Department of City Planning",
             "url": "https://data.cityofnewyork.us/d/64uk-42ks"},
        ],
        "notes": "Co-ops and condos are sold by unit and the city does not publish unit floor area, so price per "
                 "square foot covers one- to three-family homes only. Sales newer than the Finance files come from "
                 "recorded deeds (ACRIS), which cover houses and condos but not co-ops or Staten Island; Finance's own record replaces "
                 "them once it reaches those dates. A deed covering several lots is left out, as its price is not "
                 "per home.",
    },
    "chicago": {
        "name": "Chicago", "state": "IL", "center": [41.84, -87.68], "zoom": 10, "timezone": "America/Chicago",
        "area_noun": "Community area", "area_by": "area", "area_names": {},
        # official community-area outlines: residents and incidents are counted in the outline they fall in, so
        # suburban residents beyond the city limit never enter a rate (the sales already name their community area)
        "outlines": {"url": "https://data.cityofchicago.org/resource/igwz-8jzy.geojson", "name": "community"},
        "harvest": chicago.harvest,
        "sources": [
            {"name": "Assessor parcel sales", "publisher": "Cook County Assessor's Office",
             "url": "https://datacatalog.cookcountyil.gov/d/wvhk-k5uv"},
            {"name": "Parcel universe, addresses, and characteristics", "publisher": "Cook County Assessor's Office",
             "url": "https://datacatalog.cookcountyil.gov/d/pabr-t5kh"},
            {"name": "Community area boundaries", "publisher": "City of Chicago",
             "url": "https://data.cityofchicago.org/d/igwz-8jzy"},
        ],
        "notes": "Covers the City of Chicago townships. Building size is published for houses and small "
                 "multi-family buildings, not for condo units.",
    },
    "san-francisco": {
        "name": "San Francisco", "state": "CA", "center": [37.76, -122.44], "zoom": 12, "timezone": "America/Los_Angeles",
        "area_noun": "Neighborhood", "area_by": "area", "area_names": {},
        # the city's 41 analysis neighborhoods: each roll row names its own, and the outlines are held for the map
        "outlines": {"url": f"{san_francisco.BASE}/resource/{san_francisco.NEIGHBORHOODS}.geojson", "name": "nhood"},
        # the roll gives no ZIP code: each sale's ZIP comes from DataSF's ZIP outlines (point in polygon, analytics.load),
        # so the ZIP-based figures (rents, listings, buyer competition) reach the neighbourhoods as elsewhere
        "zip_outlines": {"url": f"{san_francisco.BASE}/resource/uq3t-6t53.geojson", "name": "zip_code"},
        # rent yield from the free research rent index (no listing-site request). False: no yield anywhere for the city
        "rent_yield": True,
        # the prices are of a past year (2024): a yield divides that year's average rent by that year's prices, never
        # today's rent by an old price (analytics.add_context)
        "yield_rent_year": "price",
        "harvest": san_francisco.harvest,
        # homes sold since the newest DataSF roll, from the newer roll the Assessor posts on sf.gov: counted ("sold,
        # price pending") and a few priced one by one, never in a median (<city>/newer-roll.json)
        "newer_roll": sf_newer_roll.publish,
        # no sale prices are published: every price is inferred from the tax roll (schema.ROLL_PRICE), shown so
        "price_source": "tax roll",
        # stated in every output file's metadata (priceNote), beside priceSource
        "price_note": "Prices are estimated from San Francisco tax-roll reassessments, not recorded sale prices. The "
                      "Assessor takes about two years to reassess a sold home, so the newest prices are about two years "
                      "old; some sales are missed, and individual homes may be off by several percent.",
        # the counts are sales seen in the tax roll, not market volume (their coverage of all sales swings 10-15 points
        # from year to year): no change in the number of sales, and no pace, is published for the city
        "counts_not_volume": True,
        # the newest sale year is provisional (its late sales come with the next roll, about a year later): its
        # multi-family medians and its area-level sale counts are not published
        "provisional_newest_year": True,
        # a roll reaches DataSF about 18 months after its lien date, so the newest sale is 18-30 months old; "Data is
        # fresh" passes until a roll is a few months overdue (default: 150 / 240 days)
        "fresh_days": (1000, 1100),
        "sources": [
            {"name": "Historical secured property tax rolls", "publisher": "San Francisco Office of the Assessor-Recorder (DataSF)",
             "url": "https://data.sfgov.org/d/wv5m-vpq2"},
            {"name": "Analysis neighborhoods", "publisher": "DataSF",
             "url": "https://data.sfgov.org/d/j2bu-swwd", "licence": "Public domain (PDDL)"},
            {"name": "ZIP code outlines", "publisher": "DataSF",
             "url": "https://data.sf.gov/d/uq3t-6t53", "licence": "Public domain (PDDL)"},
        ],
        "notes": "The city publishes no sale prices. Prices are estimated from the assessor's yearly tax roll, which "
                 "resets a home's value when it sells; one home's figure may be off by several percent. The Assessor takes "
                 "about two years to set a sold home's new value, so the newest prices are about two years old, and "
                 "some sales are missed, so counts are sales seen in tax records, not market volume, "
                 "and the newest year is provisional. Price-restricted homes, co-ops, and buildings of five or more "
                 "units are left out.",
    },
    "alameda": {
        "name": "Alameda County", "short_name": "Alameda Co.", "state": "CA", "center": [37.70, -122.08], "zoom": 10,
        "timezone": "America/Los_Angeles",
        # areas are ZIP codes (a ZIP shared by two cities is split): see alameda.AREA_DOC. Shown as "Area" and labelled
        # without the ZIP (alameda.area_names: "Rockridge · Oakland", "North Livermore", "Dublin"); the keys stay
        # "Oakland 94618|", so every id and link is unchanged
        "area_noun": "Area", "area_by": "area", "area_names": alameda.area_names(),
        "area_name_parts": alameda.area_name_parts(),
        # rent yield from the free research rent index (no listing-site request). False: no yield anywhere for the county
        "rent_yield": True,
        # each area's town ("Oakland 94618|" -> "Oakland"); residents and incidents are counted within their own town's
        # Census outline (analytics.by_place): each police department reports its own town only; within the town, in the
        # Census 2020 ZIP code outline (ZCTA, layer 84, public domain) they fall in, so an area's rate covers its own ZIP
        "area_town": alameda.area_town,
        "places": {"service": "https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/tigerWMS_Census2020/MapServer",
                   "layers": [26, 28], "state": "06", "name": "BASENAME", "towns": alameda.TOWNS,
                   "zip_layer": 84, "zip_name": "ZCTA5", "bbox": [-122.35, 37.45, -121.46, 37.91],
                   "zip_prefixes": ["945", "946", "947"]},
        "unincorporated": alameda.UNINCORPORATED,
        "harvest": alameda.harvest, "prepare": alameda.prepare_sales,
        # the home types whose own price series show tax-roll estimates before recorded prices begin: not condos, whose
        # estimates ran 5-7% low (alameda.ESTIMATED_TYPES)
        "estimated_types": alameda.ESTIMATED_TYPES,
        # recorded prices from the transfer list's first day on, and inferred ones before it (engine/sources/alameda.py):
        # each output file says from when prices are recorded (recordedFrom), and the in-engine comparison of the two
        # over the months both cover goes to index.json (priceCheck)
        "mixed_prices": True, "price_check": alameda.price_check,
        # the transfer list is a snapshot: every file says from which day (listAsOf), beside the newest sale
        "list_as_of": alameda.list_as_of,
        # the transfer list reaches the county's site about 7-8 months after its newest sale; "Data is fresh" passes until
        # it is a few months more overdue than that (default: 150 / 240 days)
        "fresh_days": (300, 420), "fresh_note": "the county publishes its transfer list about 7-8 months behind",
        # the transfer list covers only the last two years: --rebuild must not wipe the recorded sales it no longer holds
        "keeps_history": True,
        "sources": [
            {"name": "Ownership transfer list (recorded sale prices)", "publisher": "Alameda County Assessor's Office",
             "url": f"{alameda.BASE}/{alameda.TRANSFERS}/FeatureServer"},
            {"name": "Secured property tax rolls, 2019-20 to 2026-27", "publisher": "Alameda County Assessor's Office",
             "url": "https://data.acgov.org/search?q=Secured%20Tax%20Roll"},   # one service per roll year
            {"name": "Parcels (locations)", "publisher": "Alameda County",
             "url": f"{alameda.BASE}/{alameda.PARCELS}/FeatureServer"},
            {"name": "Town and ZIP code outlines (2020 places, ZIP code tabulation areas)", "publisher": "U.S. Census Bureau (TIGERweb)",
             "url": "https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/tigerWMS_Census2020/MapServer",
             "licence": "Public domain"},
            *alameda.name_sources(),
        ],
        "notes": "Sale prices from April 2024 on are recorded prices from the county's transfer list. Earlier prices are "
                 "estimated from the yearly tax roll, which resets a home's value when it sells (marked ≈); they run a few "
                 "percent low, and the condo price line starts in April 2024. Changes across April 2024 compare "
                 "tax-roll estimates at both ends. The county publishes no floor area, beds or "
                 "baths. Areas are ZIP codes, labelled by their main neighborhood where the city publishes neighborhood outlines. Co-ops, buildings of five or more units and documents "
                 "covering several parcels are left out.",
    },
    "norfolk": {
        "name": "Norfolk", "state": "VA", "center": [36.89, -76.26], "zoom": 12, "timezone": "America/New_York",
        # the city's 87 Planning Districts, which cover the whole city: each sale is placed by its parcel's centre point
        # in the district outlines (no sale row names its district). Shown in ordinary case (norfolk.area_names); the
        # key (and so every id and link) keeps the outline's name
        "area_noun": "District", "area_by": "area", "area_names": norfolk.area_names(),
        # robots: the outlines' host has no robots.txt (404); it is on robots.GOVERNMENT_DATA_HOSTS for this folder
        "boundaries": {"url": norfolk.DISTRICTS, "name": "TEXT", "robots": True},
        # rent yield from the free research rent index (no listing-site request), as for the other places
        "rent_yield": True,
        "harvest": norfolk.harvest,
        "sources": [
            {"name": "Property assessment and sales (current year and yearly copies FY19-FY26)",
             "publisher": "City of Norfolk, Office of the Real Estate Assessor (Open Data Norfolk)",
             "url": f"{norfolk.BASE}/d/{norfolk.CURRENT}"},
            {"name": "Address information (parcel locations; the blocks police incidents are placed on)", "publisher": "City of Norfolk (Open Data Norfolk)",
             "url": f"{norfolk.BASE}/d/{norfolk.ADDRESSES}"},
            {"name": "Real Estate Assessor property table (bedrooms, baths, condition, last three transfers)",
             "publisher": "City of Norfolk, Office of the Real Estate Assessor",
             "url": "https://gisshare.norfolk.gov/server/rest/services/NORFOLKAIR/AIR_Basemap2284/MapServer/47"},
            {"name": "Planning district outlines", "publisher": "City of Norfolk, Department of City Planning",
             "url": "https://gisshare.norfolk.gov/pubserver/rest/services/OpenData/Planning/FeatureServer/2"},
        ],
        "notes": "Sale prices are recorded deed prices, rebuilt from the city's yearly files (2019 on) and the "
                 "assessor's last three transfers per home. Left out: foreclosure, court, gift, and other non-sale "
                 "deeds where the assessor records the deed type; where it does not (older sales), prices under half "
                 "that year's assessment; transfers under $10,000; deeds covering several properties. Two deeds of a "
                 "home on one day (a double closing) count as one sale. Size, bedrooms, baths, and assessed value are "
                 "today's figures. A ZIP code's asking rent is used only once it has three years of history.",
    },
}

context.CITIES_BOUNDARIES.update({city: cfg.get("boundaries") or cfg["outlines"] for city, cfg in CITIES.items()
                                  if cfg.get("boundaries") or cfg.get("outlines")})
context.CITIES_PLACES.update({city: cfg["places"] for city, cfg in CITIES.items() if cfg.get("places")})
context.CITIES_ZIP_OUTLINES.update({city: cfg["zip_outlines"] for city, cfg in CITIES.items() if cfg.get("zip_outlines")})

# Asking-side listing figures by ZIP code, shown apart from recorded sales (see context.harvest_listings)
LISTINGS_SOURCE = {"name": "Listings by ZIP code", "publisher": "Zillow Research", "url": "https://www.zillow.com/research/data/"}
# Listing views per property by ZIP code, ranked within the city as "buyer competition" (see context.harvest_attention)
ATTENTION_SOURCE = {"name": "Buyer attention by ZIP code (listing views per property)", "publisher": "Realtor.com® Economic Research",
                    "url": "https://www.realtor.com/research/data/"}
# The two rent figures behind each area's rent (see engine/rents.py)
RENT_SOURCES = [
    {"name": "Asking rents by ZIP code (Observed Rent Index)", "publisher": "Zillow Research", "url": "https://www.zillow.com/research/data/"},
    {"name": "Rents tenants pay, by census tract (American Community Survey 5-year: median gross rent)",
     "publisher": "U.S. Census Bureau", "url": "https://www.census.gov/programs-surveys/acs/data/summary-file.html"},
    {"name": "Small Area Fair Market Rents by ZIP code and bedrooms", "publisher": "U.S. Department of Housing and Urban Development (HUD USER)",
     "url": "https://www.huduser.gov/portal/datasets/fmr/smallarea/index.html"},
]
for _city, _cfg in CITIES.items():
    if _city in context.COUNTIES:     # the ZIP and tract figures come only where the context harvest covers the city
        _cfg["sources"].extend([LISTINGS_SOURCE, ATTENTION_SOURCE, *RENT_SOURCES])
