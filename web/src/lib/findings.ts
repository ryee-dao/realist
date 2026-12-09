// Photo findings the site counts and shows by default. A finding is "low confidence" when the photo reading's own
// confidence in it was low (engine LOW_CONFIDENCE, flagged lowConfidence / low). It passed the same crop check as any
// other finding; it is hidden unless the reader asks for it, and never counted in a headline, filter or sort.

/** The card's photo block, as far as counting goes (listingParts Card['photo']). */
export type PhotoCounts = { findings: number; clearFindings?: number; allLow?: boolean }

/** Findings the photo reading is sure of: the engine's clearFindings; for files built before it, none when every
 *  finding is low confidence, else every finding. */
export function clearCount(p: PhotoCounts | null | undefined): number {
  if (!p) return 0
  if (typeof p.clearFindings === 'number') return p.clearFindings
  return p.allLow ? 0 : p.findings ?? 0
}

/** A detail-file finding, as far as the toggle goes. */
export type Flagged = { lowConfidence?: boolean; rooms?: number }

/** The findings to list: the clear ones, and the low-confidence ones too when asked for. */
export function shownFindings<T extends Flagged>(findings: T[], showLow: boolean): T[] {
  return showLow ? findings : findings.filter((f) => !f.lowConfidence)
}

/** How many findings the "Show low confidence (N)" toggle holds, counted as the headline counts (one per room). */
export function lessClearCount(findings: Flagged[]): number {
  return findings.reduce((n, f) => n + (f.lowConfidence ? f.rooms || 1 : 0), 0)
}

/** The card's crops shown without asking: clear ones only, so a low-confidence crop's image is never requested. */
export function clearCrops<T extends { low?: boolean }>(crops: T[]): T[] {
  return crops.filter((x) => !x.low)
}

// ---- photo inconsistencies: what differs between two photos of the same room (engine photo_inconsistencies) ----
// They are findings: clear ones show and are counted in "N findings in photos" (the engine puts them in clearFindings,
// listing_cards INCONSISTENCIES_COUNT_AS_FINDINGS), low-confidence ones wait behind the toggle uncounted (their crops
// are not requested until then). They keep the purple mark and a group of their own, whose heading shows its own
// count. The words never name or imply a cause; they state what differs.

/** One crop of a difference pair: a small part of one of the two photos, captioned "Photo A" or "Photo B". */
export type PairCrop = { src: string; mark?: { x: number; y: number; w: number; h: number } | null; caption: string
  /** the crop's share of its photo's area (at most a quarter; the publish guard checks it) */
  share?: number }
/** A detail-file photo inconsistency: the observed fact, e.g. "Room is empty in one photo and furnished in the other",
 *  with its crop pair when one could be cut within the crop limits. */
export type Inconsistency = { text: string; confidence: number | null; lowConfidence?: boolean; room?: string | null; crops?: PairCrop[] }

/** The group heading with its own count: "Photo inconsistencies (2)". */
export const oddHead = (n: number) => `${ODD_HEAD} (${n})`
/** The group's heading in the Findings tab. */
export const ODD_HEAD = 'Photo inconsistencies'
/** The purple mark's label and tooltip beside each line. */
export const ODD_MSG = 'Visual inconsistency in a photo'
/** A crop pair's crops, in order, as the panel shows and enlarges them (low-confidence ones only when asked for). */
export function pairCrops(items: Inconsistency[]): { item: Inconsistency; crop: PairCrop }[] {
  return items.flatMap((item) => (item.crops?.length === 2 ? item.crops.map((crop) => ({ item, crop })) : []))
}
/** The inconsistencies the panel may list: those with their two crops. A line without its images is never shown (the
 *  engine no longer publishes one; files built before that may still carry them). */
export const pairedOnly = (items: Inconsistency[]): Inconsistency[] => items.filter((x) => x.crops?.length === 2)
/** The purple mark's label and tooltip beside a card's count. */
export const ODD_CARD = 'A photo has a visual inconsistency'

/** Whether the card's count includes a clear photo inconsistency (files built before them: no). */
export const hasClearInconsistency = (p: { inconsistencies?: number } | null | undefined): boolean => (p?.inconsistencies ?? 0) > 0

/** The listing's own photo label (its "virtually staged" / "digitally altered" disclosure), always worded as the
 *  listing's statement, never as ours. The card data says "Listing says: …"; card files built before 2026-12-09 say
 *  "Photos virtually staged (labelled)" until they are rebuilt, so both are recognised. */
const LABEL_NOTE_OLD = 'Photos virtually staged'
export const LABEL_NOTE_PREFIX = 'Listing says: '
export const isPhotoLabelNote = (x: { kind?: string; text: string }): boolean =>
  x.kind === 'photo' && (x.text.startsWith(LABEL_NOTE_PREFIX) || x.text.startsWith(LABEL_NOTE_OLD))
/** The words shown for such a note: the card's own, or for an older file the same note in today's words. */
export const photoLabelNote = (text: string): string =>
  text.startsWith(LABEL_NOTE_OLD) ? `${LABEL_NOTE_PREFIX}virtually staged` : text
/** The label as printed in a photo or written in the description, quoted as the listing's. */
export const listingLabel = (label: string): string => `Listing label: “${label}”`
