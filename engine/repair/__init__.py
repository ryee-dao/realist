"""Reader repair: when a listing reader breaks because a site changed its page (never because the site refused us), a
cloud job drafts a fix and opens a pull request for the owner to approve. Never a push to main, never a merge.

    gate.py        the gate: what keeps a bad patch out (path, secret, leak and test-weakening checks, the sandboxed
                   unit suite and sanity read). The job may NEVER edit it (gate.PROTECTED), nor the workflow.
    candidates.py  which site, if any, needs a repair (the candidate rule) and the job's memory of its attempts
    fetch.py       one paced, robots-checked read of the reader's first search page and at most one listing page
    job.py         the steps: select, fetch, the Claude call, outcome notes, the pull request text, the dry run (canary)

See README, "Reader repair", and .github/workflows/reader-repair.yml. This file stays free of imports: the gate's own
process must never load reader code.
"""
