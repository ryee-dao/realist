// The row's headline on New listings: a written one from the engine when it publishes one (`card.headline`,
// engine/listing_summary.py), else a plain one built only from facts the row already shows, so it claims nothing more.
import type { Card } from '../components/listingParts'

/** Home types that are adjectives in the listing data, worded as a noun so the headline is not a fragment. */
const NOUN: Record<string, string> = {
  'single family': 'single-family home', 'multi-family': 'multi-family home', commercial: 'commercial property',
  'manufactured mobile': 'manufactured mobile home', 'manufactured in park': 'manufactured home in a park',
}
const MANUFACTURED = /manufactured|mobile/i

/** The home type the row's facts show: the listing's own words (`homeType` before `type`), but a manufactured or mobile
 *  home always says so, whichever field holds it ("Manufactured home", or "Manufactured home in a park"), "Other" reads
 *  "Other type", and a listing with neither "Type not given". */
export function typeLabel(f: { homeType?: string | null; type?: string | null }): string {
  const both = `${f.homeType ?? ''} ${f.type ?? ''}`
  if (MANUFACTURED.test(both)) return /\bpark\b/i.test(both) ? 'Manufactured home in a park' : 'Manufactured home'
  const given = f.homeType ?? f.type ?? null
  if (!given) return 'Type not given'
  return given.trim().toLowerCase() === 'other' ? 'Other type' : given
}

/** "3-bed row house", "1,368 sq ft single family", "Condo"; "Home for sale" when the listing gives none of these.
 *  The home type is the one the facts line shows (`homeType` before `type`), adjectives made nouns ("single-family
 *  home"); a bed count of 0 is not read as a claim. */
export function plainHeadline(c: Pick<Card, 'facts'>): string {
  const f = c.facts
  const given = MANUFACTURED.test(`${f.homeType ?? ''} ${f.type ?? ''}`) ? typeLabel(f) : f.homeType ?? f.type ?? null
  const type = given ? NOUN[given.toLowerCase()] ?? given : null
  const size = f.beds ? `${f.beds}-bed` : f.sqft ? `${f.sqft.toLocaleString('en-US')} sq ft` : null
  if (size) return `${size} ${type ? type.toLowerCase() : 'home'}`
  return type ? type.charAt(0).toUpperCase() + type.slice(1).toLowerCase() : 'Home for sale'
}

export const headlineOf = (c: Pick<Card, 'facts' | 'headline'>): string => c.headline ?? plainHeadline(c)
