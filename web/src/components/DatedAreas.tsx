import { useCallback, useMemo, useState } from 'react'
import { Area, Areas, City, Grid, useData } from '../lib/data'
import { cssVar, Theme } from '../lib/hooks'
import { num, pct, usd, usdCompact } from '../lib/format'
import { periods } from '../lib/period'
import { yieldHead, yieldOn } from '../lib/rent'
import { classOf, quintiles, SCALE } from './MapView'
import SectionMap, { escapeHtml, SectionFill } from './SectionMap'
import { NAVal, revealOnPhone, Segmented, SortHead, SortHeadTip, TableDialog } from './bits'
import { InfoTip } from './InfoTip'
import { areaStandings, BUYER_LABEL, BUYER_TIP, buyerLevel, gradeHollow, gradeOf, gradeStyle, gradeTip, Graded, hollowStyle, hollowTip, incidentsWord,
  noIncidentData, NO_OPEN_DATA, PROPERTY_DEF, propertyHead, Ramp, useRamp, whyThin } from '../lib/grades'

/** Find areas where the newest prices are too old to rank areas for a buyer (lib/period.ts noRanking; San Francisco):
 *  a comparison on today's figures (incidents, rent, buyer competition, homes for sale), with the old prices and growth
  *  beside them as history. No goals, weights, scores or fifths; every history figure names its years. */
type Measure = 'violentRate' | 'propertyRate' | 'rent' | 'active' | 'median12' | 'medianYoY' | 'change5y' | 'yield'
type Key = Measure | 'name' | 'buyers'

const BUYER_ORDER: Record<string, number> = { low: 1, typical: 2, high: 3 }
const valueOf = (a: Area, k: Exclude<Key, 'name'>): number | null =>
  k === 'active' ? a.listings?.active ?? null : k === 'buyers' ? (a.buyerCompetition ? BUYER_ORDER[a.buyerCompetition] ?? null : null)
    : k === 'violentRate' || k === 'propertyRate' ? (noIncidentData(a) ? null : a[k]) : a[k]
const RAMP: Record<Measure, string> = {
  violentRate: SCALE.incidents, propertyRate: SCALE.incidents, rent: 'seq', active: 'seq', yield: 'seq',
  median12: SCALE.price, medianYoY: SCALE.price, change5y: SCALE.price,
}

export default function DatedAreas({ city, theme }: { city: City; theme: Theme }) {
  const { data } = useData<Areas>(`${city.id}/areas.json`)
  const { data: grid } = useData<Grid>(`${city.id}/grid.json`)
  const cx = city.context
  const [measure, setMeasure] = useState<Measure>('violentRate')
  const [sort, setSort] = useState<{ key: Key; dir: 1 | -1 }>({ key: 'name', dir: 1 })
  const [picked, setPicked] = useState<string | null>(null)
  const [query, setQuery] = useState('')
  const [tableOpen, setTableOpen] = useState(false)   // the table is one tap away, as on Find areas
  const ramp = useRamp(theme)
  const P = periods(city, data?.through ?? city.through)
  const areas = data?.areas ?? []
  const has = (k: Exclude<Key, 'name'>) => areas.some((a) => valueOf(a, k) != null)
  const yearOfYield = areas.find((a) => a.yieldYear)?.yieldYear ?? cx.yieldYear ?? null
  const yieldLabel = yieldHead({ yieldYear: yearOfYield }, 'Gross yield')
  const show = {
    violent: cx.violentRate != null && has('violentRate'), property: cx.propertyRate != null && has('propertyRate'),
    rent: has('rent'), buyers: has('buyers'), active: has('active'), yield: yieldOn(cx) && has('yield'),
  }
  const label: Record<Measure, string> = {
    violentRate: 'Violent / 1k', propertyRate: propertyHead(), rent: 'Rent now', active: 'For sale now',
    median12: `Median ${P.tag12}`, medianYoY: P.growth1, change5y: P.growth5, yield: yieldLabel,
  }
  const fmt = (m: Measure, v: number | null) => (v == null ? null : m === 'median12' ? usdCompact(v) : m === 'rent' ? usdCompact(v)
    : m === 'active' ? num(v) : m === 'yield' ? `${v.toFixed(1)}%` : m === 'violentRate' || m === 'propertyRate' ? v.toFixed(1) : pct(v, m === 'change5y' ? 0 : 1))
  const mapOptions = ([
    show.violent && { id: 'violentRate', label: 'Violent' }, show.property && { id: 'propertyRate', label: 'Property' },
    show.rent && { id: 'rent', label: 'Rent' }, show.active && { id: 'active', label: 'For sale' },
    { id: 'median12', label: `Price ${P.when ?? ''}`.trim() }, { id: 'medianYoY', label: P.span1 }, { id: 'change5y', label: P.span5 },
  ].filter(Boolean)) as { id: Measure; label: string }[]
  const m = mapOptions.some((o) => o.id === measure) ? measure : mapOptions[0].id

  const standing = useMemo(() => areaStandings(areas.map((a) => (noIncidentData(a) ? { ...a, violentRate: null, propertyRate: null } : a))), [areas])
  const bounds = useMemo(() => quintiles(areas.map((a) => valueOf(a, m)).filter((v): v is number => v != null)), [areas, m])
  const rows = useMemo(() => {
    const q = query.trim().toLowerCase()
    return areas.filter((a) => !q || `${a.name} ${(a.zips ?? []).join(' ')}`.toLowerCase().includes(q)).sort((a, b) => {
      if (sort.key === 'name') return a.name.localeCompare(b.name) * sort.dir
      const [x, y] = [valueOf(a, sort.key), valueOf(b, sort.key)]
      if (x == null) return y == null ? 0 : 1
      if (y == null) return -1
      return (x - y) * sort.dir
    })
  }, [areas, sort, query])
  const fillOf = useCallback((ai: number): SectionFill | null => {
    const a = areas[ai]
    if (!a) return null
    const v = valueOf(a, m)
    return v == null ? { color: cssVar('--text-2'), opacity: 0.3 } : { color: cssVar(`--${RAMP[m]}-${classOf(v, bounds) + 1}`), opacity: 0.85 }
  }, [areas, m, bounds, theme])   // eslint-disable-line react-hooks/exhaustive-deps
  const tipOf = (ai: number) => {
    const a = areas[ai]
    if (!a) return ''
    const now = ([show.violent && 'violentRate', show.property && 'propertyRate', show.rent && 'rent'].filter(Boolean) as Measure[])
      .map((k) => `${escapeHtml(label[k])}: ${noIncidentData(a) && k !== 'rent' ? NO_OPEN_DATA : fmt(k, valueOf(a, k)) ?? 'N/A'}`)
    const then = (['median12', 'medianYoY', 'change5y'] as Measure[]).map((k) => `${escapeHtml(label[k])}: ${fmt(k, a[k as 'median12']) ?? 'N/A'}`)
    return `<b>${escapeHtml(a.name)}</b><br>${[...now, ...then].join('<br>')}`
  }
  if (!data) return <div className="loading">Loading areas…</div>

  const sel = areas.find((a) => a.key === picked) ?? null
  const onSort = (key: Key) => setSort((s) => ({ key, dir: s.key === key ? (s.dir === 1 ? -1 : 1) : key === 'name' ? 1 : -1 }))
  const grade = (a: Area, id: Graded) => <GradeBox ramp={ramp} p={standing.get(a.key)?.pctl[id]} area={a} id={id} city={city.name} />
  const rate = (a: Area, id: 'violentRate' | 'propertyRate') => {
    if (noIncidentData(a)) return <span className="muted">{NO_OPEN_DATA}</span>
    const v = a[id], c = id === 'violentRate' ? a.violentCount : a.propertyCount
    if (v == null) return <NAVal title={whyThin(a, c == null ? 'rate' : id === 'violentRate' ? 'violent' : 'property')} />
    return <span title={c == null ? undefined : `${incidentsWord(c, num)} in 12 months`}>{v.toFixed(1)}{grade(a, id)}</span>
  }
  const history = (a: Area, k: 'medianYoY' | 'change5y') => fmt(k, a[k]) ?? <NAVal title={whyThin(a, k === 'medianYoY' ? 'change1y' : 'change5y')} />
  const nowCols = 1 + +show.violent + +show.property + +show.rent + +show.buyers + +show.active
  const thenCols = 3 + +show.yield

  return (
    <div className="finder dated-areas">
      <section className="card f-controls">
        <header className="card-head">
          <div><h3>How {city.areaNoun.toLowerCase()}s compare</h3>
            <p>Prices and growth: {P.tag12} (newest published). Incidents, rents, listings: now.</p></div>
          <Segmented label="Map colour" value={m} onChange={setMeasure} options={mapOptions} />
        </header>
        {grid ? <SectionMap city={city} theme={theme} grid={grid} fillOf={fillOf} tipOf={tipOf} height={window.innerWidth < 600 ? 300 : 420}
            selected={sel ? areas.indexOf(sel) : null} onSelect={(ai) => { const a = areas[ai]; if (a) setPicked(a.key) }} />
          : <div className="map loading" style={{ height: window.innerWidth < 600 ? 300 : 420 }}>Loading the map…</div>}
        <div className="map-legend">
          <span className="muted">{label[m]}:</span>
          {[0, 1, 2, 3, 4].map((i) => (
            <span key={i}><i className="key-box" style={{ background: `var(--${RAMP[m]}-${i + 1})` }} />
              {`${i === 0 ? 'up to' : fmt(m, bounds[i - 1]) + ' –'} ${fmt(m, bounds[i])}`}</span>
          ))}
        </div>
      </section>

      <section className="card f-rank">
        <header className="card-head">
          <div>{sel && <p>{sel.name}, <a href={`#/${city.id}/areas?area=${encodeURIComponent(sel.key)}`}>Detailed view</a></p>}</div>
        </header>
        <button className="lc-link f-tablebtn" aria-haspopup="dialog" onClick={() => setTableOpen(true)}>{`See all ${areas.length} ${city.areaNoun.toLowerCase()}s in a table`}</button>
        <TableDialog open={tableOpen} onClose={() => setTableOpen(false)} title={`${areas.length} ${city.areaNoun.toLowerCase()}s`}
          tools={<label className="field"><span>Find</span><input type="search" value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Name" /></label>}>
        <div className="table-scroll f-table">
          <table className="data compact da-table">
            <thead>
              <tr className="da-groups">
                <th colSpan={nowCols} className="da-now">Now</th>
                <th colSpan={thenCols} className="da-then">{P.when ?? P.tag12}</th>
              </tr>
              <tr>
                <SortHead id="name" label={city.areaNoun} sort={sort} onSort={onSort} />
                {show.violent && (cx.violentNote ? <SortHeadTip id="violentRate" label="Violent / 1k" tip={cx.violentNote} sort={sort} onSort={onSort} num />
                  : <SortHead id="violentRate" label="Violent / 1k" sort={sort} onSort={onSort} num />)}
                {show.property && <SortHeadTip id="propertyRate" label={propertyHead()} tip={PROPERTY_DEF} sort={sort} onSort={onSort} num />}
                {show.rent && <SortHead id="rent" label="Rent now" sort={sort} onSort={onSort} num />}
                {show.buyers && <SortHeadTip id="buyers" label={BUYER_LABEL} tip={BUYER_TIP} sort={sort} onSort={onSort} />}
                {show.active && <SortHead id="active" label="For sale now" sort={sort} onSort={onSort} num />}
                <SortHead id="median12" label={label.median12} sort={sort} onSort={onSort} num className="da-first" />
                <SortHead id="medianYoY" label={`Growth ${P.span1}`} sort={sort} onSort={onSort} num />
                <SortHead id="change5y" label={`Growth ${P.span5}`} sort={sort} onSort={onSort} num />
                {show.yield && <SortHead id="yield" label={yieldLabel} sort={sort} onSort={onSort} num />}
              </tr>
            </thead>
            <tbody>
              {rows.map((a) => (
                <tr key={a.key} className={`click ${a.key === picked ? 'sel' : ''}`} onClick={() => { setPicked(a.key); setTableOpen(false); revealOnPhone(document.querySelector('.dated-areas .f-controls')) }}>
                  <td className="f-name"><b>{a.name}</b></td>
                  {show.violent && <td className="num">{rate(a, 'violentRate')}</td>}
                  {show.property && <td className="num">{rate(a, 'propertyRate')}</td>}
                  {show.rent && <td className="num">{a.rent == null ? '–' : usd(a.rent)}</td>}
                  {show.buyers && <td>{buyerLevel(a) ?? '–'}</td>}
                  {show.active && <td className="num">{a.listings?.active == null ? '–' : num(a.listings.active)}</td>}
                  <td className="num da-first">{city.priceSource && a.median12 != null ? '≈' : ''}{a.median12 == null ? '–' : usdCompact(a.median12)}</td>
                  <td className="num">{history(a, 'medianYoY')}</td>
                  <td className="num">{history(a, 'change5y')}</td>
                  {show.yield && <td className="num" title={a.yieldRent != null && a.yieldYear ? `Rent ${a.yieldYear} ${usd(a.yieldRent)}/mo` : undefined}>{a.yield == null ? '–' : `${a.yield.toFixed(1)}%`}</td>}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        </TableDialog>
      </section>
    </div>
  )
}

/** An incident grade in its slot, as on the Areas page: filled, or hollow where the area is small and had few
 *  incidents (lib/grades.ts gradeHollow). */
function GradeBox({ p, ramp, area, id, city }: { p: number | null | undefined; ramp: Ramp; area: Area; id: Graded; city: string }) {
  const g = gradeOf(p)
  if (g == null) return <span className="g-slot sm" />
  const hollow = gradeHollow(area, id)
  const tip = hollow ? hollowTip(area, id, g) : gradeTip(g, id, city)
  return <span className="g-slot sm"><InfoTip tip={tip} label={tip}>
    <span className={`g-sq sm ${g === 'E' ? 'e' : ''} ${hollow ? 'hollow' : ''}`} style={hollow ? hollowStyle(g, ramp) : gradeStyle(g, ramp)}>{g}</span>
  </InfoTip></span>
}
