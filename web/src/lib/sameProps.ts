/** A React.memo comparator: the props are the same when every one is identical except the named event handlers. Those
 *  are only called on a click or hover, never while drawing, so a fresh copy made by the parent's render need not draw
 *  the row again. Anything called while drawing (a tip's text, a date's age) is compared like any other prop, so its
 *  maker must keep it identical while what it reads is unchanged (useCallback). */
export function sameExcept<P extends object>(handlers: readonly (keyof P)[]): (a: Readonly<P>, b: Readonly<P>) => boolean {
  return (a, b) => {
    const keys = new Set([...Object.keys(a), ...Object.keys(b)] as (keyof P)[])
    for (const k of keys) if (!handlers.includes(k) && !Object.is(a[k], b[k])) return false
    return true
  }
}
