import { useEffect, useRef } from 'react'
import L from 'leaflet'
import { keepTipsInside } from '../lib/mapTip'
import { City, Grid } from '../lib/data'
import { cssVar, Theme } from '../lib/hooks'
import { touchFriendly } from './MapView'

/** How one area's cells are filled. `color` must be a resolved colour (canvas cannot read CSS variables). `edge`: in
 *  the plat look, the colour of the area's own lot lines (default the paper colour). */
export interface SectionFill { color: string; opacity?: number; edge?: string }

/**
 * Neighbourhoods drawn as filled sections: each area is the grid cells (grid.json) it holds, small squares in its colour,
 * with the selected area outlined. Used by the Crime and Find areas pages.
 * `fillOf` and `tipOf` take an index into areas.json; return null from `fillOf` to leave an area unfilled.
 * Memoise both (they are effect dependencies) and include the theme in their inputs so colours follow it.
 */
export default function SectionMap({ city, theme, grid, fillOf, tipOf, selected, onSelect, marked, className = '', height, look }: {
  city: City; theme: Theme; grid: Grid
  fillOf: (areaIndex: number) => SectionFill | null
  tipOf: (areaIndex: number) => string   // HTML; escape any text with escapeHtml
  selected: number | null; onSelect: (areaIndex: number) => void
  marked?: number[]   // areas outlined in a dashed line (the watchlist)
  className?: string; height?: number
  /** The plat look (Find areas): thin paper-coloured lines between areas, the selected area in the survey flag, and
   *  the city fitted into the room the sheets beside it leave (`pad`: pixels kept clear at the left, right, top and bottom; the city
   *  is fitted again when it changes, as when the layout crosses a breakpoint). `fade`: a veil between the street tiles and
   *  the areas, held still over the map as it is moved, for the page's CSS to fade the streets toward the ground
   *  (.map-fade, styles/finder.css). */
  look?: { plat: true; pad?: { left: number; right: number; top?: number; bottom?: number }; fade?: boolean }
}) {
  const el = useRef<HTMLDivElement>(null)
  const map = useRef<L.Map | null>(null)
  const fill = useRef<L.LayerGroup | null>(null)
  const outline = useRef<L.LayerGroup | null>(null)
  const marks = useRef<L.LayerGroup | null>(null)
  const lines = useRef<L.LayerGroup | null>(null)
  const renderer = useRef<L.Canvas | null>(null)
  const select = useRef(onSelect)
  select.current = onSelect
  const tip = useRef(tipOf)
  tip.current = tipOf

  useEffect(() => {
    const m = L.map(el.current!, { scrollWheelZoom: false, zoomSnap: 0.5 }).setView(city.center, city.zoom)
    keepTipsInside(m)
    L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors', maxZoom: 17,
    }).addTo(m)
    m.on('click', () => m.scrollWheelZoom.enable())
    m.on('mouseout', () => m.scrollWheelZoom.disable())
    touchFriendly(m)
    renderer.current = L.canvas({ padding: 0.5 })
    fill.current = L.layerGroup().addTo(m)
    lines.current = L.layerGroup().addTo(m)
    marks.current = L.layerGroup().addTo(m)
    outline.current = L.layerGroup().addTo(m)
    map.current = m
    if (look?.fade) {
      // over the tiles (200) and under the areas (400); kept over the map's box as the map is dragged or zoomed
      const pane = m.createPane('fade')
      pane.style.zIndex = '250'; pane.style.pointerEvents = 'none'
      const veil = L.DomUtil.create('div', 'map-fade', pane)
      const keep = () => { const s = m.getSize(); L.DomUtil.setPosition(veil, m.containerPointToLayerPoint([0, 0])); veil.style.width = `${s.x}px`; veil.style.height = `${s.y}px` }
      m.on('move zoomend viewreset resize', keep)
      keep()
    }
    // a map in a pane that changes size (pinned beside the page on wide screens, a block on top below) is re-measured
    const ro = new ResizeObserver(() => m.invalidateSize())
    ro.observe(el.current!)
    return () => {
      ro.disconnect()
      // a recolour queued for the next frame must not draw on the removed canvas (React's dev double mount does this)
      const queued = (renderer.current as unknown as { _redrawRequest?: number } | null)?._redrawRequest
      if (queued) L.Util.cancelAnimFrame(queued)
      m.remove(); map.current = null
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // Fit the city to the map, clear of any sheets over it; again whenever that room changes.
  const padL = look?.pad?.left, padR = look?.pad?.right, padT = look?.pad?.top ?? 16, padB = look?.pad?.bottom ?? 16
  useEffect(() => {
    const m = map.current!
    const g = grid.columns
    const pts: L.LatLngTuple[] = []
    for (let i = 0; i < g.lat.length; i++) if (g.area[i] >= 0) pts.push([g.lat[i], g.lon[i]])
    if (!pts.length) return
    m.invalidateSize()
    m.fitBounds(L.latLngBounds(pts), padL != null && padR != null ? { paddingTopLeft: [padL, padT], paddingBottomRight: [padR, padB], animate: false } : { padding: [8, 8], animate: false })
  }, [grid, padL, padR, padT, padB])

  // Each area is one shape made of its grid squares (one layer per area, not per square: some 100 to 300 layers rather
  // than 1,500 to 3,500, which is most of the time a slow device spends building and fitting the map). Built once per
  // grid; a change of weights or theme only recolours them (one canvas redraw).
  const cells = useRef<{ rect: L.Polygon; ai: number }[]>([])
  useEffect(() => {
    const group = fill.current!
    group.clearLayers()
    const g = grid.columns
    const h = grid.cell / 2
    const squares = new Map<number, L.LatLngTuple[][][]>()
    for (let i = 0; i < g.lat.length; i++) {
      const ai = g.area[i]
      if (ai < 0) continue
      const la = g.lat[i], lo = g.lon[i]
      const ring: L.LatLngTuple[] = [[la - h, lo - h], [la + h, lo - h], [la + h, lo + h], [la - h, lo + h]]
      const list = squares.get(ai)
      if (list) list.push([ring]); else squares.set(ai, [[ring]])
    }
    const out: { rect: L.Polygon; ai: number }[] = []
    squares.forEach((rings, ai) => {
      const rect = L.polygon(rings, { renderer: renderer.current!, stroke: false, fillOpacity: 0 })
        .bindTooltip(() => tip.current(ai), { className: 'map-tip', sticky: true })
        .on('click', (e) => { L.DomEvent.stopPropagation(e); select.current(ai) })
        .addTo(group)
      out.push({ rect, ai })
    })
    cells.current = out
  }, [grid])

  useEffect(() => {
    const none = cssVar('--surface-2')
    for (const { rect, ai } of cells.current) {
      const f = fillOf(ai)
      const fillColor = f ? f.color : none, fillOpacity = f ? f.opacity ?? 0.85 : 0
      if (rect.options.fillColor !== fillColor || rect.options.fillOpacity !== fillOpacity) rect.setStyle({ fillColor, fillOpacity })
    }
  }, [grid, fillOf, theme])

  // The plat look: every area's edge in a thin line, like lot lines on a survey plat: paper-coloured, or the area's own
  // `edge` colour (drawn last, so it shows where it meets a paper line). Redrawn only when the areas' edge colours change.
  const plat = look?.plat === true
  const drawnEdges = useRef('')
  useEffect(() => {
    const group = lines.current!
    const byColor = new Map<string, number[]>()
    if (plat) {
      const paper = cssVar('--paper')
      for (const ai of new Set(grid.columns.area)) {
        if (ai < 0) continue
        const c = fillOf(ai)?.edge ?? paper
        byColor.set(c, [...(byColor.get(c) ?? []), ai])
      }
    }
    const key = JSON.stringify([...byColor])
    if (key === drawnEdges.current) return
    drawnEdges.current = key
    group.clearLayers()
    const paper = cssVar('--paper')
    const order = [...byColor.keys()].sort((a, b) => (a === paper ? -1 : b === paper ? 1 : 0))
    for (const c of order) {
      const segs = edges(grid, byColor.get(c)!)
      if (segs.length) L.polyline(segs, { renderer: renderer.current!, color: c, weight: 1, interactive: false }).addTo(group)
    }
  }, [grid, fillOf, theme, plat])

  // Outline the selected area: draw only the cell edges that border another area.
  useEffect(() => {
    const group = outline.current!
    group.clearLayers()
    if (selected == null) return
    const segs = edges(grid, [selected])
    if (segs.length) L.polyline(segs, { renderer: renderer.current!, color: cssVar(plat ? '--flag' : '--text'), weight: 2.5, interactive: false }).addTo(group)
  }, [grid, selected, theme, plat])

  const markKey = (marked ?? []).join(',')
  useEffect(() => {
    const group = marks.current!
    group.clearLayers()
    if (!marked?.length) return
    const segs = edges(grid, marked)
    if (segs.length) L.polyline(segs, { renderer: renderer.current!, color: cssVar('--warn'), weight: 2.5, dashArray: '5 4', interactive: false }).addTo(group)
  }, [grid, markKey, theme])   // eslint-disable-line react-hooks/exhaustive-deps

  return <div ref={el} className={`map ${className}`} style={height ? { height } : undefined} />
}

/** The cell edges of these areas that border another area (each area outlined on its own). */
function edges(grid: Grid, areas: number[]): L.LatLngTuple[][] {
  const g = grid.columns
  const s = grid.cell
  const h = s / 2
  const want = new Set(areas)
  const key = (ai: number, la: number, lo: number) => `${ai}:${Math.round(la / s)},${Math.round(lo / s)}`
  const mine = new Set<string>()
  for (let i = 0; i < g.lat.length; i++) if (want.has(g.area[i])) mine.add(key(g.area[i], g.lat[i], g.lon[i]))
  const segs: L.LatLngTuple[][] = []
  for (let i = 0; i < g.lat.length; i++) {
    const ai = g.area[i]
    if (!want.has(ai)) continue
    const la = g.lat[i], lo = g.lon[i]
    if (!mine.has(key(ai, la + s, lo))) segs.push([[la + h, lo - h], [la + h, lo + h]])
    if (!mine.has(key(ai, la - s, lo))) segs.push([[la - h, lo - h], [la - h, lo + h]])
    if (!mine.has(key(ai, la, lo + s))) segs.push([[la - h, lo + h], [la + h, lo + h]])
    if (!mine.has(key(ai, la, lo - s))) segs.push([[la - h, lo - h], [la + h, lo - h]])
  }
  return segs
}

export { escapeHtml } from '../lib/safeUrl'
