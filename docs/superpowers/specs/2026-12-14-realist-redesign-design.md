# Realist redesign: Plat map look, fifths, headline and lot drawing

Date: 2026-12-14. Status: approved by the owner on 2026-12-14.

## Intent

Realist is a portfolio piece shown to real estate professionals (property managers, small landlords, agents). An
earlier version was called overstimulating, "like a stock market"; the current one was calmed down and now looks too
basic to show skill. The redesign changes presentation only: a distinct, calm look built from the subject's own
material (survey and plat maps), figures that can be skimmed, and a listings page where each home can be told apart
without photographs.

## Goals

1. One look across every page: the "Plat map" system (below).
2. Find areas laid out as in the approved mock-up (map-led, direction 2).
3. Data pages (Areas, Compare) show each area as a profile of stat bars, easy to skim.
4. New listings as the approved "Ledger": one row per home.
5. Every listing row leads with a short headline and a lot drawing, so rows differ at a glance.
6. The S to D tier letters are replaced everywhere by fifths ("top fifth of 102").
7. Publishers' names do not appear on the listings page.

## Non-goals

- No change to any figure, ranking score, model or data source other than the two additions in goal 5.
- No new pages, no removed pages, no removed controls. Every filter, sort, map layer, tab, link and tooltip that
  exists today still exists and does the same thing.
- No building footprints, street names or photos in the lot drawing.
- Norfolk has no listings; nothing is added for it.

## Anti-goals (a failure even if it works)

- Looks busy again: tickers, many colours at once, dense numbers without hierarchy.
- Template tells: all-caps labels, eyebrow labels above headings, middle-dot strings, arrows on links, emoji,
  drop shadows, identical rounded cards, monospace data labels.
- A headline that states something the listing does not, or that judges the home or the area.
- A row with nothing leading it.
- Any breach of the standing publishing rules (see Constraints).

## Constraints

- Standing rules: no publishers' photo links or full photos; the listings feed and pages do not name source sites;
  no demographic data; never describe an area as safe, unsafe, good or bad (grade or colour figures, not places);
  contact address is ryan@ryandao.dev only; secrets stay where they are.
- Site text: few words, layman's terms.
- Every new figure or generated text needs an independent check and a plain-language justification before it reaches
  the page. Here that covers the headlines and the fifths wording.
- Nothing is pushed until the owner says "push". Work happens on a branch with a local preview on port 3002.
- No new runtime dependencies in `web/` unless unavoidable; fonts are self-hosted like the current ones
  (`web/src/fonts.css`).

## Approaches considered

**Overall direction.** Three were mocked on the design canvas: 1 Appraisal report (pretty, but hard to decipher and
not visual enough), 2 Plat map (chosen), 3 Listing sheet. New listings: A Ledger (chosen), B Sheets, C Split.
Tier replacement: three styles mocked, Fifths chosen. Defining feature of a listing: headline, enlarged price scale
(rejected: all rows looked alike and the caption could seem to contradict the dot), lot drawing. Chosen: headline
and lot drawing together.

**Headline writing.**
1. A small second pass that sees only the checked facts (chosen). Mirrors the existing `rewrite` pass in
   `engine/listing_summary.py`; never sees the publisher's text; cheap; does not force existing records to be asked
   again through the main call.
2. A new field in the main summary call. Rejected: a prompt-version change re-asks old records at 20 a run, so the
   backlog would take weeks.
3. Fixed rules with no model. Rejected as the main route (stiff), kept as the fallback.

**Lot drawing.**
1. The pipeline fetches outlines once per listing and stores a small simplified drawing (chosen).
2. The browser queries the cities' map servers live. Rejected: slow, and the page would depend on five outside
   services.

## Design

### 1. Plat map system

Reference mock-ups (the source of truth for look and layout): design canvas
https://claude.ai/artifact/D4anfeYwH5tbbG93tdsjFP, copied as static HTML into
`docs/superpowers/specs/redesign-mocks/` (`Platmap-front`, `Platmap-find`, `Platmap-area`, `Listings-ledger`,
`Listings-features`, `Match-styles`; open in a browser). In `Listings-features` the third section is the chosen row.

- Colours (light): paper #EEF1EE, water #C9D8DD, ink #22303A, sheet white with a 1px #C3CBC7 edge. Interface teal
  (`--teal-*`, `--brand`) #CFE3E0 #9CC4C4 #69A2A6 #3A7B84 #0F4C5C for buttons, links, lot drawings and chrome.
  Survey-flag pink #D9427A for the selected thing only.
- Map and ranked-data colours ("Dusk", changed on 2026-12-14 at the owner's request: the maps read bland and hard to
  decipher). Street tiles are plain grey on every map (`--map-filter`: light `grayscale(1) contrast(0.85)
  brightness(1.08)`, dark `grayscale(1) invert(1) brightness(0.82) contrast(0.85)`), so the only colour on a map is
  data; Find areas holds its tiles at opacity 0.55. Ranked data (map fifths, their key, the fifth pips, grade squares,
  and the one-hue measures rent, for sale and yield) use the dusk ramp `--seq-*`, bottom to top: light #DDC8E6
  #C5ACD8 #9C84C4 #6557A6 #2D2F6E; dark #4A3F74 #63549A #8572BC #AE9BDA #DFD2F0 (reversed in lightness, as the dark
  teal was).
- Colour meaning is kept from the current site (`web/src/styles/scales.css`): figures with a better direction use
  the green-to-red scale #1f7a43 #79b84a #f2cd3c #e8782c #b3221f; figures with no better direction use a neutral
  ramp. On data pages the neutral ramp stays the current blue (#eaf2fc to #0b2d66), as approved on the area
  profile; the dusk ramp is for ranked map shading, teal for chrome. Listing asking-against-estimate dot: under the range #1f7a43, inside
  #4a5056, over #e8782c, more than 30% over #b3221f.
- Type: Barlow for text, Barlow Semi Condensed for headings and figures. Sentence case everywhere.
- Flat white sheets, no shadows, square or near-square corners.
- Dark mode is kept and redrawn in the same system (builder's call on exact dark values; same meanings).
- Phone layout is kept working for every page (builder's call on the stacking).

### 2. Pages

Where a mock-up leaves out something the site has today, the site wins: the mock-ups set the look and the main
layout, not the feature list. (Writer's calls below unless marked as the owner's.)

- Navigation: all eleven pages stay with today's names and groups (`App.tsx`: Find areas, New listings;
  Neighborhoods, Crime, Explore; Market, Sold prices, Price drivers, Methods; Data Engine, About). The mock-ups'
  header is abbreviated. The side navigation stays, restyled, since eleven items do not fit a top bar.
- Opening view: the site opens on Find areas today and still does. `Platmap-front` is the top of that page: its
  heading and map treatment lead into the Find areas layout of `Platmap-find`. No separate landing page is added.
- Find areas (`Screener.tsx`, `RankList`, `GoalWeights`): layout as `Platmap-find`. The map keeps its current
  shading choice: by rank (now five fifths on the dusk ramp, in place of five tier colours) and by the measures it
  offers today. The per-measure A to E grade squares stay as they are (letters, hollow "rough" squares, N/A
  reasons), restyled; only the S to D tier letters change. "View by tier" becomes "View by fifth" and groups the
  same way. The score shown in the mock-up is today's score.
- Neighborhoods (`Areas.tsx`): the stat-bar area profile from `Platmap-area`. Each figure is one labelled bar with
  its value; colour by the rule above. "Rough" marks and notes stay.
- Crime (`Compare.tsx`): same content and layout as today, restyled; rates drawn as bars on the incident scale;
  totals, notes (for example Norfolk's) and the change map tab rules unchanged.
- Explore (`Explore.tsx`): restyled, unchanged.
- New listings (`NewListings.tsx`, `listingParts`, `ListingPanel`, `ListingGoal`): the Ledger, section 3 below.
- Market, Sold, Drivers, Methods, About: restyled into the system; content and behaviour unchanged, except
  Methods text that explains tiers, which is rewritten for fifths.
- Data Engine (`Pipeline.tsx`): keeps a somewhat futuristic feel (owner's request): its live-machine character
  and effects (`pipeline-fx.css`) stay, retuned to the Plat map colours and type so it belongs to the same site.
- Clean-up is part of the work: styles, components, helpers and tests made stale by the redesign are removed, not
  left behind. No function a visitor can use today is removed.

### 3. Listing row

Left to right: lot drawing (132 by 96), asking price, headline with address and basic facts under it, area with its
fifths, asking against estimate, "Summary" control. The summary opens in place under the row; the existing detail
panel still opens as it does today. A home with no summary has no "Summary" control and keeps today's reason text
(`web/src/lib/reasons.ts`) inside the panel.

City record line (kept from today's cards, `recordAll` in `web/src/components/listingParts.tsx`): every row states
how the listing's facts compare with the city record, so a reader never has to wonder whether a figure matched or
was not checked. Under the basic facts, one line:
- something differs: "City record: 3 bd, 1 ba, 1,062 sq ft", listing every field the record holds; each differing
  value in bold on a pale amber mark (#FBE9D2); a difference that is only half baths is plain with a dotted
  underline and today's hover reason; a field the record lacks reads "beds not recorded", muted;
- everything matches: "Matches the city record", muted;
- no record: "No city record found", muted.
The comparison logic and data do not change. The estimate note "Based on the city record: ..." stays.

Publishers' names: a change to what the site shows only. Names are removed from the list, its filters, its footers
and the panel's links. The data files keep `source` (the links and the crop credit need it); stripping it from the
data branch is out of scope. Every outbound link reads "Open listing" (owner's decision); a home listed twice (about one in eight in
Philadelphia) shows "Open listing" and "Second listing". The photo-crop credit under the crops also becomes an
unnamed "Open listing" link: the crops stay linked to their listing, the publisher is not named.

The rule for when floor area counts as a difference (`MISMATCH_SQFT` in `engine/listing_cards.py`) is unchanged; the
record's floor area is always printed on the line, so a smaller gap is still visible, just not marked.

### 4. Headline

- A written headline exists only for a listing that has checked facts. It is produced by a facts-only pass like
  `rewrite`: input is the home word and the checked fact list; output is one phrase.
- Code checks, all required: at most 6 words and 48 characters; no number that is not in a fact; every other word is
  a fact word, the home word or a joining word; the existing opinion, area-judgement, people and contact filters;
  not a sentence (no full stop). One re-ask with the reason; then dropped.
- Must-not-miss terms come first: when the listing's safety-net terms include as-is, cash only, auction, tenants,
  damage and the like, the headline must carry one of them, or it is dropped. A headline must never make a
  problem home sound clean.
- Since v5 (owner's HOA note): an HOA, association fee, assessment, common charges or co-op maintenance is a short
  part of a headline, in the fact's own word, never all of it while another fact is worth saying, and alone only with
  the home word. Never a lead: pets, furniture, what a fee includes. Occupancy, an unpermitted part and "sold together"
  are said beside the most serious term, or the listing gets no written headline; so does a phrase cut from the unit,
  tenant or store a fact is about.
- Budget: its own per-run cap, sized so the backlog (about 620 listings with facts today) clears within a week of
  daily runs; batched like the main call. Builder sets the number from measured cost.
- Launch order: the redesign ships with plain headlines on every row. Written headlines are held behind a switch
  and turned on only after the stress test below passes and the owner has seen its result.
- Stored beside the summary in the summaries store with its own version key, so a version change re-asks only this
  small pass. Published on the card as `headline`.
- Plain headline (fallback, built on the site or in `listing_cards.py`, builder's call): from fields already shown,
  in this order of preference: beds and home type ("3-bed row house"), then size ("1,368 sq ft") when beds are
  missing; home type alone; "Home for sale" as the last resort. Plain headlines carry no claim beyond those fields.
- Every row therefore has a headline. The two kinds are not marked differently in the row.
- Stress test before it reaches the page: an independent reviewer (a fresh agent that did not build the pass, per the owner's stress-test rule) reads a sample of at least 100 written headlines
  across cities against their fact lists and descriptions, counts wrong, misleading and judging ones, and the pass
  ships only at zero wrong and zero judging; misleading ones lead to a rule change and a re-run.
- 2026-12-14, owner's decision: written headlines are turned on with the v5 rules (HOA as a small part) although
  the third judged sample did not meet that bar (150 written: 141 right, 7 misleading, 2 wrong, 0 judging). The
  known gaps (wrong home word for condo units, a part stated as the whole, a number cut from its limit, needless
  withholding) are the next rule round.
- v6 (that rule round): at most 8 words (48 characters as before), as the judge's withheld rows needed 7 and 8. A
  unit in a building (an address's unit marker, condo or co-op facts) is never called a house or row house; a
  building-level fact never reads as the unit for sale, nor "unit occupied" when one of two is; a fee, assessment,
  rent or price keeps its period and end date, and another thing's price is never used; rents paid now count as
  occupancy; a past gut renovation is not today's condition, "No HOA fees" not an HOA, "included" alone not a fee's
  inclusions, a cracked tile not structural, a seller-paid transfer fee never the lead. Code appends the HOA ("…, has
  an HOA", or the fee fact whole) after the headline when it fits. An empty answer for a listing with must-not-miss
  terms is asked once more, naming the facts to say. New listings get the headline in the facts call itself; it is
  checked the same way and falls to the separate pass when it fails. A v5 headline that passes every v6 check is kept
  by code with no call.

### 5. Lot drawing

- Sources (public parcel outlines, each answered a test query on 2026-12-14): Philadelphia `pwd_parcels` on
  phl.carto.com; New York MapPLUTO feature service; Chicago Cook County open data `77tz-riq7`; San Francisco
  `acdm-wktn` on data.sf.gov; Alameda County parcels feature service. Coverage beyond one test home per city is
  unverified; the builder measures it first and reports the share of listings that get a drawing per city.
- The pipeline, once per listing that has a position: fetch parcels within about 150 m, mark the home's parcel
  (the one containing the point, else the nearest within 15 m, else no drawing), simplify, and store a compact
  drawing: integer coordinates in a 1320 by 960 box, north up, home centred. Each listing gets the widest view
  that fits its city's budget, 2.7 to 6 KB a listing (1.35 MB shared across the city's listings), so the owner's
  "zoom out" holds while the city file stays under its cap (simplify outlines; drop far lots as needed).
- Stored per city in its own file holding only the listings the page shows (those in the cards file, about 230 to
  510 a city today), fetched after the list has rendered so it never delays the page; dropped with the card; never
  refetched for the same listing. A city's file is held under 1.4 MB by leaving out the oldest listings' drawings.
- One-off backfill for the listings already shown, at no more than one request a second per source. A source that fails delays drawings; it never fails the run.
  Honest User-Agent, modest request rate.
- Drawn as inline SVG: ground #F4F6F4, neighbours #E7ECE8 with 0.5px #AEB9B4 lines, home lot #0F4C5C with a 1.5px
  outline. No labels.
- No drawing (no position, no parcel match, source not yet read): the cell shows a plain paper block, same size.
- Condos share their building's lot; that is accepted.

### 6. Fifths

- Wherever a tier letter shows today (Find areas, New listings, area pages, tooltips, Methods), show five pips and
  words as on the approved `Match-styles` mock-up: "top fifth", "upper fifth", "middle fifth", "lower fifth",
  "bottom fifth", with "of N areas" and the goal
  named once per list or heading rather than on every row.
- Pips and map fifths use the dusk ramp (the teal ramp until 2026-12-14): a rank has no good-to-bad colour.
- Tied scores share the better fifth, as tied scores share a tier today.
- Fifth = ceil(rank × 5 / N) on the same ranked pool and scores as today (`web/src/lib/goal.ts`,
  `web/src/lib/grades.ts`); filled pips = 6 minus the fifth. Ranking and scores do not change.
- The current rule that keeps an area out of tier S when a must-have figure is weak is dropped: "top fifth of N"
  has to be literally true of the rank. (Writer's call; flagged for the owner.)
- Tooltip keeps the sentence that the rank is not a rating of the area.
- Filters and sorts that used tiers work on fifths.

## Left to the builder

Component structure, CSS organisation, dark values, phone stacking, file format of the drawing store, exact
simplification method, where the plain headline is built, test layout. Existing tests are updated where they assert
tiers; new behaviour (fifths maths, headline checks, drawing builder) gets tests first.

## Verification

Engine and tools unit tests, `npx tsc --noEmit`, `npm test`, `tools/guard_checks.py` (one known unrelated failure:
Philadelphia price model "2b"), the headline stress test, and a page-by-page look at the local preview in light and
dark, desktop and phone widths, by the owner before any push.
