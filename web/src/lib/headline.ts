// The row's headline on New listings: a written one from the engine when it publishes one (`card.headline`,
// engine/listing_summary.py), else a plain one built only from facts the row already shows, so it claims nothing more.
import type { Card } from '../components/listingParts'

/** "3-bed row house", "1,368 sq ft single family", "Condo"; "Home for sale" when the listing gives none of these.
 *  The home type is the one the facts line shows (`homeType` before `type`); a bed count of 0 is not read as a claim. */
export function plainHeadline(c: Pick<Card, 'facts'>): string {
  const f = c.facts
  const type = f.homeType ?? f.type ?? null
  const size = f.beds ? `${f.beds}-bed` : f.sqft ? `${f.sqft.toLocaleString('en-US')} sq ft` : null
  if (size) return `${size} ${type ? type.toLowerCase() : 'home'}`
  return type ? type.charAt(0).toUpperCase() + type.slice(1).toLowerCase() : 'Home for sale'
}

export const headlineOf = (c: Pick<Card, 'facts' | 'headline'>): string => c.headline ?? plainHeadline(c)
