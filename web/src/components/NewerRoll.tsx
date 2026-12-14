import { City } from '../lib/data'
import { dateLabel, monthLabel, num } from '../lib/format'

/** <city>/newer-roll.json (engine/sources/sf_newer_roll.py): homes sold since the newest roll the prices come from,
 *  read from the newer roll the Assessor posts on sf.gov. Pending homes are counted only; the few already given a new
 *  value are listed one by one (Sold prices), never in a median, trend or ranking. */
export interface NewerRollData {
  lienYear: number; postedFile: string | null; listing: string; pendingSince: string; datesThrough: string | null
  pending: { total: number; byYear: Record<string, number>; byMonth: { month: string; count: number }[]; minArea: number
    areas: { key: string; pending: number | null; few: boolean; byYear: Record<string, number> | null }[] }
  priced: { year: number; count: number; resetShare: number | null; sales: { date: string; price: number; type: string; address: string; key: string; sqft: number | null }[] }
}

const rollName = (y: number) => `${y}–${String(y + 1).slice(2)}`

/** The "sold, price pending" card: by month for the city, or one line for an area (`areaKey`). */
export default function NewerRoll({ city, data, areaKey, name }: { city: City; data: NewerRollData; areaKey?: string; name?: string }) {
  const since = monthLabel(data.pendingSince.slice(0, 7))
  const years = Object.entries(data.pending.byYear)
  const lastYear = years.length ? years[years.length - 1][0] : null
  const yearText = (y: string, n: number) => `${y}${y === lastYear && data.datesThrough?.startsWith(y) ? ` (to ${dateLabel(data.datesThrough).replace(/, \d{4}$/, '')})` : ''}: ${num(n)}`
  const source = <a href={data.listing} target="_blank" rel="noopener noreferrer">{rollName(data.lienYear)} roll</a>

  if (areaKey) {
    const a = data.pending.areas.find((x) => x.key === areaKey)
    return (
      <section className="card newer-roll newer-area">
        <header className="card-head"><div><h3>Sold since {since}, price pending</h3>
          <p>{a == null || a.few ? `Under ${data.pending.minArea} homes in ${name}` : `${num(a.pending)} homes in ${name}`}{a?.byYear && `, ${Object.entries(a.byYear).map(([y, n]) => yearText(y, n)).join(', ')}`}</p></div></header>
        <p className="muted newer-foot">Sold, still waiting for a new tax value, so no price yet. Not every sale. Source: {source}</p>
      </section>
    )
  }
  // by year, not by month: the roll's sale dates cover the months unevenly (its 2025 condo dates are far fewer than a
  // usual year's, its spring 2026 ones far more), so a monthly chart would draw a market swing that may not be there
  return (
    <section className="card newer-roll">
      <header className="card-head"><div><h3>Sold since {since}, price pending</h3>
        <p>Sold, still waiting for a new tax value, so no price yet. Not every sale.</p></div></header>
      <div className="newer-years">
        <div><b>{num(data.pending.total)}</b><span>homes in all</span></div>
        {years.map(([y, n]) => <div key={y}><b>{num(n)}</b><span>{yearText(y, n).replace(/: .*$/, '')}</span></div>)}
      </div>
      <p className="muted newer-foot">
        Counts are a floor and not comparable year to year: the roll records some sale dates late. {data.priced.count > 0 && <>{num(data.priced.count)} sales of {data.priced.year} already have a new value{data.priced.resetShare != null && ` (${Math.round(data.priced.resetShare)}%)`}: listed on <a href={`#/${city.id}/sold`}>Sold prices</a> as provisional, in no median. </>}
        From the Assessor’s {source} on sf.gov.
      </p>
    </section>
  )
}
