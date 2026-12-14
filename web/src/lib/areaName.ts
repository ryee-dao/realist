// Alameda County's area names join two parts with a middle dot ("Rockridge · Oakland"); the site shows no middle dots,
// so they read "Rockridge, Oakland". Done once as a data file is read (data.ts load), so every page, tooltip, picker,
// aria-label and sort sees the shown name; keys, ?area= links and the files themselves keep the original.

/** An area's name as shown: " · " becomes ", ". */
export const areaLabel = (name: string) => name.replace(/\s+·\s+/g, ', ')

/** A data file with its area names shown (areas.json: areas[].name; listing-cards.json: cards[].area.name); any other file as is. */
export function withAreaLabels<T>(path: string, doc: T): T {
  const d = doc as any
  if (path.endsWith('/areas.json') && Array.isArray(d?.areas))
    for (const a of d.areas) if (typeof a?.name === 'string') a.name = areaLabel(a.name)
  if (path.endsWith('/listing-cards.json') && Array.isArray(d?.cards))
    for (const c of d.cards) if (typeof c?.area?.name === 'string') c.area.name = areaLabel(c.area.name)
  return doc
}

/** The area a ?area= link names: by key, else by name as shown or as in the data (an old link may carry the dotted
 *  name), case ignored; null where none matches. */
export function findArea<T extends { key: string; name: string }>(areas: T[], param: string | null): T | null {
  if (param == null) return null
  const want = areaLabel(param).toLowerCase()
  return areas.find((a) => a.key === param) ?? areas.find((a) => a.name.toLowerCase() === want) ?? null
}
