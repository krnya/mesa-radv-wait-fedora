"""Fedora stable compose and its exact, signed Koji inputs. No build on the host."""
import concurrent.futures
import hashlib
import json
import re
import subprocess as sp
import tempfile
import urllib.parse
import xml.etree.ElementTree as ET
import xmlrpc.client
from compression import zstd
from pathlib import Path

RELEASE = 45
SERIES = "26.3"
KEY = "4F50A6114CD5C6976A7F1179655A4B02F577861E"
KOJI = "https://kojipkgs.fedoraproject.org/packages"
DISTGIT = "https://src.fedoraproject.org/rpms/mesa"
ARCHES = ("x86_64", "i686")
COMMON = {"mesa-" + n for n in (
    "dri-drivers", "dxil-devel", "filesystem", "libEGL", "libEGL-devel",
    "libGL", "libGL-devel", "libOpenCL", "libOpenCL-devel", "libgbm",
    "libgbm-devel", "vulkan-drivers")}
EXPECTED = {"x86_64": COMMON | {"mesa-libTeflon"}, "i686": COMMON}
ROOT = Path(__file__).resolve().parents[1]
PATCH = ROOT / "radv-navi10-prefetch-wait.patch"


def require(condition, msg):
    if not condition:
        raise RuntimeError(msg)


def run(*args, **kw):
    return sp.check_output(args, text=True, **kw).strip()


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def write_json(path, data):
    path.write_text(json.dumps(data, sort_keys=True, indent=2) + "\n")


def fetch(url, dest, digest=None, *, extra=(), limit=300_000_000, allow_missing=False):
    """curl follows HTTPS only. Never treat network failure as an empty repo."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as t:
        temp = Path(t.name)
    try:
        status = run("curl", "--silent", "--show-error", "--location", "--proto", "=https",
                     "--proto-redir", "=https", "--max-redirs", "5", "--connect-timeout", "12",
                     "--max-time", "480" if limit >= 300_000_000 else "90",
                     "--max-filesize", str(limit), "--retry", "3", "--retry-all-errors",
                     "-o", temp, "-w", "%{http_code}", *extra, url)
        if allow_missing and status == "404":
            return False
        require(status == "200", f"{url}: HTTP {status}")
        require(not digest or sha(temp) == digest, f"Bad SHA256 for {url}")
        temp.replace(dest)
        return True
    finally:
        temp.unlink(missing_ok=True)


def primary(path):
    """Read only Mesa NVRs, including multilib, from the published primary index."""
    with zstd.open(path, "rb") as f:
        for _, pkg in ET.iterparse(f):
            if not pkg.tag.endswith("}package"):
                continue
            name = pkg.findtext("{*}name")
            srpm = pkg.findtext("{*}format/{*}sourcerpm") or ""
            if name == "mesa" or re.fullmatch(r"mesa-[0-9][^-]*-[^-]+\.src\.rpm", srpm):
                v = pkg.find("{*}version")
                digest = pkg.find("{*}checksum")
                require(digest.get("type") == "sha256", "Unexpected Fedora hash")
                yield dict(name=name, arch=pkg.findtext("{*}arch"), version=v.get("ver"),
                           release=v.get("rel"), epoch=v.get("epoch"), source=srpm,
                           sha256=digest.text, size=int(pkg.find("{*}size").get("package")))
            pkg.clear()


def compose(folder, source=False):
    repo = f"updates-released-{'source-' if source else ''}f{RELEASE}"
    metalink = folder / f"{repo}.xml"
    fetch(f"https://mirrors.fedoraproject.org/metalink?repo={repo}&arch=x86_64", metalink, limit=2_000_000)
    desc = ET.parse(metalink).find(".//{*}file[@name='repomd.xml']")
    digest = desc.findtext("{*}verification/{*}hash[@type='sha256']")
    require(digest and re.fullmatch("[a-f0-9]{64}", digest), "Missing Fedora metalink checksum")
    urls = [e.text for e in desc.findall(".//{*}url") if e.text.startswith("https://")]
    for url in urls[:8]:
        try:
            index = folder / (repo + "-repomd.xml")
            fetch(url, index, digest, limit=2_000_000)
            data = ET.parse(index).find("{*}data[@type='primary']")
            href = data.find("{*}location").get("href")
            checksum = data.find("{*}checksum")
            require(checksum.get("type") == "sha256" and href.endswith(".xml.zst"),
                    "Unsupported Fedora metadata format")
            path = folder / (repo + ".zst")
            fetch(urllib.parse.urljoin(url.rsplit("repodata/", 1)[0], href), path, checksum.text)
            return list(primary(path))
        except (RuntimeError, sp.CalledProcessError, ET.ParseError) as err:
            print("Trying next mirror:", err, flush=True)
    raise RuntimeError(f"No current, checksum-matching mirror for {repo}")


def select(binaries, sources):
    """Fail closed on a split compose, unknown layout, or a new Mesa series."""
    from functools import cmp_to_key
    import rpm
    def cmp(a, b):
        return rpm.labelCompare(tuple(a[k] for k in ("epoch", "version", "release")),
                                tuple(b[k] for k in ("epoch", "version", "release")))
    candidates = [b for b in binaries if b["name"] == "mesa-vulkan-drivers" and b["arch"] == "x86_64"]
    require(candidates, "No Mesa in stable updates. Do not substitute testing or Rawhide.")
    best = max(candidates, key=cmp_to_key(cmp))
    v, r = best["version"], best["release"]
    require(best["epoch"] == "0" and re.fullmatch(r"\d+\.\d+\.\d+", v)
            and re.fullmatch(rf"\d+(?:\.\d+)*\.fc{RELEASE}(?:\.\d+)*", r),
            f"Review unexpected Fedora EVR: {best}")
    require(v.rsplit(".", 1)[0] == SERIES,
            f"New Mesa series {v}: review upstream CP DMA, port the patch and update SERIES")
    nvr = f"mesa-{v}-{r}"
    subset = [b for b in binaries if b["source"] == nvr + ".src.rpm"]
    expected = {(name, arch) for arch in ARCHES for name in EXPECTED[arch]}
    require({(b["name"], b["arch"]) for b in subset} == expected and len(subset) == len(expected)
            and all(cmp(b, best) == 0 for b in subset) and all(cmp(b, best) <= 0 for b in binaries),
            "Fedora multilib compose incomplete or subpackage set changed")
    matches = [s for s in sources if s["name"] == "mesa" and s["arch"] == "src" and cmp(s, best) == 0]
    require(len(matches) == 1, f"No unique matching signed source for {nvr}")
    print(nvr, len(subset), "packages,", sum(b["size"] for b in subset), "bytes before rebuild")
    return dict(nvr=nvr, version=v, release=r, source_sha256=matches[0]["sha256"],
                binaries={a: {p["name"]: p["sha256"] for p in subset if p["arch"] == a} for a in ARCHES},
                patch=sha(PATCH))


def stable(folder):
    return select(compose(folder), compose(folder, source=True))


def distgit(plan, folder):
    query = xmlrpc.client.dumps((plan["nvr"],), methodname="getBuild")
    record = folder / "koji.xml"
    fetch("https://koji.fedoraproject.org/kojihub", record,
          extra=("-H", "Content-Type: text/xml", "--data", query), limit=5_000_000)
    build = xmlrpc.client.loads(record.read_bytes())[0][0]
    source = build["source"]
    require(build["state"] == 1 and build["nvr"] == plan["nvr"] and
            re.fullmatch(r"git\+https://src\.fedoraproject\.org/rpms/mesa\.git#[0-9a-f]{40}", source),
            "Koji build is not a completed official Mesa Dist-Git revision")
    commit = source.split("#")[1]
    for name in ("mesa.spec", "sources"):
        fetch(f"{DISTGIT}/raw/{commit}/f/{name}", folder / name, limit=3_000_000)
    return commit


def signed_path(plan, arch, name):
    v, r = plan["version"], plan["release"]
    return f"{KOJI}/mesa/{v}/{r}/data/signed/{KEY[-8:].lower()}/{arch}/{name}-{v}-{r}.{arch}.rpm"


def check_key(key, fingerprint):
    keys = run("gpg", "--batch", "--with-colons", "--show-keys", key)
    require([s.split(":")[9] for s in keys.splitlines() if s.startswith("fpr:")][:1] == [fingerprint]
            and sum(s.startswith("pub:") for s in keys.splitlines()) == 1, "Unexpected signing key")


def verify_rpms(files, key, fingerprint):
    """Check all signatures against an isolated keyring containing exactly one key."""
    check_key(key, fingerprint)
    with tempfile.TemporaryDirectory() as root:
        base = ["rpmkeys", "--dbpath", root, "--define", "_keyring rpmdb"]
        run(*base, "--import", key.resolve())
        out = run(*base, "--define", "_pkgverify_level all", "--checksig",
                  *(p.resolve() for p in files))
        require(len(files) > 0 and sum(line.endswith("digests signatures OK") for line in out.splitlines())
                == len(files), "Missing or unexpected RPM signatures")


def fedora_key():
    return Path(f"/usr/share/pki/rpm-gpg/RPM-GPG-KEY-fedora-{RELEASE}-primary")


def parallel(items, action):
    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
        list(pool.map(action, items))
