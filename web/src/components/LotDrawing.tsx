// A listing's lot among its neighbours, from public parcel outlines (engine/lot_drawings.py writes
// <city>/listing-lots.json): north up, the home's lot in the middle. No labels, no streets named, no photos.
import { useEffect, useState } from 'react'
import { useData } from '../lib/data'

export type Lot = { home: string; near: string }
export type LotsDoc = { city: string; box: [number, number]; lots: Record<string, Lot> }
/** The engine's box today (lot_drawings.BOX), for a file without a readable one. */
const BOX: [number, number] = [1320, 960]

/** The drawing, 132 by 96; a plain paper block of the same size when there is none (no position, no parcel matched,
 *  or the file not read yet). Decorative: the row's address says which home it is. */
export function LotDrawing({ lot, box = BOX }: { lot: Lot | undefined; box?: [number, number] }) {
  if (!lot) return <span className="lot lot-none" aria-hidden="true" />
  return <svg className="lot" viewBox={`0 0 ${box[0]} ${box[1]}`} width="132" height="96" aria-hidden="true" focusable="false">
    <rect className="lot-ground" width={box[0]} height={box[1]} />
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
  if (!data || typeof data.lots !== 'object' || !data.lots) return null
  const b = data.box
  const box: [number, number] = Array.isArray(b) && b.length === 2 && b.every((v) => typeof v === 'number' && v > 0) ? b : BOX
  return { ...data, box }
}
