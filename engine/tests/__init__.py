# Engine tests behave the same on a laptop and in GitHub Actions: the publish switch's "public build" (which Actions
# turns on through GITHUB_ACTIONS) is off unless a test turns it on itself (engine/listing_sources/publishing.py).
from engine.listing_sources import publishing as _publishing

_publishing.OVERRIDE = False
