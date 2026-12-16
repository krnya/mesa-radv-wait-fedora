"""Choose an EVR from Fedora stable and the last authenticated Pages deployment."""
import json
import os
import re
import tempfile
from pathlib import Path

from fedora import (PATCH, RELEASE, check_key, distgit, fetch, require, run, sha, stable,
                    write_json)

WORK = Path("/work")
BASE = "https://krnya.github.io/mesa-radv-wait-fedora"
TREE = f"fedora/{RELEASE}/x86_64"
PUBLIC = "RPM-GPG-KEY-radv-wait"
RECIPE = 1  # Increment on a packaging-only change that needs an automatic rebuild.


def compare(a, b, field="release"):
    import rpm
    return rpm.labelCompare(("0", a["version"], a[field]), ("0", b["version"], b[field]))


def next_build(upstream, previous, force=False):
    revision = 1
    if previous:
        order = compare(upstream, previous)
        require(order >= 0, "Fedora metadata older than the published build")
        if order == 0:
            require(previous["source_sha256"] == upstream["source_sha256"],
                    "Source checksum changed without a new NVR")
            if not force and upstream["patch"] == previous["patch"] and RECIPE == previous["recipe"]:
                return None
            revision = previous["revision"] + 1
    custom = f"{upstream['release']}^rdnawait.{revision}"
    result = dict(upstream, revision=revision, recipe=RECIPE, custom=custom)
    require(compare(result, dict(result, custom=result["release"]), "custom") > 0
            and compare(result, dict(result, custom=result["release"] + ".1"), "custom") < 0
            and (not previous or compare(result, previous, "custom") > 0), "Bad RPM EVR ordering")
    return result


def live(tmp, fingerprint, bootstrap):
    require(re.fullmatch(r"[A-F0-9]{40}", fingerprint), "Set the uppercase RPM_FINGERPRINT variable")
    manifest = tmp / "state.json"
    if not fetch(BASE + "/state.json", manifest, limit=500_000, allow_missing=True):
        require(bootstrap, "No live state.json. Only use bootstrap for the first deployment.")
        return None, "initial"
    signature = tmp / "state.json.asc"
    key = tmp / PUBLIC
    fetch(BASE + "/state.json.asc", signature, limit=10000)
    fetch(BASE + "/" + PUBLIC, key, limit=50_000)
    check_key(key, fingerprint)
    # Isolate the signer from the calling process's normal keyring.
    with tempfile.TemporaryDirectory() as home:
        run("gpg", "--homedir", home, "--batch", "--import", key)
        run("gpg", "--homedir", home, "--batch", "--verify", signature, manifest)
    state = json.loads(manifest.read_text())
    require(state["schema"] == 1 and state["fedora"] == RELEASE and state["key"] == fingerprint,
            "Unexpected Pages state")
    return state["current"], sha(manifest)


def choose():
    fp = os.environ.get("RPM_FINGERPRINT", "")
    manual = os.environ.get("EVENT") == "workflow_dispatch"
    dry = manual and os.environ.get("VALIDATE_ONLY") == "true"
    bootstrap = manual and os.environ.get("BOOTSTRAP") == "true"
    # One-time recovery of the hash-pinned first release from run 49901165770.
    bootstrap = bootstrap or os.environ.get("EVENT") == "push"
    force = manual and os.environ.get("FORCE") == "true"
    require(fp or not (bootstrap or (manual and not dry)),
            "Configure RPM_FINGERPRINT or dispatch a validation-only build")
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        upstream = stable(tmp)
        previous, base = live(tmp, fp, bootstrap) if fp and not dry else (None, "preview")
        build = next_build(upstream, previous, force)
        print(f"Fedora {upstream['nvr']}, patch SHA256 {sha(PATCH)}")
        if build is None:
            print("Already published, skipping both builds.")
            return "skip", dict(upstream, custom=previous["custom"])
        if not fp and not dry and os.environ.get("EVENT") == "schedule":
            print("No production fingerprint configured. Only tracking Fedora.")
            return "skip", upstream
        build.update(commit=distgit(build, tmp), base=base)
        mode = "validate" if dry else ("publish" if fp else "preflight")
        print(mode, build["custom"], build["commit"], flush=True)
        return mode, build


if __name__ == "__main__":
    mode, plan = choose()
    write_json(WORK / "plan.json", plan)
    (WORK / "mode").write_text(mode + "\n")
