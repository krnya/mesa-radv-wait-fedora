"""Assemble a complete repository. Only 'sign' receives a production key, offline."""
import hashlib
import json
import os
import re
import shutil
import subprocess as sp
import sys
import tempfile
import urllib.parse
from pathlib import Path

from fedora import (ARCHES, EXPECTED, PATCH, RELEASE, ROOT, check_key, fetch, parallel,
                    require, run, sha, stable, verify_rpms, write_json)
from plan import BASE, PUBLIC, TREE, WORK, live

INPUT = WORK / "packages"
SITE = WORK / "site"
CURRENT = SITE / TREE
OLD = WORK / "previous.json"
STATIC = ("radv-wait.repo", "mesa-status")


def filenames(plan):
    stem = f"{plan['version']}-{plan['custom']}"
    return {f"{name}-{stem}.{a}.rpm": f"{TREE}/Packages" for a in ARCHES for name in EXPECTED[a]} | {
        f"mesa-{stem}.src.rpm": f"fedora/{RELEASE}/SRPMS"}


def inventory(plan):
    expected = filenames(plan)
    got = {p.name for p in INPUT.iterdir() if p.is_file() and not p.is_symlink()}
    require(got == expected.keys() and len(list(INPUT.iterdir())) == len(got),
            f"Missing or unexpected RPMs: {got ^ expected.keys()}")
    require(sha(PATCH) == plan["patch"], "Incorrect patch in checkout")
    hashes = {name: sha(INPUT / name) for name in sorted(got)}
    return hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()


def stage(plan):
    """Fetch only the authenticated last good generation. No signing material here."""
    fingerprint = os.environ["RPM_FINGERPRINT"]
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        previous, base = live(tmp, fingerprint, plan["base"] == "initial")
        require(base == plan["base"], "Concurrent deployment detected")
        # The offline signer can only write inside this directory, even on first publish.
        SITE.mkdir(mode=0o755)
        if previous:
            files = filenames(previous)
            require(files.keys() == previous["files"].keys() and
                    not (files.keys() & filenames(plan).keys()), "Invalid previous RPM inventory")

            def restore(name):
                path = Path(files[name]) / name
                fetch(BASE + "/" + urllib.parse.quote(str(path)), SITE / path, previous["files"][name])
                (SITE / path).chmod(0o644)

            parallel(files, restore)
            verify_rpms([SITE / folder / n for n, folder in files.items()], tmp / PUBLIC, fingerprint)
        write_json(OLD, previous)


def recheck(plan):
    with tempfile.TemporaryDirectory() as t:
        actual = stable(Path(t))
        require(all(plan[k] == v for k, v in actual.items()), "Fedora changed during the build. Rerun.")
        _, base = live(Path(t), os.environ["RPM_FINGERPRINT"], plan["base"] == "initial")
        require(base == plan["base"], "Live repository changed, aborting stale deployment")


def detached(path, fp):
    sig = path.with_name(path.name + ".asc")
    run("gpg", "--batch", "--armor", "-u", fp, "--output", sig, "--detach-sign", path)
    run("gpg", "--batch", "--verify", sig, path)


def assemble(plan, fp, previous):
    require(re.fullmatch(r"[A-F0-9]{40}", fp), "Invalid fingerprint")
    SITE.mkdir(parents=True, exist_ok=True)
    public = SITE / PUBLIC
    public.write_text(run("gpg", "--batch", "--armor", "--export", fp) + "\n")
    check_key(public, fp)
    files = []
    for name, folder in sorted(filenames(plan).items()):
        path = SITE / folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        require(not path.exists(), "Duplicate NEVRA")
        shutil.copyfile(INPUT / name, path)
        files.append(path)
    sp.run(["rpmsign", "--define", "_openpgp_sign gpg", "--define", f"_openpgp_sign_id {fp}",
            "--resign", *files], check=True)
    verify_rpms(files, public, fp)
    sp.run(["createrepo_c", "--unique-md-filenames", "--workers", "2", CURRENT], check=True)
    detached(CURRENT / "repodata/repomd.xml", fp)
    for name in STATIC:
        shutil.copyfile(ROOT / name, SITE / name)
        detached(SITE / name, fp)
    current = {k: plan[k] for k in ("version", "release", "custom", "revision", "recipe",
                                    "source_sha256", "commit", "patch", "nvr")}
    current["files"] = {p.name: sha(p) for p in files}
    write_json(SITE / "state.json", dict(schema=1, fedora=RELEASE, key=fp,
                                          current=current, previous=previous))
    detached(SITE / "state.json", fp)
    size = sum(p.stat().st_size for p in SITE.rglob("*") if p.is_file())
    print("Repository bytes:", size, "key:", fp, "current:", current["custom"], flush=True)
    require(size < 950_000_000, "Site would exceed Pages budget. Leave the live site intact.")


def production(plan):
    require(inventory(plan) == os.environ["VALIDATED"], "Build artifacts changed after validation")
    fp = os.environ["RPM_FINGERPRINT"]
    sp.run(["gpg", "--batch", "--import"], check=True, stdout=sp.DEVNULL, stderr=sp.DEVNULL)
    listing = run("gpg", "--batch", "--with-colons", "--list-secret-keys")
    require(sum(line.startswith("sec:") for line in listing.splitlines()) == 1
            and next(line.split(":")[9] for line in listing.splitlines() if line.startswith("fpr:")) == fp,
            "Signing key does not match RPM_FINGERPRINT")
    assemble(plan, fp, json.loads(OLD.read_text()))


if __name__ == "__main__":
    {"stage": stage, "sign": production, "recheck": recheck}[sys.argv[1]](
        json.loads((WORK / "plan.json").read_text()))
