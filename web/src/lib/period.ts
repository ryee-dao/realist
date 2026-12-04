/** How a figure's period is named, by how old the city's data is.
 *
 *  The sales figures end at the city's newest complete month (`through`). Where that month is recent, "last 12 months"
 *  and "vs a year earlier" read true. Where it is old, they would pass a past market off as today's, so the period is
 *  named instead ("2024", "2019 to 2024", "12 months to Aug 2025").
 *
 *  RELATIVE_MAX_MONTHS = 9: a 12-month window that ended more than 9 months ago shares under a quarter of its months
 *  with the real last 12 months, so it mostly describes the year before. The fresh cities' normal lag (deeds recorded
 *  late, plus the complete-month rule) is 3 to 8 months, so they keep the relative words.
 *  RANK_MAX_MONTHS = 18: past this, Find areas stops ranking areas for a buyer (no tiers or scores), and shows the
 *  figures as a dated comparison: the newest window ended more than a year and a half ago, a full extra year of
 *  sales the page cannot see. Between the two, areas are still ranked, with the period named.
 *  Age is counted in whole calendar months from `through` to today (Dec 2024 to Dec 2026 = 24). */
import { City } from './data'
import { monthLabel } from './format'

export const RELATIVE_MAX_MONTHS = 9
export const RANK_MAX_MONTHS = 18

const index = (m: string) => +m.slice(0, 4) * 12 + +m.slice(5, 7) - 1
const thisMonth = () => { const d = new Date(); return d.getFullYear() * 12 + d.getMonth() }

/** Whole months from the city's newest complete month to this month. */
export const dataAge = (through: string) => thisMonth() - index(through)
/** True where relative words ("last 12 months") would mislead: the period is named instead. */
export const isDated = (city: Pick<City, 'through'>) => dataAge(city.through) > RELATIVE_MAX_MONTHS
/** True where ranking areas for a buyer would mislead (Find areas shows a dated comparison instead). */
export const noRanking = (city: Pick<City, 'through'>) => dataAge(city.through) > RANK_MAX_MONTHS
/** Whether area tiers (S to D) are shown anywhere for the city: the same rule as Find areas, so a tier badge, filter
 *  or column never appears where Find areas ranks nothing (Areas, New listings cards and filter, the listing panel). */
export const tiersShown = (city: Pick<City, 'through'>) => !noRanking(city)

export const shiftMonth = (m: string, k: number) => { const i = index(m) + k; return `${Math.floor(i / 12)}-${String((i % 12) + 1).padStart(2, '0')}` }
/** A 12-month window by its end month: "2024" for a calendar year, else "12 months to Aug 2025". */
export const year12 = (to: string) => (to.endsWith('-12') ? to.slice(0, 4) : `12 months to ${monthLabel(to)}`)
/** The end of a 12-month window in a few characters: "2024" or "Aug 2025". */
const end12 = (to: string) => (to.endsWith('-12') ? to.slice(0, 4) : monthLabel(to))
/** Two 12-month windows' ends, short: "2023–24", or "Aug 2024–Aug 2025". */
const years = (from: string, to: string) => (to.endsWith('-12') ? `${from.slice(0, 4)}–${to.slice(2, 4)}` : `${end12(from)}–${end12(to)}`)
/** A run of months: "Oct–Dec 2024", "Nov 2023–Jan 2024". */
export function monthSpan(from: string, to: string) {
  const [a, b] = [monthLabel(from), monthLabel(to)]
  return from.slice(0, 4) === to.slice(0, 4) ? `${a.slice(0, 3)}–${b}` : `${a}–${b}`
}

/** Every period label a page needs for one city's figures, relative or named by its age. `through` defaults to the
 *  city's (a file's own through may be passed). */
export function periods(city: Pick<City, 'through'>, through = city.through) {
  const dated = isDated({ through })
  const prev = shiftMonth(through, -12), old = shiftMonth(through, -60)
  return {
    dated,
    /** the newest 12 months, as a label suffix: "last 12 months" / "2024" */
    last12: dated ? year12(through) : 'last 12 months',
    /** the same as a short tag: "12 months" / "2024" */
    tag12: dated ? year12(through) : '12 months',
    /** "in 12 months" / "in 2024" */
    in12: dated ? `in ${year12(through)}` : 'in 12 months',
    /** the 12 months before, compared with: "vs the 12 months before" / "vs 2023" */
    vsPrev12: dated ? `vs ${year12(prev)}` : 'vs the 12 months before',
    /** a 3-month figure's comparison: "vs a year earlier" / "vs Oct–Dec 2023" */
    vsPrev3: dated ? `vs ${monthSpan(shiftMonth(through, -14), prev)}` : 'vs a year earlier',
    /** a 12-month figure's comparison: "vs a year earlier" / "vs 2023" */
    vsYear: dated ? `vs ${year12(prev)}` : 'vs a year earlier',
    /** the one-year change, as a heading: "1-yr growth" / "Growth 2023 to 2024" */
    growth1: dated ? `Growth ${end12(prev)} to ${end12(through)}` : '1-yr growth',
    /** the five-year change: "5-yr growth" / "Growth 2019 to 2024" */
    growth5: dated ? `Growth ${end12(old)} to ${end12(through)}` : '5-yr growth',
    /** the one-year change in a sentence: "1-yr change" / "change 2023 to 2024" */
    change1: dated ? `Change ${end12(prev)} to ${end12(through)}` : '1-yr change',
    /** the years alone, for tight spots: "1 yr" / "2023–24" */
    span1: dated ? years(prev, through) : '1 yr',
    span5: dated ? years(old, through) : '5 yrs',
    /** the year of the newest prices, for a tag beside them: "2024" (null where recent) */
    when: dated ? end12(through) : null,
  }
}
export type Periods = ReturnType<typeof periods>

/** Alameda County: where a growth figure reaches back before the day recorded prices begin, it compares tax-roll
 *  estimates at both ends (engine/analytics.py PriceBasis). A few words saying so, or null. */
export function spanNote(city: Pick<City, 'through' | 'recordedFrom'>, through = city.through) {
  const from = city.recordedFrom?.slice(0, 7)
  if (!from || through < from || shiftMonth(through, -71) >= from) return null
  return `Growth across ${monthLabel(from)}: tax-roll estimates at both ends`
}
