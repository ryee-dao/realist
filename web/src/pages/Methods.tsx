import '../styles/methods.css'
import { ReactNode, useEffect } from 'react'
import { Index, useData } from '../lib/data'
import { monthLabel } from '../lib/format'
import { site } from '../site'
import { TESTED } from '../lib/methodsFacts'

/** Methods: each figure as a plain question with a verdict and one line of evidence; a closed "Method" drop-down holds
 *  a plain account and the technical workings. All copy lives in TOPICS and WORDS below. The numbers are the audits'
 *  (provenance in lib/methodsFacts.ts and the audit folder it names); "Data through" is read from index.json. */

type Verdict = 'yes' | 'part' | 'no' | 'wait'
const LABEL: Record<Verdict, string> = { yes: 'Yes', part: 'Partly', no: 'No', wait: 'Too early' }
const CHIP: Record<Verdict, string> = { yes: 'pass', part: 'warn', no: 'fail', wait: 'wait' }
const KEY: [Verdict, string][] = [['yes', 'passed our test'], ['part', 'passed with a limit'], ['no', 'failed'], ['wait', 'not graded yet']]
const TALLY: Record<Verdict, string> = { yes: 'passed', part: 'passed in part', no: 'failed', wait: 'still running' }

type Row = {
  id: string          // #/methods?<id> scrolls here
  q: string           // the plain question
  v: Verdict
  say?: string        // the chip's words where the plain verdict would overstate it (still counted under v)
  ev: string          // one evidence line
  note?: string       // a short grey caveat, only where the answer would otherwise mislead
  plain: string       // "In plain terms": no jargon, at most 45 words, same headline number as the technical box
  tech: ReactNode     // "Technical": formula and a short label/value list
}
type Topic = { id: string; title: string; sub: string; icon: string; rows: Row[] }

// ---- small pieces for the technical boxes ----
const Eq = ({ children }: { children: ReactNode }) => <div className="mt-eq">{children}</div>
const KV = ({ rows }: { rows: [string, ReactNode][] }) => (
  <dl className="mt-kv">{rows.map(([k, v]) => [<dt key={`${k}-t`}>{k}</dt>, <dd key={`${k}-d`}>{v}</dd>])}</dl>
)
const y = <var>y</var>, yh = <var>ŷ</var>, n = <var>n</var>
const SYM = <>{y} = sale price, {yh} = our estimate</>

const INTRO = 'We test each figure on sales it never saw, and set the pass mark first. Here is what passed and what didn’t.'
/** the cities these tests cover; "Data through" names only these */
const TESTED_CITIES = ['philadelphia', 'nyc', 'chicago']

const TOPICS: Topic[] = [
  {
    id: 'prices', title: 'Home prices', sub: 'How close our numbers are',
    icon: 'M3 12V4h8l10 10-8 8zM7.5 7.5h.01',
    rows: [
      {
        id: 'price', q: 'Are our price estimates close to the sale price?', v: 'yes',
        ev: 'Half our prices land within 19% of what the home sold for.',
        note: 'Not an appraisal. Under $100k our prices miss by more.',
        plain: 'We priced 28,061 Philadelphia homes that later sold and compared our price with what each sold for. Half were within 19%. Under $100k we miss by more.',
        tech: <>
          <Eq>ln {y} = α<sub>nbhd</sub> + τ<sub>qtr</sub> + Σ<sub><var>k</var></sub> β<sub><var>k</var></sub><var>x</var><sub><var>k</var></sub> + γ·<var>g</var> + ε</Eq>
          <p>OLS; {SYM}. <var>x</var><sub><var>k</var></sub>: 16 home attributes (log floor and lot area; age band, bedrooms, bathrooms, stories, interior and exterior condition, quality grade, building form, home type, garage, central air, basement, fireplace, view; a missing value is its own level). 141 neighbourhood (α) and 32 quarter (τ) effects.</p>
          <Eq><var>g</var><sub><var>i</var></sub> = median<sub><var>j</var> ∈ <var>N</var>(<var>i</var>)</sub> (ln <var>y</var><sub><var>j</var></sub> − ln <var>ŷ</var><sup>0</sup><sub><var>j</var></sub>)</Eq>
          <p><var>N</var>(<var>i</var>): the 15 nearest sales within 1.5 km in the 730 days before sale <var>i</var> (in the test, sales up to the end of training only), of the same home type where 5 or more exist, else of any type; <var>ŷ</var><sup>0</sup>: the same model without <var>g</var>. Under 5 such sales: no <var>g</var>, an indicator instead.</p>
          <KV rows={[
            ['Fit', <><var>n</var> = 123,267, <var>R</var><sup>2</sup> = 0.874; residuals beyond 3 robust SD (1.4826 × MAD) trimmed, refitted once; the earlier sale of a home resold within 3 years left out</>],
            ['Test', <>fit to 31 Dec 2024; scored 1 Jan 2025 – 13 Oct 2026, {n} = 28,061; 2024 quarter effects averaged and carried forward</>],
            ['Metric', <>median |{yh} − {y}| / {y} = 19.3% (city assessment 21.2%); within 20%: 51.6% (18.8% and 52.4% before Dec 2026, when test sales could still draw on later neighbours)</>],
            ['By band', 'under $100k 35.8%, $100–200k 25.1%, $200–350k 16.3%, $350–600k 12.5%, $600k+ 14.6%'],
            ['On listings', <>listing estimates use the fit without <var>g</var>: 20.8% with the level carried forward, 19.4% with each test quarter’s level re-aligned</>],
            ['Limits', 'condos excluded; homes rated sealed or compromised miss by 42.3%'],
          ]} />
        </>,
      },
      {
        id: 'range', q: 'Do sales land inside our price range?', v: 'yes',
        ev: 'About 8 in 10 homes sold inside our range.',
        plain: 'Each home gets a price range. We checked 7,553 homes that later sold, and about 8 in 10 sold inside their range. That holds across many homes, not for any one home.',
        tech: <>
          <Eq>range = {yh} · [<var>q</var><sub>0.1</sub>, <var>q</var><sub>0.9</sub>]</Eq>
          <p>{SYM} (the listing fit, without nearby sales); <var>q</var><sub><var>p</var></sub> = empirical quantile of {y}/{yh} within the home’s estimate band. Fit through each cut-off, priced at the mean of its last 2 quarters, scored on the next 6 months’ sales.</p>
          <KV rows={[
            ['Choice', <>cut-offs 30 Jun and 30 Sep 2025: 80.1% inside, {n} = 15,278</>],
            ['Confirm', <>31 Mar 2026, used once: P({y} ∈ range) = 78.3%, {n} = 7,553</>],
            ['With outliers', <>including {y} &gt; 2{yh}: 75.2%, {n} = 7,870</>],
            ['Bands', <>{y}/{yh} under $100k 0.47–1.62 … $600k+ 0.69–1.30</>],
            ['Limits', 'a coverage rate over many homes, not a probability for one home'],
          ]} />
        </>,
      },
      {
        id: 'condo', q: 'Are condo estimates close?', v: 'yes',
        ev: 'Half our condo prices land within 10–11% of what the condo sold for.',
        plain: 'For a condo we start from the city’s assessed value and adjust it by what recent condo sales fetched. Four years running, half our condo prices were within 10 to 11% of the sale.',
        tech: <>
          <Eq>{yh} = <var>V</var> · <var>r</var><sub><var>g</var></sub>,  <var>r</var><sub><var>g</var></sub> = median(<var>y</var><sub><var>i</var></sub> / <var>V</var><sub><var>i</var></sub>)</Eq>
          <p><var>V</var> = city certified value, same tax year; <var>r</var> over matched condo sales in the 12 months ending 60 days before; <var>g</var> ∈ {'{'}5+ storeys, other{'}'}, pooled if {n} &lt; 30. Today <var>r</var> = 1.009 ({n} = 612) and 1.109 ({n} = 475).</p>
          <KV rows={[
            ['Test', 'walk-forward: height split, price floor, and range set on earlier years only, scored on the next Aug–Jul year, 2022–23 to 2025–26'],
            ['Metric', <>median |{yh} − {y}| / {y} = 11.0, 11.1, 10.1, 9.6%; naive (neighbourhood condo $/sq ft × floor area) 14.8–17.5%</>],
            ['Coverage', 'estimate given for 70.8–79.8% of sales; range held 78.1–81.5%'],
            ['Limits', <>{yh} &lt; $200k withheld ($100–200k ran 7–15% low); untested after Jul 2026</>],
          ]} />
        </>,
      },
      {
        id: 'factors', q: 'Do features like size and condition really move the price?', v: 'part',
        ev: '25 of 26 features clearly move the price. The exact amounts are less certain.',
        plain: 'We measured how much each feature, like size or condition, moves the price, then re-checked it six ways. 25 of 26 features moved it the same way every time. How much they moved it was less steady.',
        tech: <>
          <Eq>effect = (<var>e</var><sup>β</sup> − 1) × 100%</Eq>
          <p>β from the price model above, against the reference level; size terms as % per +10%. Audited on the fit before the resale rule ({n} = 143,377).</p>
          <KV rows={[
            ['Ranges', '95% CI six ways: CR1 cluster-robust by neighbourhood (as now shown), HC1, CR1 by ZIP and by parcel, sale and neighbourhood bootstrap; cluster SE = 1.1–5.0× HC1'],
            ['Multiple tests', <>Benjamini–Hochberg, FDR 5%: 25 of 26 clear all six ways; detached form not (<var>q</var> = 0.57)</>],
            ['Refits', <>halves of the sales, neighbourhood price thirds, no trimming, no nearby term, {y} ≥ $30k, record likely after sale removed, drop-one-factor: 8 stable, 16 same sign but size moved &gt; ⅓, 2 unreliable</>],
            ['Limits', 'conditional associations, not causes; new construction +36.5% in cheaper areas vs +18.4% in dearer'],
          ]} />
        </>,
      },
      {
        id: 'condition', q: 'Do we know what a renovation adds?', v: 'part',
        ev: 'Roughly +15% to +30%. Our tests gave anything from +9% to +33%.',
        plain: 'The city’s “Rehabbed” rating is today’s, so some homes sold before the work was done. Allowing for that in different ways gave anything from +9% to +33%. So we show a rough +15% to +30%.',
        tech: <>
          <p>Condition ratings are current, so a sale may predate the renovation. Rule: leave out sales whose parcel resold within 3 years (blind to price).</p>
          <KV rows={[
            ['Sensitivity', <>β<sub>Rehabbed</sub>: −0.3% with no rule; +9% to +33% across rule variants (resale windows, 1.25–2× price rules, assessment jump), splits, and start dates; price-blind rules +19.4% to +32.1%</>],
            ['Placebos', <>drop sales before a big price fall ({n} = 238): −0.3%; price rule on “Average” homes: −1.3%</>],
            ['Error', <>median |{yh} − {y}|/{y}, Rehabbed test homes 32.5% → 21.7%; all 20.9% → 18.8%; but resold-within-3-yrs homes 39.3% → 51.6% and 44.5% → 57.9% on two later splits</>],
            ['Shown', 'today’s fit +28.9% (95% CI +26.9 to +30.8); the page says +15% to +30%'],
          ]} />
        </>,
      },
    ],
  },
  {
    id: 'listings', title: 'Listings', sub: 'What listings can and can’t tell you',
    icon: 'M3 11l9-8 9 8M5 10v11h14V10M9 21v-7h6v7',
    rows: [
      {
        id: 'listing', q: 'Can our estimate spot a bargain listing?', v: 'no',
        ev: 'The asking price alone came within about 3% of the sale. Our estimate added nothing.',
        plain: 'We checked 715 listings that later sold. When our estimate and the asking price disagreed, the sale landed near the asking price, not our estimate. So our estimate can’t spot a bargain.',
        tech: <>
          <Eq>ln({y} / <var>a</var>) = <var>c</var> + <var>b</var> · ln({yh} / <var>a</var>) + ε</Eq>
          <p>OLS; {SYM} (the listing fit), <var>a</var> = asking price; 95% CI from 1,000 bootstrap draws of homes. <var>b</var> = 0: the estimate adds nothing to the asking price; <var>b</var> = 1: the sale lands on the estimate.</p>
          <KV rows={[
            ['Sample', <>Philadelphia homes that sold: 754 → 750 priced at list date → 35 withheld (<var>a</var> &gt; 2{yh}) → {n} = 715</>],
            ['Accuracy', 'median miss: asking 2.7%, our estimate 18.8%'],
            ['Result', <><var>b̂</var> = 0.018 (95% CI −0.011 to 0.049); power 90% for <var>b</var> = 0.04; re-run {n} = 957: 0.008 (−0.024 to 0.036)</>],
            ['Also', <>listed ≥ 10% under {yh} ({n} = 133): repairs in photos or ad 41.4% vs 16.3% for others</>],
            ['Limits', 'says nothing on whether a buyer paid under value'],
          ]} />
        </>,
      },
      {
        id: 'photos', q: 'Do listing photos make estimates closer?', v: 'part',
        ev: 'Our estimates came about 2 points closer on 430 homes. Without homes under $100k, too small to tell.',
        note: 'An AI tool reads the photos.',
        plain: 'An AI tool read the photos of 430 homes we had not used. Adding its findings brought our estimate about 2 points closer to the sale; without homes under $100k, too small to tell. Low-confidence findings stay hidden unless you ask.',
        tech: <>
          <Eq>ln({y} / {yh}) = <var>a</var> + <var>b</var>(ln {yh} − <var>c</var>) + Σ<sub><var>j</var></sub> θ<sub><var>j</var></sub><var>z</var><sub><var>j</var></sub> + ε</Eq>
          <Eq>minimise Σ<sub><var>i</var></sub> <var>w</var><sub><var>i</var></sub> ε<sub><var>i</var></sub><sup>2</sup> + λ Σ<sub><var>j</var></sub> θ<sub><var>j</var></sub><sup>2</sup></Eq>
          <p>Weighted ridge regression (identity link, <var>w</var> = sampling weight); {yh} = the listing fit refitted without these homes, <var>c</var> its weighted mean. <var>z</var><sub><var>j</var></sub>: 0/1 for each level of 7 photo ratings (condition, renovation, kitchen, bath, staging, exterior, photo quality), each verified finding type (once per home; types on under 15 homes pooled), publisher, and gallery size. <var>a</var>, <var>b</var> unpenalised; λ = 3, chosen from 0.3–300 by 4-fold inner CV. Weights undo the even sampling by price band; homes beyond 3 robust SD left out of fitting. Re-levelled: <var>a</var> + <var>b</var>(ln {yh} − <var>c</var>) only.</p>
          <KV rows={[
            ['Fit', '572 homes sold Oct 2025 – Oct 2026, stratified by price; 10-fold CV, 1,000 bootstrap draws, Benjamini–Hochberg 5%'],
            ['Kept', '5 of 35: BH-clear on all 1,002 homes and 95% CI on the 430 unseen alone excludes 0, same sign'],
            ['Blind test', <>pre-registered 26 Nov 2026: Δ = MdAPE<sub>photo</sub> − MdAPE<sub>re-levelled</sub> = −2.0 points (95% CI −4.4 to −0.1), {n} = 430</>],
            ['Fragile', 'without 33 homes under $100k: −1.3 (−3.7 to +0.7); without the worst 5%: −1.95 (−4.1 to +0.4)'],
            ['On listings', 'findings show what a photo shows; low-confidence ones are hidden unless asked for and never counted'],
            ['Limits', 'no sample size fixed in advance; two looks (52, 430); not used in listing estimates'],
          ]} />
        </>,
      },
      {
        id: 'feed', q: 'Are the homes-for-sale counts complete?', v: 'part',
        ev: 'Our area counts add up to 99–100% of each city. Our new-listings feed covers only 1–4% of homes for sale.',
        plain: 'A public source counts homes for sale in each ZIP code. We split each count across our areas by where that ZIP’s sales happen. Added back up, they come to 99 to 100% of each city’s total.',
        tech: <>
          <Eq><var>L̂</var><sub><var>a</var></sub> = Σ<sub><var>z</var></sub> <var>L</var><sub><var>z</var></sub> · <var>s</var><sub><var>a,z</var></sub></Eq>
          <p><var>L</var><sub><var>z</var></sub> = homes for sale in ZIP <var>z</var> (public ZIP index); <var>s</var><sub><var>a,z</var></sub> = area <var>a</var>’s share of that ZIP’s recorded sales in the last 12 months.</p>
          <KV rows={[
            ['Check', <>Σ<sub><var>a</var></sub> <var>L̂</var><sub><var>a</var></sub> / city total = 98.9–100%; Spearman ρ with area sales 0.84–0.93</>],
            ['Feed', 'listings we collected ÷ index total = 1.3–4.4% (Nov 2026, one week of listings); kept 180 days; unseen 14 days → possibly off the market'],
            ['Listing text', 'each listing’s short summary and fact list are written by an AI reader from the listing text and checked by code; the listing’s own wording is never shown'],
            ['Limits', 'assumes listings spread within a ZIP as sales do; whether the feed’s homes are typical of all homes for sale has not been tested; asking figures never mixed into recorded sales'],
          ]} />
        </>,
      },
    ],
  },
  {
    id: 'areas', title: 'Areas', sub: 'Ranks, trends, rents, and incidents',
    icon: 'M12 21s-7-6.2-7-11a7 7 0 0114 0c0 4.8-7 11-7 11zm0-8.5a2.5 2.5 0 100-5 2.5 2.5 0 000 5z',
    rows: [
      {
        id: 'tier', q: 'Do the top-ranked areas rise more?', v: 'part',
        ev: 'On middle sale prices, no better than chance. On homes sold twice, the top-ranked areas rose more about 6 in 10 times.',
        note: 'Ranks describe past figures. They are not a forecast.',
        plain: 'We went back four years and compared the top-ranked 30% of areas with the bottom 40% over the next year. On middle sale prices, the top-ranked areas rose more only half the time. On the same homes sold twice, about 6 in 10 times. The site now shows the rank as fifths; this check was run on the earlier five groups.',
        tech: <>
          <Eq><var>p</var> = (rank − 0.5) / {n} × 100</Eq>
          <Eq>blend = (Π<sub><var>j</var></sub> <var>p</var><sub><var>j</var></sub>)<sup>1/<var>m</var></sup></Eq>
          <p><var>m</var> within-city percentiles (5-year change, homes sold, rent against price); geometric mean. The earlier five groups: top 10%, then 20%, 30%, 25%, and the rest.</p>
          <KV rows={[
            ['Test', 'cut-offs Dec 2021–24, 3 cities, 15 city-years; next 12 months'],
            ['Statistic', 'share of (top 30%, bottom 40%) area pairs where the top 30% rose more; chance = 50%; 95% CI resampling areas'],
            ['Medians', '50.7% (47.2–53.6); a true gap of 2.2 points a year would be caught 97% of the time'],
            ['Same homes', '61.1% (55.9–65.8), +2.9 points a year (+1.4 to +4.3); confirm years alone 57.4% (50.0–65.6)'],
            ['Limits', 'past ranks use today’s rents; resales may include renovations'],
          ]} />
        </>,
      },
      {
        id: 'oneyear', q: 'Does a rise last year predict next year?', v: 'no',
        ev: 'None of the 8 signs we tested predicted it. Most one-year moves are chance.',
        plain: 'Before looking, we wrote down 8 signs that a rising area would keep rising. We tested them in three cities over four years. None of them worked. Most one-year moves are chance.',
        tech: <>
          <p>Pre-registered before outcomes: did top-third risers keep rising? 8 signals plus 1 combined rule; unit city × cut-off; choice Dec 2021–22, confirm Dec 2023–24; outcome next 12 months’ median and like-for-like change.</p>
          <KV rows={[
            ['Pass', <>registered sign, |<var>z</var>| ≥ 2.99 (Bonferroni over 18), same sign in ≥ 2 of 3 cities and in choice years</>],
            ['Result', <>0 of 18 pass; 0 suggestive (<var>z</var> ≥ 1.645); continuous split-half check max <var>z</var> = 1.58</>],
            ['Noise', 'sampling variance ÷ variance of areas’ 1-yr change: 68% Philadelphia, 66% New York, 107% Chicago'],
            ['Limits', 'the pass rule had 80% power only at 8–12 log points; the finer check at 1–1.25 points per SD'],
          ]} />
        </>,
      },
      {
        id: 'fiveyear', q: 'Is the 5-year price change solid?', v: 'part',
        ev: 'It also reflects which homes happened to sell. Homes sold twice differ from it by 13–20 points on average.',
        plain: 'We compare an area’s middle sale price now with five years ago. Where homes sold twice, we also measured what those same homes gained. The two differed by 13 to 20 points on average.',
        tech: <>
          <Eq>Δ<sub>5</sub> = med({y}<sub><var>t</var></sub>) / med({y}<sub><var>t</var>−5</sub>) − 1</Eq>
          <p><var>t</var> = latest 12 months, <var>t</var>−5 = same 12 months five years earlier; ≥ 10 sales in each. The 8-in-10 range:</p>
          <Eq>(1 + Δ<sub>5</sub>) · exp(± 1.2816 √(<var>s</var><sub><var>t</var></sub><sup>2</sup> + <var>s</var><sub><var>t</var>−5</sub><sup>2</sup>)) − 1</Eq>
          <p><var>s</var> = standard deviation of the log median over 1,000 seeded resamples, with replacement, of that window’s sales. Same-home check: Bailey–Muth–Nourse repeat-sales index, OLS, equal weights:</p>
          <Eq>ln({y}<sub><var>i</var>,<var>t</var>′</sub> / {y}<sub><var>i</var>,<var>t</var></sub>) = δ<sub><var>t</var>′</sub> − δ<sub><var>t</var></sub> + ε</Eq>
          <Eq>change = <var>e</var><sup>δ<sub><var>T</var></sub> − δ<sub><var>T</var>−5</sub></sup> − 1</Eq>
          <p>12-month periods counted back from the latest month; consecutive sales of one home ≥ 12 months apart; moves over 40% a year, co-ops, multi-unit records, and homes sold more than 5 times dropped; ≥ 100 pairs per area and ≥ 25 sales in each end period.</p>
          <KV rows={[
            ['Compared', '101 areas with both'],
            ['Order', <>Pearson <var>r</var> 0.47–0.69 by city</>],
            ['Gap', 'mean 12.9–20.3 points; over 10 points in 65–71% of areas'],
            ['Limits', <>Δ<sub>5</sub> mixes price change with which homes sold</>],
          ]} />
        </>,
      },
      {
        id: 'rent', q: 'Do the rent figures hold up?', v: 'part',
        ev: 'Two rent sources put areas in much the same order, less so in New York.',
        note: 'This is the area’s typical rent, not this home’s.',
        plain: 'We use the typical rent for the area’s ZIP codes, from asking rents and from what tenants tell the Census. The two sources put areas in much the same order, less so in New York. It is not this home’s rent.',
        tech: <>
          <Eq>yield = 12 × rent / median price</Eq>
          <p>Gross; median over sales ≥ $50k. Rent: ZIP asking-rent index weighted by the area’s sales, averaged with Census tenant-reported median rent (ACS 5-year, tract, renter-weighted, brought to today by the asking-rent change) when within 25%; otherwise shown as a range.</p>
          <KV rows={[
            ['Check', <>Spearman ρ, asking vs tenant: 0.75 Philadelphia ({n} = 108), 0.79 Chicago (67), 0.49 New York (110); vs federal small-area fair-market rent 0.85 Philadelphia, 0.82 Chicago (none for New York)</>],
            ['Dropped', <>tenant figure with margin of error &gt; 25%, &lt; 300 renter homes, &lt; 60% coverage, or ≥ ¼ weight top-coded</>],
            ['Limits', 'ZIP-level, not this home; before costs'],
          ]} />
        </>,
      },
      {
        id: 'incidents', q: 'Are incident grades steady year to year?', v: 'yes', say: 'Mostly',
        ev: '7 to 9 in 10 areas kept their violent grade the next year; in Norfolk, about half.',
        note: 'Counts only incidents reported to police.',
        plain: 'We count police-recorded incidents per 1,000 residents over a year. Comparing each area’s grade in one year with the next, across the past five years, 7 to 9 in 10 kept the same violent grade; in Norfolk, about half did. Only reported incidents count. Norfolk lists incidents by block, so we place each at its block’s centre using the city’s address list; about 6% can’t be placed (9% of violent ones) and are left out. Norfolk’s 1-year change leaves out shoplifting: reports of it jumped at a few stores in 2026. Its districts are too small for a 1-year move to be marked up or down (earlier marks mostly reversed the next year), so only the figure is shown.',
        tech: <>
          <Eq>rate = incidents<sub>12 mo</sub> / residents × 1,000</Eq>
          <p>Residents from the 2020 Census; small areas shrunk toward the city rate (global empirical Bayes). A 1-year change is marked only if</p>
          <Eq>|ln(<var>N</var><sub>1</sub>/<var>N</var><sub>0</sub>) − ln(<var>C</var><sub>1</sub>/<var>C</var><sub>0</sub>)| &gt; 1.96 √(1/<var>N</var><sub>1</sub> + 1/<var>N</var><sub>0</sub> + <var>s</var><sup>2</sup>)</Eq>
          <p><var>N</var>, <var>C</var> = area and city counts, ≥ 10 each side; <var>s</var> = usual yearly swing, 10–20% by city, set on earlier years.</p>
          <KV rows={[
            ['Stability', 'grades A–E (fifths within the city) on raw, unshrunk rates, each 12-month window against the next: four pairs, Nov 2021 – Oct 2026 (New York a month earlier); same violent grade in 67–92% of areas (Philadelphia 67–80, New York 70–77, Chicago 82–92); Norfolk, Dec 2021 – Nov 2026: violent 45–60%, property 38–55%'],
            ['Errors', '≈ 5% marked with no real change; a rise beyond the city’s is marked 8 in 10 times at +62% Philadelphia, +42% New York, +35% Chicago (median-size area)'],
            ['Limits', 'recorded incidents only'],
          ]} />
        </>,
      },
    ],
  },
  {
    id: 'data', title: 'Our data', sub: 'The records, and the test still running',
    icon: 'M4 6c0-1.7 3.6-3 8-3s8 1.3 8 3-3.6 3-8 3-8-1.3-8-3zM4 6v12c0 1.7 3.6 3 8 3s8-1.3 8-3V6M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3',
    rows: [
      {
        id: 'records', q: 'Are the sale figures built correctly?', v: 'yes',
        ev: 'A second program rebuilt all 444 areas’ figures. Every one matched.',
        plain: 'All sale figures come from public deed records. A second program sorted the same stored sales into areas and months again and recomputed each area’s figures; all 444 matched. It shares some of our math, and it doesn’t check the records.',
        tech: <>
          <p>Recorded deeds kept with a valid date, price ≥ $10,000, residential, one property; every rejected record counted by reason.</p>
          <KV rows={[
            ['Check', 'a second program regrouped the stored sales by area and 12-month window and recomputed 7 published fields per area (sales in 12 months, 12-month median, 1-year median change, 5-year change, headline 1- and 5-year change, yield): 444 of 444 areas matched within 0.05 points (yield 0.15)'],
            ['Shared', 'it reuses our median, 5-year change, and repeat-sales routines, so it checks the grouping and windows, not those routines'],
            ['Medians', 'distribution-free 95% CI from order statistics; ≥ 12 sales in 12 months to list an area, ≥ 20 a year for a change'],
            ['Recency', 'a month is used once its count reaches 90% of the same month a year earlier'],
            ['Limits', 'checks the arithmetic, not the public records themselves'],
          ]} />
        </>,
      },
      {
        id: 'live', q: 'Will today’s figures hold up on future sales?', v: 'wait',
        ev: 'We froze today’s figures on 1 Dec 2026. Results come in June 2027, pass or fail.',
        plain: 'On 1 Dec 2026 we froze today’s prices, ranges, and area ranks and wrote down what counts as a pass. From June 2027 we check them against real sales and publish the result either way.',
        tech: <>
          <p>Frozen 1 Dec 2026 (sha256 of the snapshot begins 7a1599a968a895eb, of the rule d61fa60ee36e5f98; rule version 2, replacing a 28 Nov draft before any grading): 132 Philadelphia listing estimates shown against the asking price, and the area ranks (in the earlier five groups) and 5-year changes of 444 areas. Graded at 6 months (1 Jun 2027) and 12 months (1 Dec 2027); a run in the 90 days after is a first read, then final; no interim looks kept. Pass rules, written that day:</p>
          <KV rows={[
            ['Range', <>95% Wilson interval of P({y} ∈ range) contains 0.80; ≥ 30 sales</>],
            ['Accuracy', <>95% bootstrap interval of median |{y}/{yh} − 1| starts at or below the stated 19.4%; asking price’s miss reported beside it</>],
            ['Bargain', <><var>b</var> in the asking-price test: interval contains 0, upper end &lt; 0.25</>],
            ['Area ranks', '12 months, same-home pairing share: interval above 50% holds, ≤ 50% fails (past ≈ 61%); on medians the interval should contain 50%'],
            ['Ungraded', 'a year on, ungraded 5-year changes move more than graded ones: difference > 0 with its interval above 0'],
            ['Also logged', 'buyer competition, 12-month price momentum, and price level against the next year’s ZIP prices'],
          ]} />
        </>,
      },
    ],
  },
]

const WORDS: [string, string][] = [
  ['Fifth', 'An area’s rank in its city for your chosen goal, split into five equal groups, on Find areas and New listings.'],
  ['Grades A–E', 'Fifths within the city. Hollow letters are rough grades: few sales, or a small area with few incidents.'],
  ['Price range', 'The span that held 8 in 10 similar sales.'],
  ['Yield', 'A year’s rent over the typical price, before fees, taxes, and repairs.'],
  ['Buyer competition', 'Views per listing. High is the top third of the city. Since 2020 those ZIP codes rose a few points more a year: a record, not a forecast, so not graded.'],
]

const Icon = ({ d }: { d: string }) => (
  <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={d} /></svg>
)

function Answer({ r }: { r: Row }) {
  return (
    <li id={`m-${r.id}`}>
      <h3>{r.q}</h3>
      <span className={`chip mt-chip ${CHIP[r.v]}`}>{r.say ?? LABEL[r.v]}</span>
      <div className="mt-body">
        <p>{r.ev}</p>
        {r.note && <div className="mt-sub">{r.note}</div>}
        <details className="mt-method">
          <summary>Method</summary>
          <div className="mt-two">
            <div className="mt-plain"><h4>In plain terms</h4><p>{r.plain}</p></div>
            <div className="mt-tech"><h4>Technical</h4>{r.tech}</div>
          </div>
        </details>
      </div>
    </li>
  )
}

export default function Methods() {
  const { data: index } = useData<Index>('index.json')
  const cities = (index?.cities ?? []).filter((c) => TESTED_CITIES.includes(c.id))
  const through = cities.map((c) => `${c.name} ${monthLabel(c.through)}`).join(', ')

  // #/methods?<id> scrolls to a topic or an answer (the router ignores what follows '?')
  useEffect(() => {
    const go = () => {
      const id = window.location.hash.split('?')[1]
      if (id) setTimeout(() => document.getElementById(`m-${id}`)?.scrollIntoView({ block: 'start' }), 30)
    }
    go()
    window.addEventListener('hashchange', go)
    return () => window.removeEventListener('hashchange', go)
  }, [])

  const rows = TOPICS.flatMap((t) => t.rows)
  const tally = (['yes', 'part', 'no', 'wait'] as Verdict[])
    .map((v) => [rows.filter((r) => r.v === v).length, TALLY[v]] as const)
    .filter(([k]) => k > 0).map(([k, w]) => `${k} ${w}`).join(', ')

  return (
    <div className="methods">
      <div className="page-head"><div><h1>Methods</h1></div></div>

      <section className="mt-intro">
        <p>{INTRO}</p>
        <p className="muted">Last tested {TESTED}.{through ? ` Data through ${through}.` : ''}</p>
      </section>

      <div className="mt-key" aria-label="What the answers mean">
        {KEY.map(([v, d]) => <span key={v}><i className={`chip mt-chip ${CHIP[v]}`}>{LABEL[v]}</i>{d}</span>)}
      </div>
      <p className="mt-sub">{tally}. Open “Method” under any answer to see how it was worked out.</p>

      <nav className="mt-jump" aria-label="Jump to">
        {TOPICS.map((t) => <a key={t.id} href={`#/methods?${t.id}`}>{t.title} <span className="muted">{t.rows.length}</span></a>)}
      </nav>

      {TOPICS.map((t) => (
        <section key={t.id} className="card mt-topic" id={`m-${t.id}`} aria-labelledby={`m-${t.id}-h`}>
          <header className="mt-topic-head">
            <span className="mt-icon"><Icon d={t.icon} /></span>
            <div><h2 id={`m-${t.id}-h`}>{t.title}</h2><p>{t.sub}</p></div>
          </header>
          <ul>{t.rows.map((r) => <Answer key={r.id} r={r} />)}</ul>
        </section>
      ))}

      <section className="card mt-words">
        <details>
          <summary>Words on the site</summary>
          <dl>{WORDS.map(([w, d]) => <div key={w}><dt>{w}</dt><dd>{d}</dd></div>)}</dl>
        </details>
      </section>

      <section className="card mt-ask">
        <p>Questions about a test? <a href={`mailto:${site.email}`}>{site.email}</a></p>
      </section>
    </div>
  )
}
