// Plain-words rent notes shared by every page that shows rent or rent yield. The figures come from engine/rents.py:
// `rent` is the headline (the midpoint of what tenants pay, brought to today, and asking rents where the two roughly
// agree; otherwise, and always in New York, the asking rent for new leases), `rentYoY` the asking trend.
import type { RentPicture } from './data'
import { pct, usd } from './format'

type WithRent = RentPicture & { rent: number | null; rentYoY: number | null; yield?: number | null }

/** The yield's heading: "Gross yield, 2024" where it divides an older year's rent by that year's prices (San Francisco),
 *  else `plain`. */
export const yieldHead = (r: { yieldYear?: number | null } | null | undefined, plain = 'Rent yield') =>
  r?.yieldYear ? `Gross yield, ${r.yieldYear}` : plain
/** The rent behind a dated yield, one short line: "Rent 2024 $3,054/mo"; null where the yield uses today's rent. */
export const yieldRentLine = (r: { yieldRent?: number | null; yieldYear?: number | null }) =>
  r.yieldYear && r.yieldRent != null ? `Rent ${r.yieldYear} ${usd(r.yieldRent)}/mo` : null
/** Whether rent yield is shown for the city at all (off where the city switches it off). */
export const yieldOn = (cx: { yieldOff?: true }) => !cx.yieldOff

const bed = (k: string) => (k === '0' ? 'studio' : `${k === '5' ? '5+' : k} bd`)

/** "1 bd $1,050 · 2 bd $1,300 · 3 bd $1,600": HUD fair market rents where published, else the Census survey. */
export function bedsLine(r: RentPicture): string | null {
  const hud = r.rentHud?.beds, census = r.rentPaid?.reliable ? r.rentPaid.beds : null
  const beds = hud && Object.keys(hud).length ? hud : census
  if (!beds) return null
  const common = ['1', '2', '3'].filter((k) => beds[k] != null)     // keep it to one short line
  const keys = common.length ? common : Object.keys(beds).sort()
  if (!keys.length) return null
  const line = keys.map((k) => `${bed(k)} ${usd(beds[k])}`).join(' · ')
  return beds === hud ? `${line} (HUD${r.rentHud?.year ? ` FY${r.rentHud.year}` : ''}, recent movers)` : `${line} (Census survey ${r.rentPaid?.period ?? ''})`
}

/** Where an area holds under this share of its ZIP codes' sales, its ZIP-wide rent is shown muted. */
export const ZIP_SHARE_MIN = 25
export const ZIP_NOTE = 'Rent is for the whole ZIP code, not this neighborhood.'
/** The ZIP-wide rent says little about this area: it holds a small part of the ZIP's sales. */
export const rentMuted = (r: { rentZipShare?: number | null }) => r.rentZipShare != null && r.rentZipShare < ZIP_SHARE_MIN
/** What tenants report paying, shown as a second figure beside a new-lease headline (never averaged with it). */
export const paidBeside = (r: RentPicture): number | null =>
  r.rentBasis === 'asking' && r.rentPaid?.reliable && r.rentPaid.today != null ? r.rentPaid.today : null

/** The figures behind the headline, one short line each. */
export function rentLines(r: WithRent, city?: WithRent | null): string[] {
  const out: string[] = []
  const p = r.rentPaid
  if (r.rentAsking != null) out.push(`New leases ${usd(r.rentAsking)}${r.rentYoY != null ? ` · ${r.rentYoY >= 0 ? 'up' : 'down'} ${Math.abs(r.rentYoY).toFixed(1)}% in a year` : ''}`)
  else if (r.rentYoY != null) out.push(`Asking rents ${pct(r.rentYoY)} in a year`)
  if (p?.reliable && p.today != null) out.push(`Tenants pay ${usd(p.today)} (Census, brought to today)`)
  else if (p?.reliable) out.push(`Tenants paid ${usd(p.value)} (Census survey ${p.period})`)
  const beds = bedsLine(r)
  if (beds) out.push(beds)
  if (r.rentBasis === 'blend') out.push('Shown: the midpoint of the two')
  else if (paidBeside(r) != null) out.push('Shown: new leases')
  const dated = yieldRentLine(r)
  if (dated && r.yield != null) out.push(`${dated}, for the ${r.yieldYear} yield`)
  const metro = city?.rentHud?.metroWide && !r.rentHud ? city.rentHud : null
  if (metro?.beds['2'] != null) out.push(`HUD fair rent, whole metro: 2 bd ${usd(metro.beds['2'])}${metro.year ? ` (FY${metro.year})` : ''}`)
  if (city?.rent != null) out.push(`City ${usd(city.rent)}`)
  return out
}

/** "$1,330/mo", or "$2,900/mo new leases" where the headline is the asking rent and a tenant figure sits beside it. */
export const rentValue = (r: WithRent) => (r.rent == null ? 'no estimate' : `${usd(r.rent)}/mo`)

/** "5.1–6.4% from what tenants pay to asking rents", when the rent has a range. */
export function yieldRange(r: WithRent): string | null {
  if (r.yieldLow == null || r.yieldHigh == null) return null
  return `${r.yieldLow.toFixed(1)}–${r.yieldHigh.toFixed(1)}% from what tenants pay to new-lease asking rents`
}
