import { City } from '../lib/data'
import { monthLabel } from '../lib/format'

/** The city's page on the reassessment wait (San Francisco Office of the Assessor-Recorder). */
export const WAIT_URL = 'https://www.sf.gov/waiting-for-a-new-assessed-value'

/** Why a tax-roll city's newest prices are old, in two sentences (San Francisco; engine/sources/san_francisco.py).
 *  The newest month comes from the data. */
export default function RollNote({ city }: { city: Pick<City, 'through'> }) {
  const newest = city.through.endsWith('-12') ? city.through.slice(0, 4) : monthLabel(city.through)
  return <>Prices are estimated from the tax roll, so the newest are from {newest}. The city records a sale quickly but takes about two years to set the home’s new taxable value, and that value is where these prices come from (<a href={WAIT_URL} target="_blank" rel="noopener noreferrer">why the wait</a>).</>
}
