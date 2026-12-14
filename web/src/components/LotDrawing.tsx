// A listing's lot among its neighbours, from public parcel outlines (engine/lot_drawings.py writes
// <city>/listing-lots.json): north up, the home's lot in the middle. No labels, no streets named, no photos.
import { useEffect, useState } from 'react'
import { useData } from '../lib/data'

export type Lot = { home: string; near: string }
export type LotsDoc = { city: string; box: [number, number]; lots: Record<string, Lot> }

/** The drawing, 132 by 96; a plain paper block of the same size when there is none (no position, no parcel matched,
 *  or the file not read yet). Decorative: the row's address says which home it is. */
export function LotDrawing({ lot }: { lot: Lot | undefined }) {
  if (!lot) return <span className="lot lot-none" aria-hidden="true" />
  return <svg className="lot" viewBox="0 0 1320 960" width="132" height="96" aria-hidden="true" focusable="false">
    <rect className="lot-ground" width="1320" height="960" />
    <path className="lot-near" d={lot.near} vectorEffect="non-scaling-stroke" />
    <path className="lot-home" d={lot.home} vectorEffect="non-scaling-stroke" />
  </svg>
}

/** The city's drawings, fetched once the list has rendered (pass null until then) so they never delay the page.
 *  A missing or unreadable file gives null and no error: every row then shows the paper block. */
export function useLots(cityId: string | null): LotsDoc | null {
  const [go, setGo] = useState(false)
  useEffect(() => {
    if (!cityId) return
    const t = setTimeout(() => setGo(true), 0)   // after the list's first paint
    return () => clearTimeout(t)
  }, [cityId])
  const { data } = useData<LotsDoc>(cityId && go ? `${cityId}/listing-lots.json` : null)
  return data && typeof data.lots === 'object' && data.lots ? data : null
}
