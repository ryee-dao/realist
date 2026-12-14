# Realist function checklist

Everything the site does at commit `80d14e94` (before the redesign), one checkbox per control, filter, sort, tab, map layer, link, tooltip, address parameter and saved setting, with the file and line it comes from. Later redesign tasks tick these off; Task 10 does the final tick-through. A box is ticked only when the same function exists and works the same in the new design (it may look different).

Paths are under `web/src/` unless they start with `public/` or `index.html`. Line numbers are those of `git show 80d14e94:web/src/<path>`. Cities: Philadelphia, New York City, Chicago, San Francisco ("dated" prices, tax roll), Alameda County (partial incidents, tax-roll before a date), Norfolk; behaviour that differs by city is noted where it applies.

## 1. Shell (every page)

Source: `App.tsx`, `components/CityPicker.tsx`, `lib/hooks.ts`, `public/theme.js`, `index.html`. All paths below are under `web/src/` at commit `80d14e94` unless stated.

### Side navigation
- [x] Brand link "Realist" with house icon, goes to `#/` (App.tsx:103)
- [x] Main group (always visible): Find areas, New listings (App.tsx:70, 112)
- [x] "More" menu button (phone: shows the current page name when it is inside More; desktop: "More"), toggles `aria-expanded`, menu icon turns to a cross (App.tsx:107-110)
- [x] The More menu closes on any route or city change (App.tsx:84)
- [x] Group "Research": Neighborhoods, Crime, Explore (App.tsx:71, 116-117)
- [x] Group "Data": Market, Sold prices, Price drivers, Methods (App.tsx:72, 118-119)
- [x] Group "Site": Data Engine, About (App.tsx:120-121)
- [x] Each nav item has an icon and `aria-current="page"` when on (App.tsx:58-64)
- [x] The current item is highlighted; the More button is highlighted when the page is inside More (App.tsx:97, 101, 107)
- [x] Hover or focus on a nav item preloads that page's code (App.tsx:25, 60) (Task 10: code unchanged (App.tsx Item: onPointerEnter/onFocus preload))
- [x] Nav links keep the current city: `#/<city>/<page>`; Data Engine is `#/engine`, About `#/about`, Methods `#/methods` (App.tsx:95)

### Status line (side foot)
- [x] Status link to `#/engine`: coloured dot (ok, warn, bad) and "Data engine healthy / passed, N warning(s) / failed its checks" (App.tsx:123-131) (Task 10: verified at 1440: link to #/engine, dot "ok", "Data engine healthy")
- [x] "Last run <time ago>" under it (App.tsx:128)
- [x] Hidden when status.json has no last run (App.tsx:123)

### Theme toggle
- [x] Two-button Dark / Light group with sun and moon icons, `aria-pressed` (App.tsx:132-140)
- [x] Choice saved in localStorage `realist-theme` (hooks.ts:40, 54)
- [x] `?theme=dark|light` in the address wins over the saved choice; the system colour scheme is never consulted; first visit is light (public/theme.js, theme.test.mjs:1-3) (Task 10: verified: ?theme=dark opens dark; public/theme.js unchanged apart from the theme colours; theme.test.mjs passes)
- [x] Theme set before first paint (blocking script) with no flash; `meta theme-color` follows (index.html:12-17, hooks.ts:42-45) (Task 10: index.html blocking script kept; meta theme-color now #EEF1EE / #141C22, follows the toggle (verified))
- [x] Maps and canvases redraw when the theme changes (hooks.ts:47-49, passed as `theme` prop App.tsx:168-173)

### Page head and city picker
- [x] Heading is the city picker (city name large with a chevron) plus the page name: Housing market, Price drivers, By <area noun>, Sold prices by <area noun>, Sales explorer, New listings, Crime, Area finder (App.tsx:94, 159)
- [x] City picker button: `aria-haspopup="menu"`, `aria-expanded`, label "<city>, change city" (CityPicker.tsx:31-33)
- [x] City menu lists Philadelphia, New York City, Chicago first, then every other city in index.json (CityPicker.tsx:5, 14, 37-40)
- [x] City menu links keep the current page: `#/<city>/<page>`; current city marked `aria-current` (CityPicker.tsx:38)
- [x] Keyboard: ArrowDown opens and moves, ArrowUp moves, Escape closes and refocuses the button; an outside pointer press closes; the menu closes on city or page change; focus wraps (CityPicker.tsx:15-28) (Task 10: verified: ArrowDown opens and focuses the first city, ArrowUp wraps to the last, Escape closes and refocuses the button, an outside click closes)
- [x] City notes under the heading (not on New listings or Crime): Alameda County "Prices before <month> are tax-roll estimates" (App.tsx:161); San Francisco tax-roll caution via RollNote (App.tsx:163, components/RollNote.tsx) (Task 10: verified for Alameda and San Francisco on Market)
- [x] Loading text "Loading market data…" while index.json loads, and a red notice "The data files could not be loaded. <error>" on failure (App.tsx:147-152)

### Routing and addresses
- [x] Hash routes `#/<city>/<page>`; pages: find, areas, listings, compare, market, sold, drivers, explore; default page is `find`, default city is the first in index.json (hooks.ts:25, App.tsx:68, 87, 90)
- [x] Old address `#/<city>/sales` opens Sold prices (App.tsx:69, 88)
- [x] `#/engine` and the old `#/pipeline` open Data Engine; `#/about`, `#/methods` have no city (hooks.ts:23-24)
- [x] An unknown page name falls back to Find areas (App.tsx:90)
- [x] Page state may follow `?` in the hash (Explore, Find areas `inc=1`, listings, areas `area=`); the route is read from the part before `?` (hooks.ts:21-22)
- [x] Route change scrolls to the top; the old page stays up while the next page's code loads (hooks.ts:30-32)
- [x] Each page is its own code chunk; the opened page starts downloading with the app (App.tsx:10-42) (Task 10: App.tsx lazy imports unchanged)
- [x] The page is keyed by city so state resets on a city change (App.tsx:166-173)

### Footer (every page)
- [x] Disclaimer "Public records and listings, analysed. Not an appraisal or financial advice..." and the corrections mailto link to site.email (App.tsx:182-185, site.ts) (Task 10: verified; copy now "Not an appraisal or financial advice. Check the facts before you buy." (no em dash), mailto ryan@ryandao.dev)
- [x] City data line: sales count, first sale year, "through <month>"; variants for Alameda (tax-roll estimates, newest sale and months ago), San Francisco (tax records, provisional year) (App.tsx:187-193) (Task 10: verified for Alameda and San Francisco; separators now commas)
- [x] "Built by <author>" link opens in a new tab (App.tsx:194)

### Shared components (used on several pages)
- [x] InfoTip popover: opens on mouse hover, keyboard focus and touch tap; Escape or outside tap closes; stays inside the viewport, flips above; one open at a time; `full` and `hover` modes (components/InfoTip.tsx:15-93)
- [x] Segmented control (button group, `aria-pressed`) (components/bits.tsx:47-57)
- [x] Sortable column header, `aria-sort`, arrow mark; header with a definition popover (bits.tsx:67-97)
- [x] "N/A" value with the reason in a popover (bits.tsx:82-84)
- [x] `revealOnPhone`: on screens under 900 px a pick scrolls the detail panel into view (smooth unless reduced motion) (bits.tsx:13-17) (Task 10: bits.tsx unchanged; verified on Find areas at 390 (a row tap scrolls the page to the detail card))
- [x] Estimated price mark "≈" with hover label for tax-roll prices (bits.tsx:20-22)
- [x] Change figure in words: "up 4.3%", "down 1.2 points", "about flat", "no comparison yet" (bits.tsx:25-35)
- [x] Stat tile (label, value, foot) (bits.tsx:37-45)
- [x] Watch button "☆ Watch / ★ Watching" (bits.tsx:100-102) (Task 10: bits.tsx WatchBtn unchanged, used on Find areas and Neighborhoods)
- [x] Map hover labels kept inside the map (lib/mapTip.ts:8-34)
- [x] Charts: ChartCard, ColumnChart, LineChart, Sparkline (charts/*) (Task 10: ChartCard, ColumnChart, LineChart, Sparkline still used by Market, Drivers, Neighborhoods, Data Engine)

### Saved settings (localStorage), whole site
- [x] `realist-theme`: "light" or "dark" (lib/hooks.ts:40)
- [x] `realist-goal`: `{preset, w}` the goal and weights, shared by Find areas and New listings, synced across tabs (lib/goal.ts:132, lib/useGoal.ts:20-24)
- [x] `realist-watchlist:<city>`: JSON list of starred area keys, synced across tabs and pages (lib/areaPick.ts:30-51)
- [x] Others are listed per page below (search the code for `localStorage`)

## 2. Find areas (`pages/Screener.tsx`; address `#/<city>/find`)

A city whose newest prices are older than 18 months (San Francisco) shows the dated comparison in section 3 instead (Screener.tsx:72, lib/period.ts:28).

### Goal line and tuning panel
- [x] Goal line "Areas ranked for <goal>", plus " up to $<budget>" when a max price is set (Screener.tsx:218) (Round 2a: now "Ranked for <goal>" in its own small sheet above the list sheet, the goal name in the heading face; "?" sits after the name and "Change" at the right)
- [x] "?" popover "How ranking works" (Screener.tsx:219, 52-56) (Round 2a: the goal sheet's "?"; its text now also says what period the median price covers and that a star follows an area's homes for sale)
- [x] "Change / Done" button opens and closes the tuning panel (`aria-expanded`) (Screener.tsx:221) (Round 2a: opens the goal, limits and sliders inside the goal sheet, Screener.tsx f-goalsheet)
- [x] "<n> hidden by must-haves" with a hover list of the hidden areas and why (first 40, then "and N more") (Screener.tsx:222, 176)
- [x] Goal buttons: Rental income, Buy and hold, Homebuyer, Balanced, plus "Custom" while weights match none; choosing a goal clears all must-haves (Screener.tsx:226, lib/goal.ts:33-36, components/GoalWeights.tsx:8-11)
- [x] Slider labels show the long factor name on wide screens and the short name on narrow ones (GoalWeights.tsx:22)
- [x] Max price ($) text box, digits only, placeholder "No limit" (Screener.tsx:229)
- [x] Min sales / yr menu: 12, 30 (default), 60, 120, 250 (Screener.tsx:231)
- [x] One 0 to 5 slider per factor offered, with "ignored" or "weight N" and a hover hint; factors: Rental yield, 5-yr growth, 1-yr growth, Lower price, Active market, Fewer violent incidents, Fewer property incidents (GoalWeights.tsx:14-30, lib/goal.ts:23-29); shows long label wide and short label narrow (GoalWeights.tsx:24)
- [x] "must" toggle on each slider, `aria-pressed`, title "Must: hide areas graded D or E on <factor> (bottom N%)" (GoalWeights.tsx:25-26, Screener.tsx:173, 234)
- [x] Note "0 ignores a factor · must hides its bottom N%" (Screener.tsx:235)
- [x] Partial incident coverage cities (Alameda County): "Ranked: All N areas / N with incident data" toggle, with the no-incident-figures notes (Screener.tsx:97-99, 236-242)
- [x] "How scoring works" details (Screener.tsx:243-245)
- [x] Factors not offered for a city are dropped and the presets rebalanced: no incidents, no rent yield, no activity for San Francisco (Screener.tsx:102-106, lib/goal.ts:69-82)
- [x] Dated cities name periods in factor labels ("Growth 2019 to 2024") (lib/goal.ts:51-52, lib/period.ts:48-77)

### Your areas (watchlist)
- [x] Row "Your areas" with a removable chip per starred area and a link "Their listings" to `#/<city>/listings?areas=...&watch=1` (RankList.tsx:61-67, Screener.tsx:249, lib/areaPick.ts:22-25)
- [x] Hidden when nothing is starred (RankList.tsx:62)
- [x] Star buttons everywhere an area is listed: add or remove, `aria-pressed`, titles "Save: follow its listings" and "Saved: its listings are in New listings" (Screener.tsx:182-186)
- [x] Hint "Star an area to follow its homes for sale." (RankList.tsx:40, Screener.tsx:259) (Round 2a: removed from under the list heading and from the fifths view; the sentence is in the goal sheet's "?" popover)

### Ranked list ("Best matches for your goal")
- [x] Short scrolling box of every ranked area, best first: rank number, name, the goal's main figure in words, and the median sale price (Screener.tsx:206-210, RankList.tsx:37-58)
- [x] Median window note "Median sale prices over the 12 months to <month>" and hover title on the price (RankList.tsx:40, 49) (Round 2a: the note under the heading is removed; "Median prices cover the 12 months to <month>" is in the goal sheet's "?" popover; the hover title on each price stays)
- [x] "<n> areas" count (RankList.tsx:38) (Round 2a: removed beside the heading; the count stays in the "See all N areas in a table" button and the list's aria label)
- [x] Keyboard: ArrowUp, ArrowDown, Home, End move the selection; the list is focusable with an aria label (RankList.tsx:27-36, 42)
- [x] Selection scrolls into view inside the box only; the page does not move; fade at the foot clears at the end (RankList.tsx:26, 41-43)
- [x] Tap or click a row selects it and on a phone scrolls to the detail card (Screener.tsx:212, RankList.tsx:45) (Task 10: verified at 390: tap on a ranked row scrolls to the detail card)
- [x] "View by tier" button switches to the tier view (RankList.tsx:39) (Task 3: "View by fifth", hidden under 5 ranked areas)

### Tier view
- [x] Heading "Best matches first" with "?" popover about ranks and the among-towns note (Screener.tsx:256, 58)
- [x] Dated cities show "On <period> prices, the newest published" and the growth span note (Screener.tsx:257)
- [x] "Back to list" button (Screener.tsx:258)
- [x] One row per tier S, A, B, C, D with a chip per area (name; hover "#rank · score N"), "none" when empty; a star beside every chip (Screener.tsx:261-281) (now one row per fifth)
- [x] Tier badge colours follow the theme ramp (Screener.tsx:187, lib/grades.ts)

### Map
- [x] Section map: every area filled by tier colour; areas left out are muted; tooltip "<tier> tier · #rank of N · score N", or why left out ("Hidden by a must-have", "Left out by max price or min sales", "No open incident data") (Screener.tsx:130-153)
- [x] Click an area selects it (only ranked areas) (Screener.tsx:290)
- [x] Selected area outlined; starred areas outlined dashed (SectionMap.tsx:95-111, Screener.tsx:289)
- [x] OpenStreetMap tiles with attribution; zoom buttons; mouse wheel zoom only after a click, off again on mouse out; touch: two fingers move the map (SectionMap.tsx:36-44, components/MapView.tsx:30-40) (Task 10: verified: OpenStreetMap attribution and zoom buttons on the Find areas map; MapView/SectionMap wheel and touch handling unchanged)
- [x] Map height 300 px on phones, 420 px elsewhere; "Loading the map…" placeholder (Screener.tsx:288-291) (Task 3: 300 px on phones, 460 px stacked, 640 to 860 px behind the sheets on wide screens) (Round 2b: from 1280 px wide the map is a card beside the goal and list, sticky 12 px from the top at the screen's height less 24 px (no taller than the room under the page head), the key and the selected area's sheet over it; it lets go before the table and footer; stacked and 460 / 300 px below) (Round 3: from 1000px one fixed-height pane, an ordinary block that scrolls with the page, clamp(480px, 100vh - 172px, 820px); nothing in it makes it grow; the goal and list column and the selected area's card each scroll inside the frame when they must)
- [x] Legend: S to D tier swatches, "Left out", and "Your areas" when any starred (Screener.tsx:292-296) (Task 3: one five-shade bar, bottom to top fifth, plus "Selected area") (Round 3: a strip on its own sheet directly under the map, on every layout; no title line, "Rank for <goal>" kept as the strip's aria-label)

### Detail card
- [x] Big tier badge, area name, group, ZIP codes beside the name (zipsBeside), score, "#rank of N", among-towns note (Screener.tsx:300-311)
- [x] Warnings "Held out of S: weak on a heavily weighted factor" and "No <x> data" (Screener.tsx:312-317)
- [x] One row per factor offered: label ("not weighted" when weight 0), value, grade square with popover; for violent and property incidents the "N incidents in 12 mo" note; for yield the "Rent $N/mo · before costs" note (Screener.tsx:318-333)
- [x] Activity row reads "N sold · N for sale" when listing counts exist (Screener.tsx:321)
- [x] N/A values with reason popovers; "No open incident data" where the area has none; "not graded" for a flagged yield (Screener.tsx:193, 325)
- [x] Hollow grade square for a thin figure (few sales, small area with few incidents), with its own popover text (Screener.tsx:196-197)
- [ ] Listing line "Listings, <month>: N for sale · N newly listed · N% with a price cut" (Screener.tsx:394-401) (Round 3: removed from the Find areas card; the figures live in the Neighborhoods "Homes for sale" card)
- [x] "Save area / Saved ✓" button (Screener.tsx:336)
- [x] "Detailed View" link to `#/<city>/areas?area=<key>` (Screener.tsx:337)
- [x] "No area selected." when nothing ranked (Screener.tsx:339)

### Table (on demand)
- [x] Button "See all N areas in a table" / "Hide the table" (Screener.tsx:344) (Round 3: the button opens a modal dialog over the dimmed page (components/bits.tsx TableDialog): Close button, Escape, a click on the dimmed page; focus stays inside and returns to the button; a row click selects the area and closes it; "Hide the table" is gone)
- [x] Heading "N areas ranked", or "N of your areas" when filtered (Screener.tsx:347)
- [x] "★ Your areas (N)" chip filters the table to starred areas (Screener.tsx:348)
- [x] Empty message "Nothing fits. Raise the price limit, lower the sales minimum, or weight at least one factor." (Screener.tsx:350)
- [x] Sortable columns: star, #, area name, Tier · score (with a score bar), then one column per weighted factor (Violent / 1k, property with definition popover, Gross yield, others); click sorts, second click reverses (Screener.tsx:353-361, 179)
- [x] Table star column header has title "Your areas" and aria label "Save"; the name cell has a hover title "<name> · <group ZIPs>" (Screener.tsx:354, 369)
- [x] Row shows name, group and ZIPs, "*" with a hover note when data is missing; click selects the row (Screener.tsx:366-370)
- [x] Cell grade squares with popovers; growth cells add the range detail (Screener.tsx:375)

### Addresses and saved settings
- [x] `?w=5,0,1,1,2,1,0` weights in order yield, growth1, growth5, price, activity, crime, property; applied once on the first visit and saved (Screener.tsx:60-68, 108-110, lib/goal.ts:126-129)
- [x] `?must=crime,yield` pre-selects must-haves (Screener.tsx:65)
- [x] `?inc=1` opens the incident-data pool, also after the hash (Screener.tsx:63, 66)
- [x] Saved: `realist-goal` and `realist-watchlist:<city>` (see section 1)
- [x] Not saved: max price, min sales, must-haves, table open, tier view, sort

## 3. Find areas for a dated city (San Francisco; `components/DatedAreas.tsx`)
- [x] Heading "How <area noun>s compare" and the line "Prices and growth: <period> (newest published). Incidents, rents, listings: now." (DatedAreas.tsx:105-106)
- [x] "Map colour" segmented control: Violent, Property, Rent, For sale, Price <year>, 1-yr span, 5-yr span (only measures the city has) (DatedAreas.tsx:53-58, 107) (Task 10: verified: Violent, Property, Rent, For sale, Price 2024, 2023–24, 2019–24)
- [x] Map with 5-step legend ("up to X", "X – Y") and quintile colouring; tooltip lists the incident, rent and price figures (DatedAreas.tsx:72-85, 109-118)
- [x] Click an area selects it; click on a table row selects and scrolls to the map on a phone (DatedAreas.tsx:110, 149) (Task 10: verified: table row click selects (selected line "Mission, Detailed view"))
- [x] "Find" search box over name and ZIPs (DatedAreas.tsx:124) (Task 10: verified: "Mission" leaves 3 rows) (Round 2a: the table, its search box and its "N <noun>s" heading are closed by default behind "See all N <noun>s in a table" / "Hide the table", as on Find areas; the selected area line with "Detailed view" stays visible) (Round 3: the table, its search box and heading open in the same modal dialog as Find areas; a row click selects and closes)
- [x] Selected area line with "Detailed view" link to `#/<city>/areas?area=<key>` (DatedAreas.tsx:123) (Task 10: verified: link #/san-francisco/areas?area=Mission%7C; now "<name>, Detailed view" (comma, no middle dot))
- [x] Table with groups "Now" and the price year; sortable columns Name, Violent / 1k (with note popover where the city gives one), Property, Rent now, Buyer competition (popover), For sale now, Median, growth spans, Gross yield (DatedAreas.tsx:128-146)
- [x] Incident cells carry grade squares, hollow where thin; "No open incident data" and N/A reasons; "≈" before tax-roll prices; yield hover shows the rent year (DatedAreas.tsx:90-97, 150-159, 172-180)
- [x] First sort click on a number column sorts high to low, name low to high (DatedAreas.tsx:89) (Task 10: verified: first click on Violent / 1k sorts descending)

## 4. New listings (`pages/NewListings.tsx` and its components; address `#/<city>/listings`)

### Page chrome
- [x] Count badge with the number of homes after the filters, placed in the page heading row, aria label "N homes" (NewListings.tsx:198, 92)
- [x] Loading and empty text: "Loading listings…", "Listings could not be loaded.", "No listings for <city> yet." (NewListings.tsx:199) Task 6: "Loading listings…" and "Listings could not be loaded." seen with the cards request held and blocked. "No listings for <city> yet." is unreachable today: index.json gives Norfolk hasListings true, so Norfolk shows "Listings could not be loaded." (data, not page code).
- [x] "No homes match." when filters leave nothing (NewListings.tsx:288)
- [x] The city's own time zone decides "today" for listing ages (NewListings.tsx:95-96, lib/listingFilters.ts:34)

### Control bar
- [x] "Filters (N)" button opens and closes the filter drawer, shows the count of active filters, `aria-expanded` (NewListings.tsx:228-229, 222)
- [x] List / Map toggle (`aria-pressed`); on a phone the page opens on the list and the map is only built when Map is first chosen; where the map sits beside the list it loads at once (Round 2b: beside the list it is sticky 12 px from the top, the screen's height less 24 px, its key over the map's corner); a phone turned landscape shows the map (NewListings.tsx:49-54, 68-79, 230-232) (Task 10: verified at 390: page opens on List, no map built until Map is chosen, then 263 pins; landscape 844x390 shows the map) (Round 3: beside the list the map is a sheet in line with the filters above it, of one fixed size, the screen's height (100svh), held at the top as the page scrolls and let go before the footer; nothing about its size changes on scroll; its key sits at its top beside the zoom buttons)
- [x] Sort menu (label "Sort"): Newest (default), Oldest, Price: low to high, Price: high to low, and "Below range first" only where a tested price model exists (Philadelphia) (NewListings.tsx:33-35, 205, 233-234)
- [x] Active filters shown as removable chips with a x each (aria label "Remove <label>"): price (From / Up to / range in $k), beds "N+ beds", baths "N+ baths", area rank "Area rank S" or "X or better", condition, usual range, "My watchlist", and one chip per chosen area (NewListings.tsx:211-221, 238) Task 6: Area rank chip now reads "Area rank: upper fifth or better" / "top fifth only".
- [x] More than 6 area chips fold to the first 5 plus "+N more", which expands them (NewListings.tsx:86-87, 219-220) (Task 10: verified with 8 areas: five chips plus "+3 more", which expands to all eight)
- [x] "Clear all" when more than one chip (keeps the sort) (NewListings.tsx:239)
- [x] "N hidden · show / hide" toggle for homes the visitor hid (NewListings.tsx:240) Task 6: Now "N hidden, show" (comma, no middle dot).

### Filters (drawer)
- [x] Price: Min and Max boxes, digits only, labels "Minimum asking price" / "Maximum asking price"; homes with no price drop out once either is set (NewListings.tsx:243-248, 127)
- [x] Beds: Any, 1+ to 5+ (homes with no bed count drop out) (NewListings.tsx:249-250, 128)
- [x] Baths: Any, 1+ to 3+ (NewListings.tsx:251-252, 129)
- [x] Area rank: Any, "S only", "A or better", "B or better", "C or better"; shown only where Find areas ranks (tiersShown) (NewListings.tsx:253-255, 130, lib/period.ts:31) Task 6: Now fifths: "Top fifth only", "Upper/Middle/Lower fifth or better"; hidden and not applied when fewer than FIFTH_MIN_POOL areas are ranked.
- [x] Condition: Any; "Findings in photos" and "Photos not analysed" (only where photos are read); "As-is or needs work (per listing)"; "Renovated or new (per listing)" (NewListings.tsx:256-260, 131-134)
- [x] Usual range: Any, Inside, Below, Above; only where a tested price model exists (NewListings.tsx:261-264, 135) Task 6: the label now reads "Likely range" (chips "Inside/Below/Above likely range"); values and behaviour unchanged.
- [x] "+ <area noun>" add menu: searchable list of areas with the number of homes listed in each, sorted by name, Enter adds the first match, Escape and an outside press close, "No match" when empty (NewListings.tsx:265-267, 300-328)
- [x] "★ My watchlist (N)" toggle, shown when areas are starred or the toggle is on (NewListings.tsx:268-269, 115-119) Task 6: with one starred area, "★ My watchlist (1)" toggles `watch=1`, a "My watchlist" chip, Filters (1).
- [x] Any filter change returns to page 1 (NewListings.tsx:93) (Task 10: verified: from page=3 a sort change drops page (back to page 1))

### Area-rank goal (the goal line inside the controls)
- [x] "Areas ranked for <goal>" line with "?" popover "About area ranks", "Change / Done" button, then goal buttons and weight sliders (same as Find areas, without must-haves) (components/ListingGoal.tsx:45-57)
- [x] The goal and weights are the Find areas choice (shared `realist-goal`) (ListingGoal.tsx:1-2, lib/useGoal.ts)
- [x] Shown only where Find areas ranks and areas.json has loaded (NewListings.tsx:272) (Task 10: verified: goal line "Areas ranked for rental income" on Philadelphia; hidden where Find areas ranks nothing (rankShown))
- [x] Each area's tier recomputed live from the goal (deferred) (ListingGoal.tsx:20-39) (Task 10: ListingGoal.tsx useDeferredValue kept; now fifths, not tiers)
- [x] N/A square reasons: "Not ranked: too little data here for this goal." and "Not ranked: fewer than N sales here a year, too few to rank." (ListingGoal.tsx:36-38) (Task 10: strings kept in ListingGoal.tsx)

### Map
- [x] Leaflet map with OpenStreetMap tiles and attribution, zoom buttons, wheel zoom only after a click (components/ListingsMap.tsx:62-67) (Task 10: verified: OpenStreetMap attribution, two zoom buttons; ListingsMap.tsx wheel rule unchanged)
- [x] One price pin per home with a position (label "$245K", "$1.2M", "?" when no price), pin tooltip "Asking $X · <address>" (NewListings.tsx:156-160, lib/listingFilters.ts:39-40, ListingsMap.tsx:93)
- [x] Pin style by days on market: under 30 days, 30 to 90, 90 plus (solid, light, hatched outline, not colour alone) (NewListings.tsx:56, ListingsMap.tsx:30) (Task 10: ListingsMap.tsx age styles unchanged (a0/a1/a2 classes))
- [x] Pins of the current page labelled first; other pages' pins faded and small; labels that would overlap shrink to dots; the active pin sits on top (NewListings.tsx:161, ListingsMap.tsx:39-58) (Task 10: verified: off / dot classes on other pages' and clashing pins; ListingsMap declutter unchanged)
- [x] Hover a pin highlights its card; hover a card highlights its pin; click a pin selects the card (moves to its page, scrolls it into view) and opens the panel (NewListings.tsx:169-176, 278, ListingsMap.tsx:94-96, 112) Task 6: Hovering a row marks its pin (now survey-flag pink); the row gets a pink edge.
- [x] Map fits all pins on first show and again when the area filter or watchlist toggle changes (NewListings.tsx:279, ListingsMap.tsx:38, 104-107) Task 6: map pin click verified (selects the row, opens the panel); fit not separately checked. (Task 10: ListingsMap fit logic unchanged)
- [x] Map re-measures and re-fits when shown after being hidden (phone Map toggle) (ListingsMap.tsx:116-126) (Task 10: verified at 390: map built on first Map tap, sized and fitted (pins visible))
- [x] A picked card pans its pin into view without changing zoom (ListingsMap.tsx:128-132) (Task 10: ListingsMap panInside code unchanged; verified a row pick opens the panel and sets ?home=)
- [x] Legend "Pin style by days on market": "< 30 days", "30-90", "90+", "other pages" (NewListings.tsx:281-284)

### Card list
- [x] 10 cards per page (NewListings.tsx:22, 152-154) Task 6: Now 10 ledger rows per page.
- [x] Pager: Prev, first, previous, current, next, last with "…" gaps, Next; scrolls to the list top on change; current page marked `aria-current` (NewListings.tsx:165-168, 330-340)
- [x] Card click (outside links and buttons) opens the panel (NewListings.tsx:366) Task 6: Row click outside links, buttons and the opened summary opens the panel. (Round 3: a row click outside its controls opens or closes the row's summary instead, as does a click in the opened summary (not on a link or button, nor one ending a text selection); the "Detailed view" button opens the panel) (Round 3, later: the visible "Summary" toggle is gone; the row click is the mouse's way, a focus-only "Show summary" button the keyboard's; the row itself takes no tab stop)
- [x] Price "Asking $X" or "not given" (NewListings.tsx:370) Task 6: The column heading says Asking; on a narrow list the row shows "Asking $X".
- [x] "Last sold" badge: last recorded sale price and month; or a non-sale transfer named as the record names it (sheriff's sale, multi-property sale, quit-claim, executor's deed, partial-interest deed, non-home parcel, non-market) with a popover; or why there is none (none on record, address not matched, unit not matched, co-op none since 2016, no public price, records unclear, not checked yet) with a popover; per-city wording for Philadelphia, New York City, Chicago, Alameda, Norfolk (components/LastSold.tsx:16-74, NewListings.tsx:371) Task 6: price and date joined by a comma ("$205,000, Mar 2023"), also in the panel lines.
- [x] "Last seen <date>" when the home has not been seen for over 14 days (NewListings.tsx:23, 353, 373)
- [x] Address button opens the panel; "Address not given" fallback (NewListings.tsx:374)
- [x] External arrow link to the publisher's listing, new tab, title "Open on <source>" (NewListings.tsx:375). Note for later tasks: the Global Constraints say the listings pages do not name source sites; this link and the "<source> ↗" links below name them today Task 6: Replaced: no arrow and no publisher name; the links read "Open listing" / "Second listing", in the opened summary, or in the row itself when the home has nothing to open.
- [x] Area line: tier square (popover naming the goal) or N/A square (popover with reason), then a link to `#/<city>/areas?area=<key>` titled "<noun>: <name>. Detailed view"; shown under the address on a phone and right-aligned on wider screens (NewListings.tsx:358-363, 376, 381) Task 6: Now its own column: area name link (no arrow), fifths pips with the goal in the tip, or N/A; the goal named once in the column heading "Area, match for <goal>".
- [x] Facts line "2 bd · 1 ba · 1,114 sq ft · Single family", with the city record's value where it differs: a "City record: ..." chip with differing figures bold, half-bath note and "Not in the city record" popovers (components/listingParts.tsx:200-255, NewListings.tsx:377) Task 6: Facts now comma-separated ("3 bd, 3 ba, 1,504 sq ft, Single family"); under them one city-record line: "City record: ..." with differing values bold on the pale amber mark, half baths dotted with the tip, missing fields "beds and baths not recorded"; "Matches the city record"; or "Not checked against the city record" (no estimate).
- [x] `?diff=inline|line|chip` (in the query or after the hash) overrides how record differences are drawn; default chip (listingParts.tsx:225-236). Developer display switch, may be removed with its modes Task 6: Removed with its modes (one city-record line now).
- [x] `?tint=single|redgreen` (in the query or after the hash, read once at load) overrides the estimate chip tint mode: "single" is one amber tone with an up or down arrow, "redgreen" is red above the range and green below. Developer display switch, may be removed with its modes (components/listingParts.tsx:98-104) Task 6: Kept (the chip code is still in use); ?tint=redgreen checked.
- [x] Estimate chip (right side) with popover breakdown: estimate and range, rough-estimate note, "Based on the city record", gap "Asking N% over/under the estimate", photo-adjusted figure, "Typical home" base and the parts that move it (area, size, etc., at least 3%, top 5), condo basis (city value and recent condo sales adjustment) (NewListings.tsx:429-437, listingParts.tsx:341-380) (Task 10: verified: popover shows on hover ("Condos are not estimated" on a none chip, breakdown on an estimate chip); Breakdown unchanged in substance)
- [x] Chip is plain inside the usual range, tinted with an up or down marker outside it, hollow when rough; screen-reader label states estimate, roughness and position (listingParts.tsx:93-137)
- [x] Chip tint strength has three steps by how far asking sits beyond the range edge: up to 10% of the estimate, 10 to 25%, over 25% (listingParts.tsx:105-114, 133) (Task 10: verified: chip classes s1 and s2 seen with t-single; TINT_STEPS unchanged; ?tint=redgreen still read)
- [x] "No estimate" chip with the reason in a popover, only where the place has estimates (priced) (NewListings.tsx:203, 380, 431-433)
- [x] Range bar: the usual range as a band, asking price as a marker, ends labelled, label "8 in 10 similar homes sold between X and Y" (NewListings.tsx:385, listingParts.tsx:169-191) Task 6: The marker now takes the asking-against-estimate colour (under, inside, over, more than 30% over), with "under/inside/over the likely range" and a dot beside the chip.
- [x] Condo basis line "City's assessed value, adjusted to recent condo sales" (NewListings.tsx:386) Task 6: no card in any city's data has a condo estimate today (searched all five listing-cards.json); the line is kept in the opened summary, unexercised. (Task 10: line kept in the opened summary and the panel (CONDO_BASIS); unexercised, no condo estimate in local data)
- [x] "Listed N days ago / today / yesterday / N months ago", hover shows the date; "List date not given" (NewListings.tsx:382, lib/listingFilters.ts:38)
- [x] "Listing summary" block: summary text (hover shows full text), or the reason there is none: No listing description, No summary: description too short, The AI reader found no facts..., Not summarised yet, No summary after 30 days, No summary: removed on request, each with its popover where one exists (NewListings.tsx:387-389, 405-408, lib/reasons.ts:11-36) Task 6: Now inside the "Summary" disclosure under the row (full text, no clamp); a home with no summary and nothing else to open has no Summary button and shows the reason in the panel Overview.
- [x] "Photo findings" block (only where photos are read): count "N findings in photos" or "No findings in photos" with the method as hover title; purple mark where a photo shows an inconsistency; up to 5 crop thumbnails (clear findings only) linking to the listing, with "+N" for more; or the reason there are none: No photos to read, Too few photos to read, No photo findings after 30 days, Photos can't be read: site rules unclear, Photo analysis not run yet (NewListings.tsx:390-391, 410-426, lib/reasons.ts:23-42, lib/findings.ts) Task 6: Now inside the "Summary" disclosure.
- [x] Footer of the card: source link(s) "<source> ↗" to each publisher listing; "Hide / Unhide" button (NewListings.tsx:392-395) Task 6: Replaced by "Open listing" / "Second listing" links and Hide / Unhide in the row's last column. (Round 3: the row's action cell is "Detailed view" and "More" (the "Summary" toggle there was removed: a row click opens the summary; for the keyboard a "Show summary" / "Show details" button, with aria-expanded and aria-controls, stays out of sight until it has focus); "More" opens a menu "See listing 1", "See listing 2", ... (new tab, noopener noreferrer, no source named) and, after a hairline, Hide / Unhide; arrows, Escape and an outside click as the city menu)
- [x] Hidden homes stay out of the list unless "show" is chosen, then they appear dimmed (NewListings.tsx:125, 364)
- [x] Cards carry `data-id`, `on` class for hover or picked (NewListings.tsx:364) Task 6: Rows carry data-id and "on".
- [x] Crop thumbnails on a card have the title "<label>. Crop of a <credit> photo; opens the listing."; the "+N" link has "More crops of <credit> photos; opens the listing."; the external arrow has aria label "Open the publisher's listing" (NewListings.tsx:375, 421-423) Task 6: Titles now "<label>. Opens the listing." and "More crops. Opens the listing."; the arrow link is gone.
- [x] The "Filters (N)" count counts the areas filter as one however many areas are chosen, and the watchlist toggle as one (NewListings.tsx:222)

### Detail panel (`components/ListingPanel.tsx`; `?home=<id>`)
- [x] Opens as a slide-in panel (full-screen sheet on phones); `?home=<id>` in the hash; opening pushes a history entry so Back closes it; Close uses history.back when it pushed (NewListings.tsx:178-189, ListingPanel.tsx:99-100)
- [x] Back and Forward re-read the address and keep the scroll position (NewListings.tsx:190-195) Task 6: Back closes the panel, Forward reopens it.
- [x] An address with `?home=` opens the panel straight away (NewListings.tsx:196, 293)
- [x] Close button "✕ Close", Escape (when no lightbox is open), click on the dim backdrop (ListingPanel.tsx:75-79, 99, 111)
- [x] Focus moves to Close on open and returns to the opener on close (ListingPanel.tsx:66-71)
- [x] Header: asking price; estimate chip with gap words ("Asking N% over the estimate") or the No estimate chip; address; area line with tier square (hover names the goal), "Tier X for <goal> · <noun>: <area>" or N/A square (ListingPanel.tsx:101-118) Task 6: Area line reworded to "<noun>: <area>" then the fifths (goal named in the tip).
- [x] Tabs Overview, Findings (with count when photos are read), Price, Area; a tab opens at its top; the panel returns to Overview for another home (ListingPanel.tsx:72-74, 119-122)
- [x] Footer: "View on <publisher> ↗" link, Hide / Unhide button (ListingPanel.tsx:133-136) Task 6: Now "Open listing" (and "Second listing") buttons, no publisher name.
- [x] Detail data loads on first open from `<city>/listing-detail/<name>.json` (ListingPanel.tsx:58)

#### Overview tab
- [x] Fact grid: Beds, Baths, Size, $/sq ft, Built, Type, each with "record <value>" where the city record differs (ListingPanel.tsx:147-160)
- [x] "Listing summary" section: "Listing says" tag chips (with popovers saying what each means), then the AI-read facts grouped Condition and updates, Sale terms, Location, Features; first 8, "Show all (N)" / "Show fewer"; credit line "Facts taken from the listing text by an automated reader..." plus the publisher link (ListingPanel.tsx:161-193, components/listingTags.tsx:11-35, 125-135) Task 6: The link now reads "Open listing"; with no facts and no summary the reason line (lib/reasons.ts) shows here.
- [x] Listed date, "first seen" and "last seen" dates (ListingPanel.tsx:165-169)

#### Findings tab (photos)
- [x] "No photos analysed for this place." where the city has no photo reading; "Photos not analysed yet." / the reason text; "Loading…" (ListingPanel.tsx:241-248) (Task 10: strings kept in ListingPanel.tsx; verified "Photos not analysed yet." on a Philadelphia listing)
- [x] Condition chip (from the photos, "from a few photos" when thin) and "N findings in photos"; method line (ListingPanel.tsx:252-254)
- [x] Condition chip hover title: "From the listing photos", or "From a few of the listing photos" when thin (listingParts.tsx:83) (Task 10: ConditionChip title kept, used in the panel's Findings tab)
- [x] Findings grouped by room (Exterior, Yard, Utility room, Bedroom 1, Unknown bedroom, Kitchen...), rooms with most findings first, numbered rooms in order, Unknown room last; each line "Label, item" with crops (ListingPanel.tsx:199-237, 255-266)
- [x] Crop images with marks (box or point); click enlarges (ListingPanel.tsx:258-264)
- [x] "Photo inconsistencies (N)" group with purple mark and a pair of crops "Photo A" / "Photo B" per item (ListingPanel.tsx:267-278) Task 6: 711 Kenmore Rd (Philadelphia): "Photo inconsistencies (1)" with its crop pair.
- [x] "Show low confidence (N)" / "Hide low confidence" toggle; low-confidence lines carry a "!" mark with a tip (ListingPanel.tsx:62, 279-280)
- [x] "Crops of <credit> photos (tap to enlarge)" and a link "all photos on <credit> ↗" (ListingPanel.tsx:281). Note: this is the publishers' photo link the Global Constraints rule out for new work; record it here so its removal is deliberate Task 6: Now "Crops from the listing's photos (tap to enlarge), Open listing": no publisher named.
- [x] Listing's own photo label ("Listing label: ...") and "Not shown in photos: ..." line (ListingPanel.tsx:282-283)
- [x] Lightbox: enlarged crop sized to the screen, caption with evidence text, "N of M", credit and listing link, "Hide marks / Show marks" toggle, previous and next buttons, ArrowLeft/ArrowRight keys, swipe left or right, Escape and backdrop click and X close, focus on close (ListingPanel.tsx:360-397) Task 6: Caption now ", N of M, a crop of a listing photo, enlarged. Open listing".
- [x] Lightbox caption carries the "!" low-confidence mark for a low-confidence finding (ListingPanel.tsx:388) Task 6: 743 S Mildred St, after "Show low confidence (1)".

#### Price tab
- [x] "Estimate" section with the full breakdown, range bar, "8 in 10 similar homes sold between...", and the "Worth checking" list (photo findings, not shown in photos, listing label, minus tags) for homes asking outside the usual range (ListingPanel.tsx:287-295, listingParts.tsx:151-165, 193-198)
- [x] "No estimate" with the reason; or a plain "Asking $X · $N/sq ft" line (ListingPanel.tsx:294-295) (Task 10: kept; the plain line now reads "Asking $X, $N/sq ft" (comma))
- [x] "$/sq ft" section: asking against sold here (houses only) (ListingPanel.tsx:296-298)
- [x] "This address" section: last sold lines, transfer notes, "Before that", "City assessment $X" (ListingPanel.tsx:299-302, components/LastSold.tsx:77-92)
- [x] "Recently sold nearby" list: address, price, month year, sq ft, distance in m or km (ListingPanel.tsx:303-307)

#### Area tab
- [x] Area head: tier square or N/A, area name, "ZIP ..." and "Detailed View" link to `#/<city>/areas?area=<key>` (ListingPanel.tsx:345-351)
- [x] Rows with a mini bar comparing the area with the city: Median sold, Growth 1 yr (N/A with reason when thin), Rent / mo (with rent detail title), Gross yield (where the city has it), Violent / 1,000 and property incidents with incident counts, or "No open data" (ListingPanel.tsx:325-343, 352-356, components/MiniBar.tsx)
- [x] "This home is not placed in an area." when no area (ListingPanel.tsx:320) (Task 10: string kept in ListingPanel.tsx)

### Saved settings and addresses
- [x] localStorage `realist-hidden-listings:<city>`: ids of hidden homes (NewListings.tsx:25, 90)
- [x] Hash query, kept in step with the filters (replaceState): `min`, `max`, `beds`, `baths`, `tier`, `cond`, `est`, `sort`, `page`, `home`, `areas` (comma-joined encoded area keys), `watch=1`; defaults left out; an old `sort=gap` reads as `below`; an invalid `est` reads as Any; `tier` is S, A, B, C or D (the redesign changes these to fifths, so an old `tier=A` link must read as Any without an error) (lib/listingFilters.ts:6-31) Task 6: checked `tier=A` (reads as Any, dropped from the hash), `page`, `home`, `areas`, `sort`, `min`, `beds`, `tier=2`.
- [x] Links from Find areas: `#/<city>/listings?areas=<keys>&watch=1` (lib/areaPick.ts:21-25) (Task 10: areaPick.ts unchanged; areaPick.test.mjs passes)
- [x] Filters are not rewritten while the route is another page (listingFilters.ts:25-28) (Task 10: listingFilters.ts unchanged in this respect; listingFilters.test.mjs passes)
- [x] Shared `realist-goal`, `realist-watchlist:<city>` (see section 1)

## 5. Neighborhoods (`pages/Areas.tsx`; address `#/<city>/areas`)

### Map card
- [x] Heading "<metric title> by <area noun>" and the line "Bigger circle = more homes sold in 12 months. Tap one for details." (San Francisco: "Tap a circle for details.", all circles one size) (Areas.tsx:147-148, 74, 110)
- [x] "Map colour" segmented control: Price, 1-yr change, Rent yield, Violent, Property; a colouring that no area has a figure for, or that the city does not offer, is not listed; dated cities name the periods ("Change 2023-24", "Yield <year>") (Areas.tsx:34-40, 79-85, 150-151)
- [x] `?metric=price|change|yield|violent|property` in the page query (before the hash) opens that colouring (Areas.tsx:63)
- [x] Circle map: one circle per area, size by homes sold, colour by the chosen measure in five classes; selected circle larger with a dark ring; hover label "<name> (<group>): <measure> · $median median, N sold" with "≈" before tax-roll prices; click selects and on a phone scrolls to the detail (Areas.tsx:104-117, 153, components/MapView.tsx:74-89)
- [x] 1-yr change map only separates Down, No clear change, Up (Areas.tsx:28-30, 36, 156-157)
- [x] Legend: five classes "up to X", "X – Y" with "Lower ... higher price", "Fewer ... more incidents per 1,000 residents" end words (Areas.tsx:42-46, 154-163)
- [x] MapView: OpenStreetMap tiles with attribution, zoom, wheel zoom only after a click, touch behaviour (one finger scrolls the page, two move the map, hint shown) (components/MapView.tsx:30-72)

### Detail card
- [x] Opens on `?area=<key>` in the hash (an area name also works); selecting an area rewrites `?area=` without a new history entry; changing the hash re-reads it; an opening link on a phone scrolls to the card once (Areas.tsx:48-71, 130-136)
- [x] Opens on the area menu's first entry (alphabetical, the menu's own sort, lib/areaPick.ts firstByName) when none is named; a named area (?area=, the watch list, Detailed view from Find areas) opens that area (Areas.tsx) (Round 3: was the busiest area)
- [x] "Pick an area" summary (areas tracked, highest median, lowest median, city median) after Close (Areas.tsx:167-177, 236-239) (Round 2a: its text now says "Pick one above or select a circle on the map"; it also carries the table button. Close still returns to the busiest area, so this summary shows only when the city has no areas)
- [x] Heading "<area> · <group>", ZIP codes, "N% <type> homes", "Where its homes are: ..." split for combined areas (Areas.tsx:371-373) (Task 4: name is the page heading with the flag mark; group, ZIPs and home type on the line under it, joined by commas) (Round 2a: the name is a picker like the city picker: button with the open area's name, a search box and the city's areas A to Z; typing filters, arrows move, Enter picks, Escape closes; "Pick a <noun>" with no area open; components/AreaPicker.tsx)
- [x] "☆ Watch / ★ Watching" button (shared watchlist) and "Close" button (Areas.tsx:374, components/bits.tsx:100)
- [x] Row group "Prices and sales": Median price, Growth 1 and 5 years, Price / sq ft, Homes sold, Rent / mo, Gross yield (net and gross), Buyer competition (popover); group "Compared with the city": violent, property, incidents 1 yr (Areas.tsx:291-349, 377-381) (Task 4: second group now headed "Growth, yield, and incidents" under "How it compares with <city>'s <noun>s")
- [x] Each row: label, value and a comparison bar against the city (hover shows "Area X · City Y", colour shows better or worse than the city); N/A with reason popover where thin; "No open incident data" where the town publishes none (Areas.tsx:351-366, components/MiniBar.tsx) (Task 4: StatBar, position among the city's areas in fifths, green to red or neutral blue; hover now "Area X, city Y", with the rough reason first where hatched; the bar has a text alternative) (Round 2a: one line per measure: label, the city's lowest figure, bar with the middle tick, highest figure, then the value with its note beside it; low-confidence bars hatched (key "Low confidence") with "(small sample)" (count reasons) or "(low confidence)" (many very cheap sales behind a yield) muted beside the value and in the bar's text alternative; a change on 100+ sales rough only for its period or spread is plain, its tap line "Likely between X and Y" (lib/statBar.ts caveatOf))
- [x] Rows with more detail are buttons that open an extra text line (exact figures, ranges, "Could be ... with this few sales", "Homes that sold twice: N%", rent lines, yield before and after costs, buyer detail) (Areas.tsx:246, 359-363)
- [x] Rows not shown: Homes sold for San Francisco, Price / sq ft where no floor area is on record (Alameda County), Gross yield where switched off (Areas.tsx:327)
- [x] Listings line "Listings, <month>: N for sale · N newly listed · N% with a price cut" (Areas.tsx:383, 393-401) (Task 4: commas instead of middle dots) (Round 2c: the line is gone from the comparison card; the figures now live in their own card "Homes for sale, <Month YYYY>" (ForSaleCard): the count for sale in <Month> with "Up/Down N% in a year", the count newly listed in <Month> with a ring for its share of those for sale ("N% of those for sale"; no ring where either count is missing or new exceeds for sale), and the share with a price cut with a ring and "Up/Down N points in a year"; a figure the engine leaves out is not shown, and the card is not shown when an area has none; wording in lib/listingsCard.ts)
- [x] Line chart of the quarterly median sale price with year ticks (Areas.tsx:384-386, charts/LineChart.tsx) (Task 4: in its own card under the map) (Round 2c: from 1180px wide it sits in a second row of the page grid, right column beside the "Homes for sale" card, both cards one height; with no listing figures it takes the whole row)
- [x] Footnote "Quarterly median" with span note and a link "Recent sales" to `#/<city>/sales` (Areas.tsx:387) (Task 4: "Quarterly median, <span note>." then the link)

### Table "All areas"
- [x] Search box "Find an area" over name, group and ZIPs; "No area matches ..." (Areas.tsx:184, 218) (Round 2a: the whole table is closed by default behind "See all N <noun>s in a table" / "Hide the table" at the foot of the comparison card, as on Find areas; opening scrolls to it; nothing stored)
- [x] Sortable columns: name, Median price, growth 1 and 5 years, $/sq ft, Homes sold, Rent / mo, Gross yield, Violent / 1k (popover note where the city gives one), Property (definition popover); Trend sparkline; default sort Homes sold high to low (San Francisco: median) (Areas.tsx:86, 188-200)
- [x] First click on a column sorts high to low (name: low to high); second reverses (Areas.tsx:139)
- [x] Row click selects the area and scrolls to the card on a phone; selected row marked (Areas.tsx:204)
- [x] Cell content: name with group and ZIPs; "≈" nowhere here but N/A reasons; "No open incident data"; hover on rent shows rent lines, hover on incident rates shows counts (Areas.tsx:205-215)
- [x] Table drawn just after the map and card (interruptible render); box scrolls at 560 px (Areas.tsx:88-95, 186)

## 6. Crime (`pages/Compare.tsx`; address `#/<city>/compare`; named "Crime" in the nav, headed "Crime")

- [x] Empty state "No incident data for <city> yet." when the city has no source (Compare.tsx:219) (Task 10: string kept in Compare.tsx (no local city lacks a source))
- [x] Stat tiles: Violent per 1,000 (with count, "12 months to <month>" and the city's note; not for cities without violent figures), Property incidents per 1,000 (definition popover), Incidents 1 year (change vs the year before, with the span and note), Median sale price with change (Compare.tsx:225-235) (Task 5: the city note and change note now on their own line, no middle dot)
- [x] Heading "Reported incidents by <area noun or neighbourhood>" and the none-line for partial coverage (Compare.tsx:239)
- [x] "Map shows" segmented control: Violent rate, Property rate, 1-year change, Median price; violent hidden where the city publishes none; change hidden where the city does not mark area trends (Compare.tsx:16-21, 171, 185)
- [x] `?metric=` in the page query opens a tab (falls back to the first if not offered) (Compare.tsx:172)
- [x] Section map coloured in five classes; click selects an area; hover label with violent and property rates and counts, change, and median price; "No open incident data" where none (Compare.tsx:166-196, 91-98) (Task 10: verified: hover label with violent and property rates, counts, change and median; a map click selects the area (Oxford Circle to Hunting Park, same as the old site)) (Round 2b: the "Map shows" switch, map and key are one sticky pane beside the area panel, at most the screen's height; verified a map click while scrolled selects the area)
- [x] Legend with end words, class ranges, hollow swatch "No figure" / "No figure or no open data", the change note (Compare.tsx:32-42, 191-194)
- [x] Area panel: area picker menu (sorted by name, with group), name, residents and ZIPs, meters for Violent / 1k, Property incidents / 1k, Incidents 1 yr, Median sale price, each with a city tick; Buyer competition line with popover (Compare.tsx:122-163) (Task 5: drawn as stat bars, position among the city's areas with lowest and highest under each; the tick is the city middle and the city figure is the note under each value, "city 7.3"; a short key below)
- [x] Meters drawn muted for small areas with few incidents; N/A with reason popover (Compare.tsx:52-54, 100-120) (Task 5: hatched, as Neighborhoods, with "Small area, only N incidents" on hover) (Round 2a: still hatched, now also "(small sample)" muted under the city figure and in the bar's text alternative; key entry "Low confidence". Crime has no all-areas table, so nothing to collapse)
- [x] Opens on the most populous area that has a rate (Compare.tsx:208-214)
- [x] Footnote naming the police source(s) with links (new tab), "last 12 months", and the violent and property definitions (Compare.tsx:245-249)

## 7. Explore (`pages/Explore.tsx`, `lib/duck.ts`; address `#/<city>/explore`; headed "Sales explorer")

### Loading
- [x] Sales are read in the browser with DuckDB-WASM, loaded only on this page; the file is Parquet over HTTP where published, else CSV; phones and devices with 4 GB or less default to the last few years (Explore.tsx:320-326, 273-276)
- [x] Status card with progress bar (role progressbar), numbered steps, seconds elapsed and "slower than usual" after 25 s; when ready "N sales · full history or <from> to <to> · ready in N s" (Explore.tsx:698-719)
- [x] "Sales loaded" segmented control: recent years or full history, disabled while loading; "Load full history (N MB)" notices where recent only is loaded and the filter wants more (Explore.tsx:664-668, 886, 1055)
- [x] Error card (role alert): out-of-memory, damaged file, or the message; "Try again", and "Load only the last N years (N MB)" (Explore.tsx:674-682, 375-381) (Task 10: Explore.tsx logic unchanged (copy only: separators, Previous/Next without arrows))
- [x] The Parquet read retries once past every cache, then falls back to the plain download; a notice appears after the fast file has failed for over a week: "Please let me know: ryan@ryandao.dev" (Explore.tsx:351-368, 558) (Task 10: unchanged; contact ryan@ryandao.dev)
- [x] localStorage `realist-explore-fast-fail`: when the fast file first failed (Explore.tsx:642-647)
- [x] "The sales files for <city> are not published yet." and "Loading…" states (Explore.tsx:535-536)

### Quick questions
- [x] Eight one-click questions (`aria-pressed`, disabled until ready): What sells under $250K, and where? Where are 3-bed homes cheapest per sq ft? Where does $400K buy 1,500+ sq ft? How have prices moved year by year? Homes sold twice within 2 years: how much did the price change? Where did typical prices rise most this year? Recent sales at under half the area's typical price. Do prices change with the season? (Explore.tsx:151-243, 561-570)
- [x] Questions whose preset matches no sale in the city (San Francisco near $400K) or that need beds or size the city lacks are not offered (Explore.tsx:146, 390-400)
- [x] An answered question shows its text and note, "Adjust the filters to refine" for filter presets, and "← Back to search" for SQL answers (Explore.tsx:884, 1051-1052)
- [x] Answers to quick questions and SQL also say "Whole city; the filters do not apply here."; "Working it out…" while waiting; "Nothing matched." for no rows; "≈" on prices beside an address where estimated (San Francisco) (Explore.tsx:1053, 1056, 1075, 1095)
- [x] Hand-written SQL result columns are formatted by a guess from the column name (dates, percents, dollars, plain numbers) (Explore.tsx:264-271)
- [x] SQL answers: stats tiles (flips: Homes sold twice, Typical change, Typical $ change, Sold for more), result table with a "Bars show" switch, "Show more" in steps of 100, row count line "N rows (first N kept; CSV has all)" (Explore.tsx:186-193, 1058-1105)

### Search sold homes (filter panel; a drawer behind a Filters button on phones, with a scrim and a close "×")
- [x] Where: search box "<area noun> or ZIP", suggestions with sale counts, "Most sales" hint, ArrowUp/ArrowDown/Enter/Escape, Backspace removes the last pick, "No match"; picks as removable chips (Explore.tsx:739-741, 813-860)
- [x] Sold in the last: 6 mo, 1 yr, 2 yr, 3 yr, 5 yr, All; dated cities read "Sold in the ... to <month>"; titles warn when only some years are loaded (Explore.tsx:46-48, 743-750)
- [x] Price: Min and Max menus (50K to 3M) (Explore.tsx:44, 753-760)
- [x] Beds: Any, 1 to 4, 5+; shown where the city has bed counts (Explore.tsx:762-770)
- [x] Note "Beds recorded for N% of sales; the rest are left out." under Beds when a bed filter is set and coverage is under 90% (Explore.tsx:769) (Task 10: string kept in Explore.tsx)
- [x] Home type chips, multi-select (Explore.tsx:772-780)
- [x] Size (sq ft): Min and Max menus (500 to 4,000) (Explore.tsx:45, 783-790)
- [x] Note "Size recorded for N% of sales; the rest are left out." under Size when a size filter is set and coverage is under 90% (Explore.tsx:790) (Task 10: string kept in Explore.tsx)
- [x] "Clear all" and "Show N homes" (Explore.tsx:793-795)
- [x] "Clear all" also resets the grouping, ranking and sort and returns to search; it is disabled when nothing is set and the period is 12 months; the other button reads "Show results" when no count exists (Explore.tsx:551, 794-795)
- [x] Filters button on the toolbar, with the active count (Explore.tsx:580)
- [x] On a phone the open drawer locks the page behind it from scrolling and a tap on the scrim closes it; choosing a quick question closes the drawer and scrolls to the results (Explore.tsx:418-423, 490, 502, 576)

### Results
- [x] Headline "N homes sold <filters in words>", or "N sales seen in tax records" for San Francisco; "Searching…" (Explore.tsx:888-890)
- [x] Four tiles: Typical price, Most sold between (middle half), Typical $/sq ft (with the share that has a size), Homes sold or Sales seen with the date span (Explore.tsx:891-897)
- [x] Tile foot texts: "median sold price", "middle half of sales", "No floor area on record" / "N% have a size on record" / "where size is known", and the date span (Explore.tsx:892-896)
- [x] Wait texts "Getting the sales ready…" and, when loading failed, "Results appear once the sales load."; after Cancel, "Stopped." adds "Change a filter or pick a question to search again." (Explore.tsx:593, 597)
- [x] "No sales match. Try a wider price range or a longer period." (Explore.tsx:898) (Task 10: string kept in Explore.tsx)
- [x] "Break down by": Nothing, <area noun>, Year, Home type; group table with "Rank by" Sales / Price / $/sq ft, ascending or descending toggle, bars, click a name to show only it, "Show all N" / "Show fewer"; "Sales seen" label for San Francisco (Explore.tsx:900-913, 944-1000)
- [x] Group table rule: with Price or $/sq ft ranking, groups with under 5 sales are left out and counted in "N <areas|groups> with under 5 sales not ranked"; years are always ranked; foot notes "Tap a name to filter to it." and, for San Francisco years, "Counts are sales seen in tax records, not every sale; the newest year is provisional." (Explore.tsx:53, 952, 996-998) (Task 10: string kept in Explore.tsx)
- [x] "The sales" list with Sort menu (Newest, Oldest, Price high to low, low to high, $/sq ft low to high, Biggest; the last two only where sizes are known), 25 per page, "← Prev / Next →" and "N to N of N"; "≈" on estimated prices; per-row price source for Alameda (Explore.tsx:13, 917-931, 1010-1020)
- [x] Toolbar: "Cancel" while a slow query runs, "Copy link" (copies the address, shows "Link copied"), "Download CSV" (file `realist-<city>-sales.csv`, or `realist-<city>-<question>.csv`) (Explore.tsx:583-587, 505-530)
- [x] "Answered in N ms/s, on your device." (Explore.tsx:614)
- [x] Error box "That did not work." with the message, or "Stopped." after Cancel (Explore.tsx:591)
- [x] Results area is an `aria-live="polite"` region (Explore.tsx:578) (Task 10: aria-live kept in Explore.tsx)

### Advanced: write SQL
- [x] Collapsible "Advanced: write SQL" (`details`, open when a shared query is in the link) (Explore.tsx:618)
- [x] SQL box (label "SQL query", placeholder example), "Run" (Ctrl or Cmd + Enter also runs), "Cancel", "Start from what is on screen", hint "Ctrl/⌘ + Enter runs. DuckDB SQL." (Explore.tsx:623, 1117-1125)
- [x] Column list: tables `sales` and `areas` with every column and type, folded `details`, `sales` open; note about `USING (area)` (Explore.tsx:1130-1148, lib/querySchema.ts)
- [x] Read-only copy in the browser; a query in a shared link shows in the box but never runs until Run is pressed (Explore.tsx:299-305) (Task 10: unchanged)
- [x] Note under the SQL box for a shared link: "This link came with a query. Read it, then press Run." (Explore.tsx:627) (Task 10: string kept in Explore.tsx)
- [x] Page footnote, by city: San Francisco tax-roll estimate note; Alameda County "Recorded sales from <month> · ≈ earlier prices estimated from the tax roll"; else "Recorded sales only"; then "typical = median · not adjusted for inflation · runs on your device, nothing is sent" (Explore.tsx:633-634)

### Addresses (all after `?` in the hash, kept in step by replaceState)
- [x] `in` (places joined by `~`), `w` (months), `lo`, `hi`, `beds`, `t` (types joined by `~`), `s1`, `s2`, `g` (none, area, year, type), `m` (sales, price, ppsf), `asc=1`, `o` (new, old, priceDown, priceUp, ppsfUp, big), `ask` (question id), `sql`, `data` (full, recent, parquet) (Explore.tsx:15-25, 100-134, 323-325)
- [x] Defaults left out (12 months, newest, etc.) (Explore.tsx:115-133)

## 8. Market (`pages/Market.tsx`; address `#/<city>/market`; headed "Housing market")

### City view
- [x] Filter row: "Area" menu ("All of <city>" or one area, sorted by name, with group), "Home type" segmented control (All homes, Single family, Condo, Co-op, Multi-family as the city has them), "Time range" (3 years, 5 years, All), "Compare home types" checkbox (only when more than one type) (Market.tsx:91-100)
- [x] Choosing a home type clears Compare (Market.tsx:93) (Task 10: verified: Compare home types unticks when a home type is chosen)
- [x] Stat tiles: Median sale price (with change vs a year earlier and "3 months to <month>"; "Held back: <year> is provisional" for San Francisco), Price per sq ft ("Not published, no floor area on record"), Homes sold (or "<tax-roll count>, not every sale" for San Francisco), Middle half of sales (Market.tsx:102-120)
- [x] "Sold since <month>, price pending" card for San Francisco (components/NewerRoll.tsx, Market.tsx:121) (Task 10: verified on San Francisco Market)
- [x] Listing tiles when present: Homes for sale, Newly listed, Median asking price, Listings with a price cut (each with change vs a year earlier) (Market.tsx:123-134)
- [x] Chart "Median sale price" with the middle-half band; or one line per home type in compare mode (Market.tsx:137-141)
- [x] Chart "Homes sold per month" (not for San Francisco; starts at the first recorded month for Alameda County) (Market.tsx:143-146)
- [x] Chart "Sale prices, <period>" histogram by price band (Market.tsx:148, 176-184)
- [x] Chart "Price per square foot" (where floor areas exist) (Market.tsx:150-155)
- [x] Chart "Repeat-sales price index" (Market.tsx:157-165)
- [x] Every chart card has a "Show table / Show chart" toggle with the same numbers, newest first (charts/ChartCard.tsx:21-38)
- [x] Chart hover: crosshair and tooltip with month and value (or "too few sales"); line charts label series ends; end labels when they fit (charts/LineChart.tsx:77-125, charts/ColumnChart.tsx:44-69)
- [x] City footnote text (Market.tsx:168)
- [x] Tax-roll note "≈ before <month>: estimated from the tax roll." in chart subtitles (Market.tsx:138) (Task 10: verified on Alameda Market)

### One-area view (`?area=<key>` in the hash, set by the Area menu)
- [x] `?area=<key>` kept in the hash by replaceState; arriving from Sold prices or elsewhere opens that area (Market.tsx:27, 31, lib/areaTrends.ts:36-47)
- [x] Time range 3 or 5 years; note "All home types · sold prices only" (Market.tsx:238-243)
- [x] Tiles with "!" warning marks for figures resting on few sales: Median sale price, Price per sq ft, Homes sold, Middle half of sales (Market.tsx:245-269)
- [x] Charts: Median sale price (rolling, with hollow "few sales" points), Homes sold per month, Sale prices histogram, Price per sq ft (Market.tsx:272-295)
- [x] Footnote "Hollow yellow points: under N sales." and the growth span note (Market.tsx:297)
- [x] "!" warning marker: hover, focus or touch shows "Based on few sales" (Market.tsx:199-205) (Task 10: Market.tsx marker code unchanged (no thin area exercised))
- [x] "No monthly figures for <area> yet." and "Loading <area>…" (Market.tsx:46-48) (Task 10: strings kept in Market.tsx)

## 9. Sold prices (`pages/Sold.tsx`; address `#/<city>/sold`, old `#/<city>/sales`; headed "Sold prices by <area noun>")
- [x] Lead line naming the months compared ("Last N complete months (<period>), against the same months a year earlier"), the provisional-year note, and the count of provisional sales listed under areas (San Francisco) (Sold.tsx:72-74)
- [x] "Show" segmented control: All N, Selling more N, Selling less N (not for San Francisco) (Sold.tsx:77-79)
- [x] "Sort by" menu: Most sold, Typical price, Price per sq ft, Price change, Sales change, Latest sale, Name; entries dropped where the city has no counts or no floor area (Sold.tsx:12-16, 80-84)
- [x] "Find" search over name, group and ZIPs, placeholder "<noun> or ZIP" (Sold.tsx:85-87)
- [x] Header row of sortable column buttons (arrow marks, `aria-sort`): name, Typical price, Middle half, Per sq ft, Vs year ago, Sold (N mo), Sales pace, Latest sale; first click on a number sorts high to low (Sold.tsx:63-68, 91-100)
- [x] Each area is a row button (`aria-expanded`) showing typical price (rounded to $1,000; "Too few sales"), middle half, $/sq ft, price change in words ("up N%", "down N%", "flat"), sold count with change, "Selling more / Selling less / Steady", latest sale date (Sold.tsx:107-116)
- [x] Open row: latest sales list (date, address, type, price with "≈" where estimated, $/sq ft), "Address not published", "Sold in <year>, provisional" list for San Francisco, "Latest on the county's list as of <date>", and a link "Price trend for <area>" to `#/<city>/market?area=<key>` (Sold.tsx:117-146) (Task 10: verified: San Francisco "Sold in 2025, provisional" and "Price trend for Noe Valley" (#/san-francisco/market?area=Noe%20Valley%7C); Alameda "Latest on the county's list as of Nov 5, 2026")
- [x] "No <noun> matches." (Sold.tsx:150)
- [x] Footnote with price basis, county list date and "typical = median" (Sold.tsx:153-156)

## 10. Price drivers (`pages/Drivers.tsx`; address `#/<city>/drivers`)
- [x] "Price drivers are not available for <city> yet." / "Loading <city>…" (Drivers.tsx:218-219) (Task 10: strings kept in Drivers.tsx)
- [x] Headline sentence comparing the estimate with the city's assessment (or price per sq ft), flagged style when ours is not best; "Half of estimates were within N% of the later sale price" with the lean note (Drivers.tsx:233-273)
- [x] "How the model was tested" segmented control: Blind test, Not blind, with a note saying what each means (Drivers.tsx:275-279)
- [x] Stat tiles: nearby-sales estimate, adjusted assessment (where present), the reference method, each with typical error and share within 10% (Drivers.tsx:281-291)
- [x] Chart card "How close each estimate gets" (horizontal bars, hover tooltip rows: Typical error, Within 10%, Within 20%, Leans high or low) with table toggle (Drivers.tsx:294-297, 33-110)
- [x] "What the assessment misses" numbered list (up to 6) with the share each explains (Drivers.tsx:298-315)
- [x] Chart card "What moves price" (effect bars with 95% interval whiskers, hover tooltip: Sold for, Range, Explains, Known for) with table toggle (Drivers.tsx:318-321, 244-258)
- [x] Ladder cards "Interior condition" and "Exterior condition": dots per rating, a second dot set "2023-24 sales only", rough-level text, table toggle (Drivers.tsx:323-334, 29-31)
- [x] "What photos tell us" card, only where the city has photo effects: typical error before and after photos, "N points better", bars per clear finding and sub-finding, "Tested on N unseen homes", table toggle (Drivers.tsx:176-212, 336)
- [x] "Error by price and home type" card: "Group by" Estimated price / Home type, table of typical error per method with the closest in bold, "All" row, table toggle (Drivers.tsx:338-359)
- [x] Narrow screens draw effect charts with labels above bars (Drivers.tsx:39-44)

## 11. Methods (`pages/Methods.tsx`; address `#/methods`)
- [x] Heading, intro paragraph, "Last tested <date>. Data through <cities and months>." from the tested cities (Methods.tsx:368-373)
- [x] Key of the four verdict chips with meanings, and the tally line "N yes, N partly, ..." with "Open 'Method' under any answer..." (Methods.tsx:375-378)
- [x] Jump links to the four topics with counts: Home prices, Listings, Areas, Our data (`#/methods?<topic id>`) (Methods.tsx:380-382, 43, 129, 185, 275)
- [x] `#/methods?<id>` scrolls to a topic or one answer (ids `m-<id>`), on load and on hash change (Methods.tsx:350-359)
- [x] Each topic is a card with icon, title, subtitle; each answer has the question as a heading, a verdict chip, the evidence text, an optional note, and a "Method" fold with "In plain terms" and "Technical" (Methods.tsx:325-343, 384-392)
- [x] "Words on the site" fold with the glossary (Methods.tsx:394-399)
- [x] "Questions about a test?" mailto link (Methods.tsx:401-403) (Task 10: verified: mailto:ryan@ryandao.dev)
- [x] No city in the address; hides the city heading (App.tsx:89, 178)

## 12. Data Engine (`pages/Pipeline.tsx`, `components/LiveFeed.tsx`; address `#/engine`)
- [x] "The data engine has not completed a run yet." when status.json has no run (Pipeline.tsx:46) (Task 10: string kept in Pipeline.tsx (local status.json has a run))
- [x] Heading "Data Engine" and "Public records in, checked numbers out." (Pipeline.tsx:57-58)
- [x] City segmented control: All cities and each city; kept in `?city=` (in the page query, before the hash) with replaceState (Pipeline.tsx:26-41, 61-62)
- [x] Chips: "Last run <time ago> · <duration>" (hover shows the date and time), and "N/N checks passed", "N warnings" or "N failed" (Pipeline.tsx:63-68)
- [x] Intake terminal (live feed): header with a pulse, a Sales / Listings switch (listings only where a listings file exists), "Newest sale the city has published: <date>, checked <date>" per city, replayed rows arriving one by one (60 ms), "Kept" or "Left out" with the reason on hover, "≈" on tax-roll prices; footer "next run in" and counts; rechecks on an interval and highlights new rows; honours reduced motion (LiveFeed.tsx:23-202)
- [x] Listings feed: Read time, asking price, street, Kept or Dropped, reasons, "!" mark for not seen lately, tally "N new, N merged, N price changed, N not seen lately, N taken off", "N taken off: no longer for sale", "skipped while reading: ..." (LiveFeed.tsx:160-202)
- [x] "Next run in" card with a live countdown (role timer) and a light per source (pulled, unchanged, failed, hover names it) with a key (Pipeline.tsx:118-141)
- [x] City view: "Kept and thrown out" list of rejection reasons with counts and shares; city panel with ring (share kept), Read, Kept, Rejected, Stored, Latest sale, check lights, and coverage meters (Area, Map point, Floor area); Quality gate list with each check's detail; Sources table (Read, Kept, New, Req., Result; grey rows for unchanged sources with hover "From the pull of ..."; "Pulled / Failed / Unchanged") (Pipeline.tsx:144-160, 196-233, 267-315)
- [x] All-cities view: one card per city (ring, read, kept, latest sale, check lights, kept-versus-rejected bar with legend, coverage meters) whose city name opens that city; Quality gate with "Show evidence" and "Show sources" toggles (Pipeline.tsx:84-88, 236-264, 318-345)
- [x] "Sales by sale date" chart per city (or all cities), by month, with hover tooltip, "city still publishing" months marked, and a table toggle (Pipeline.tsx:348-452)
- [x] "Public records" card: link to each dataset (name, publisher, licence), reported-crime sources, and "sales stored <from> to <to>" (Pipeline.tsx:92-105, 110-116)
- [x] Heading area has no city picker (global page) (App.tsx:89)

## 13. About (`pages/About.tsx`; address `#/about`)
- [x] Author line with link to the author's site (new tab) (About.tsx:9)
- [x] The three-line offer of small tools, and the contact line with the mailto link to the site email (About.tsx:11-19)
- [x] "Good to know" list (six items on estimates, tiers and grades, hollow grades, ZIP-based figures, incident counts, listings and photo notes) (About.tsx:22-30)
- [x] Link to Methods (About.tsx:31)

## 14. Behaviours that cut across pages
- [x] Phone layout under 900 px: More menu collapses, detail cards scroll into view after a pick, map and list stack (nav.css:6, App.tsx:107, bits.tsx:13)
- [x] Phone map and list toggle on New listings at 760 px (NewListings.tsx:51) (Task 10: verified at 390 (list first, Map toggle))
- [x] Touch maps: one finger scrolls the page, two move the map, a hint shows on a one-finger drag (components/MapView.tsx:30-43) (Task 10: MapView.tsx unchanged)
- [x] Reduced motion respected (smooth scrolls, live feed animation) (bits.tsx:15, LiveFeed.tsx:23, nav and pipeline css `prefers-reduced-motion`) (Task 10: prefers-reduced-motion rules kept in nav, pipeline and listing CSS; bits.tsx unchanged)
- [x] Tax-roll caution mark "≈" with hover text wherever San Francisco or Alameda estimated prices show (bits.tsx:20-22, lib/roll.ts)
- [x] "N/A" with a reason wherever a figure is too thin; "No open incident data" where a town publishes none; hollow grades for thin figures (components/bits.tsx:82, lib/grades.ts)
- [x] City differences handled by data flags, not by page: `countsNotVolume`, `priceSource`, `recordedFrom`, `provisionalYear`, `newerRoll`, `hasListings`, `hasPhotoEffects`, `timeZone`, `areaNoun`, `context.incidentTowns`, `context.yieldOff`, `context.violentRate == null`, `crimeSources`, `listAsOf` (App.tsx, pages above)
- [x] Map tiles come from OpenStreetMap with attribution on every map (SectionMap.tsx:39-41, MapView.tsx:69-71, ListingsMap.tsx:66) (Task 10: verified on Find areas, Crime and New listings maps)
- [x] Dark theme: map tiles toned down by CSS, charts and maps read colours from CSS variables so they follow the theme (components/MapView.tsx:27, lib/hooks.ts:60) (Task 10: hooks.ts cssVar unchanged; maps redraw with the theme prop)
- [x] External links open in a new tab with `rel="noopener noreferrer"` (every `target="_blank"` above)
- [x] `lib/safeUrl.ts`: publisher and source links pass through `safeUrl`; map labels pass through `escapeHtml` (lib/safeUrl.ts:1-21)

## 15. Saved settings and addresses, in one place

localStorage keys:
- [x] `realist-theme` (hooks.ts:40)
- [x] `realist-goal` (lib/goal.ts:132)
- [x] `realist-watchlist:<city>` (lib/areaPick.ts:30)
- [x] `realist-hidden-listings:<city>` (NewListings.tsx:25)
- [x] `realist-explore-fast-fail` (Explore.tsx:642)

Address parameters:
- [x] Route: `#/`, `#/<city>/<page>`, `#/engine`, `#/about`, `#/methods`, old `#/<city>/sales`, old `#/pipeline` (hooks.ts:20-26, App.tsx:68-69)
- [x] Page query (before the `#`): `?theme=dark|light` (public/theme.js), `?w=` and `?must=` and `?inc=1` (Find areas), `?metric=` (Neighborhoods, Crime), `?city=` (Data Engine), `?diff=` and `?tint=` (listing cards; developer display switches, may be removed with their modes) (Task 10: ?diff= removed with its card mode in Task 6, as this line allows; ?tint= still read (listingParts.tsx))
- [x] Hash query: Find areas `inc=1`; Neighborhoods `area`; Market `area`; New listings `min max beds baths tier cond est sort page home areas watch`; Explore `in w lo hi beds t s1 s2 g m asc o ask sql data`; Methods `<topic or answer id>`
