import '../styles/methods.css'
import { ReactNode, useEffect } from 'react'
import { Areas, CondoSection, Index, PhotoEffects, PriceModel, useData } from '../lib/data'
import { dateLabel, monthLabel, num } from '../lib/format'
import { site } from '../site'
import { propertyGraded, violentGraded } from '../lib/grades'
import RollNote from '../components/RollNote'
import { RANK_MAX_MONTHS, RELATIVE_MAX_MONTHS } from '../lib/period'
import { BLIND, BLIND_FRAGILE, CONTEXT, DRIVERS, EXCLUSION, GROWTH, GROWTH5, LEAVEOUT, LISTINGS, LISTING_POWER, LISTING_SITE_ERROR, BUYERS, PHOTO_EST, PHOTOS, SCORECARD, SF_ROLL, SWING, TESTED, TIER } from '../lib/methodsFacts'

/** How each figure on the site is made and tested, in plain words first; the workings sit behind each card's Details.
 *  Audit-only numbers come from lib/methodsFacts.ts; everything the engine publishes (errors, ranges, counts) is read
 *  from the data files, so the page stays true after each build. */

type Mark = 'holds' | 'partly' | 'fail' | 'progress'
const MARK: Record<Mark, string> = { holds: 'Holds', partly: 'Partly', fail: 'Didn’t hold', progress: 'In progress' }
const MarkTag = ({ m }: { m: Mark }) => <span className={`mt-mark ${m}`}>{MARK[m]}</span>

const f1 = (v: number | null | undefined) => (v == null ? '–' : v.toFixed(1))
const f0 = (v: number | null | undefined) => (v == null ? '–' : v.toFixed(0))
const sg = (v: number) => `${v > 0 ? '+' : v < 0 ? '−' : ''}${Math.abs(v).toFixed(1)}`
const span = ([a, b]: number[], unit = '') => `${a}${unit}–${b}${unit}`
/** a share said the way people talk: 78.3 -> "8 in 10" */
const inTen = (v: number | null | undefined) => (v == null ? '–' : `${Math.round(v / 10)} in 10`)

const blindLine = () => BLIND.status === 'preliminary'
  ? `Preliminary, ${BLIND.homes} homes: ${sg(BLIND.diff)} points (${sg(BLIND.lo)} to ${sg(BLIND.hi)}), inconclusive.`
  : BLIND.status === 'pass'
    ? `${BLIND.homes} homes: ${sg(BLIND.diff)} points (${sg(BLIND.lo)} to ${sg(BLIND.hi)}), a narrow pass; it fails without the ${BLIND_FRAGILE.under100k} under $100k.`
    : `${BLIND.homes} homes: ${sg(BLIND.diff)} points (${sg(BLIND.lo)} to ${sg(BLIND.hi)}): ${BLIND.status === 'fail' ? 'failed' : 'inconclusive'}.`
// a pass that rests on the homes under $100k is marked Partly (meta-fixes/report.txt)
const blindMark: Mark = BLIND.status === 'pass' ? (BLIND_FRAGILE.hi > 0 ? 'partly' : 'holds') : BLIND.status === 'fail' ? 'fail' : BLIND.status === 'inconclusive' ? 'partly' : 'progress'
// the blind test in everyday words, following its status
const blindPlain = () => BLIND.status === 'preliminary'
  ? `A test on new homes is still running (${BLIND.homes} so far).`
  : BLIND.status === 'pass'
    ? `On ${BLIND.homes} new homes, adding photos cut the typical miss by about ${f0(Math.abs(BLIND.diff))} points${BLIND_FRAGILE.hi > 0 ? ', a gain that doesn’t hold without homes under $100k' : ''}.`
    : BLIND.status === 'fail'
      ? `On ${BLIND.homes} new homes, adding photos did not make estimates closer.`
      : `On ${BLIND.homes} new homes, adding photos made no clear difference.`

function Card({ id, q, mark, answer, checked, keep, tech }: {
  id: string; q: string; mark?: Mark; answer: ReactNode; checked?: ReactNode; keep?: ReactNode; tech: ReactNode[]
}) {
  return (
    <section className="card mt-card" id={`m-${id}`} aria-labelledby={`m-${id}-h`}>
      <header className="mt-card-head"><h2 id={`m-${id}-h`}>{q}</h2>{mark && <MarkTag m={mark} />}</header>
      <div className="mt-answer">{answer}</div>
      {checked && <p className="mt-line"><b>How we checked</b> {checked}</p>}
      {keep && <p className="mt-line"><b>Keep in mind</b> {keep}</p>}
      <details className="mt-tech">
        <summary>Details</summary>
        <ul>{tech.map((t, i) => <li key={i}>{t}</li>)}</ul>
      </details>
    </section>
  )
}

export default function Methods() {
  const { data: index } = useData<Index>('index.json')
  const { data: model } = useData<PriceModel>('philadelphia/model.json')
  const { data: photo } = useData<PhotoEffects>('philadelphia/photo-effects.json')
  const a0 = useData<Areas>('philadelphia/areas.json').data, a1 = useData<Areas>('nyc/areas.json').data, a2 = useData<Areas>('chicago/areas.json').data
  const areas = [a0, a1, a2].every(Boolean) ? [a0!, a1!, a2!].flatMap((x) => x.areas) : null

  // a takeaway links to its card: #/methods?card (the router ignores what follows '?')
  useEffect(() => {
    const go = () => {
      const id = window.location.hash.split('?')[1]
      if (id) setTimeout(() => document.getElementById(`m-${id}`)?.scrollIntoView({ block: 'start' }), 30)
    }
    go()
    window.addEventListener('hashchange', go)
    return () => window.removeEventListener('hashchange', go)
  }, [])

  // ---- published figures, read from the data ----
  const bt = model?.backtest
  const m = (id: string) => bt?.methods.find((x) => x.id === id)
  const nb = m('nearby')?.forecast, as = m('assessor')?.forecast
  const sr = bt?.saleRanges
  const under100 = bt?.byBand.find((b) => b.label === 'Under $100k')?.forecast.nearby
  const pre = model?.currentRecord?.preRenovation
  const rehab = model?.drivers.find((d) => d.name === 'Interior condition')?.levels?.find((l) => l.level === 'Rehabbed')
  // today's fit: shown effect ranges (headlines, plus condition levels the Price drivers page draws) that exclude zero
  const shown = model ? (() => {
    const seen = new Set<string>(); const out: { lo: number | null; hi: number | null }[] = []
    for (const d of model.drivers) {
      if (d.kind === 'fe') continue
      const ls = d.name === 'Interior condition' || d.name === 'Exterior condition' ? d.levels ?? [] : d.headline ? [d.headline] : []
      for (const l of ls) {
        if (l.ref || l.missing || l.level === 'Not recorded' || l.level === 'Rehabbed' || seen.has(d.name + l.level)) continue
        seen.add(d.name + l.level); out.push(l)
      }
    }
    return { n: out.length, clear: out.filter((l) => l.lo != null && l.hi != null && (l.lo > 0 || l.hi < 0)).length }
  })() : null
  const clearPhotos = photo ? photo.effects.filter((e) => e.clear).length : null
  const pe = photo?.error
  const cities = index?.cities ?? []
  const rows = cities.reduce((s, c) => s + c.rows, 0)
  const yoy = areas?.filter((a) => a.medianYoY != null)
  const few = yoy?.filter((a) => a.medianYoYWhy === 'few').length
  const incNow = areas?.filter((a) => a.crimeTrend === 'up' || a.crimeTrend === 'down').length
  const thinZip = areas?.filter((a) => a.rentZipShare != null && a.rentZipShare < 25).length
  const withRent = areas?.filter((a) => a.rentZipShare != null).length
  const fewViolent = areas?.filter((a) => a.violentRate != null && !violentGraded(a)).length
  const rated = areas?.filter((a) => a.violentRate != null).length
  const floors = cities.filter((c) => c.crimeSource).map((c) => `${c.name} ${c.context?.propertyMin ?? '–'}`).join(', ')
  const sf = cities.find((c) => c.priceSource === 'tax roll')   // San Francisco: prices inferred from the tax roll
  // Alameda County: recorded prices from recordedFrom, tax-roll estimates before it, compared where both exist
  const ac = cities.find((c) => c.recordedFrom)
  const pc = ac?.priceCheck
  const acGap = (type: string) => pc?.byYear.filter((y) => y.key[0] === type && y.gap != null).map((y) => `${y.gap! > 0 ? '+' : ''}${y.gap}% (${y.key[1]})`).join(', ') || '–'
  const acHome = (type: string) => pc?.homes[type]
  const acLag = ac ? Math.floor((Date.parse(index!.generatedAt) - Date.parse(ac.latestSale)) / (30.44 * 86400000)) : null
  const acCondos = !ac?.estimatedTypes || ac.estimatedTypes.includes('Condo')
  const fewProperty = areas?.filter((a) => a.propertyRate != null && !propertyGraded(a)).length
  const same5 = areas?.filter((a) => a.repeat5 != null).length
  const attentionMonth = cities.map((c) => c.context?.attentionMonth).find(Boolean)
  const through = cities.length ? cities.map((c) => `${c.name} ${monthLabel(c.through)}`).join(', ') : '–'

  const rehabHeld = sr?.confirmByInterior?.Rehabbed
  const worstInterior = (bt?.byInterior?.find((r) => /^Sealed/.test(r.label))?.nearby as { mdape?: number } | undefined)?.mdape
  const pr = (xs: number[][]) => xs.map(([a, b]) => `${f1(a)}% → ${f1(b)}%`).join(' and ')

  // condos (engine/condos.py): the walk-forward test and today's ratios, both from model.json's condo section
  const cs: CondoSection | undefined = model?.condo
  const wf = cs?.walkForward.years ?? []
  const lo = (k: 'mdape' | 'coverage' | 'held' | 'naive') => (wf.length ? Math.min(...wf.map((y) => y[k])) : null)
  const hi = (k: 'mdape' | 'coverage' | 'held' | 'naive') => (wf.length ? Math.max(...wf.map((y) => y[k])) : null)
  const monthOf = (d: string | undefined) => (d ? monthLabel(d.slice(0, 7)) : '–')

  // the headline takeaways, each tapping through to its card; verdicts as tested
  const SUMMARY: [string, string, Mark][] = [
    ['price', `Estimates: half within ${f0(nb?.mdape)}% of the sale`, 'holds'],
    ['price', `About ${inTen(sr?.confirm.held)} sales inside our range`, 'holds'],
    ['condo', `Condos: half within ${f0(lo('mdape'))}–${f0(hi('mdape'))}% of the sale`, 'holds'],
    ['listing', 'Our estimate didn’t beat the asking price', 'fail'],
    ['photos', BLIND.status === 'preliminary' ? 'Photo test still running' : BLIND.status === 'pass' ? (BLIND_FRAGILE.hi > 0 ? 'Photos: a small gain, mostly on cheap homes' : 'Photos make estimates a little closer') : 'Photos did not clearly help', blindMark],
    ['tier', 'Tiers: chance on medians, a small edge on resales', 'partly'],
    ['oneyear', 'Last year’s rise didn’t predict the next', 'fail'],
    ['records', 'Sale figures rebuilt separately: all matched', 'holds'],
    ['sfroll', `San Francisco prices: ${SF_ROLL.within2[1]}–${SF_ROLL.within2[0]}% within 2% in tests elsewhere`, 'partly'],
    ...(ac ? [['alameda', `${ac.name}: recorded prices from ${monthOf(ac.recordedFrom)}, estimates before`, 'partly'] as [string, string, Mark]] : []),
  ]

  return (
    <div className="methods">
      <div className="page-head"><div><h1>Methods</h1></div></div>

      <section className="mt-intro">
        <p>Each card answers a question a client might ask. Details has the full workings.</p>
        <p className="muted">Last tested {TESTED}. Data through {through}.</p>
      </section>

      <section className="mt-sum" aria-label="Headline results">
        <h2>What the checks found</h2>
        <ul>
          {SUMMARY.map(([id, text, mk]) => (
            <li key={text}><a href={`#/methods?${id}`}><span>{text}</span><MarkTag m={mk} /></a></li>
          ))}
        </ul>
      </section>

      <Card id="price" q="How close are the price estimates?" mark="holds"
        answer={<p>Half our Philadelphia estimates land within {f0(nb?.mdape)}% of the sale price, a bit closer than the city’s assessment. About {inTen(sr?.confirm.held)} sales fell inside our range.</p>}
        checked={<>We hid sales after {bt ? dateLabel(bt.trainThrough) : '–'} from the model, then checked its guesses on {num(bt?.n)} of them.</>}
        keep={<>It can’t see renovations or hidden damage; under $100k it typically misses by {f0(under100?.mdape)}%.</>}
        tech={[
          <>Result: fitted to {bt ? dateLabel(bt.trainThrough) : '–'}; scored on {num(bt?.n)} later sales. Half within {f1(nb?.mdape)}% (city assessment {f1(as?.mdape)}%). Range held for {f1(sr?.confirm.held)}% of {num(sr?.confirm.n)}. Homes under $100k: typical error {f1(under100?.mdape)}%. Homes the city rates sealed, vacant or damaged: error about double ({f1(worstInterior)}%).</>,
          <>Ordinary least squares on ln(sale price). Terms: log floor and lot area, age band, bedrooms, bathrooms, stories, interior and exterior condition, quality grade, building form, home type, garage, central air, basement, fireplace, view; neighborhood ({model?.fit.areas ?? '–'}) and sale-quarter ({model?.fit.quarters ?? '–'}) fixed effects (one constant per group).</>,
          <>Nearby-sales term: typical gap of the {bt?.nearby?.k ?? '–'} nearest sales (at least {bt?.nearby?.min ?? '–'}) within {bt?.nearby?.km ?? '–'} km and {bt?.nearby?.days ?? '–'} days before the sale.</>,
          <>Fit: {num(model?.fit.n)} sales, R² {model?.fit.r2 ?? '–'}; {num(model?.fit.trimmed)} beyond 3 robust SDs trimmed, model refitted once. A missing value gets its own level. Condos are not in this model (see How are condos estimated?).</>,
          <>Leave-out rule: {num(pre?.leftOut)} sales ({f1(pre?.share)}%) whose parcel sold again within 3 years are left out of every fit (see Condition).</>,
          <>Back-test: fit through {bt?.trainThrough ?? '–'}; scored {bt?.testFrom ?? '–'} to {bt?.testTo ?? '–'}: {num(bt?.n)} of {num(bt?.testSales)} sales. Market level carried forward: {bt?.forecastLevel ?? '–'}.</>,
          <>Typical error (MdAPE) = median of |estimate − sale| ÷ sale. Within 10%: {f1(nb?.within10)}% of sales; within 20%: {f1(nb?.within20)}%; median lean {sg(nb?.bias ?? 0)}% (estimates run low until the level catches up).</>,
          <>By estimate band: {bt?.byBand.map((b) => `${b.label} ${f1(b.forecast.nearby?.mdape)}%`).join('; ') ?? '–'}.</>,
          <>Ranges: {sr?.protocol ?? '–'}. Choice cuts {sr?.choiceCuts.join(', ') ?? '–'}: held {f1(sr?.choice.held)}% of {num(sr?.choice.n)}. Confirm cut {sr?.confirmCut ?? '–'}: {f1(sr?.confirm.held)}% of {num(sr?.confirm.n)}. Sale ÷ estimate by band: {sr?.bands.map((b) => `${b.label} ${b.low}–${b.high}`).join('; ') ?? '–'}.</>,
          <>The {f1(sr?.confirm.held)}% leaves out sales over twice the estimate; with them, {f1(LISTING_POWER.confirmAll[0])}% of {num(LISTING_POWER.confirmAll[1])} (audit, {TESTED}).</>,
          'No under / over on a card when: the estimate is under $100k; the area is pooled (under 30 sales); listing and city record differ on beds, size (over 25%) or type; the range held for under 75% of later sales with the home’s interior rating; or asking is over twice the estimate.',
          <>Independent check: tools/exclusion_check.py rebuilds the fit with its own loop and gets {EXCLUSION.errAny}%.</>,
          <>Comparison: Zillow's Zestimate accuracy page, read November 2026: {LISTING_SITE_ERROR.onMarket}% on-market (it sees the asking price), {LISTING_SITE_ERROR.offMarket}% off-market median error. Not verified by us.</>,
          'Code: engine/model.py, engine/listing_cards.py. Audit: tools/driver_stress.py, tools/exclusion_check.py.',
        ]} />

      <Card id="condo" q="How are condos estimated?" mark="holds"
        answer={<p>We take the city’s assessed value for the unit and adjust it by how recent condo sales compared with their own assessed values. High-rises get their own adjustment. Half our condo estimates landed within {f0(lo('mdape'))}–{f0(hi('mdape'))}% of the sale price.</p>}
        checked={<>We chose the settings from earlier years only, then scored the next year, four years in a row. About {inTen(lo('coverage'))} to {inTen(hi('coverage'))} condo sales got an estimate, and about {inTen(((lo('held') ?? 0) + (hi('held') ?? 0)) / 2)} of those sold inside our range.</>}
        keep={<>Condos we would estimate under $200,000 get no estimate: in the $100–200k range our estimates ran about 7–15% low every year. Sales after {monthOf(cs?.walkForward.testedThrough)} are untested: the city’s deed records stopped updating in {monthOf(cs?.walkForward.deedsStopped)}.</>}
        tech={[
          <>Rule: estimate = the unit’s certified market value for the tax year of the estimate date × ratio. Ratio = median of sale price ÷ that same tax year’s certified value, over matched condo sales in the 12 months ending 60 days before the estimate date (deeds are recorded late). Two ratios: buildings of 5+ storeys, and all others; a group with under 30 sales uses the pooled ratio.</>,
          <>Now (as of {cs ? dateLabel(cs.estimateDate) : '–'}, tax year {cs?.taxYear ?? '–'}): 5+ storeys ×{cs?.ratios.high.ratio?.toFixed(3) ?? '–'} ({num(cs?.ratios.high.n)} sales{cs && !cs.ratios.high.own ? ', pooled' : ''}), others ×{cs?.ratios.other.ratio?.toFixed(3) ?? '–'} ({num(cs?.ratios.other.n)}{cs && !cs.ratios.other.own ? ', pooled' : ''}); window {cs ? `${dateLabel(cs.window.from)} – ${dateLabel(cs.window.to)}` : '–'}, {num(cs?.sales)} sales, newest {cs?.newestSale ? dateLabel(cs.newestSale) : '–'} (staleness is timed from the {cs?.clockRank ?? 10}th newest, {cs?.clockSale ? dateLabel(cs.clockSale) : '–'}).</>,
          <>No estimate: the estimate would be under $200,000 (the floor is on our estimate, not the asking price: a condo asking $260k can be one we would estimate under $200k; the card then says “Condo estimate would fall below our tested range”); no certified value for that tax year; the listing gives no unit, or its address and unit do not match exactly one condo unit record (the unit must match in full); the window holds under 30 sales, or its 10th-newest sale is over 9 months old; the latest full year (Aug–Jul) holds under 50 scored sales to set the range; asking over twice the estimate. A listing whose beds or size (over 25%) differ from the unit’s record gets a rough estimate with no range.</>,
          <>Range: 10th–90th percentile of sale ÷ estimate by estimate band ($200–350k, $350–600k, $600k+), from the latest full year (Aug–Jul) of sales scored with the same rule{cs?.ranges ? ` (${dateLabel(cs.ranges.from)} – ${dateLabel(cs.ranges.to)}: ${cs.ranges.bands.map((b) => `${b.label} ${b.low.toFixed(2)}–${b.high.toFixed(2)}${b.pooled ? ' pooled' : ''}`).join('; ')})` : ''}. Sales over twice the estimate left out; a band under 50 sales uses the pooled range.</>,
          <>Walk-forward test ({cs?.walkForward.protocol ?? '–'}): {wf.map((y) => `${y.year}: typical error ${f1(y.mdape)}%, within 20% ${f1(y.within20)}%, range held ${f1(y.held)}%, coverage ${f1(y.coverage)}% (${num(y.n)} of ${num(y.matched)})`).join('; ') || '–'}.</>,
          <>Naive comparison ({cs?.walkForward.naive ?? '–'}): typical error {f1(lo('naive'))}–{f1(hi('naive'))}% on the same sales.</>,
          'Sales used: recorded condo deeds matched to a unit by the parcel number on the deed, else street address + unit, else the house number inside the building’s range of numbers + unit; price $10,000 or more; one property per deed; one row per document; a repeat filing (same unit and price within 90 days) dropped. Sales of every price count in the ratio; only estimates under $200,000 are withheld.',
          <>Why the $200,000 floor: {cs?.walkForward.underFloorBias ?? '–'}; the floor itself was chosen from earlier years only.</>,
          <>Each January the city’s new assessed values replace the old, and the ratio is re-measured against them: the overall level stays the same, but one condo’s estimate can step up or down then ({cs?.walkForward.januaryMoved.share ?? '–'} moved more than {cs?.walkForward.januaryMoved.over ?? '–'}% this year).</>,
          <>Coverage: share of matched condo sales that got an estimate ({f1(lo('coverage'))}–{f1(hi('coverage'))}% across the four years). Sales after {monthOf(cs?.walkForward.testedThrough)} have not been scored: the city’s deed table stopped updating in {monthOf(cs?.walkForward.deedsStopped)}.</>,
          'Code: engine/condos.py, engine/condo_rule.json, engine/listing_cards.py. Check: tools/guard_checks.py 2d recounts the ratios from the stored sales.',
        ]} />

      <Card id="factors" q="Do the price factors hold up?" mark="partly"
        answer={<p>Mostly. {DRIVERS.clearAfterBH} of {DRIVERS.shown} clearly push the price up or down, however we measured. The exact percentages are looser: {DRIVERS.sizeSoft} shifted by more than a third in some re-runs.</p>}
        keep="City-wide patterns, not causes, and not your street."
        tech={[
          <>Result: “sells for Y% more, other things equal”, in Philadelphia: each factor's weight in the regression, with a 95% range. Ranges computed {DRIVERS.rangeWays} ways; refits on parts of the data. {DRIVERS.clearAfterBH} of {DRIVERS.shown} clear all {DRIVERS.rangeWays} ways; directions held, {DRIVERS.sizeSoft} sizes moved by a third.</>,
          <>Effect = (e<sup>b</sup> − 1) × 100 for a category against its reference; for logged size terms, the % for +10%. A range crossing zero reads “not clear”.</>,
          <>Ranges on the site: cluster-robust (CR1) standard errors by neighborhood ({model?.fit.clusters ?? '–'} clusters). Audit alternatives: HC1, CR1 by ZIP and by parcel, a sale bootstrap and a whole-neighborhood bootstrap; cluster errors ran {DRIVERS.clusterRatio[0]}–{DRIVERS.clusterRatio[1]}× HC1.</>,
          <>Correction for many tests: Benjamini–Hochberg at 5% false-discovery rate. Not clear: {DRIVERS.notClear}.</>,
          <>Verdicts: {DRIVERS.solid} solid, {DRIVERS.sizeSoft} direction solid but size soft, {DRIVERS.unreliable} not reliable (detached form; interior “Rehabbed”, see Condition). Example: “new construction” +{DRIVERS.newCheapDear[0]}% in cheaper areas, +{DRIVERS.newCheapDear[1]}% in dearer ones.</>,
          'Refits (sizes moving by over a third count as soft): first and second half of sales; cheaper, middle, dearer neighborhood thirds (by fitted level, not sale price); no trimming; no nearby-sales term; price ≥ $30k; record likely after sale removed; drop-one-factor.',
          <>The audit ran before the leave-out rule, which has its own cost (see Condition). Today's fit: {shown?.clear ?? '–'} of {shown?.n ?? '–'} shown ranges exclude zero (95%, not corrected).</>,
          'Script: tools/driver_stress.py.',
        ]} />

      <Card id="condition" q="What is “Rehabbed” worth?" mark="partly"
        answer={<p>We show a rough +15% to +30%. One exact figure isn’t solid: across the ways we tried of setting aside homes flipped soon after a sale, it ran from +{f0(EXCLUSION.rehabAll[0])}% to +{f0(EXCLUSION.rehabAll[1])}%.</p>}
        keep="The rating is today’s, so it can’t show whether a home was renovated before it sold."
        tech={[
          <>Result: ratings are today's, so sales resold within 3 years (perhaps renovated since) are left out. Many leave-out rules, two placebos, two more time splits. “Rehabbed” {sg(EXCLUSION.rehabNone)}% without the rule, +{f0(EXCLUSION.rehabAll[0])}% to +{f0(EXCLUSION.rehabAll[1])}% with. Most estimates improved; sales later resold got worse. Recent sales: few are caught yet.</>,
          <>Rules tried: resold within 3 years at any price (the engine's; price-blind), “last sale only” (price-blind), price rules (resold for ≥1.25×, 1.5× or 2× the market-adjusted price within 2, 3 or 5 years), an assessment-jump rule. Price-blind rules: +{EXCLUSION.rehabPriceBlind[0]}% to +{EXCLUSION.rehabPriceBlind[1]}%.</>,
          <>Mirror placebo: leave out sales before a big price drop ({EXCLUSION.mirrorLeftOut} sales): “Rehabbed” {sg(EXCLUSION.mirrorRehab)}%, error {EXCLUSION.mirrorErr}%, as with no rule. Price rule on “Average” homes only: {sg(EXCLUSION.averageOnlyRehab)}%.</>,
          <>Why price-blind: dropping sales because a later price was high would be selection on the outcome. Typical error, rehabbed test homes {EXCLUSION.rehabTestBefore}% → {EXCLUSION.rehabTestAfter}%; all test sales: {EXCLUSION.errNone}% → {EXCLUSION.errAny}%; homes with other ratings {EXCLUSION.othersBefore}% → {EXCLUSION.othersAfter}%.</>,
          <>Cost of the rule, two splits no audit had used (fit to 2021, score 2022; fit to 2022, score 2023), typical error before → after: all sales {pr(LEAVEOUT.all)}; sales later resold within 3 years {pr(LEAVEOUT.resold)}; those rated Rehabbed {pr(LEAVEOUT.rehabResold)}. A shell still rated “Rehabbed” is now priced as renovated.</>,
          <>Rehabbed sales the rule catches (earlier sale of a quick resale): {span(LEAVEOUT.caught, '%')} for 2019–24, {LEAVEOUT.caught2025}% for 2025, {LEAVEOUT.caught2026}% for 2026.</>,
          <>8-in-10 range on Rehabbed-rated homes: held {LEAVEOUT.rehabRangeHeld[0]}% and {LEAVEOUT.rehabRangeHeld[1]}% on those splits; {rehabHeld ? `${f1(rehabHeld.held)}% of ${num(rehabHeld.n)}` : '–'} on today's confirm cut. Cards hide under / over when it falls below 75%.</>,
          <>Published fit today: “Rehabbed” {rehab ? `${sg(rehab.pct)}% (${sg(rehab.lo ?? 0)} to ${sg(rehab.hi ?? 0)})` : '–'}; the page shows +15% to +30%, inside the rules' spread.</>,
          'The back-test’s fits only see resales up to their own training end.',
          'Script: tools/exclusion_check.py.',
        ]} />

      <Card id="listing" q="Is a home listed below the estimate a bargain?" mark="fail"
        answer={<p>Our estimate can’t tell you. On {LISTINGS.homes} Philadelphia homes that sold, the asking price alone came within about {f0(LISTINGS.listMiss)}% of the sale, and our estimate added nothing. Cards show only where the asking price sits against our range.</p>}
        keep="It can’t say whether a buyer paid less than a home was worth."
        tech={[
          <>Result: where a Philadelphia asking price sits against its 8-in-10 range, only the position, never a % “discount”. Test: {LISTINGS.homes} sold homes; does our estimate add to the asking price? Asking predicted the sale within {LISTINGS.listMiss}%; our estimate added nothing, though the test could catch a small effect. Asking 10%+ over our estimate: range held only {f0(LISTING_POWER.over10[0])}%.</>,
          <>Sample: {LISTINGS.files} sold-home files; {LISTINGS.priced} priced as on their list date; {LISTINGS.withheld} withheld (asking over twice the estimate); {LISTINGS.homes} scored. Our estimate's typical error on them: {LISTINGS.estMiss}%.</>,
          <>Slope: log(sale ÷ asking) regressed on log(estimate ÷ asking): {LISTINGS.slope}, 95% range {LISTINGS.slopeLo} to {LISTINGS.slopeHi}; 0 = the estimate adds nothing, 1 = the sale lands on the estimate. A true slope of {LISTING_POWER.detect} is found {LISTING_POWER.detectPower}% of the time. Re-run on {LISTING_POWER.rerunN} homes ({LISTING_POWER.rerunNew} new): {LISTING_POWER.rerunSlope} ({LISTING_POWER.rerunLo} to {LISTING_POWER.rerunHi}).</>,
          <>8-in-10 range on these homes: held {LISTING_POWER.rangeHeld}% of {LISTING_POWER.rerunN}; asking within 10% of the estimate {LISTING_POWER.within10[0]}% ({LISTING_POWER.within10[1]}), 10%+ over {LISTING_POWER.over10[0]}% ({LISTING_POWER.over10[1]}), 10%+ under {LISTING_POWER.under10[0]}% ({LISTING_POWER.under10[1]}).</>,
          <>Listed 10%+ under the estimate: {LISTINGS.under10} homes, a problem in photos or ad {LISTINGS.under10Problem}% (others {LISTINGS.othersProblem}%); 20%+ under: {LISTINGS.under20} homes, {LISTINGS.under20Problem}%.</>,
          'New York and Chicago: no tested estimate; cards compare with the area’s $/sq ft or median.',
          'Script: tools/listing_stress.py. Code: engine/listing_cards.py, web/src/components/listingParts.tsx.',
        ]} />

      <Card id="photos" q="Do photos change the price?" mark={blindMark}
        answer={<p>{clearPhotos ?? '–'} of {photo?.effects.length ?? '–'} photo findings held up on homes the model hadn’t seen. {blindPlain()}</p>}
        checked="Claude, an AI model, reads the photos. We set the pass mark before scoring."
        keep="A finding is a link, not a cause."
        tech={[
          <>Result: defects and finishes in listing photos, against sale prices; Claude reads up to {PHOTOS.maxPhotos} photos per home. Fitted on {num(photo?.fitted ?? photo?.homes)} sold homes, checked on {num(photo?.tested)} unseen. {clearPhotos ?? '–'} of {photo?.effects.length ?? '–'} findings clear. Error on unseen homes {f1(pe?.levelled)}% → {f1(pe?.after)}%: about 1–2 points, less without homes under $100k. Cannot tell: what photos don’t show; cause (a fine kitchen comes with other things).</>,
          <>Blind test (mark: {MARK[blindMark]}): rule set {BLIND.registered}: photos must cut the error. {blindLine()}</>,
          <>First fit: homes sold {photo?.salesFrom ?? '–'} to {photo?.salesTo ?? '–'}, sampled evenly across sale-price bands, weighted back to the city's mix. Estimate refitted on {num(PHOTOS.refitSales)} sales without the tagged homes. {PHOTOS.trimmed} homes beyond 3 robust SDs trimmed.</>,
          <>A second pass checks each defect on a crop. Each finding names its photo by a random label; a label or room that does not match, or a crop that does not show the defect, means no finding.</>,
          <>“Re-levelled”: the estimate with its overall level refitted, no photos. Unseen homes, before re-levelling: {f1(pe?.before)}%; one condition score alone {f1(pe?.score)}%. Findings are fitted against sale ÷ estimate. First fit (cross-validation): photo-adjusted minus re-levelled {sg(PHOTOS.levelledDiff)} points ({sg(PHOTOS.levelledDiffLo)} to {sg(PHOTOS.levelledDiffHi)}).</>,
          <>Clear: still clear after Benjamini–Hochberg 5% in the fit on all {num(photo?.homes)} homes, and its 95% range on the {num(photo?.tested)} unseen homes alone excludes zero, pointing the same way (that fit keeps the first {num(photo?.fitted)} homes' smoothing, set before any unseen home was scored). Passing only the first test: “not confirmed on new homes”. Sizes and ranges: the fit on all homes.</>,
          <>Not used in listing estimates. A photo-adjusted estimate (condition-score model fitted on the first {num(PHOTO_EST.fitted)} homes) gave {f1(PHOTO_EST.current)}% → {f1(PHOTO_EST.adjusted)}% on {num(PHOTO_EST.homes)} unseen homes ({sg(PHOTO_EST.diff)} points, {sg(PHOTO_EST.lo)} to {sg(PHOTO_EST.hi)}), but most of the gain came from re-levelling cheap homes, and the pass does not hold without homes under $100k. Held back until tested on fresh homes.</>,
          <>{PHOTOS.folds}-fold cross-validation (fit on 9 parts, score the 10th). Ridge regression (coefficients shrunk toward zero), penalty by inner cross-validation; {num(PHOTOS.bootstrap)} bootstrap draws; Benjamini–Hochberg 5%. Clear before correction: {PHOTOS.clearBeforeBH} ({PHOTOS.chanceExpected} expected by chance alone).</>,
          <>Ceiling, not usable: the asking price itself misses by {PHOTOS.listCeiling}%.</>,
          <>Blind test: fitting homes frozen at the first {num(photo?.fitted ?? photo?.homes)}; measure: median absolute % error, photo-adjusted minus re-levelled on the same homes, 1,000 stratified bootstrap draws. Fail if the range lies above zero, or the point is ≥ 0 with 300+ homes; under 100 homes = preliminary. No sample size was set in advance; two looks (52, then {num(BLIND.homes)} homes). Replication: {BLIND.replicated}.</>,
          <>Fragility: without the {BLIND_FRAGILE.under100k} homes under $100k, {sg(BLIND_FRAGILE.diff)} points ({sg(BLIND_FRAGILE.lo)} to {sg(BLIND_FRAGILE.hi)}); without the worst 5%, {sg(BLIND_FRAGILE.trim5[0])} ({sg(BLIND_FRAGILE.trim5[1])} to {sg(BLIND_FRAGILE.trim5[2])}). Both ranges cross zero.</>,
          'Code: engine/listing_analysis.py, engine/photo_condition.py. Script: tools/photo_effects.py (fit, blind test, --followup).',
        ]} />

      <Card id="tier" q="What does an S‑tier area mean?" mark="partly"
        answer={<p>A rank within its city on 5-year price change, homes sold and rent against price. S is the top tenth; grades A–E are fifths.</p>}
        checked={<>Looking back, top tiers did no better than chance on median prices. On homes sold twice, they rose more than C and D areas about {inTen(TIER.same)} times.</>}
        keep="It describes today, not a forecast."
        tech={[
          <>Result: past tiers against each area's next 12 months, {TIER.cityYears} city-years. Medians: no better than chance (S/A beat C/D in {f0(TIER.allShare)}% of pairings, {f0(TIER.allRange[0])}–{f0(TIER.allRange[1])}%). Same homes resold: S/A grew about {f0(TIER.sameGap)} points a year more ({f0(TIER.same)}%, {f0(TIER.sameRange[0])}–{f0(TIER.sameRange[1])}%), a modest edge. Not for comparisons across cities.</>,
          'Percentile: mid-rank, (average rank − 0.5) ÷ n × 100. Blend: geometric mean of the percentiles (at least half needed; a missing one counts as 50 and bars S). Homes sold: 3/4 recorded sales, 1/4 current listings. Tiers: S top 10%, A 20%, B 30%, C 25%, D the rest. Grades: A ≥ 80, B ≥ 60, C ≥ 40, D ≥ 20, else E; a change grade below weight 0.7 is drawn hollow; an incident grade only where the area is small and had few incidents: under its set count (violent 50; property set per city) both in its own count and in residents × the city rate.',
          'Where an area has few sales, its 5-year change score is pulled toward the city middle in proportion to how unsure it is (shrinkage).',
          'Incidents are shown beside the tier, not in it. Find areas: the same blend with your weights, so a weak result on a heavily weighted factor pulls hard; “must” hides grades D and E on that factor.',
          'Cut-offs: Dec 2021, Dec 2022 (choice); Dec 2023, Dec 2024 (confirmation, never used to choose); plus the latest month. Philadelphia, New York, Chicago.',
          <>Pairing share: of all (S or A, C or D) area pairs, the share where the first rose more; chance gives 50%. Ranges: 95%, resampling whole areas. Median outcome: confirmation {f1(TIER.confirmShare)}% ({span(TIER.confirmRange)}), all {TIER.cityYears} city-years {f1(TIER.allShare)}% ({span(TIER.allRange)}), gap {sg(TIER.allGap)} points a year ({sg(TIER.allGapRange[0])} to {sg(TIER.allGapRange[1])}). The test caught a true gap of {TIER.power[0]} points a year {TIER.power[1]}% of the time. S beat D in {TIER.sBeatsD} of {TIER.cityYears} city-years. Old five-part tier with incidents: {f1(TIER.withIncidents)}%.</>,
          <>Same-home outcome (repeat sales), {TIER.sameCells} city-years: {f1(TIER.same)}% ({span(TIER.sameRange)}), gap {sg(TIER.sameGap)} points a year ({sg(TIER.sameGapRange[0])} to {sg(TIER.sameGapRange[1])}); confirmation only {f1(TIER.sameConfirm)}% ({span(TIER.sameConfirmRange)}); over 24 months {sg(TIER.same24Gap)} ({sg(TIER.same24GapRange[0])} to {sg(TIER.same24GapRange[1])}). Covers only areas with enough resales, and may include renovation gains.</>,
          '1-year change taken out: it did not predict the next year’s.',
          <>Incidents taken out: they set most of the order; removing them moved {num(CONTEXT.tierMovedWithoutIncidents)} of {CONTEXT.tierAreas} areas to another tier. Shown beside the tier instead.</>,
          'Look-ahead: rents and incident rates exist only as of today, so past tiers use today’s.',
          'Script: tools/area_stress.py (re-run for the three-part tier the same day); re-checked by an independent audit. Code: web/src/lib/grades.ts.',
        ]} />

      <Card id="grey" q="Why are some grades hollow?"
        answer={<p>A hollow grade is a rough one: few sales, or a small area with few incidents, so its grade is kept away from the extremes.</p>}
        tech={[
          <>Every figure is graded. A change’s percentile is pulled toward the city middle by its weight, 50 + weight × (percentile − 50); incident rates are already shrunk toward the city rate. The same values feed the tier and Find areas.</>,
          <>5-year change: shown from {GROWTH5.minSales}+ sales in both years with its 8-in-10 range; 1-year change from 20+. Each grade hollow below weight {SCORECARD.growthSure} (the weight falls as the range widens; grades.ts GROWTH_SURE). Both weights: the real spread between areas from random half-samples of each area’s sales (200 seeded splits); each area’s noise from 1,000 seeded resamples.</>,
          <>Violent grade hollow only where the area is small and had under 50 incidents: {num(fewViolent)} of {num(rated)} areas.</>,
          'N/A in a figure’s place: too few sales, residents or incidents to work it out (also 0 incidents in a year). Grey rent: the area holds a small share of its ZIP’s sales.',
          <>Rent: areas holding under a quarter of their ZIPs' sales are shown muted ({num(thinZip)} of {num(withRent)}). Yield is flagged and not graded where over 20% of sales are under $50k.</>,
        ]} />

      <Card id="oneyear" q="Does a rise last year predict next year?" mark="fail"
        answer={<p>No. None of the {GROWTH.signals} signs we tested predicted a rising area would keep rising.</p>}
        checked="We fixed the signs and pass mark first, then tested four past years in three cities."
        keep="Most of the difference between areas’ one-year moves is chance (in Chicago, all of it)."
        tech={[
          <>Result: an area's 12-month change in median price, with one line on why; split into like-for-like and mix (which homes sold); “too few sales to tell” when the range includes zero. Pre-registered: {GROWTH.signals} signals, on whether risers kept rising. {GROWTH.passed} of {GROWTH.tests} tests passed; a finer check, sensitive to about 2–3 points, found nothing. Chance is about two-thirds of the spread in small-area moves (all of it in Chicago).</>,
          'Like-for-like price: log price minus the citywide median of the same type, size fifth, age band and (Philadelphia) bedroom band; cells under 10 sales fall back to type × age, then type. 20+ sales each year. Mix part ≥ 60%: “mostly different homes selling”.',
          <>Latest 12 complete months vs the 12 before. Range: 95%, from 1,000 seeded resamples of each year’s sales. Today {num(few)} of {num(yoy?.length)} read “too few sales to tell”.</>,
          <>Noise share (sampling noise over the spread of areas’ 1-year changes, split-half, 20+ sales each year), today: Philadelphia {TIER.noiseShare.philadelphia}%, New York {TIER.noiseShare.nyc}%, Chicago {TIER.noiseShare.chicago}%; across cut-offs {span(TIER.noiseShareCuts.philadelphia, '%')}, {span(TIER.noiseShareCuts.nyc, '%')}, {span(TIER.noiseShareCuts.chicago, '%')}.</>,
          'Question: did top-third risers keep rising? Signals: like-for-like rise, breadth, volume, rise two years running, spillover from neighbours, rent support, quick resales, new-build wave; plus one combined rule. Test unit: city × cut-off; choice Dec 2021, Dec 2022; confirmation Dec 2023, Dec 2024. Outcomes: next 12 months’ change in median and like-for-like, against the city, within cheap and dear areas.',
          <>Pass: registered sign, |z| ≥ {GROWTH.z} (Bonferroni over {GROWTH.tests} tests), same sign in 2 of 3 cities and on the choice years. Suggestive (z ≥ 1.645): {GROWTH.suggestive}. With planted effects, the pass rule caught one 8 times in 10 only at {span(GROWTH.passDetect)} points (log × 100) or more; some tests not even at {GROWTH.passDetect[1]}.</>,
          <>Finer check: each signal as a number, all areas, outcome measured on separate sales (split-half); 8 in 10 at {span(GROWTH.finerPerSD)} points per standard deviation of the signal. No pass; largest z {GROWTH.finerMaxZ}.</>,
          <>{GROWTH.contradicted} tests read “contradicted” (opposite to the registered sign). They share sales between the past and next change; on separate sales the same signals gave z {sg(GROWTH.splitZ[0])} to {sg(GROWTH.splitZ[1])}, no reversal.</>,
          <>Pre-registration hash (sha256) begins {GROWTH.sha}. Script: tools/growth_why.py. Code: engine/price_why.py.</>,
        ]} />

      <Card id="fiveyear" q="How solid is the 5‑year price change?" mark="partly"
        answer={<p>An area’s middle sale price now against five years ago. Where enough homes sold twice, a same-home figure sits beside it; the two order areas alike but differ by {span(TIER.mix5Gap.map(Math.round))} points on average.</p>}
        keep="The middle price moves with which homes sold; it isn’t what one home gained."
        tech={[
          <>Result: an area's median price, latest 12 months vs five years earlier. Median change everywhere; a same-home figure beside it where 100+ homes sold twice ({num(same5)} areas). The two compared where both exist: rank alike ({span(TIER.mix5Corr)}) but differ by {span(TIER.mix5Gap.map(Math.round))} points on average.</>,
          `Median change from ${GROWTH5.minSales}+ sales in both years, with its 8-in-10 range. Grade hollow where its sales are too few to rely on.`,
          `Same-home index: Bailey–Muth–Nourse repeat-sales regression on 12-month periods; pairs a year or more apart; co-ops, multi-unit parcels and changes beyond about 40% a year left out; 100+ pairs, 25 sales at each end.`,
          <>Rank correlation: 1 = same order, 0 = unrelated. Gap over 10 points in {span(TIER.mix5GapOver10, '%')} of areas.</>,
          'Code: engine/analytics.py, engine/stats.py. Audit: tools/area_stress.py (“mix”).',
        ]} />

      <Card id="rent" q="Are rents for this home?" mark="partly"
        answer={<p>No, they’re typical for the ZIP code. Yield is a year’s rent over the typical price, before fees, taxes and repairs.</p>}
        checked="Listed rents and tenants’ own figures put areas in a similar order, more loosely in New York."
        tech={[
          <>Result: gross yield, a year's typical rent over the typical price (sales $50k+). Asking rents and rents tenants report, averaged where they agree. Both sources and a federal rent compared by area. Rank alike: {CONTEXT.rentRank.philadelphia} Philadelphia, {CONTEXT.rentRank.chicago} Chicago, {CONTEXT.rentRank.nyc} New York; federal {span(CONTEXT.hudRank)}.</>,
          'Asking (ZIP index): Zillow Observed Rent Index by ZIP, weighted by where the area’s sales are; in San Francisco and Alameda County a ZIP needs 12 months of index history first (a new series is a handful of listings), else the tenant figure stands alone. Tenant (Census): American Community Survey 5-year median gross rent (B25064) by tract, weighted by renter homes, brought to today by the asking-rent change.',
          'A tenant figure is dropped when its margin of error exceeds 25%, fewer than 300 renter homes or 60% coverage stand behind it, or a quarter of the weight is in top-coded tracts. Sources over 25% apart: shown as a range, never averaged.',
          <>Areas with over 20% of sales under $50k: yield flagged and not graded. Areas holding under a quarter of their ZIPs' sales: rent shown muted ({num(thinZip)} of {num(withRent)}).</>,
          'Federal: HUD Small Area Fair Market Rents (40th percentile of recent movers), a cross-check only; New York has a metro-wide figure. Net yield: half the gross (the “50% rule”); mortgage costs not included.',
          'Code: engine/rents.py, engine/analytics.py. Audit: tools/context_stress.py.',
        ]} />

      <Card id="incidents" q="What do the incident figures count?" mark="holds"
        answer={<p>Police-recorded incidents over 12 months, per 1,000 residents. {Math.round(CONTEXT.violentSameNextYear[0] / 10)} to {inTen(CONTEXT.violentSameNextYear[1])} areas kept their violent grade the next year.</p>}
        keep="Only what gets reported; a change within a normal year’s swing is muted."
        tech={[
          <>Result: the 1-year change is always shown (N/A under 10 incidents a year), muted unless beyond the city's change and an ordinary swing; a violent grade is hollow only where the area is small and had under 50 incidents. Areas regraded on earlier years; swing set on earlier years only. Same violent grade next year in {span(CONTEXT.violentSameNextYear, '%')} of areas. Changes marked (not muted): {CONTEXT.changesBefore} before the swing rule, {num(incNow)} today. Moderate changes: a typical area must rise about {SWING.philadelphia[2]}% (Philadelphia), {SWING.nyc[2]}% (New York), {SWING.chicago[2]}% (Chicago) to show reliably. No comparisons across cities. No demographic data is used.</>,
          'Residents: 2020 Census. Small areas’ rates are pulled toward the city rate: global empirical Bayes (Marshall 1991); raw rate and count kept beside it.',
          <>Swing rule: |ln(now ÷ before) − ln(city now ÷ city before)| &gt; 1.96 × √(1/now + 1/before + swing²), 10+ incidents each side; 1.96 shows about 1 area in 20 with no real change. Swing (the usual yearly move beyond chance and the city, the same for small and large areas): {span(CONTEXT.swing, '%')} by city, median-based, set on the three earlier year pairs, never re-tuned. The shown figure is the area’s own change, with the city’s beside it. Before the rule {CONTEXT.changesBefore} areas showed a change; {CONTEXT.beyondSwing} were beyond an ordinary swing in the audit.</>,
          <>Smallest true rise beyond the city’s shown half / 8 in 10 of the time, at the median area count: Philadelphia ({num(SWING.philadelphia[0])} a year) {SWING.philadelphia[1]}% / {SWING.philadelphia[2]}%; New York ({num(SWING.nyc[0])}) {SWING.nyc[1]}% / {SWING.nyc[2]}%; Chicago ({num(SWING.chicago[0])}) {SWING.chicago[1]}% / {SWING.chicago[2]}%; an area with 100 incidents {SWING.at100[0]}–{SWING.at100[1]}% / {SWING.at100[2]}–{SWING.at100[3]}% (replaced rule, a mean-type swing on the raw change: {SWING.old.philadelphia[0]}% / {SWING.old.philadelphia[1]}%, {SWING.old.nyc[0]}% / {SWING.old.nyc[1]}%, {SWING.old.chicago[0]}% / {SWING.old.chicago[1]}%; {SWING.old.at100[0]}–{SWING.old.at100[1]}% / {SWING.old.at100[2]}–{SWING.old.at100[3]}%). Shown with no real change: about {SWING.falseShow}% if the noise model fits; replaying similar areas’ real moves, up to {span(SWING.falseShowUpper100, '%')} at 100 incidents. Shown changes keeping their sign a year on: {SWING.kept[0]}% (replaced rule {SWING.kept[1]}%).</>,
          <>Violent grade hollow only where the area is small and had under 50 incidents: {num(fewViolent)} of {num(rated)} areas.</>,
          'Property incidents (burglary, theft, vehicle theft, arson) are counted where they happen and divided by residents, so busy shopping and business districts rate high. Weightable, never in the tier. Cities classify offences differently. New York’s change ends three months early (late reports).',
          'Dividing by residents plus workers was tested and dropped: it made office districts rank lowest.',
          <>Set counts for a filled letter: property {floors}; violent 50. A grade is hollow only where the area is small and had few incidents: both its own count and residents × the city rate fall short of the set count. Its letter could be a step or two off, so it is drawn hollow, a rough grade kept away from the extremes: property {num(fewProperty)} of {num(rated)} areas. A large area with few incidents, or a small one with many, keeps a filled letter.</>,
          'San Francisco: each incident counted once (one per incident number, under its most serious offence on the first report, or on a later supplement where only that names a counted offence). The open file holds published reports only: SFPD withholds confidential ones (most homicides and rapes, domestic-violence assaults), so its violent count runs about 15% under the state’s; the violent figure says so wherever it shows.',
          'Alameda County: property incidents for Oakland and Berkeley only; their open data match the state’s counts within about 10%. Oakland’s violent counts come to about two thirds of the state’s, so no violent figures are shown. The Sheriff’s file lists arrests, not reports. Other towns publish none: their areas show “No open data” and are ranked without incidents.',
          'Incidents are placed by where they happened, counted on a grid of about 100 m in Philadelphia, San Francisco and Alameda County and 500 m in New York and Chicago. In Alameda County residents and incidents count in the ZIP code outline (Census) they fall in, within their own town. An area with 0 incidents in a year shows N/A, not a rate.',
          'Scripts: tools/context_stress.py, tools/incident_swing.py. Code: engine/context.py, engine/stats.py.',
        ]} />

      <Card id="feed" q="How complete are the listing counts?" mark="partly"
        answer={<p>Area counts split ZIP-code totals by each area’s share of sales, and add back up to {span(CONTEXT.listingSum.map(Math.round), '%')} of each city. The new-listings feed is a sample, {span(CONTEXT.feedShare.map(Math.round), '%')} of homes for sale.</p>}
        keep="One area’s count is an estimate."
        tech={[
          <>Result: homes for sale and price cuts by area, and a feed of new listings. ZIP totals from a public index, shared out by each area's share of sales. Area estimates summed back to city totals: {span(CONTEXT.listingSum, '%')}. The feed holds {span(CONTEXT.feedShare, '%')} of homes for sale.</>,
          'Also new listings by area. Index: Zillow Research for-sale listings by ZIP (inventory, new listings, median list price, share with a price cut). Asking-side figures are never added to recorded sales.',
          <>Area estimates rank areas like sales ({span(CONTEXT.listingRank)}).</>,
          'Feed: listings our reader collected, compared with the index totals; homes kept 180 days from list date; one not seen for 14 days is marked possibly off the market.',
          'Audit: tools/context_stress.py. Code: engine/listing_cards.py.',
        ]} />

      <Card id="buyers" q="What is buyer competition?"
        answer={<p>How many people view each listing, compared across the city. High: the top third of areas. Low: the bottom third.</p>}
        keep="Since 2020, high-attention ZIP codes have tended to rise a few points more a year. That is a record of the past, not a forecast, so it isn’t graded or weighted."
        tech={[
          'Measured by ZIP code, so neighbouring areas can share a value. An area’s figure is its ZIPs’ figures weighted by where its sales are; none where under 60% of its sales lie in ZIPs with one.',
          <>Source: <a href="https://www.realtor.com/research/data/" target="_blank" rel="noreferrer">Realtor.com® Economic Research</a>, listing page views per property by ZIP against the US, 3-month average, updated monthly{attentionMonth ? <> (latest {monthLabel(attentionMonth)})</> : null}.</>,
          <>Tested before use, {BUYERS.from}–{BUYERS.to}: ZIPs in the city’s top fifth rose {BUYERS.gap} points more over the next 12 months than the bottom fifth ({span(BUYERS.gapRange)}), {BUYERS.beyondMomentum} beyond recent price momentum. Never in the tier or a Find areas weight.</>,
          'Code: engine/context.py, engine/analytics.py. Scripts: tools/ba_test.py, tools/baa_audit.py. Forward test: tools/scorecard.py.',
        ]} />

      <Card id="records" q="Where do sale prices and counts come from?" mark="holds"
        answer={<p>Public sale records, {num(rows)} sales. A separate script rebuilt all {TIER.rebuilt} areas’ figures and every one matched.</p>}
        keep="Records arrive late, so the last few weeks are thin."
        tech={[
          <>Result: median prices, sales counts and dates from recorded sales. Kept: a valid date, $10,000+, residential, one property. {TIER.rebuilt} of {TIER.rebuilt} areas matched exactly; {num(rows)} sales.</>,
          'Median range: distribution-free 95% interval from order statistics. An area is listed with 12+ sales in 12 months; a change needs 20+ in each year; a monthly or quarterly median needs 5+.',
          'A recent month is used once it holds 90% of the same month a year earlier. Sold prices: “selling more / less” shows only when the change in the number sold is beyond chance.',
          'Every rejected record is counted by reason on the Data Engine page.',
          `Old data: where a city’s newest complete month is over ${RELATIVE_MAX_MONTHS} months old, periods are named (“2024”, “2019 to 2024”) instead of “last 12 months”; over ${RANK_MAX_MONTHS} months, Find areas compares areas for those years and gives no tiers or scores.`,
          'Code: engine/analytics.py, engine/stats.py. Audit: tools/area_stress.py.',
        ]} />

      <Card id="sfroll" q="Where do San Francisco prices come from?" mark="partly"
        answer={<p>San Francisco doesn’t publish sale prices. In California a home’s tax value is reset to its price when it sells, and otherwise rises by a set amount each year (at most 2%). So a home whose value jumped, with a sale recorded that year, sold, and its new value is close to the price.</p>}
        checked={<>Tested in two neighbouring counties that publish real prices: about {SF_ROLL.within2[0]}% and {SF_ROLL.within2[1]}% came within 2% when the sale date was known. Yearly citywide medians land within about {SF_ROLL.benchmark}% of published market reports. Not checkable home by home in San Francisco.</>}
        keep={<>{sf ? <RollNote city={sf} /> : null} One home can be off by several percent, and some sales are missed. Counts are sales seen in tax records, so we show no sales change or pace. {sf?.provisionalYear ? <>{sf.provisionalYear} is provisional until next year’s roll.</> : null}</>}
        tech={[
          <>Roll year Y holds values on 1 January Y. A home sold in Y−1 if its value (land + buildings) moved from roll Y−1 by something other than that year’s uniform increase (beyond ±{SF_ROLL.tolerance}%), and its recorded sale date falls in Y−1. Without the date check, {SF_ROLL.notSales[0]}–{SF_ROLL.notSales[1]}% of value changes in the test were not sales (temporary cuts and their reversal, new buildings).</>,
          'Price = value on roll Y, less one year’s increase for a January–June sale (it has been applied once by 1 January); as it stands for July–December. Each year’s increase is read from the data: the most common ratio between the two rolls.',
          <>Late sales: some sales of Y−1 reach roll Y+1 instead (the value, or the date and the value, a roll late; {SF_ROLL.lateMin} to {SF_ROLL.lateMax} a year in 2019–2023). They are kept and flagged; price = roll Y+1 value less roll Y+1’s increase, and roll Y’s too for a January–June sale. A sale already found on roll Y is not counted again. So the newest year is provisional, and its multi-family medians and neighborhood counts are held back.</>,
          'Part-ownership is kept: the roll’s ownership share says how the parcel is held, not what share changed hands, and those homes sold at the same price per square foot as the rest.',
          'Left out: a home sold twice in the year; a sale date later than the roll (the 2024 roll was refreshed after it closed, so those dates are not used for that year); parcels new on the roll (new buildings and new condos); price-restricted (BMR) homes, co-ops, shared-ownership (TIC) buildings, buildings of 5+ units, and non-homes.',
          <>In the test counties prices appeared {SF_ROLL.testLagMonths[0]} to {SF_ROLL.testLagMonths[1]} months after the sale; San Francisco’s rolls reach the city’s open-data site about 18 months after 1 January.</>,
          <>Sold, price pending: the Assessor posts each new roll on sf.gov months before the open-data site has it. A home with a sale dated since {sf?.newerRoll ? monthOf(sf.newerRoll.pendingSince.slice(0, 7)) : 'the last roll'} whose value is still last year’s plus the yearly increase is counted, with no price. Dates after the roll’s own 1 January are refreshed later, so they count only with the old value. The few sales already given a new value are listed one by one as provisional, never in a median, trend or tier: they lean to January–February sales and dearer homes, so they are not a fair sample.</>,
          'Neighborhoods: the city’s 41 analysis neighborhoods, as named on each roll row.',
          'Code: engine/sources/san_francisco.py. Tests: engine/tests/test_san_francisco.py, engine/tests/test_sf_outputs.py.',
        ]} />

      {ac && pc && <Card id="alameda" q={`Where do ${ac.name} prices come from?`} mark="partly"
        answer={<p>From {monthOf(ac.recordedFrom)} on: the county’s recorded sale prices. Before that: estimated from the yearly tax roll, the same way as San Francisco, and marked ≈.{acCondos ? '' : ` The condo price line starts in ${monthOf(ac.recordedFrom)}: condo estimates ran too low.`}</p>}
        checked={<>Where both exist ({monthOf(pc.from)} to {monthOf(pc.to)}), an estimate that matched a real sale was within 2% of it {acHome('Single family')?.within2 ?? '–'}% of the time for houses and {acHome('Condo')?.within2 ?? '–'}% for condos. Yearly median of the estimates against recorded prices: houses {acGap('Single family')}; condos {acGap('Condo')}; 2–4 units {acGap('Multi-family')}.</>}
        keep={<>About {acHome('Single family')?.matchedPct != null ? Math.round(100 - acHome('Single family')!.matchedPct!) : '–'}% of house estimates and {acHome('Condo')?.matchedPct != null ? Math.round(100 - acHome('Condo')!.matchedPct!) : '–'}% of condo estimates are not sales (mostly inheritances), so older medians run a little low (all homes {acGap('All homes')}). Growth that spans {monthOf(ac.recordedFrom)} is measured on tax-roll estimates at both ends, so the two methods are never mixed. The county publishes sales {acLag ?? '–'} months late; the newest months still fill in. No floor area, beds or baths are published, so no price per sq ft.</>}
        tech={[
          'Recorded: the Assessor’s ownership transfer list (a rolling two years). One row per document and parcel; a sale is a transfer with a price (from the transfer tax) on one parcel. Sales that roll out of the list stay in our store; one the county withdraws while it is still in the list’s window is removed.',
          'Estimated: roll year Y holds values on 1 January Y. A home sold in Y−1 if its value (land + buildings) moved from roll Y−1 by something other than that year’s uniform increase (beyond ±0.2%), and the roll’s latest document is dated in Y−1 and covers no other parcel. Price = roll Y value, less one year’s increase for a January–June sale.',
          'Recorded prices replace estimates from the list’s first day; an estimate of the same home and month as a recorded sale is dropped.',
          <>Growth and other changes: both periods before {monthOf(ac.recordedFrom)}, or both from it, use the prices shown for them. A change that spans it (5-year growth, a 1-year change from a year that straddles it, a home bought before and resold after) compares tax-roll estimates at both ends; the estimates of later sales stay in our store for this and are never shown or counted as sales. Where no estimate exists yet at the later end, the change is not shown. By area, estimates ran from 13% below to 3% above recorded prices, lower in dearer areas, so no single correction would do. No change in the number of sales is shown across {monthOf(ac.recordedFrom)}: estimated counts include revaluations that were not sales.</>,
          'Known limit: since a 2021 law (Proposition 19) more inheritances trigger a new value, so recent years’ estimates may include more non-sales than 2019–20’s. Not yet measured.',
          'Each roll is a snapshot taken a few months after its 1 January date, so a small share of estimated sales carry the wrong month.',
          'Houses include townhouses and half-duplexes on their own lot, as in our other cities. Reports on detached houses alone run higher: without them the 2025 house median is about 4% higher.',
          ...(ac.listAsOf ? [`The newest sales are the county’s list as of ${monthOf(ac.listAsOf)}: a snapshot, so later sales are not on it yet.`] : []),
          'Areas: ZIP codes, named without the ZIP (shown beside the name). Where the city publishes neighborhood outlines (Oakland, Berkeley, Fremont, Hayward, San Leandro): the main neighborhood(s) by share of homes’ land, else the two largest not already used (no name used twice). Elsewhere: the town, or North/South-style if the town has several. A ZIP shared by two towns is split.',
          'Left out: co-ops, buildings of 5+ units, live/work and mixed-use units, vacant land, special assessor categories, and documents covering several parcels.',
          'Code: engine/sources/alameda.py. Tests: engine/tests/test_alameda.py. Every figure here is recomputed from the stored sales on each build (index.json priceCheck).',
        ]} />}

      <section className="card mt-card" id="m-live" aria-labelledby="m-live-h">
        <header className="mt-card-head"><h2 id="m-live-h">Is this being tested going forward?</h2><MarkTag m={SCORECARD.status} /></header>
        <div className="mt-answer"><p>Yes. On {SCORECARD.frozen} we froze today’s estimates, ranges and tiers. From {SCORECARD.firstResults} we grade them on sales that hadn’t happened yet, and publish the result either way.</p></div>
        <details className="mt-tech">
          <summary>Details</summary>
          <ul>
            <li>Why: every test above used past sales, and the methods were revised on them. This one grades today's figures on sales that had not happened yet.</li>
            <li>Frozen: {SCORECARD.listings} Philadelphia listing estimates shown against the asking price, and the tiers and 5-year changes of {SCORECARD.areas} areas. Graded 6 and 12 months on; a run in the first {SCORECARD.finalLagDays} days after is a first read (deeds lag), then final.</li>
            <li>1. Ranges: of those listings that sell, do about 8 in 10 sell inside their range? Holds if the 95% interval includes 80%; {SCORECARD.minSold}+ sales needed.</li>
            <li>2. Accuracy: typical miss against the stated {SCORECARD.statedError}%, beside the asking price's miss as the benchmark.</li>
            <li>3. Below the estimate is not a bargain: the asking-to-estimate gap should not predict the sale against asking (slope range includes 0, upper end under {SCORECARD.slopeBar}).</li>
            <li>4. Tiers: over 12 months do S/A areas beat C/D areas on same homes resold? Past tests: about {SCORECARD.tierExpected}% of pairings. At or below 50% counts against the tier. Medians: expected a coin flip.</li>
            <li>5. Ungraded (N/A) 5-year changes (weight under {SCORECARD.growthSure}): do they move more than graded ones when measured again a year later?</li>
            <li>No early looks are saved. Snapshot sha256 begins {SCORECARD.snapshotSha}; rule {SCORECARD.ruleSha}. Script: tools/scorecard.py.</li>
          </ul>
          <dl className="mt-gloss">
            <div><dt>Terms used in Details</dt></div>
            {GLOSSARY.map(([t, d]) => <div key={t}><dt>{t}</dt><dd>{d}</dd></div>)}
          </dl>
        </details>
      </section>

      <section className="card mt-ask">
        <p>Details name the script behind each figure. Questions: <a href={`mailto:${site.email}`}>{site.email}</a></p>
      </section>
    </div>
  )
}

const GLOSSARY: [string, string][] = [
  ['Out-of-sample', 'Tested on sales or years the method never saw while being fitted.'],
  ['Median', 'The middle value: half are above, half below.'],
  ['Typical error', 'Median miss of estimate against sale price, in %.'],
  ['8-in-10 range', 'The span that held 8 in 10 similar sales.'],
  ['Regression', 'A formula fitted to many sales that weighs each factor at once.'],
  ['Like-for-like', 'Prices compared against similar homes, so a change of mix does not count.'],
  ['Same-home change', 'Price change of homes that sold twice.'],
  ['Percentile', 'Rank within the city, 0 to 100.'],
  ['Rank correlation', 'How alike two orderings are: 1 the same, 0 unrelated.'],
  ['Pre-registered', 'The question and pass rule written down before the outcome was looked at.'],
  ['Resampling', 'Re-running on many random redraws of the data to see how much a figure moves.'],
  ['Correction for many tests', 'Stricter bar when many effects are tested, so chance hits are not counted.'],
  ['Selection on the outcome', 'Choosing sales by their price, which biases what the price shows.'],
  ['95% range', 'Where the true value likely lies; crossing zero means “not clear”.'],
]
