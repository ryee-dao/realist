"""Small, deliberately boring human-pacing helpers for the browser-backed listing readers.

The point is not to defeat a challenge. It is to stop the reader looking like a tight loop: vary the gap between
requests, move the pointer to a control before clicking it, and let a page settle. A refused or challenged page is
still a refusal: callers keep the same cool-down rules.
"""
import random


def delay(pause, base, jitter=0.35):
    """Sleep for a jittered multiple of `base` (never less than 0.1 s)."""
    if base is None or base <= 0:
        return
    spread = max(0.0, min(0.9, float(jitter)))
    pause(max(0.1, random.uniform(base * (1 - spread), base * (1 + spread))))


def settle(session, low=250, high=750):
    """Let a page's own scripts finish for a short, varied moment."""
    session.wait(random.randint(int(low), int(high)))


def scroll(page, steps=1):
    """A small, human-sized scroll or two. Used to make a page look read, not hammered."""
    for _ in range(max(1, int(steps))):
        page.mouse.wheel(0, random.randint(180, 520))
        page.wait_for_timeout(random.randint(120, 320))


def click(session, locator):
    """Move the pointer to a control, hover briefly, then click it."""
    page = session.page
    locator.scroll_into_view_if_needed(timeout=5000)
    box = locator.bounding_box()
    if box:
        x = box["x"] + box["width"] * random.uniform(0.25, 0.75)
        y = box["y"] + box["height"] * random.uniform(0.25, 0.75)
        page.mouse.move(x, y, steps=random.randint(4, 14))
        page.wait_for_timeout(random.randint(120, 350))
    locator.hover()
    page.wait_for_timeout(random.randint(120, 300))
    locator.click()
