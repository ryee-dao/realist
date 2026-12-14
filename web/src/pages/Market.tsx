import '../styles/market.css'
import { useState } from 'react'
import { Areas, City, Overview, useData } from '../lib/data'
import { AreaSeries, hashParam, setHashParam } from '../lib/areaTrends'
import { compact, monthLabel, num, pct, usd, usdCompact } from '../lib/format'
import { priceWhyMuted } from '../lib/grades'
import { isThin, sharePct } from '../lib/listingsCard'
import ChartCard from '../charts/ChartCard'
import LineChart, { LineSeries } from '../charts/LineChart'
import ColumnChart from '../charts/ColumnChart'
import { yearTicks } from '../charts/scale'
import { Delta, placeTip, Segmented, StatTile, TYPE_COLOR } from '../components/bits'
import { ROLL_COUNT } from '../lib/roll'
import { periods, spanNote } from '../lib/period'
import NewerRoll, { NewerRollData } from '../components/NewerRoll'

type Range = '3y' | '5y' | 'all'
const RANGE_MONTHS: Record<Range, number> = { '3y': 36, '5y': 60, all: 10000 }
/** Citywide repeat-sales index, one value per 12-month period (years = each period's last month). */
interface RepeatIndex { years: string[]; index: (number | null)[]; halfPairs: number[]; pairs: number; growth1: number | null; growth5: number | null }

export default function Market({ city }: { city: City }) {
  const { data } = useData<Overview & { repeatIndex?: RepeatIndex | null }>(`${city.id}/overview.json`)
  const { data: areas } = useData<Areas>(`${city.id}/areas.json`)
  const [type, setType] = useState('All homes')
  const [range, setRange] = useState<Range>('5y')
  const [compare, setCompare] = useState(false)
  const [areaKey, setAreaKey] = useState(hashParam('area'))
  const { data: series } = useData<AreaSeries>(areaKey ? `${city.id}/area-series.json` : null)
  // San Francisco: homes sold since the newest priced roll, counted from the newer roll on sf.gov
  const { data: newer } = useData<NewerRollData>(city.newerRoll ? `${city.id}/newer-roll.json` : null)
  const pick = (key: string) => { setAreaKey(key); setHashParam('area', key) }

  const area = areas?.areas.find((a) => a.key === areaKey)
  const picker = areas && (
    <label className="field market-area"><span>Area</span>
      <select value={area ? areaKey : ''} onChange={(e) => pick(e.target.value)}>
        <option value="">All of {city.name}</option>
        {[...areas.areas].sort((x, y) => x.name.localeCompare(y.name)).map((a) => (
          <option key={a.key} value={a.key}>{a.name}{a.group && a.group !== a.name ? ` (${a.group})` : ''}</option>
        ))}
      </select>
    </label>
  )
  if (!data) return <div className="loading">Loading {city.name}…</div>
  if (area) {
    if (!series) return <>{picker}<div className="loading">Loading {area.name}…</div></>
    const s = series.areas[area.key]
    if (!s) return <>{picker}<p className="muted">No monthly figures for {area.name} yet.</p></>
    return <AreaView city={city} picker={picker} name={area.name} series={series} s={s} range={range === 'all' ? '5y' : range} setRange={setRange} newer={newer} areaKey={area.key} />
  }

  const t = data.types[type] ?? data.types['All homes']
  const start = Math.max(0, data.months.length - RANGE_MONTHS[range])
  const months = data.months.slice(start)
  const labels = months.map(monthLabel)
  const cut = <T,>(a: T[]) => a.slice(start)
  const ticks = (w: number) => yearTicks(months, w)
  const k = t.kpi
  const last = t.series.median.length - 1
  const homeTypes = data.typeOrder.filter((n) => n !== 'All homes')
  // San Francisco: counts are sales seen in tax records (not market volume), so no count trend or change is shown; the
  // newest year is provisional, and its multi-family medians are held back (engine/analytics.py hide_provisional)
  const noVolume = !!city.countsNotVolume
  const prov = city.provisionalYear && data.through.startsWith(String(city.provisionalYear)) ? city.provisionalYear : null
  const held = prov != null && k.median12 == null && k.sales12 > 0
  // Alameda County: prices before recordedFrom are estimated from the tax roll, and its counts are not market volume,
  // so the monthly count chart starts where recorded prices do
  const est = estimatedBefore(city, months)
  const cs = countStart(city, months)
  // the period words: relative where the data is recent, named where it is old (lib/period.ts)
  const P = periods(city, data.through)

  const priceSeries: LineSeries[] = compare
    ? homeTypes.map((n) => ({ name: n, color: TYPE_COLOR[n], values: cut(data.types[n].series.median) }))
    : [{
        name: 'Median sale price', color: TYPE_COLOR[type], values: cut(t.series.median),
        band: { lo: cut(t.series.p25), hi: cut(t.series.p75), label: 'Middle half of sales' },
      }]
  const ppsfSeries: LineSeries[] = compare
    ? homeTypes.filter((n) => data.types[n].series.ppsf.some((v) => v != null))
        .map((n) => ({ name: n, color: TYPE_COLOR[n], values: cut(data.types[n].series.ppsf) }))
    : [{ name: 'Median price per sq ft', color: TYPE_COLOR[type], values: cut(t.series.ppsf) }]
  const hasPpsf = ppsfSeries.some((s) => s.values.some((v) => v != null))
  const hist = t.hist
  const ri = data.repeatIndex
  const riLabels = ri ? ri.years.map((m) => `12 months to ${monthLabel(m)}`) : []
  const histLabels = bandLabels(hist.edges, hist.counts.length)

  return (
    <>
      <div className="filters market-filters">
        {picker}
        <Segmented label="Home type" value={type} onChange={(v) => { setType(v); setCompare(false) }}
          options={data.typeOrder.map((n) => ({ id: n, label: n }))} />
        <Segmented label="Time range" value={range} onChange={setRange}
          options={[{ id: '3y', label: '3 years' }, { id: '5y', label: '5 years' }, { id: 'all', label: 'All' }]} />
        {homeTypes.length > 1 && (
          <label className="check"><input type="checkbox" checked={compare} onChange={(e) => setCompare(e.target.checked)} /> Compare home types</label>
        )}
      </div>

      <div className="tiles market-tiles">
        <StatTile hero label={`Median sale price, ${type.toLowerCase()}`} value={usd(k.median)}>
          {held ? <span className="muted">Held back: {prov} is provisional</span> : <>
          <Delta value={k.medianYoY} suffix={P.vsPrev3} />
          <span className="muted">, 3 months to {monthLabel(data.through)}</span></>}
        </StatTile>
        <StatTile label="Price per sq ft" value={k.ppsf == null ? 'Not published' : usd(k.ppsf)}>
          {k.ppsf == null ? <span className="muted">No floor area on record</span> : <Delta value={k.ppsfYoY} suffix={P.vsPrev3} />}
        </StatTile>
        {noVolume
          ? <StatTile label={`${ROLL_COUNT}, ${P.last12}`} value={num(k.sales12)}>
              <span className="muted">Not every sale{prov ? `, ${prov} provisional` : ''}</span>
            </StatTile>
          : <StatTile label={`Homes sold, ${P.last12}`} value={num(k.sales12)}>
              <Delta value={k.salesYoY} suffix={P.vsPrev12} />
            </StatTile>}
        <StatTile label={`Middle half of sales, ${monthLabel(data.through)}`} value={t.series.p25[last] == null ? '–' : `${usdCompact(t.series.p25[last])} – ${usdCompact(t.series.p75[last])}`}>
        </StatTile>
      </div>
      {newer && <NewerRoll city={city} data={newer} />}

      {data.listings && (() => {
        const l = data.listings
        const foot = `Listings, ${monthLabel(l.month)}, vs a year earlier`
        // figures the engine marks as resting on few homes are marked as on the Neighborhoods card (lib/listingsCard.ts);
        // the cut share's change is marked only where the share itself is not
        const small = <span className="muted"> (small sample)</span>
        const cutThin = l.priceCutShare != null && isThin(l, 'priceCutShare')
        return (
          <div className="tiles market-tiles">
            <StatTile label="Homes for sale" value={num(l.active)}><Delta value={l.activeYoY} short />{l.activeYoY != null && isThin(l, 'activeYoY') && small} <span className="muted">{foot}</span></StatTile>
            <StatTile label="Newly listed" value={num(l.newListings)}><Delta value={l.newListingsYoY} short /> <span className="muted">{foot}</span></StatTile>
            <StatTile label="Median asking price" value={usdCompact(l.listPrice)}><Delta value={l.listPriceYoY} short /> <span className="muted">Asking, not sale prices</span></StatTile>
            <StatTile label={<>Listings with a price cut{cutThin && small}</>} value={l.priceCutShare == null ? '–' : sharePct(l.priceCutShare / 100)}>
              <Delta value={l.priceCutShareYoY} points short />{!cutThin && l.priceCutShareYoY != null && isThin(l, 'priceCutShareYoY') && small} <span className="muted">{foot}</span></StatTile>
          </div>
        )
      })()}

      <div className="grid-2">
        <ChartCard className="span-2" title={compare ? 'Median sale price by home type' : 'Median sale price'}
          subtitle={<>{compare ? `Monthly median of ${city.priceSource ? 'sales (prices inferred from the tax roll)' : 'recorded sales'}` : `Monthly median for ${type.toLowerCase()}. The shaded range holds the middle half of sales.`}{est && <> ≈ before {est}: estimated from the tax roll.</>}</>}
          table={{ head: ['Month', ...priceSeries.map((s) => s.name)], rows: labels.map((l, i) => [l, ...priceSeries.map((s) => usd(s.values[i]))]).reverse() }}>
          <LineChart labels={labels} ticks={ticks} series={priceSeries} format={usd} axisFormat={usdCompact} height={320} />
        </ChartCard>

        {!noVolume && <ChartCard title="Homes sold per month" subtitle={`Recorded sales of ${type.toLowerCase()}`}
          table={{ head: ['Month', 'Homes sold'], rows: labels.slice(cs).map((l, i) => [l, num(cut(t.series.count)[cs + i])]).reverse() }}>
          <ColumnChart labels={labels.slice(cs)} values={cut(t.series.count).slice(cs)} ticks={(w) => yearTicks(months.slice(cs), w)} format={compact} unit="Homes sold" color={TYPE_COLOR[type]} />
        </ChartCard>}

        {hist.counts.some((c) => c > 0) && <HistCard edges={hist.edges} counts={hist.counts} labels={histLabels} what={type.toLowerCase()} color={TYPE_COLOR[type]} period={P.last12} />}

        {hasPpsf && (
          <ChartCard className="span-2" title="Price per square foot" subtitle="Monthly median, for homes whose floor area is on record"
            table={{ head: ['Month', ...ppsfSeries.map((s) => s.name)], rows: labels.map((l, i) => [l, ...ppsfSeries.map((s) => usd(s.values[i]))]).reverse() }}>
            <LineChart labels={labels} ticks={ticks} series={ppsfSeries} format={usd} height={240} />
          </ChartCard>
        )}

        {ri && ri.index.some((v) => v != null) && (
          <ChartCard className="span-2" title="Repeat-sales price index"
            subtitle={`Homes that sold twice, including some renovated in between. First year = 100. ${num(ri.pairs)} pairs.`}
            table={{ head: ['Period', 'Index'], rows: riLabels.map((l, i) => [l, ri.index[i] == null ? '–' : ri.index[i]!.toFixed(1)]).reverse() }}>
            <LineChart labels={riLabels} series={[{ name: 'Repeat-sales index', color: 'var(--series-1)', values: ri.index }]}
              ticks={() => ri.years.map((m, index) => ({ index, label: m.slice(0, 4) }))}
              format={(v) => v.toFixed(1)} axisFormat={(v) => v.toFixed(0)} height={240} />
          </ChartCard>
        )}

      </div>
      <p className="footnote">{city.notes}</p>
    </>
  )
}

const bandLabels = (edges: number[], n: number) =>
  Array.from({ length: n }, (_, i) => i === n - 1 ? `${usdCompact(edges[i])} and up` : `${usdCompact(edges[i])} – ${usdCompact(edges[i + 1])}`)

function HistCard({ edges, counts, labels, what, color, warn, period }: { edges: number[]; counts: number[]; labels: string[]; what: string; color: string; warn?: boolean; period: string }) {
  return (
    <ChartCard title={<>Sale prices, {period} <Few on={!!warn} /></>} subtitle={`How many ${what} sold in each price band`}
      table={{ head: ['Price band', 'Homes sold'], rows: labels.map((l, i) => [l, num(counts[i])]) }}>
      <ColumnChart labels={labels} values={counts} tickAlign="edge" format={compact} unit="Homes sold" color={color}
        ticks={(w) => edges.map((e, index) => ({ index, label: usdCompact(e) })).filter((_, i) => i % (w < 420 ? 5 : 3) === 0)} />
    </ChartCard>
  )
}

/** Alameda County: the month label from which prices are recorded, where the charted months start before it (else null). */
function estimatedBefore(city: City, months: string[]) {
  const from = city.recordedFrom?.slice(0, 7)
  return from && months.length && months[0] < from ? monthLabel(from) : null
}

/** Index of the first charted month whose count is market volume (Alameda County: from recordedFrom; elsewhere 0). */
function countStart(city: City, months: string[]) {
  const from = city.recordedFrom?.slice(0, 7)
  return from ? Math.max(0, months.findIndex((m) => m >= from)) : 0
}

/** One area: recorded sales only. Listing figures are published by ZIP code, so they are left out here. */
const FEW_MSG = 'Based on few sales'

/** Small warning marker; hover or tap (focus) shows the message. */
function Few({ on = true }: { on?: boolean }) {
  if (!on) return null
  return <button type="button" className="few-mark" aria-label={FEW_MSG} data-tip={FEW_MSG} onFocus={placeTip} onPointerEnter={placeTip} onPointerDown={placeTip}>!</button>
}

/** An area's change on a year: published only with 20 sales a side (engine/area_trends.py), else said plainly. */
const AreaDelta = ({ value, suffix }: { value: number | null; suffix: string }) =>
  value == null ? <span className="delta muted">–</span> : <Delta value={value} suffix={suffix} />

/** One area: recorded sales only. Every figure is shown; those resting on few sales carry a warning marker. */
function AreaView({ city, picker, name, series, s, range, setRange, newer, areaKey }: {
  city: City; picker: React.ReactNode; name: string; series: AreaSeries; s: AreaSeries['areas'][string]; range: Range; setRange: (r: Range) => void
  newer: NewerRollData | null; areaKey: string
}) {
  const P = periods(city, series.through)
  const start = Math.max(0, series.months.length - RANGE_MONTHS[range])
  const months = series.months.slice(start)
  const labels = months.map(monthLabel)
  const ticks = (w: number) => yearTicks(months, w)
  const k = s.kpi
  const f = k.few
  const color = TYPE_COLOR['All homes']
  const edges = Array.from({ length: s.hist.counts.length + 1 }, (_, i) => i * s.hist.step)
  const median = s.median.slice(start)
  const medianN = s.medianN.slice(start)
  const ppsf = s.ppsf.slice(start)
  const ppsfN = s.ppsfN.slice(start)
  const count = s.count.slice(start)
  const fewMed = median.map((v, i) => v != null && medianN[i] < series.fewBelow)
  const fewPpsf = ppsf.map((v, i) => v != null && ppsfN[i] < series.fewBelow)
  // San Francisco: no area-level counts for the provisional year, and no count trend at all (sales seen in tax records)
  const noVolume = !!city.countsNotVolume
  const est = estimatedBefore(city, months)
  const cs = countStart(city, months)
  return (
    <>
      <div className="filters market-filters">
        {picker}
        <Segmented label="Time range" value={range} onChange={setRange}
          options={[{ id: '3y', label: '3 years' }, { id: '5y', label: '5 years' }]} />
        <span className="muted market-note">All home types, sold prices only</span>
      </div>

      <div className="tiles market-tiles">
        <div className="few-wrap hero"><Few on={f.median || (k.medianYoY != null && f.medianYoY)} />
          <StatTile hero label={`Median sale price, ${name}`} value={usd(k.median12)}>
            {k.medianYoY != null && priceWhyMuted(k.medianYoYWhy) ? <span className="delta muted">{pct(k.medianYoY)} {P.vsYear}</span>
              : <AreaDelta value={k.medianYoY} suffix={P.vsYear} />}<span className="muted">, {P.dated ? P.tag12 : `12 months to ${monthLabel(series.through)}`}</span>
          </StatTile>
        </div>
        <div className="few-wrap"><Few on={k.ppsf12 != null && (f.ppsf || (k.ppsfYoY != null && f.ppsfYoY))} />
          <StatTile label="Price per sq ft" value={k.ppsf12 == null ? 'Not published' : usd(k.ppsf12)}>
            {k.ppsf12 == null ? <span className="muted">No floor area on record</span> : <AreaDelta value={k.ppsfYoY} suffix={P.vsYear} />}
          </StatTile>
        </div>
        {k.sales12 != null && <div className="few-wrap"><Few on={k.salesYoY != null && f.salesYoY} />
          <StatTile label={noVolume ? `${ROLL_COUNT}, ${P.tag12}` : `Homes sold, ${P.tag12}`} value={num(k.sales12)}>
            {noVolume ? <span className="muted">Not every sale</span> : <AreaDelta value={k.salesYoY} suffix={P.dated ? P.vsPrev12 : 'vs the year before'} />}
          </StatTile>
        </div>}
        {k.p25 != null && (
          <div className="few-wrap"><Few on={f.range} />
            <StatTile label="Middle half of sales" value={`${usdCompact(k.p25)} – ${usdCompact(k.p75)}`}>
              <span className="muted">{P.dated ? P.tag12 : 'Last 12 months'}</span>
            </StatTile>
          </div>
        )}
      </div>
      {newer && <NewerRoll city={city} data={newer} areaKey={areaKey} name={name} />}

      <div className="grid-2">
        {median.some((v) => v != null) && (
          <ChartCard className="span-2" title={<>Median sale price <Few on={fewMed.some(Boolean)} /></>}
            subtitle={<>{series.rollMonths}-month rolling median{est && <>. ≈ before {est}: estimated from the tax roll.</>}</>}
            table={noVolume ? { head: ['Month', 'Median sale price'], rows: labels.map((l, i) => [l, usd(median[i])]).reverse() }
              : { head: ['Month', 'Median sale price', 'Sales'], rows: labels.map((l, i) => [l, usd(median[i]), num(medianN[i])]).reverse() }}>
            <LineChart labels={labels} ticks={ticks} series={[{ name: 'Median sale price', color, values: median, few: fewMed }]}
              format={usd} axisFormat={usdCompact} height={300} />
          </ChartCard>
        )}
        {count.length > 0 && <ChartCard title="Homes sold per month" subtitle={name}
          table={{ head: ['Month', 'Homes sold'], rows: labels.slice(cs).map((l, i) => [l, num(count[cs + i])]).reverse() }}>
          <ColumnChart labels={labels.slice(cs)} values={count.slice(cs)} ticks={(w) => yearTicks(months.slice(cs), w)} format={compact} unit="Homes sold" color={color} />
        </ChartCard>}
        {s.hist.counts.some((c) => c > 0) && <HistCard edges={edges} counts={s.hist.counts} labels={bandLabels(edges, s.hist.counts.length)} what="homes" color={color} warn={f.range} period={P.last12} />}
        {ppsf.some((v) => v != null) && (
          <ChartCard className="span-2" title={<>Price per sq ft <Few on={fewPpsf.some(Boolean)} /></>}
            subtitle={`${series.rollMonths}-month rolling median, homes with floor area on record`}
            table={noVolume ? { head: ['Month', 'Price per sq ft'], rows: labels.map((l, i) => [l, usd(ppsf[i])]).reverse() }
              : { head: ['Month', 'Price per sq ft', 'Sales'], rows: labels.map((l, i) => [l, usd(ppsf[i]), num(ppsfN[i])]).reverse() }}>
            <LineChart labels={labels} ticks={ticks} series={[{ name: 'Median price per sq ft', color, values: ppsf, few: fewPpsf }]}
              format={(v) => usd(v)} height={240} />
          </ChartCard>
        )}
      </div>
      <p className="footnote">Hollow yellow points: under {series.fewBelow} sales.{spanNote(city, series.through) ? ` ${spanNote(city, series.through)}.` : ''}</p>
    </>
  )
}
