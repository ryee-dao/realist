"""The shape of .github/workflows/listing-summaries.yml and what moved out of photo-tags.yml (text checks; the YAML
checks run where PyYAML is installed)."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WF = ROOT / ".github" / "workflows"
SUMMARIES = (WF / "listing-summaries.yml").read_text()
PHOTO = (WF / "photo-tags.yml").read_text()

try:
    import yaml
except ImportError:      # the text checks below still run
    yaml = None


def steps(text):
    """[(name or uses, step text)] of the (single) job's steps, in order."""
    body = text[text.index("    steps:\n"):]
    parts = re.split(r"\n      - ", body)[1:]
    out = []
    for p in parts:
        m = re.search(r"(?:name|uses): ([^\n]+)", p)
        out.append((m.group(1).strip() if m else "", p))
    return out


def step(text, name):
    found = [t for n, t in steps(text) if n == name]
    assert len(found) == 1, name
    return found[0]


class ListingSummariesWorkflowTests(unittest.TestCase):
    def test_triggers_concurrency_and_timeout(self):
        head = SUMMARIES[:SUMMARIES.index("\njobs:")]
        self.assertIn('  workflow_run:\n    workflows: ["Harvest live listings"]\n    types: [completed]', head)
        self.assertIn("  workflow_dispatch:\n    inputs:\n      summary_calls:", head)
        self.assertIn("      summary_minutes:", head)
        self.assertIn("concurrency:\n  group: listing-summaries\n  cancel-in-progress: false", head)
        self.assertIn("permissions: {}", head)
        self.assertIn("timeout-minutes: ${{ github.event_name == 'workflow_dispatch' && 240 || 60 }}", SUMMARIES)
        self.assertIn("if: github.event_name != 'workflow_run' || github.event.workflow_run.conclusion == 'success'",
                      SUMMARIES)

    def test_the_hourly_slot_is_offset_from_every_other_timer(self):
        mine = re.findall(r'cron: "([^"]+)"', SUMMARIES)
        self.assertEqual(mine, ["11 * * * *"])
        others = set()
        for f in WF.glob("*.yml"):
            if f.name != "listing-summaries.yml":
                for cron in re.findall(r'cron: "([^"]+)"', f.read_text()):
                    others |= {int(m) for m in cron.split()[0].split(",")}
        self.assertNotIn(11, others)

    def test_least_privilege_and_pinned_actions(self):
        self.assertIn("    permissions:\n      contents: write", SUMMARIES)
        perms = SUMMARIES[SUMMARIES.index("    permissions:\n"):SUMMARIES.index("    env:\n")]
        self.assertEqual(sorted(re.findall(r"^      ([a-z-]+): ", perms, re.M)), ["contents", "pages"])
        self.assertIn("pages: read", perms)
        pinned = {}
        for f in WF.glob("*.yml"):
            if f.name != "listing-summaries.yml":
                for action, sha in re.findall(r"uses: ([\w./-]+)@([0-9a-f]{40})", f.read_text()):
                    pinned.setdefault(action, set()).add(sha)
        uses = re.findall(r"uses: (\S+)", SUMMARIES)
        self.assertTrue(uses)
        for u in uses:
            action, _, sha = u.partition("@")
            self.assertRegex(sha, r"^[0-9a-f]{40}$", u)
            self.assertIn(sha, pinned.get(action, ()), u)       # the same SHA the other workflows use

    def test_no_input_or_secret_is_interpolated_into_a_script(self):
        for name, text in steps(SUMMARIES):
            run = text[text.index("run:"):] if "run:" in text else ""
            self.assertNotIn("inputs.", run, name)
            self.assertNotIn("secrets.", run, name)
        self.assertIn("SUMMARY_CALLS: ${{ inputs.summary_calls || '15' }}", SUMMARIES)
        check = step(SUMMARIES, "Check the run settings")
        self.assertIn('case "$SUMMARY_CALLS$SUMMARY_MINUTES" in \'\'|*[!0-9]*)', check)

    def test_secrets_only_in_the_steps_that_need_them(self):
        owners = {}
        for name, text in steps(SUMMARIES):
            for secret in re.findall(r"secrets\.(\w+)", text):
                owners.setdefault(secret, []).append(name)
        self.assertEqual(owners, {"REALIST_CACHE_KEY": ["Open the listings cache"],
                                  "CLAUDE_CODE_OAUTH_TOKEN": ["Summarise listing descriptions"]})

    def test_the_summary_step_keeps_its_arguments_and_the_order(self):
        names = [n for n, _ in steps(SUMMARIES)]
        order = ["Check out the data branch", "Install Claude Code", "Open the listings cache",
                 "Fetch the site's listing cards", "Summarise listing descriptions",
                 "Check that no held photo reaches the data branch", "Save the summaries"]
        self.assertEqual([n for n in names if n in order], order)
        run = step(SUMMARIES, "Summarise listing descriptions")
        self.assertIn("python -m engine.listing_summary --output photo-data --listings harvested-listings", run)
        self.assertIn('--cache-dir store/listing-analysis --run-calls "$SUMMARY_CALLS" --max-calls "$SUMMARY_CALLS" '
                      '--max-minutes "$SUMMARY_MINUTES"', run)
        self.assertIn('|| echo "::warning::', run)
        self.assertIn(".github/claude-code-version", step(SUMMARIES, "Install Claude Code"))
        self.assertIn("bash .github/scripts/sealed-cache.sh open harvested-listings sealed/listings",
                      step(SUMMARIES, "Open the listings cache"))
        guard = step(SUMMARIES, "Check that no held photo reaches the data branch")
        self.assertIn("python -m engine.photo_hold --check photo-data --check-store store/listing-analysis", guard)
        self.assertIn("python -m engine.listing_sources.publishing --check store/listing-analysis", guard)

    def test_place_and_headline_inputs_pass_through_with_safe_defaults(self):
        head = SUMMARIES[:SUMMARIES.index("\njobs:")]
        for name in ("places", "headline_places", "headline_max"):
            self.assertRegex(head, rf'      {name}:\n        description: "[^"]+"\n        default: ""\n', name)
        # blank on the timer: no flag passed, so the scheduled run is the module's defaults exactly
        self.assertIn("PLACES: ${{ inputs.places || '' }}", SUMMARIES)
        self.assertIn("HEADLINE_PLACES: ${{ inputs.headline_places || '' }}", SUMMARIES)
        self.assertIn("HEADLINE_MAX: ${{ inputs.headline_max || '' }}", SUMMARIES)
        run = step(SUMMARIES, "Summarise listing descriptions")
        self.assertIn('${PLACES:+--places "$PLACES"}', run)
        self.assertIn('${HEADLINE_PLACES:+--headline-places "$HEADLINE_PLACES"}', run)
        self.assertIn('${HEADLINE_MAX:+--headline-max "$HEADLINE_MAX"}', run)
        check = step(SUMMARIES, "Check the run settings")
        self.assertIn('case "$HEADLINE_MAX" in *[!0-9]*)', check)
        self.assertIn('case "$PLACES,$HEADLINE_PLACES" in *[!a-z,-]*)', check)

    def test_it_saves_only_its_own_files_never_forced(self):
        save = step(SUMMARIES, "Save the summaries")
        self.assertIn("if: always() && steps.guard.outcome == 'success'", save)
        self.assertIn("python3 .github/scripts/save_store.py store", save)
        self.assertEqual(re.findall(r"--path (\S+)", save), ["listing-analysis/summaries",
                                                             "listing-analysis/usage-ledger.jsonl",
                                                             "listing-analysis/repair-health.json"])
        self.assertNotIn("--force", SUMMARIES)
        self.assertNotIn("git push", SUMMARIES)

    def test_a_run_the_watchdog_started_starts_the_site_build_when_it_saved(self):
        # the workflow token's runs start no workflow_run (GitHub), so the pipeline is dispatched with `after`
        self.assertIn("      - id: save\n        name: Save the summaries\n", SUMMARIES)
        self.assertIn("--note listing-analysis/summaries", step(SUMMARIES, "Save the summaries"))   # not the ledger
        summarise = SUMMARIES[SUMMARIES.index("\n  summarise:"):SUMMARIES.index("\n  # A run the schedule watchdog")]
        self.assertNotIn("actions:", summarise)          # the job with the model and the data token never gets it
        self.assertIn("    outputs:\n      # ", summarise)
        self.assertIn("      summaries: ${{ steps.save.outputs.noted }}", summarise)
        build = SUMMARIES[SUMMARIES.index("\n  build:"):]
        self.assertIn("    needs: summarise\n", build)
        self.assertIn("    if: always() && needs.summarise.outputs.summaries == 'true' && "
                      "github.actor == 'github-actions[bot]'", build)
        self.assertIn("    permissions:\n      actions: write      # start the Data pipeline\n    steps:", build)
        self.assertEqual(re.findall(r"^      - name: (.+)$", build, re.M), ["Start the site build"])
        start = step(SUMMARIES, "Start the site build")
        self.assertIn('gh workflow run pipeline.yml --repo "$GITHUB_REPOSITORY" --ref "$REF" -f after="Listing summaries"',
                      start)
        self.assertIn("GH_TOKEN: ${{ github.token }}", start)
        self.assertIn('|| echo "::warning::', start)        # never fails the run: the summaries are saved already
        pipeline = (WF / "pipeline.yml").read_text()
        self.assertIn("      after:\n", pipeline)
        self.assertIn("options: [none, Listing summaries]", pipeline)

    @unittest.skipIf(yaml is None, "PyYAML not installed")
    def test_every_workflow_is_valid_yaml(self):
        for f in sorted(WF.glob("*.yml")):
            doc = yaml.safe_load(f.read_text())
            self.assertIn("jobs", doc, f.name)
        doc = yaml.safe_load(SUMMARIES)
        on = doc[True]          # YAML 1.1 reads the key `on` as True
        self.assertEqual(on["workflow_run"]["workflows"], ["Harvest live listings"])
        inputs = on["workflow_dispatch"]["inputs"]
        self.assertEqual(set(inputs), {"summary_calls", "summary_minutes", "places", "headline_places", "headline_max"})
        self.assertEqual({k: v["default"] for k, v in inputs.items()},
                         {"summary_calls": "15", "summary_minutes": "40", "places": "", "headline_places": "",
                          "headline_max": ""})
        self.assertEqual(doc["concurrency"], {"group": "listing-summaries", "cancel-in-progress": False})
        job = doc["jobs"]["summarise"]
        self.assertEqual(job["permissions"], {"contents": "write", "pages": "read"})
        self.assertEqual(doc["jobs"]["build"]["permissions"], {"actions": "write"})
        names = [s.get("name") for s in job["steps"]]
        self.assertLess(names.index("Summarise listing descriptions"), names.index("Save the summaries"))


class PhotoTagsTests(unittest.TestCase):
    def test_the_summaries_moved_out(self):
        self.assertNotIn("engine.listing_summary", PHOTO)
        self.assertNotIn("summary_calls", PHOTO)
        self.assertNotIn("SUMMARY_", PHOTO)

    def test_it_saves_its_files_but_never_the_summaries(self):
        save = step(PHOTO, "Save the analysis store")
        self.assertIn("if: always() && steps.guard.outcome == 'success'", save)
        self.assertIn("python3 .github/scripts/save_store.py store", save)
        self.assertIn("--path listing-analysis --skip listing-analysis/summaries", save)
        self.assertNotIn("git push", save)
        self.assertIn("id: guard", PHOTO)

    def test_the_tagger_reads_the_ledger_from_the_data_branch_clone(self):
        # the summaries' plan-usage readings reach the tagger through store/ (the data branch), cloned before tagging
        names = [n for n, _ in steps(PHOTO)]
        self.assertLess(names.index("Check out the data branch"), names.index("Tag photos"))
        self.assertIn("--cache-dir store/listing-analysis", step(PHOTO, "Tag photos"))

    @unittest.skipIf(yaml is None, "PyYAML not installed")
    def test_photo_tags_is_valid_yaml_without_summary_inputs(self):
        doc = yaml.safe_load(PHOTO)
        self.assertEqual(set(doc[True]["workflow_dispatch"]["inputs"]), {"limit", "mode"})
        self.assertEqual(doc["jobs"]["tag"]["timeout-minutes"], 150)


if __name__ == "__main__":
    unittest.main()
