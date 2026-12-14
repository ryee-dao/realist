# Realist Redesign (Plat map) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Restyle every page of Realist into the Plat map look, replace S to D tier letters with fifths, rebuild
New listings as a Ledger whose rows lead with a headline and a lot drawing, and add the two engine pieces behind
those (lot drawings, written headlines), with no function a visitor can use today removed.

**Architecture:** The site stays a React/Vite app styled by CSS tokens in `web/src/styles.css`; the redesign swaps
the token set, type and component styles and rebuilds three page layouts (Find areas, Neighborhoods, New listings)
on the same data and logic. Tier letters become a `Fifth` (1 to 5) computed on the same ranked pool. Two engine
modules add data: `engine/lot_drawings.py` (public parcel outlines to a per-city `listing-lots.json`) and a
facts-only headline pass in `engine/listing_summary.py`, published on cards behind a switch that starts off.

**Tech Stack:** React 18, TypeScript, Vite, Leaflet, plain CSS; Python 3 standard library engine with
`engine/http.py` for requests; `node` test files in `web/src/lib/*.test.mjs`; `unittest` for the engine.

**Spec:** `docs/superpowers/specs/2026-12-14-realist-redesign-design.md`. Mock-ups (look and main layout):
`docs/superpowers/specs/redesign-mocks/*.dc.html`, open in a browser. Where a mock-up leaves out something the site
has, the site wins.

## Global Constraints

- No function a visitor can use today is removed: every control, filter, sort, map layer, tab, link and tooltip
  still exists and does the same thing. `docs/superpowers/plans/redesign-function-checklist.md` (Task 0) is the list.
- No change to any figure, ranking score, model or data source, other than lot drawings and headlines.
- Publishing rules: no publishers' photo links or full photos; the listings pages do not name source sites; no
  demographic data; never describe an area as safe, unsafe, good or bad (grade or colour figures, not places);
  the only contact address is ryan@ryandao.dev; the owner's account email never appears anywhere.
- Copy: few words, layman's terms, sentence case. No all-caps labels, no eyebrow labels above headings, no middle
  dots as separators in new copy (use commas), no arrows on links, no emoji, no drop shadows.
- Colours and type, verbatim from the spec: paper #EEF1EE, water #C9D8DD, ink #22303A, sheet #FFFFFF with a 1px
  #C3CBC7 edge; teal ramp #CFE3E0 #9CC4C4 #69A2A6 #3A7B84 #0F4C5C; survey-flag pink #D9427A for the selected thing
  only; better-direction scale #1f7a43 #79b84a #f2cd3c #e8782c #b3221f; neutral data ramp #eaf2fc #9ec4ee #4f8fd8
  #1f5aaa #0b2d66; listing dot under #1f7a43, inside #4a5056, over #e8782c, more than 30% over #b3221f. Barlow for
  text, Barlow Semi Condensed for headings and figures.
- No new runtime dependencies in `web/` unless unavoidable. Fonts are self-hosted like the current ones.
- Work on branch `redesign-plat-map`. Never push. Do not touch `.claude/`. Never read `~/.devstate/secrets.env`.
  Never push backup branches or restore MIT licence text.
- Every commit message ends with `Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>`.
- Verification commands (all from the repo root unless noted):
  - `python3 -m unittest discover -s engine/tests`
  - `python3 -m unittest discover -s tools/tests -t .`
  - `cd web && npx tsc --noEmit && npm test`
  - `python3 tools/guard_checks.py` (one known unrelated failure: Philadelphia price model "2b")
- Local preview: `cd web && npx vite --host 0.0.0.0 --port 3002`. Screenshots:
  `/usr/bin/google-chrome --headless=new --no-sandbox --disable-gpu --hide-scrollbars --window-size=W,H --screenshot=OUT 'http://localhost:3002/#/philadelphia/find'`
  (add `?theme=dark` before the `#` for dark).
- Web tasks (1 to 6, 9, 10) change `web/` only. Tasks 7a and 8 change only `engine/`, `tools/` and
  `.github/workflows/`, so they are safe to run alongside the web tasks.

## Review Focus

1. A ranked pool of fewer than five areas (a filtered Find areas list): "top fifth of 3" would be untrue. Expected:
   no pips, the rank alone ("1 of 3"). Test in Task 2.
2. An old shared link with `tier=A` in the listings hash. Expected: the filter reads as "Any", no error. Test in
   Task 2.
3. A listing with no beds, no size and no home type. Expected: the row still leads with "Home for sale". Test in
   Task 6.
4. A listing with no map position, or whose point falls in a street (no parcel within 15 m). Expected: no drawing
   is stored and the row shows the paper block; the run goes on. Tests in Task 7.
5. A parcel source that times out or returns HTML. Expected: that city's new drawings wait for the next run; cards
   still publish; exit code 0. Test in Task 7.
6. A written headline for a home whose facts say "sold as-is" that leaves it out. Expected: dropped, the plain
   headline shows. Test in Task 8.
7. A listing older than 30 days or on the takedown list. Expected: no written headline is published (same window
   as facts), plain headline shows. Test in Task 8.

---

### Task 0: Function checklist from today's site

Moved to the front (the directive had it in Task 10) so each page task can check itself against it; Task 10 does
the final tick-through.

**Files:**
- Create: `docs/superpowers/plans/redesign-function-checklist.md`

- [ ] **Step 1:** From the code at commit `80d14e94` (`git show 80d14e94:web/src/...`), list per page (Find areas,
  New listings and its panel, Neighborhoods, Crime, Explore, Market, Sold prices, Price drivers, Methods, Data
  Engine, About, plus the shell: side navigation, city picker, theme toggle, status line) every control, filter,
  sort, tab, map layer, link, tooltip, URL parameter and saved setting (localStorage keys), one checkbox line each
  with the file and line it comes from.
- [ ] **Step 2:** Commit `docs/superpowers/plans/redesign-function-checklist.md`.

### Task 1: Plat map tokens, type and chrome

**Files:**
- Modify: `web/src/styles.css`, `web/src/styles/scales.css`, `web/src/fonts.css`, `web/src/styles/nav.css`,
  `web/public/theme.js`, `web/index.html` (theme-color meta), `web/src/lib/theme.test.mjs`, `web/src/App.tsx`
  (class names only if needed)
- Create: `web/src/assets/fonts/barlow-latin.woff2`, `barlow-latin-ext.woff2`,
  `barlow-semi-condensed-latin.woff2`, `barlow-semi-condensed-latin-ext.woff2` (weights 400, 500, 600, 700 for
  Barlow; 400, 500, 600 for Semi Condensed; SIL Open Font License; one file per weight if no variable file exists)
- Delete: the Inter files in `web/src/assets/fonts/` once nothing uses them. JetBrains Mono stays only if Data
  Engine still uses `--code` (Task 9 decides; delete it there if not).

**Interfaces:**
- Produces: the token names every later task uses. Existing names keep working (`--bg --surface --surface-2 --text
  --text-2 --muted --line --line-strong --brand --brand-soft --brand-ink --accent --seq-1..5 --div-1..5 --good
  --warn --bad --inc-1..5 --chg-1..5 --pchg-1..5 --price-1..5 --font --mono --code`) with new values, plus new:
  `--paper` (#EEF1EE), `--water` (#C9D8DD), `--ink` (#22303A), `--sheet-edge` (#C3CBC7), `--flag` (#D9427A),
  `--font-head` (Barlow Semi Condensed), `--mark` (#FBE9D2, the city-record difference mark),
  `--lot-ground` (#F4F6F4), `--lot-near` (#E7ECE8), `--lot-line` (#AEB9B4), `--lot-home` (#0F4C5C).
- `--seq-1..5` become the teal ramp (light: #CFE3E0 #9CC4C4 #69A2A6 #3A7B84 #0F4C5C). `--inc-*` and `--price-*`
  light values are already the spec's; do not change them. `--shadow: none`; `--radius: 2px`.
- Dark set (builder may tune, same meanings): `--bg #141C22`, `--surface #1B252C`, `--surface-2 #222E36`,
  `--text #E4EAE8`, `--line #2F3D45`, teal ramp reversed in lightness, `--flag #E86A9A`. `theme.js` sets the
  browser bar colour to `--bg` of the chosen theme.

- [ ] **Step 1: Update the failing test.** In `theme.test.mjs` change the expected colours to
  `{ theme: 'light', color: '#EEF1EE' }` and `{ theme: 'dark', color: '#141C22' }` (and the stub meta's start
  value). Run `node src/lib/theme.test.mjs` from `web/`: FAIL.
- [ ] **Step 2:** Change `public/theme.js` and the `theme-color` meta. Test passes.
- [ ] **Step 3:** Add the font files and rewrite `fonts.css` in the same form as today (same unicode ranges,
  `font-display: swap`); set `--font` to Barlow, `--font-head` to Barlow Semi Condensed, `--mono` (figures) to Barlow Semi
  Condensed with tabular figures. Fonts come from the Google Fonts woff2 files, downloaded once with a generic client; no page
  links to another origin.
- [ ] **Step 4:** Replace both token blocks in `styles.css` and the shared rules below them: headings use
  `--font-head`; cards become flat sheets (white, 1px `--sheet-edge`, no shadow, 2px radius); the selected state of
  nav items, rows and map shapes uses `--flag`; remove every `box-shadow`, `text-transform: uppercase` and
  letter-spaced label rule in `styles.css` and `nav.css`. Side navigation keeps its groups and all eleven items.
- [ ] **Step 5:** Run the web verification commands; start the preview and screenshot all eleven pages in light
  and dark at 1440 wide into the scratchpad. Every page renders with no unstyled or unreadable text (pages are not
  yet re-laid-out; that is later tasks).
- [ ] **Step 6:** Commit.

### Task 2: Fifths

**Files:**
- Modify: `web/src/lib/grades.ts`, `web/src/lib/goal.ts`, `web/src/lib/grades.test.mjs`,
  `web/src/lib/goal.test.mjs`, `web/src/lib/listingFilters.ts`, `web/src/lib/listingFilters.test.mjs`,
  `web/src/lib/period.ts` (comment and `tiersShown` renamed `rankShown`), `web/src/components/RankList.tsx`,
  `web/src/components/ListingGoal.tsx`, `web/src/components/ListingPanel.tsx`, `web/src/pages/Screener.tsx`,
  `web/src/pages/NewListings.tsx`, `web/src/pages/Methods.tsx`, `web/src/pages/About.tsx`,
  `web/src/styles/finder.css`, `web/src/styles/finder-list.css`, `web/src/styles/listing-goal.css`
- Create: `web/src/components/Fifths.tsx`

Every place a tier shows, filters, sorts or is explained today (from a search for `tier`, `Tier`, `TIERS`):
`Screener.tsx` lines 50 to 58 (`Scored`, `howFor`, `TIER_LINE`), 125, 142 (map colour), 149 (map tooltip), 187
(`tierBadge`), 262 to 263 ("View by tier" groups), 293 (map key), 302 (selected card badge), 312 to 314 ("Held out
of S"), 357 ("Tier · score" column), 370; `RankList.tsx` 9, 39; `ListingGoal.tsx` 14, 27, 39; `ListingPanel.tsx`
46 to 48, 115 to 117, 130, 311, 346 to 347; `NewListings.tsx` 101 to 150 (filter), 215 (filter chip), 254 to 255
(select), 294, 346, 358 to 359; `Methods.tsx` 185 to 202, 296 to 303, 314; `About.tsx` 25; `goal.ts` 109 to 119;
`grades.ts` 7 to 11, 63 to 85, 158, 256 to 257, 283, 383 to 430, 502.

**Interfaces (produced):**
- `grades.ts`: `export type Fifth = 1 | 2 | 3 | 4 | 5`; `export const FIFTHS: Fifth[]`;
  `export const FIFTH_WORDS: Record<Fifth, string> = { 1: 'top fifth', 2: 'upper fifth', 3: 'middle fifth',
  4: 'lower fifth', 5: 'bottom fifth' }`; `export const FIFTH_MIN_POOL = 5`;
  `export function fifthOf(rank0: number, n: number): Fifth` (0-based rank; `ceil((rank0 + 1) * 5 / n)`, held to
  1..5); `export function fifthsForSorted(scores: number[]): Fifth[]` (equal scores share the first one's fifth);
  `export const fifthStyle = (f: Fifth, ramp: Ramp)` (ramp step `6 - f`).
- `Ranked<F>`: `tier` becomes `fifth: Fifth`; `demoted` is removed; `heavyWeak: boolean` is added (true when a
  measure weighted 4 or more is below `WEAK_BELOW`). No area is moved between fifths for any reason.
- `Standing.tier`, `blendOf`, `TIER_IDS`, `TIER_TIP`, `tierOf`, `tiersForSorted`, `TIERS`, `TIER_SEQ`, `tierStyle`,
  `Tier`: deleted when the search shows no remaining use (`areaStandings` keeps `pctl` and `missing`; its comment
  already says no page shows its tier). Tests that only pinned them are deleted with them.
- `goal.ts`: `goalFifths(city, areas, w): Map<string, Fifth>`; `goalPoolSize(city, areas, w): number`;
  `goalFifthTip(f: Fifth, n: number, goal: string, cityName: string): string` returning
  `` `${Top fifth} of ${n} ${cityName} areas for ${goal === 'Custom' ? 'your custom weights' : goal}: this area's rank on the measures weighted for that goal. The rank is not a rating of the area.` ``
  (first letter capital).
- `Fifths.tsx`: `export function Fifths({ fifth, n, tip, words = true, size }: { fifth: Fifth; n: number; tip?:
  string; words?: boolean; size?: 'big' }): JSX.Element`. Five square pips, `6 - fifth` filled with
  `--seq-5`, the rest outlined; then the words (`FIFTH_WORDS[fifth]`, and "of N" where the caller's heading does
  not already say it). When `n < FIFTH_MIN_POOL` it draws no pips or words. `aria-label` "Top fifth of 102".
- `listingFilters.ts`: the `tier` filter keeps its name in the URL; values are `''`, `'1'`, `'2'`, `'3'`, `'4'`
  meaning that fifth or better. `readFilters` turns any other value into `''`.

- [ ] **Step 1: Failing tests in `grades.test.mjs`.**
  ```js
  assert.equal(fifthOf(0, 102), 1); assert.equal(fifthOf(19, 102), 1); assert.equal(fifthOf(20, 102), 2)
  assert.equal(fifthOf(40, 102), 3); assert.equal(fifthOf(101, 102), 5); assert.equal(fifthOf(0, 1), 5)
  assert.deepEqual([0, 1, 2].map((i) => fifthOf(i, 3)), [2, 4, 5])
  assert.deepEqual(fifthsForSorted([90, 80, 80, 70, 60, 50, 40, 30, 20, 10]), [1, 1, 1, 2, 3, 3, 4, 4, 5, 5])
  // ties share the better fifth: with [90, 90, ...] of 10 the second 90 is also fifth 1
  // no guard: the top-ranked area with a weak heavy measure is fifth 1 and heavyWeak
  assert.equal(top.fifth, 1); assert.ok(top.heavyWeak); assert.equal('demoted' in top, false)
  ```
  (Rewrite the existing guard tests at lines 46 to 58 and 91 to 93 this way; the tie case in the second line
  follows from `[90,80,80,...]`: indexes 1 and 2 share index 1's fifth, `ceil(2*5/10) = 1`.) Every other assertion
  on `.tier` becomes the matching `.fifth` assertion, or is deleted with `Standing.tier`.
- [ ] **Step 2: Failing tests in `goal.test.mjs` and `listingFilters.test.mjs`.**
  ```js
  assert.match(G.goalFifthTip(2, 102, 'Homebuyer', 'Philadelphia'), /^Upper fifth of 102 Philadelphia areas for Homebuyer: /)
  assert.match(G.goalFifthTip(1, 48, 'Custom', 'Norfolk'), /for your custom weights: /)
  assert.match(G.goalFifthTip(5, 102, 'Rental income', 'Philadelphia'), /The rank is not a rating of the area\.$/)
  for (const word of [/\bsafe\b/i, /\bunsafe\b/i, /\bgood\b/i, /\bbad\b/i]) assert.doesNotMatch(G.goalFifthTip(1, 77, 'Balanced', 'Chicago'), word)
  assert.equal(readFilters('#/philadelphia/listings?tier=A').tier, '')
  assert.equal(readFilters('#/philadelphia/listings?tier=2').tier, '2')
  ```
  and the `goalTiers` equality check at line 89 becomes `goalFifths` against `ref.ranked.map((r) => [r.key, r.fifth])`.
- [ ] **Step 3:** Run `npm test` from `web/`: FAIL on the new names.
- [ ] **Step 4:** Implement the `grades.ts` and `goal.ts` changes and `listingFilters.ts`. `npm test` passes.
- [ ] **Step 5:** Build `Fifths.tsx` and replace each use listed above:
  - Find areas: map shading and key by fifth (`fifthStyle`), tooltip "`Top fifth, 4 of 102, score 73`", list and
    table badges become `Fifths`, column head "Fifth, score", "View by tier" becomes "View by fifth" with the five
    groups headed by `FIFTH_WORDS`, `TIER_LINE` becomes "Fifths split the ranked areas into five equal groups on
    the measures above, weighted for your goal. The rank is not a rating of the area.", `howFor` line three becomes
    "Fifths: closest to your weights first.". The "Held out of S" warning becomes a plain note, shown when
    `heavyWeak`: "Weak on a heavily weighted measure". The per-measure A to E grade squares are not touched.
  - New listings and its panel: the tier square becomes `Fifths` (words on, "of N" in the tip); "Tier not
    available" becomes "Rank not available"; the filter select options are "Top fifth only", "Upper fifth or
    better", "Middle fifth or better", "Lower fifth or better"; the filter chip reads "Area rank: upper fifth or
    better".
  - Methods glossary line 314 becomes `['Fifth', 'An area's rank in its city for your chosen goal, split into
    five equal groups, on Find areas and New listings.']`. The evidence at lines 185 to 202 and 296 to 303 reports
    a test that was run on the old tiers: keep every number, and say what was measured in plain words ("the
    top-ranked areas", with the share `web/src/lib/methodsFacts.ts` `TIER` records), not "top fifth". Add one line
    there: "The site now shows the rank as fifths; this check was run on the earlier five groups." Do not restate
    the result as if measured on fifths.
  - About line 25: "Ranks and grades describe an area today. They don't predict prices."
- [ ] **Step 6:** `cd web && npx tsc --noEmit && npm test`; `grep -rn "tier\|Tier" web/src` shows only the
  `tier` URL parameter, Methods' account of the earlier test and `methodsFacts.ts`.
- [ ] **Step 7:** Commit.

### Task 3: Find areas page

**Files:**
- Modify: `web/src/pages/Screener.tsx`, `web/src/components/RankList.tsx`, `web/src/components/GoalWeights.tsx`,
  `web/src/components/MapView.tsx` (styling hooks only), `web/src/styles/finder.css`,
  `web/src/styles/finder-list.css`
- Reference: `redesign-mocks/Platmap-find.dc.html`, `redesign-mocks/Platmap-front.dc.html`

**Interfaces:** Consumes Task 1 tokens and Task 2 `Fifths`, `fifthStyle`. Produces no new exports.

- [ ] **Step 1:** Lay the page out as `Platmap-find`: the map fills the page on water-coloured ground, areas
  shaded by fifth on the teal ramp with 1px paper-coloured boundaries, the selected area outlined in `--flag`; the
  goal picker and weights sit in a flat sheet over the map's left edge; the ranked list is a sheet with rank,
  name, the chosen figure and median price; the selected area's sheet shows its score, `Fifths` and measures.
- [ ] **Step 2:** The page top is `Platmap-front`'s heading block: one heading in Barlow Semi Condensed and one
  sentence, above the map, with the city picker. No separate landing page, no new route.
- [ ] **Step 3:** Keep every control in the checklist's Find areas section: goal presets and custom weights,
  must-haves, price limit, minimum sales, incident pool switch, map shading choices, list and table views, sorts,
  "View by fifth", watch buttons, "Your areas", the `?w=` and `?must=` link seeds, N/A reasons, hollow rough
  squares. Tick each line in the checklist file for this page.
- [ ] **Step 4:** Phone width (390): the map stacks above the list; sheets go full width.
- [ ] **Step 5:** Web verification commands; screenshots light and dark at 1440 and 390; compare with the mock-up.
- [ ] **Step 6:** Commit.

### Task 4: Neighborhoods stat-bar profile

**Files:**
- Modify: `web/src/pages/Areas.tsx`, `web/src/components/DatedAreas.tsx`, `web/src/components/MiniBar.tsx`,
  `web/src/styles/areas.css`
- Create: `web/src/components/StatBar.tsx`, `web/src/lib/statBar.ts`, `web/src/lib/statBar.test.mjs`
- Reference: `redesign-mocks/Platmap-area.dc.html`

**Interfaces (produced):**
- `statBar.ts`: `export type Direction = 'up' | 'down' | null` (which way is better; null = no better direction);
  `export function barStep(pctl: number | null): 1 | 2 | 3 | 4 | 5 | null` (20-point bands, as `gradeOf`);
  `export function barColour(step: 1 | 2 | 3 | 4 | 5, better: Direction): string` returning a CSS variable:
  `better` null gives `var(--price-N)`; otherwise `var(--inc-N)` with step 5 of the better end mapped to
  `--inc-1` (green).
- `StatBar.tsx`: `export function StatBar({ label, value, pctl, better, rough, note, tip }: { label: string;
  value: string; pctl: number | null; better: Direction; rough?: boolean; note?: string; tip?: string })`: one row,
  label left, a five-segment bar filled to the step, the value right; `rough` draws the bar hollow with today's
  hover reason; `pctl` null shows today's N/A text.

- [ ] **Step 1: Failing test `statBar.test.mjs`.**
  ```js
  assert.equal(barStep(null), null); assert.equal(barStep(5), 1); assert.equal(barStep(85), 5)
  assert.equal(barColour(5, null), 'var(--price-5)')
  assert.equal(barColour(5, 'up'), 'var(--inc-1)')     // high and higher is better: green
  assert.equal(barColour(5, 'down'), 'var(--inc-5)')   // high and lower is better: red
  assert.equal(barColour(1, 'down'), 'var(--inc-1)')
  ```
  Run: FAIL. Implement `statBar.ts`. PASS.
- [ ] **Step 2:** Build `StatBar` and the area profile as `Platmap-area`: the area's name as the heading, its
  outline on the map, then the figures as stat bars in the order the page shows them today. Direction per figure:
  incident rates `down`; rental yield, homes sold `up`; price, price change and buyer competition `null` (neutral
  blue). Use the direction `MiniBar`'s callers pass today where one is passed; do not invent a direction for a
  figure that has none.
- [ ] **Step 3:** Keep everything in the checklist's Neighborhoods section (area picker, map, watch button, close,
  history tables in `DatedAreas`, rough marks, Norfolk notes, the `?area=` parameter). `MiniBar` is deleted if no
  caller remains, else restyled.
- [ ] **Step 4:** Verification commands; screenshots; tick the checklist; commit.

### Task 5: Crime page restyle

**Files:**
- Modify: `web/src/pages/Compare.tsx`, `web/src/styles/crime.css`

- [ ] **Step 1:** Same content and layout as today in Plat map sheets; violent and property rates drawn with
  `StatBar` (`better: 'down'`), totals, `ownNoun`, the change note, Norfolk's notes and the change-map tab rule
  (`changeMapShown`) untouched. Replace the " · " separator added for the change note with a comma or a line break.
- [ ] **Step 2:** Verification commands; screenshots for Philadelphia and Norfolk; tick the checklist; commit.

### Task 6: New listings Ledger

**Files:**
- Modify: `web/src/pages/NewListings.tsx`, `web/src/components/listingParts.tsx`,
  `web/src/components/ListingPanel.tsx`, `web/src/components/ListingsMap.tsx` (styles only),
  `web/src/styles/listing-cards.css`, `web/src/lib/data.ts` (if it types the cards document)
- Create: `web/src/lib/headline.ts`, `web/src/lib/headline.test.mjs`, `web/src/lib/recordLine.ts`,
  `web/src/lib/recordLine.test.mjs`, `web/src/components/LotDrawing.tsx`
- Reference: `redesign-mocks/Listings-features.dc.html` (third section is the row), `Listings-ledger.dc.html`

**Interfaces:**
- Consumes: Task 2 `Fifths`, `goalFifthTip`; Task 7's file shape (below) for `LotDrawing`.
- Produces:
  - `Card.headline?: string` (written headline from the engine, absent until Task 8's switch is on).
  - `headline.ts`: `export function plainHeadline(c: Pick<Card, 'facts'>): string`;
    `export const headlineOf = (c: Card): string => c.headline ?? plainHeadline(c)`.
  - `recordLine.ts`: `export type RecordPart = { text: string; kind: 'same' | 'differ' | 'half' | 'none' }`;
    `export type RecordLine = { state: 'unchecked' } | { state: 'match' } | { state: 'list'; parts: RecordPart[] }`;
    `export function recordLine(c: Pick<Card, 'facts' | 'estimate'>): RecordLine`.
  - `LotDrawing.tsx`: `export type Lot = { home: string; near: string }`;
    `export type LotsDoc = { city: string; box: [number, number]; lots: Record<string, Lot> }`;
    `export function LotDrawing({ lot }: { lot: Lot | undefined })` (inline SVG, `viewBox="0 0 1320 960"`, drawn
    132 by 96; `near` path filled `--lot-near` with a 0.5px `--lot-line` stroke, `home` path filled `--lot-home`
    with a 1.5px outline, ground `--lot-ground`; `undefined` gives a plain `--paper` block of the same size);
    `export function useLots(cityId: string): LotsDoc | null` (fetches `<city>/listing-lots.json` after the list
    has rendered; a missing file gives null and no error).
- The existing local `Headline` component in `NewListings.tsx` (the estimate chip) is renamed `EstimateHead`.

- [ ] **Step 1: Failing test `headline.test.mjs`.**
  ```js
  assert.equal(plainHeadline({ facts: { beds: 3, homeType: 'Row house', sqft: 1368 } }), '3-bed row house')
  assert.equal(plainHeadline({ facts: { beds: 3 } }), '3-bed home')
  assert.equal(plainHeadline({ facts: { sqft: 1368, type: 'Single family' } }), '1,368 sq ft single family')
  assert.equal(plainHeadline({ facts: { sqft: 1368 } }), '1,368 sq ft home')
  assert.equal(plainHeadline({ facts: { homeType: 'Condo' } }), 'Condo')
  assert.equal(plainHeadline({ facts: {} }), 'Home for sale')
  assert.equal(headlineOf({ headline: 'Three units, sold as-is', facts: { beds: 3 } }), 'Three units, sold as-is')
  ```
  (`homeType` wins over `type`, as `FactsLine` does today.) Run: FAIL. Implement. PASS.
- [ ] **Step 2: Failing test `recordLine.test.mjs`.** `cmp = (listing, record, differ) => ({ facts: listing,
  estimate: { compare: { listing, record, differ } } })`:
  ```js
  assert.deepEqual(recordLine({ facts: { beds: 3 } }), { state: 'unchecked' })                       // no compare
  assert.deepEqual(recordLine(cmp({ beds: 3, baths: 1, sqft: 1188 }, { beds: '3', baths: '1', sqft: 1188 }, [])), { state: 'match' })
  assert.deepEqual(recordLine(cmp({ beds: 3, baths: 3, sqft: 1504 }, { beds: '3', baths: '1', sqft: 1420 }, ['baths'])).parts,
    [{ text: '3 bd', kind: 'same' }, { text: '1 ba', kind: 'differ' }, { text: '1,420 sq ft', kind: 'same' }])
  assert.equal(recordLine(cmp({ beds: 3, baths: 1.5 }, { beds: '3', baths: '1' }, [])).parts[1].kind, 'half')
  assert.deepEqual(recordLine(cmp({ beds: 3, baths: 2, sqft: 1320 }, { sqft: 1320 }, [])).parts,
    [{ text: '1,320 sq ft', kind: 'same' }, { text: 'beds and baths not recorded', kind: 'none' }])
  ```
  The logic is today's `recordAll` (`listingParts.tsx` lines 214 to 224) moved here; a type difference adds a
  `differ` part with the record's type. Run: FAIL. Implement. PASS.
- [ ] **Step 3:** The city-record line component in `listingParts.tsx` (`RecordLine({ c })`), replacing the
  `DIFF`/`RECORD_DIFF`/`diffOverride` modes: `list` renders "City record: " then the parts joined by commas,
  `differ` in bold on `--mark`, `half` with a dotted underline and the `HALF_BATH` tip, `none` muted; `match`
  renders "Matches the city record" muted; `unchecked` renders "Not checked against the city record" muted (see
  Contradictions: a card with no estimate has no comparison, so "No city record found" would overstate).
  `FactsLine` keeps the listing's own facts, comma-separated.
- [ ] **Step 4:** The row (`ListingCard` becomes `LedgerRow`), left to right: `LotDrawing`; asking price with
  `LastSoldBadge` and the "Last seen" line; headline (`headlineOf`) in `--font-head`, then the address button,
  `FactsLine`, `RecordLine`; area name link with `Fifths` (goal named once in the column heading: "Area, match for
  rental income"); `RangeBar` with `EstimateHead` and the "over/inside/under the likely range" words, the list
  date; a "Summary" disclosure button and "Hide". Column headings sit above the list as in the mock-up.
- [ ] **Step 5:** The disclosure opens in place under the row and holds what the card body shows today: the
  summary, photo findings with crops (Philadelphia), the condo basis line and the "Open listing" link(s). A home
  with no summary has no "Summary" button when it has nothing else to open; its reason text (`summaryReason`)
  shows in the panel as today. Clicking the row elsewhere still opens the panel; hover still highlights the map
  pin; hidden homes, the pager, filters, sorts, area chips, watch filter and the map all behave as in the checklist.
- [ ] **Step 6:** Publisher names off every listings surface: `NewListings.tsx` 375, 393, 413 to 423 and
  `ListingPanel.tsx` 96, 134, 180, 249, 281, 389. Links read "Open listing"; a second link reads "Second listing";
  crop titles read "`${label}`. Opens the listing."; the crop credit line reads "Crops from the listing's photos
  (tap to enlarge), Open listing". The `publisher` prop and variable are removed. `Card.source` and
  `links[].source` stay in the types (the data keeps them) but nothing renders them.
- [ ] **Step 7:** `grep -n "source\b" web/src/pages/NewListings.tsx web/src/components/ListingPanel.tsx
  web/src/components/listingParts.tsx` shows no rendered use. Verification commands. Screenshots of Philadelphia
  and Chicago, light and dark, 1440 and 390, with a row opened. Tick the checklist. Commit.

### Task 7a: Engine lot drawings (safe to run alongside the web tasks)

**Files:**
- Create: `engine/lot_drawings.py`, `engine/tests/test_lot_drawings.py`, `engine/tests/fixtures/lots/` (one
  recorded answer per source, trimmed to about 30 parcels each, plus one HTML error page)
- Modify: `.github/workflows/pipeline.yml` (a step after the listing cards step at line 333),
  `engine/live_listings.py` (after `listing_cards.refresh` at line 2550), `tools/guard_checks.py` (one check),
  `README.md` (one line under data sources)

**Interfaces (produced):**
- `RADIUS_M = 150`, `HOME_NEAR_M = 15`, `BOX = (1320, 960)`, `MAX_BYTES = 3000`, `PAUSE_S = 1.0`,
  `MAX_NEW = 60` (new drawings a city a run), `FILE = "listing-lots.json"`.
- `SOURCES: dict[str, Source]` for `philadelphia` (phl.carto.com SQL API, table `pwd_parcels`), `nyc`
  (`https://services5.arcgis.com/GfwWNkhOj9bNBqoJ/arcgis/rest/services/MAPPLUTO/FeatureServer/0`), `chicago`
  (`https://datacatalog.cookcountyil.gov/resource/77tz-riq7.json`, `within_circle(the_geom, lat, lon, m)`),
  `san-francisco` (`https://data.sf.gov/resource/acdm-wktn.json`, `within_circle(shape, ...)`), `alameda`
  (`https://services5.arcgis.com/ROBnTHSNjoZ2Wm1P/arcgis/rest/services/Parcels/FeatureServer/0`). Each source has
  `fetch(client, lat, lon, radius_m) -> list[list[tuple[float, float]]]` (outer rings as lon, lat) and
  `parse(payload) -> same` (pure, what the tests call). Use `engine/http.py` `Client` (its honest User-Agent),
  `arcgis_json` for the two ArcGIS layers.
- `home_parcel(rings, lat, lon) -> int | None`: the ring containing the point, else the nearest ring edge within
  `HOME_NEAR_M`, else None.
- `draw(rings, home, lat, lon) -> {"home": str, "near": str} | None`: local flat projection centred on the
  listing point, north up, `RADIUS_M` to the box's shorter side, integer coordinates in `BOX`, rings clipped to
  the box, simplified (Douglas-Peucker), slivers under 2 units dropped, tolerance raised until the two path
  strings together are at most `MAX_BYTES`. SVG path data, absolute `M x y L ... Z`. None when `home` is None.
- `cache_path(store, city) -> Path` (`<store>/listing-lots/<city>.json`, the pattern of
  `listing_cards.address_cache_path`); entries `{card id: drawing or None, "at": date}`; an id already in the
  cache is never fetched again.
- `refresh(root, cities=..., store_dir="store", client=None, log=print, max_new=MAX_NEW, pause=time.sleep) -> dict`
  : for each city with a source, read `listing-cards.json`, fetch missing drawings newest list date first, write
  `<root>/<city>/listing-lots.json` as `{"city", "asOf", "box": [1320, 960], "lots": {id: {"home", "near"}}}`
  holding only ids in the cards file. Never raises; a failing source logs one line and stops that city's fetching
  for the run. Returns per-city counts `{"cards", "drawn", "noPosition", "noParcel", "waiting"}`.
- CLI: `python3 -m engine.lot_drawings --output web/public/data --store store [--city X] [--max-new N] [--coverage]`.
  `--coverage` prints the counts table and writes nothing new beyond the cache.

- [ ] **Step 1: Measure coverage first.** A throwaway script (scratchpad, not committed) fetches 40 listings per
  city through each source at one request a second and reports the share with a home parcel. Record the table in
  the module docstring and in the commit message. If a source is under 70%, say so in the report; do not change
  the plan.
- [ ] **Step 2: Failing tests** (no network: every test feeds fixtures to `parse` or a fake client):
  - `test_parse_each_source`: each fixture gives at least 10 rings of at least 3 points, lon within -180..180.
  - `test_home_parcel_contains`: a point inside ring 2 of a 3-ring set returns 2.
  - `test_home_parcel_near`: a point 10 m outside the only ring returns 0; 30 m outside returns None.
  - `test_draw_home_centred_north_up`: the home path's bounding box contains (660, 480); a ring north of the
    point has smaller y.
  - `test_draw_size_cap`: a 600-parcel fixture gives `len(home) + len(near) <= 3000`.
  - `test_draw_integer_paths`: both strings match `^(M\d+ \d+( L\d+ \d+)+ Z ?)+$`.
  - `test_no_position_no_drawing`: a card without `lat` is counted `noPosition`, nothing is fetched.
  - `test_source_failure_never_raises`: a client that raises `FetchError` (and one that returns the HTML fixture)
    leaves the cards file untouched, writes the lots file from the cache, returns counts, raises nothing.
  - `test_never_refetched`: a second `refresh` with the same cards makes zero client calls.
  - `test_file_only_holds_current_cards`: a cached id no longer in the cards file is not in `listing-lots.json`.
  - `test_max_new`: with 5 uncached cards and `max_new=2`, two are fetched and `waiting` is 3.
- [ ] **Step 3:** Run `python3 -m unittest engine.tests.test_lot_drawings`: FAIL. Implement. PASS.
- [ ] **Step 4:** Wire it: the pipeline step
  `python -m engine.lot_drawings --output web/public/data --store store || echo "::warning::Could not build lot drawings"`
  after the cards step; in `live_listings.py` a guarded call after `listing_cards.refresh` in the same
  never-fails style. Guard check: every id in `listing-lots.json` is in `listing-cards.json` and no city's file is
  over 1.5 MB.
- [ ] **Step 5: Backfill locally.** `python3 -m engine.lot_drawings --output web/public/data --store store
  --max-new 600` (one request a second). Report drawn, no position, no parcel per city and each file's size. If Step 1's
  sample predicts a city file over 1.5 MB, lower `MAX_BYTES` before the backfill (the cache stores finished
  drawings, not raw outlines).
- [ ] **Step 6:** Engine and tools test commands, guard checks. Commit (`web/public/data` and `store` are
  git-ignored; only code, tests and fixtures are committed).

### Task 7b: Lot drawings on the site

**Files:** Modify `web/src/pages/NewListings.tsx` (already calls `useLots` from Task 6); no new files.

- [ ] **Step 1:** With the backfilled `listing-lots.json` in place, check rows in all five cities at 1440 and 390:
  drawings differ row to row, the home lot is visible, a card without a drawing shows the paper block, the list
  renders before the lots file arrives (throttle the network in a screenshot run or delay the fetch by hand).
- [ ] **Step 2:** Fix any drawing problems in `LotDrawing.tsx` or the engine's `draw`; rerun their tests; commit.

### Task 8: Engine headline pass (safe to run alongside the web tasks)

**Files:**
- Modify: `engine/listing_summary.py`, `engine/listing_cards.py`, `engine/tests/test_listing_summary.py`,
  `engine/tests/test_listing_cards.py`, `.github/workflows/listing-summaries.yml` (only if the pass needs a flag)

**Interfaces (produced), `listing_summary.py`:**
- `HEADLINE_VERSION = "fact-headline-v1"`; `HEADLINE_WORDS, HEADLINE_CHARS = 6, 48`; `HEADLINE_MAX = 100`
  (listings a run, all places together; builder adjusts from measured cost so about 620 clear within a week);
  `HEADLINE_SCHEMA`, `HEADLINE_INSTRUCTIONS` (asks for one phrase of at most 6 words naming what kind of deal the
  home is, from the facts only, problems and sale terms first, no full stop, no opinion).
- `HEADLINE_MUST`: the names in `MUST_TERMS`/`SIGNALS` that mark a problem or a restrictive sale term (as-is,
  cash only, auction, estate, short sale, tenant occupied, `fire_water`, `structural`, `gut_shell`, `lien`,
  `violation`, `condemned`, `no_access`, `unpermitted`, `court`, `repairs_needed`, `unrenovated`), by their keys
  as defined at lines 195 to 262. Not `renovation`, `corner`, `zoning` and other neutral terms.
- `check_headline_detail(headline, facts, home, must=()) -> (headline | None, reason | None, words)`: strips
  whitespace and a trailing full stop is a failure ("a sentence"); over `HEADLINE_WORDS` or `HEADLINE_CHARS`
  fails "too long"; a number not in the facts fails "number not in facts"; a word that is not a fact word (by
  `_root`), the home word or in `JOIN_WORDS` fails "added words"; the opinion, area-judgement, people and contact
  filters that `check_summary_detail` applies fail with their own reasons (reuse them, do not copy them); when
  `must` is non-empty and no `MUST_TERMS[name]` pattern for a name in `must` matches the headline, fails
  "must-not-miss term absent". `must` for a record is `HEADLINE_MUST ∩ safetyNet.covered`.
- `headline_message(group, labels, problems=None) -> str` (like `rewrite_message`: label, home word, facts from
  `rewrite_facts`, and `"must": [words]` when there are any); `headline(group, asker, log=print) -> {index:
  {"headline", "why", "raw"}}` (one batched call, one re-ask with the reason, then dropped);
  `headline_pending(homes, results) -> [(home, facts, must)]` (a current record with facts whose
  `headlineVersion` is not `HEADLINE_VERSION`, newest list date first); `headline_for(results, home) -> str | None`;
  `SummaryCLI.headline(message)`; `Asker.ask(..., headline=True)` routed as `rewrite=True` is.
- Record fields: `headline` (when it passed), `headlineVersion` (once tried). A description change clears both
  with the record, as for the summary.
- `CityRun` runs the pass after the rewrite pass, inside the same call budget, at most `HEADLINE_MAX` a run across
  cities; report keys `headlinePlanned`, `headlined`, `headlineFailed` (reason counts).

**`listing_cards.py`:** `SHOW_HEADLINE = False`; `card_headline(card, row, ctx) -> str | None`: the stored headline
under the same rule as `card_summary` (`text_published`, takedowns, no street, area or city name); `card_for`
sets `card["headline"]` only when `SHOW_HEADLINE`; the summary block gains `"withHeadline"`.

- [ ] **Step 1: Failing tests in `test_listing_summary.py`** (facts fixture: "Sold as-is", "Three units",
  "New roof 2023", "Garage"; home word "townhouse"):
  ```python
  ok = lambda h, must=(): check_headline_detail(h, FACTS, HOME, must)
  self.assertEqual(ok("Three units, sold as-is")[0], "Three units, sold as-is")
  self.assertEqual(ok("Three units with a new roof and a garage too")[1], "too long")
  self.assertEqual(ok("Four units, sold as-is")[1], "number not in facts")      # "four" is not in the facts
  self.assertEqual(ok("Charming townhouse with garage")[1] is not None, True)   # opinion / added word
  self.assertEqual(ok("Townhouse with garage.")[1], "a sentence")
  self.assertEqual(ok("Townhouse with garage", must=("as_is",))[1], "must-not-miss term absent")
  self.assertEqual(ok("Townhouse sold as-is", must=("as_is",))[0], "Townhouse sold as-is")
  ```
  (use the real key for as-is from `SIGNALS`); plus `test_headline_message_has_no_description` (the message JSON
  holds no description text), `test_headline_pending_skips_tried_version`, `test_headline_reask_once_then_dropped`
  (a fake asker answering badly twice gives `headline None` and two entries in `raw`),
  `test_headline_cap` (with `HEADLINE_MAX` patched to 3 and 10 pending, 3 are asked).
- [ ] **Step 2: Failing tests in `test_listing_cards.py`:** `test_headline_off_by_default` (a stored headline is
  not on the card), `test_headline_on` (with `SHOW_HEADLINE` patched True it is), `test_headline_window` (list
  date over `DESCRIPTION_DAYS` old or a takedown: absent), `test_headline_names_place_dropped` (a headline holding
  the area name is not published).
- [ ] **Step 3:** Run both test files: FAIL. Implement. PASS.
- [ ] **Step 4:** `python3 -m engine.listing_summary --dry-run` still runs and reports the headline pass's
  planned count. Engine and tools test commands. Commit.

### Task 9: Remaining pages

**Files:**
- Modify: `web/src/pages/Explore.tsx`, `Market.tsx`, `Sold.tsx`, `Drivers.tsx`, `Methods.tsx`, `About.tsx`,
  `Pipeline.tsx`, `web/src/components/LiveFeed.tsx`, `SectionMap.tsx`, `NewerRoll.tsx`, `RollNote.tsx`,
  `CityPicker.tsx`, `InfoTip.tsx`, `bits.tsx`, `LastSold.tsx`, `web/src/charts/*`,
  `web/src/styles/explore.css`, `market.css`, `sold.css`, `drivers.css`, `methods.css`, `pipeline.css`,
  `pipeline-fx.css`

- [ ] **Step 1:** Explore, Market, Sold prices, Price drivers, Methods, About: sheets, type, tables, charts and
  tooltips on the Plat map tokens. Chart series use `--series-1` (teal) and the existing `--type-*` colours only
  where a chart distinguishes home types; diverging and incident scales unchanged. No content or behaviour change
  beyond Task 2's Methods and About wording. Any " · " separators and "↗"/"›" link arrows in these pages' own
  copy become commas or plain link text (data-driven strings from the engine are left alone).
- [ ] **Step 2:** Data Engine (`Pipeline.tsx`, `LiveFeed`, `pipeline.css`, `pipeline-fx.css`): keep it somewhat
  futuristic: the dark console sheet, the live feed's arriving lines and the existing effects stay, on Plat map
  colours (ink #22303A ground in light mode too, teal ramp for signal, `--flag` for the active stage), Barlow Semi
  Condensed for labels and `--code` for feed lines. It must read as the same site's machine room, not a different
  site. Respect `prefers-reduced-motion` as today.
- [ ] **Step 3:** Verification commands; screenshots of all seven pages light and dark at 1440 and 390; tick the
  checklist sections; commit.

### Task 10: Clean-up and whole-site verification

**Files:** whatever the searches below name; `docs/superpowers/plans/redesign-function-checklist.md` (ticked).

- [ ] **Step 1: Stale code out.** Remove: CSS classes no component uses (for each class in `web/src/styles*.css`
  and `web/src/styles/*.css`, `grep -rn` its name in `web/src`; delete rules with no use), unused exports
  (`npx tsc --noEmit --noUnusedLocals --noUnusedParameters` as a one-off report, then check exports by search),
  the old card modes in `listingParts.tsx` (`DiffStyle`, `RECORD_DIFF`, `TintMode` overrides if unused), unused
  tokens in `styles.css`, unused font files, comments that describe the old look ("Graphite", "Calm", "tier").
  Tests that only covered removed code go with it; no other test is weakened.
- [ ] **Step 2: Function checklist.** With the preview running, go through every line of the checklist against
  the new site; each line is ticked or has a note naming where the function now lives. Any line that cannot be
  ticked is a bug to fix before going on.
- [ ] **Step 3: Copy scan.** `grep -rn "text-transform: uppercase\|box-shadow" web/src` returns nothing outside
  Data Engine effects; `grep -rn " · \|↗\|→" web/src --include=*.tsx` shows only data-driven strings and tooltips
  listed in the report; no page names a listing publisher (`grep -rni "movoto\|everyhome\|redfin\|zillow\|realtor"
  web/src` returns nothing).
- [ ] **Step 4: Full verification.** All four verification commands; `cd web && npm run build`. Screenshots of
  all eleven pages for Philadelphia (and New listings, Find areas, Crime for Norfolk and Chicago), light and dark,
  1440 and 390 wide, saved in the scratchpad; look at each one.
- [ ] **Step 5:** Commit. Report: checklist result, test results with counts, guard check result, the screenshot
  folder path, anything unresolved.

### Task 11: Headline stress test (independent agent)

**Files:**
- Create: `tools/headline_stress.py` (samples and prints; no model calls), its test in `tools/tests/`
- Modify: `engine/listing_cards.py` (`SHOW_HEADLINE = True`) only if the test passes and the owner has seen the result

- [ ] **Step 1:** Run the headline pass locally for a sample across all five listing cities until at least 100
  written headlines exist (`python3 -m engine.listing_summary --output web/public/data ...` with the local model
  backend). If the backend cannot run in this environment, stop here: leave `SHOW_HEADLINE = False`, and report
  that the stress test must run where the summaries workflow runs.
- [ ] **Step 2:** `tools/headline_stress.py` writes a review sheet (scratchpad): for each sampled listing its
  headline, checked facts, safety-net terms and description.
- [ ] **Step 3:** A fresh agent that did not build Task 8 reads every row and marks each headline right, wrong
  (states something the facts do not), misleading (true but hides a problem or leads with a trivial fact) or
  judging (opinion about the home or area). It reports counts and every non-right row.
- [ ] **Step 4:** Zero wrong and zero judging: the result goes to the owner in plain language; `SHOW_HEADLINE`
  turns on only after the owner has seen it. Any wrong or judging: fix the checks in Task 8, rerun, re-review.
  Misleading ones lead to a rule change and a rerun.
- [ ] **Step 5:** Commit the tool and the outcome note in the module docstring.

## Contradictions between the code and the spec

1. **"No city record found".** The comparison lives on the estimate (`estimate.compare`); a card with no estimate
   has no comparison even when a record exists. The plan words that state "Not checked against the city record".
   The mock-up's extra state (nothing differs, record lacks fields) is kept as a `list` with a "not recorded" part.
2. **Methods evidence on tiers.** "Do top-tier areas rise more?" and the frozen 1 Dec 2026 forward test were
   measured on the S to D groups. The plan keeps the numbers and says they were measured on the earlier five
   groups; it does not restate them as fifths. A re-run on fifths is a separate piece of analysis.
3. **A second, unused tier.** `areaStandings` computes a fixed tier no page shows; the plan deletes it with its
   tests in Task 2.
4. **The "Held out of S" warning.** With the guard gone, the plan keeps the information as a plain note ("Weak on
   a heavily weighted measure") so nothing a visitor could learn is lost.
5. **Small pools.** `ceil(rank × 5 / N)` puts the first of three areas in the "upper fifth". The plan shows no
   fifth when fewer than five areas are ranked.
6. **Headline window.** Facts are published for 30 days and respect takedowns (`text_published`); the written
   headline follows the same rule, so older listings show the plain headline.
7. **Existing `Headline` component** in `NewListings.tsx` is the estimate chip; renamed `EstimateHead`.
