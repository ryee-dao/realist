// Bringing a row into view inside its own scroll box, never the page. Element.scrollIntoView scrolls every scrolling
// ancestor, the window included; these set only the box's scrollTop.

export interface Span { top: number; height: number }

/** The box's scrollTop that shows the whole row, moving as little as possible: unchanged when the row is already in
 *  view, else just far enough to bring its top (or bottom) inside, `pad` pixels from the edge. `view.top` is the box's
 *  current scrollTop and `view.height` its visible height; `row.top` is the row's offset in the box's content.
 *  `max` is the largest scrollTop the box allows. */
export function scrollTopFor(view: Span, row: Span, max: number, pad: { top?: number; bottom?: number } = {}): number {
  const pt = pad.top ?? 0, pb = pad.bottom ?? 0
  let next = view.top
  if (row.top - pt < view.top) next = row.top - pt
  else if (row.top + row.height + pb > view.top + view.height) next = row.top + row.height + pb - view.height
  return Math.round(Math.max(0, Math.min(max, next)))
}

/** Scroll `box` (smoothly, unless the visitor asks for less motion) so `row` is in view; the page does not move. */
export function revealInBox(box: HTMLElement | null, row: HTMLElement | null, pad?: { top?: number; bottom?: number }) {
  if (!box || !row) return
  const b = box.getBoundingClientRect(), r = row.getBoundingClientRect()
  const top = scrollTopFor({ top: box.scrollTop, height: box.clientHeight }, { top: r.top - b.top + box.scrollTop, height: r.height },
    box.scrollHeight - box.clientHeight, pad)
  if (top === box.scrollTop) return
  const smooth = !window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
  box.scrollTo({ top, behavior: smooth ? 'smooth' : 'auto' })
}
