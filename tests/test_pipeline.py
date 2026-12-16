import importlib.util
import runpy
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ci"))
import build
import fedora
import plan
import repo

sys.path.insert(0, str(fedora.ROOT))
import dnf_policy as policy

UPSTREAM = dict(version="26.3.2", release="2.fc45", source_sha256="a" * 64, patch="b" * 64)
CUSTOM = "2.fc45^rdnawait.1"
STATUS = runpy.run_path(str(fedora.ROOT / "mesa-status"))["classify"]


class Pipeline(unittest.TestCase):
    def test_initial_stage_prepares_signing_directory(self):
        with tempfile.TemporaryDirectory() as work:
            site = Path(work) / "site"
            with (patch.object(repo, "SITE", site),
                  patch.object(repo, "OLD", Path(work) / "previous.json"),
                  patch.dict(repo.os.environ, RPM_FINGERPRINT="F" * 40),
                  patch.object(repo, "live", return_value=(None, "initial"))):
                repo.stage({"base": "initial"})
            self.assertTrue(site.is_dir())
            self.assertEqual(list(site.iterdir()), [])

    def test_inventory(self):
        names = repo.filenames(dict(UPSTREAM, custom=CUSTOM))
        self.assertEqual(len(names), 26)
        self.assertTrue(all(any(f"mesa-vulkan-drivers-26.3.2-{CUSTOM}.{a}.rpm" == n for n in names)
                            for a in fedora.ARCHES))
        self.assertFalse(any("debug" in n for n in names))
        config = (fedora.ROOT / "radv-wait.repo").read_text()
        self.assertEqual(set(config.split("includepkgs=")[1].strip().split(",")), fedora.EXPECTED["x86_64"])
        self.assertIn(f"baseurl={plan.BASE}/fedora/$releasever/$basearch/", config)
        self.assertIn("\ngpgcheck=1\nrepo_gpgcheck=1\n", config)
        self.assertNotIn("priority=", config)

    def test_status(self):
        def row(arch, rel):
            return f"mesa-vulkan-drivers {arch} 26.3.2 {rel} mesa-26.3.2-{rel}.src.rpm\n"
        x64 = row("x86_64", CUSTOM)
        self.assertEqual(STATUS(x64 + row("i686", CUSTOM))[0], "PATCHED")
        self.assertEqual(STATUS(row("i686", "2.fc45"))[0], "STOCK")
        self.assertEqual(STATUS(x64 + row("i686", "2.fc45"))[0], "MIXED")
        self.assertEqual(STATUS(x64 + row("i686", CUSTOM + "0"))[0], "MIXED")
        self.assertEqual(STATUS(row("x86_64", "2.fc45.rdnawait1"))[0], "UNKNOWN")
        self.assertEqual(STATUS("mesa-libGLU x86_64 1 1.fc45 mesa-libGLU-1-1.fc45.src.rpm")[0], "ABSENT")

    def test_spec_guards(self):
        packages = "".join(f"%package {name[5:]}\n" for name in sorted(fedora.EXPECTED["x86_64"]))
        spec = ("Version: 26.3.2\nRelease: %autorelease\n%description\n" + packages +
                "%prep\n%autosetup -n %{name}-%{ver} -p1\n")
        args = (dict(UPSTREAM, custom=CUSTOM), {"example.c": "d" * 64})
        result = build.render(spec, *args)
        self.assertEqual(result.count("Conflicts:"), 13 * 13 * 2)
        self.assertIn("Patch9999:", result)
        self.assertIn("sha256sum -c", result)
        self.assertIn(CUSTOM, result)
        for before in ("-p1", "%package libGL\n", "%autorelease"):
            with self.assertRaises(RuntimeError):
                build.render(spec.replace(before, ""), *args)

    def test_refuse_wrong_buildroots(self):
        for arch in fedora.ARCHES:
            with self.assertRaises(RuntimeError):
                build.koji_paths("", "", "", arch)

    def test_bootstrap(self):
        with patch.object(plan, "fetch", return_value=False):
            with self.assertRaises(RuntimeError):
                plan.live(Path("/unused"), "F" * 40, False)
            self.assertEqual(plan.live(Path("/unused"), "F" * 40, True), (None, "initial"))
        with patch.object(plan, "fetch", side_effect=RuntimeError("network")):
            with self.assertRaises(RuntimeError):
                plan.live(Path("/unused"), "F" * 40, True)


@unittest.skipUnless(importlib.util.find_spec("rpm"), "Real librpm runs in the Fedora 45 CI gate")
class FedoraRPM(unittest.TestCase):
    def test_setup_candidates(self):
        names = policy.names(fedora.ROOT / "radv-wait.repo")
        packages = [f"{n}.{a} 0 26.3.2 {CUSTOM}" for a in fedora.ARCHES for n in fedora.EXPECTED[a]]
        good = "\n".join(packages)
        policy.check(names, good, "mesa-vulkan-drivers.x86_64 0 26.3.2 2.fc45")
        policy.check(names, good, good)
        policy.check(names, good, "mesa-libGLU.i686 0 50 1.fc45")
        for bad in (good.replace(CUSTOM, "2.fc45"), good.replace(CUSTOM, CUSTOM + "0", 1),
                    "\n".join(packages[:-1]), good.replace(" 0 ", " 1 ")):
            with self.assertRaises(ValueError):
                policy.check(names, bad, "")
        for newer in ("0 26.3.2 2.fc45.1", "0 26.3.3 1.fc45", "1 26.3.2 1.fc45"):
            with self.assertRaises(ValueError):
                policy.check(names, good, "mesa-vulkan-drivers.i686 " + newer)

    def test_evr(self):
        prev = plan.next_build(UPSTREAM, None)
        self.assertEqual(prev["custom"], CUSTOM)
        self.assertIsNone(plan.next_build(UPSTREAM, prev))
        for change in (dict(UPSTREAM, patch="c" * 64), UPSTREAM):
            nxt = plan.next_build(change, prev, force=change == UPSTREAM)
            self.assertEqual(nxt["custom"], "2.fc45^rdnawait.2")
        for higher in (dict(UPSTREAM, release="2.fc45.1"), dict(UPSTREAM, release="3.fc45"),
                       dict(UPSTREAM, version="26.3.3", release="1.fc45")):
            self.assertGreater(plan.compare(higher, dict(prev, release=CUSTOM)), 0)
            self.assertEqual(plan.next_build(higher, prev)["revision"], 1)
        self.assertGreater(plan.compare(dict(prev, release=CUSTOM + "0"),
                                        dict(prev, release="2.fc45^rdnawait.9")), 0)
        for bad in (dict(UPSTREAM, release="1.fc45"), dict(UPSTREAM, source_sha256="e" * 64)):
            with self.assertRaises(RuntimeError):
                plan.next_build(bad, prev, force=True)

    def test_stable_only(self):
        def fixture(v):
            common = dict(epoch="0", version=v, release="2.fc45", size=1, sha256="d" * 64)
            bins = [dict(common, name=n, arch=a, source=f"mesa-{v}-2.fc45.src.rpm")
                    for a in fedora.ARCHES for n in fedora.EXPECTED[a]]
            return bins, [dict(common, name="mesa", arch="src")]
        bins, src = fixture("26.3.2")
        self.assertEqual(fedora.select(bins, src)["nvr"], "mesa-26.3.2-2.fc45")
        for b, s in ((bins[:-1], src), (bins, []), fixture("27.0.0")):
            with self.assertRaises(RuntimeError):
                fedora.select(b, s)


if __name__ == "__main__":
    unittest.main()
