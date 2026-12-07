import contextlib
import io
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path

from tools import site_manifest as M


def make_site(root):
    files = {"index.json": b'{"cities":[]}', "philadelphia/areas.json": b"[1,2]",
             "nyc/listing-detail/123.json": b"{}", "analysis/crops/nyc/a b.jpg": b"\xff\xd8jpeg"}
    for rel, data in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(data)
    return files


class FakeSite:
    """Serves a folder like the live site: get(url) -> bytes, by path under /data/ (query string ignored)."""

    def __init__(self, root, broken=None, missing=(), flaky=()):
        self.root, self.broken, self.missing, self.flaky, self.calls = Path(root), broken or {}, set(missing), \
            dict.fromkeys(flaky, 1), []

    def __call__(self, url):
        self.calls.append(url)
        rel = M.urllib.parse.unquote(url.split("/data/", 1)[1].split("?", 1)[0])
        if self.flaky.get(rel):
            self.flaky[rel] -= 1
            raise urllib.error.URLError("temporary")
        if rel in self.missing or not (self.root / rel).is_file():
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        return self.broken.get(rel, (self.root / rel).read_bytes())


class Manifest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.site = self.root / "site"
        self.site.mkdir()
        self.files = make_site(self.site)

    def tearDown(self):
        self.tmp.cleanup()

    def test_write_and_verify(self):
        m = M.write(self.site)
        self.assertEqual(m["count"], 4)
        self.assertEqual(sorted(f["path"] for f in m["files"]), sorted(self.files))
        self.assertNotIn("manifest.json", [f["path"] for f in m["files"]])
        self.assertEqual(M.verify(self.site), [])
        (self.site / "philadelphia/areas.json").write_bytes(b"[1,3]")
        (self.site / "extra.json").write_bytes(b"{}")
        (self.site / "nyc/listing-detail/123.json").unlink()
        problems = M.verify(self.site)
        self.assertIn("changed: philadelphia/areas.json", problems)
        self.assertIn("not in the manifest: extra.json", problems)
        self.assertIn("missing: nyc/listing-detail/123.json", problems)

    def test_verify_without_manifest(self):
        self.assertEqual(len(M.verify(self.site)), 1)

    def test_parse_rejects_bad_manifests(self):
        good = {"version": 1, "files": [{"path": "index.json", "size": 1, "sha256": "0" * 64}]}
        M.parse(json.dumps(good))
        bad = [b"not json", json.dumps({"version": 2, "files": []}),
               json.dumps({"version": 1, "files": []}),   # no index.json
               json.dumps({**good, "count": 2})]
        for path in ("../x", "/etc/passwd", "a//b", "a\\b", "./a", "manifest.json", "a?b"):
            bad.append(json.dumps({"version": 1, "files": good["files"] + [{"path": path, "size": 1, "sha256": "0" * 64}]}))
        bad.append(json.dumps({"version": 1, "files": good["files"] * 2}))
        bad.append(json.dumps({"version": 1, "files": [{"path": "index.json", "size": -1, "sha256": "0" * 64}]}))
        bad.append(json.dumps({"version": 1, "files": [{"path": "index.json", "size": 1, "sha256": "short"}]}))
        for b in bad:
            with self.assertRaises(M.ManifestError, msg=b):
                M.parse(b)

    def test_fetch_success(self):
        M.write(self.site)
        dest = self.root / "copy"
        get = FakeSite(self.site, flaky=["philadelphia/areas.json"])
        self.assertEqual(M.fetch("https://example.org/realist/", dest, get=get, wait=0), 4)
        self.assertEqual(M.verify(dest), [])
        self.assertEqual((dest / "manifest.json").read_bytes(), (self.site / "manifest.json").read_bytes())
        self.assertTrue(all(u.startswith("https://example.org/realist/data/") and "?" in u for u in get.calls))
        self.assertTrue(any("a%20b.jpg" in u for u in get.calls))

    def test_fetch_failures_leave_nothing(self):
        M.write(self.site)
        cases = {"missing file": FakeSite(self.site, missing=["nyc/listing-detail/123.json"]),
                 "corrupted file": FakeSite(self.site, broken={"philadelphia/areas.json": b"[9,9]"}),
                 "truncated file": FakeSite(self.site, broken={"index.json": b'{"cit'}),
                 "no manifest": FakeSite(self.site, missing=["manifest.json"]),
                 "bad manifest": FakeSite(self.site, broken={"manifest.json": b"<html>404</html>"})}
        for name, get in cases.items():
            dest = self.root / f"copy-{name.replace(' ', '-')}"
            with self.assertRaises(M.ManifestError, msg=name):
                M.fetch("https://example.org/realist", dest, get=get, wait=0)
            self.assertFalse(dest.exists(), name)
            self.assertEqual([p.name for p in self.root.iterdir() if p.name.startswith(".fetch-")], [], name)

    def test_fetch_refuses_existing_dest(self):
        M.write(self.site)
        with self.assertRaises(M.ManifestError):
            M.fetch("https://example.org", self.site, get=FakeSite(self.site), wait=0)

    def test_main_exit_codes(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(M.main(["verify", str(self.site)]), 1)
            self.assertEqual(M.main(["write", str(self.site)]), 0)
            self.assertEqual(M.main(["verify", str(self.site)]), 0)
            self.assertEqual(M.main(["bogus"]), 2)


if __name__ == "__main__":
    unittest.main()
