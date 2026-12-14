// The city-record line under a listing's facts (New listings rows): how the listing's beds, baths, floor area and type
// compare with the city record the estimate is built from (`estimate.compare`, engine/listing_cards.py), so a reader
// never has to ask whether a figure matched or was missed. The comparison is the engine's; this only words it.
import type { Card } from '../components/listingParts'

/** 'differ': the engine marks the field as different; 'half': the listing's bath count has a half and the record holds
 *  its whole part (2.5 listed, 2 recorded), not a mismatch; 'none': fields the record lacks; 'record': a figure the
 *  record holds that the listing does not state (printed plain, so the line never reads as a match); 'same': the
 *  engine finds them agreeing (a record capped at "3+", floor area under its mismatch rule: the record's own figure). */
export type RecordPart = { text: string; kind: 'same' | 'differ' | 'half' | 'none' | 'record' }
/** 'unchecked': no comparison on the card (no estimate), so nothing is claimed about the record. */
export type RecordLine = { state: 'unchecked' } | { state: 'match' } | { state: 'list'; parts: RecordPart[] }

const and = (xs: string[]) => (xs.length < 2 ? xs.join('') : `${xs.slice(0, -1).join(', ')} and ${xs[xs.length - 1]}`)

export function recordLine(c: Pick<Card, 'facts' | 'estimate'>): RecordLine {
  const cmp = c.estimate?.compare
  if (!cmp) return { state: 'unchecked' }
  const r = cmp.record, l = cmp.listing
  const parts: RecordPart[] = []
  const missing: string[] = []
  const kind = (k: 'beds' | 'baths' | 'sqft'): RecordPart['kind'] => (cmp.differ.includes(k) ? 'differ' : l[k] == null ? 'record' : 'same')
  if (r.beds != null) parts.push({ text: `${r.beds} bd`, kind: kind('beds') })
  else missing.push('beds')
  if (r.baths != null) {
    const lb = Number(l.baths), rb = String(r.baths)
    const half = kind('baths') === 'same' && !rb.endsWith('+') && lb % 1 !== 0 && Math.floor(lb) === Number(rb)
    parts.push({ text: `${rb} ba`, kind: half ? 'half' : kind('baths') })
  } else missing.push('baths')
  if (r.sqft) parts.push({ text: `${Number(r.sqft).toLocaleString('en-US')} sq ft`, kind: kind('sqft') })
  else if (l.sqft) missing.push('floor area')
  if (cmp.differ.includes('type') && r.type) parts.push({ text: String(r.type).toLowerCase(), kind: 'differ' })
  if (missing.length) parts.push({ text: `${and(missing)} not recorded`, kind: 'none' })
  const sameSize = !r.sqft || !l.sqft || Number(r.sqft) === Number(l.sqft)
  return parts.every((p) => p.kind === 'same') && sameSize ? { state: 'match' } : { state: 'list', parts }
}

/** Whether the city's listings are compared with a city record at all (Philadelphia today). Where none is, the page
 *  says so once above the list instead of "Not checked" on every row. */
export const recordsCompared = (cards: Pick<Card, 'estimate'>[]): boolean => cards.some((c) => c.estimate?.compare)
