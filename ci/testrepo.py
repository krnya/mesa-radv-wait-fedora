"""Unprivileged with respect to GitHub. All installation happens in a disposable Fedora root."""
import json
import os
import shutil
import subprocess as sp
import sys
import tempfile
from pathlib import Path

from fedora import (ARCHES, EXPECTED, KEY, PATCH, ROOT, fedora_key, fetch, parallel, require, run,
                    sha, signed_path, verify_rpms)
from repo import CURRENT, INPUT, PUBLIC, SITE, WORK, assemble, inventory

sys.path.insert(0, str(ROOT))
import dnf_policy as policy

SUITE = sorted(f"{n}.{a}" for a in ARCHES for n in EXPECTED[a])


def query(path, *args):
    return run("rpm", "-qp", *args, path)


def verify_binary(plan, name, arch, original, path):
    v, rel = plan["version"], plan["custom"]
    evr = v + "-" + rel
    header = query(path, "--qf", "%{NAME} %{ARCH} %{EPOCHNUM} %{VERSION}-%{RELEASE} %{SOURCERPM}")
    require(header == f"{name} {arch} 0 {evr} mesa-{evr}.src.rpm", f"Wrong header {header}")
    for opt in ("--requires", "--provides", "--list"):
        def values(rpm, release):
            # Build IDs and the RPM feature used for ^ ordering can differ.
            return {line.replace(f"{v}-{release}", "EVR") for line in query(rpm, opt).splitlines()
                    if not line.startswith(("/usr/lib/.build-id/", "rpmlib("))}
        old = values(original, plan["release"])
        new = values(path, rel)
        require(old == new, f"Fedora {name}.{arch} {opt} mismatch: {old ^ new}")
    conflicts = query(path, "--conflicts").splitlines()
    require(all(f"{n} {op} {evr}" in conflicts for n in EXPECTED["x86_64"] for op in ("<", ">")),
            f"Missing cross-build conflicts in {name}.{arch}")


def check_packages(plan, stock_only=False):
    with tempfile.TemporaryDirectory() as t:
        temp = Path(t)
        all_pkgs = [(n, a) for a in ARCHES for n in EXPECTED[a]]

        def download(pair):
            n, a = pair
            fetch(signed_path(plan, a, n), temp / f"{n}.{a}.rpm", plan["binaries"][a][n])

        parallel(all_pkgs, download)
        verify_rpms(list(temp.glob("*.rpm")), fedora_key(), KEY)
        if stock_only:
            for a in ARCHES:
                original = temp / f"mesa-vulkan-drivers.{a}.rpm"
                sp.run(["bash", "-o", "pipefail", "-c",
                        'rpm2cpio "$1" | cpio -idm --quiet "./usr/lib*/libvulkan_radeon.so" '
                        '"./usr/share/vulkan/icd.d/radeon_icd.*.json"', "_", original],
                       cwd=temp, check=True)
            check_icds(temp)
            print("Fedora RPM inventory, signatures, stock RADV ICDs and ELF verified")
            return
        for n, a in all_pkgs:
            rebuilt = CURRENT / "Packages" / f"{n}-{plan['version']}-{plan['custom']}.{a}.rpm"
            verify_binary(plan, n, a, temp / f"{n}.{a}.rpm", rebuilt)
        src = next(INPUT.glob("*.src.rpm"))
        sp.run(["bash", "-o", "pipefail", "-c", 'rpm2cpio "$1" | cpio -idm --quiet', "_", src],
               cwd=temp, check=True)
        require(sha(temp / PATCH.name) == plan["patch"] and
                f"Patch9999:      {PATCH.name}" in (temp / "mesa.spec").read_text(),
                "Downstream SRPM is missing the reviewed patch")


def check_icds(root):
    for arch, bits, lib in (("x86_64", "64", "lib64"), ("i686", "32", "lib")):
        path = root / f"usr/share/vulkan/icd.d/radeon_icd.{arch}.json"
        data = json.loads(path.read_text())["ICD"]
        require(data["library_arch"] == bits and data["library_path"] == f"/usr/{lib}/libvulkan_radeon.so",
                f"Unexpected {arch} ICD")
        with (root / data["library_path"].lstrip("/")).open("rb") as f:
            require(f.read(5) == b"\x7fELF" + (b"\x02" if bits == "64" else b"\x01"), f"Wrong ELF {arch}")


def transaction(plan, live=False):
    root = Path("/tmp/fedora-client")
    root.mkdir()
    dnf = ["dnf5", "-y", "--use-host-config", "--releasever=45", "--installroot", root,
           "--setopt=install_weak_deps=False", "--setopt=localpkg_gpgcheck=1",
           "--setopt=fedora.gpgcheck=1", "--setopt=updates.gpgcheck=1"]

    def installed(release):
        values = run("rpm", "--root", root, "-q", "--qf",
                     "%{NAME}.%{ARCH} %{VERSION}-%{RELEASE}\n", *SUITE)
        expect = {f"{p} {plan['version']}-{release}" for p in SUITE}
        require(set(values.splitlines()) == expect, f"Wrong installed set: {values}")
        check_icds(root)
        sp.run([*dnf, "check"], check=True)

    custom = list(dnf)
    if live:
        # A fresh Fedora desktop starts on the base release, often without i686.
        sp.run([*dnf, "--repo=fedora", "install", "mesa-vulkan-drivers.x86_64",
                "mesa-libEGL.x86_64", "mesa-libGL.x86_64"], check=True)
        print("Base Fedora:", run("rpm", "--root", root, "-q", "mesa-vulkan-drivers"))
        require(not (root / "usr/lib/libvulkan_radeon.so").exists(), "Expected an x86_64-only client")
        sp.run([ROOT / "install-fedora.sh", os.environ["RPM_FINGERPRINT"]], check=True)
    else:
        # Every candidate build must replace the entire corresponding Fedora set.
        stock_nevras = [f"{n}-{plan['version']}-{plan['release']}.{a}"
                        for a in ARCHES for n in sorted(EXPECTED[a])]
        sp.run([*dnf, "--repo=fedora", "--repo=updates", "install", *stock_nevras], check=True)
        installed(plan["release"])
        Path("/etc/pki/rpm-gpg").mkdir(parents=True, exist_ok=True)
        Path("/etc/yum.repos.d").mkdir(parents=True, exist_ok=True)
        shutil.copyfile(SITE / PUBLIC, Path("/etc/pki/rpm-gpg") / PUBLIC)
        shutil.copyfile(SITE / "radv-wait.repo", "/etc/yum.repos.d/radv-wait.repo")
        policy.OVERRIDE.parent.mkdir(parents=True, exist_ok=True)
        policy.OVERRIDE.write_text(policy.render(policy.names(SITE / "radv-wait.repo")))
        custom.append(f"--setopt=radv-wait.baseurl={CURRENT.as_uri()}/")
    require(not run(*dnf, "-q", "--repo=fedora", "--repo=updates", "repoquery", "--available", *SUITE),
            "DNF still sees unpatched Fedora candidates")
    candidates = run(*custom, "-q", "--repo=radv-wait", *policy.QUERY)
    policy.check(policy.names(ROOT / "radv-wait.repo"), candidates,
                 run("rpm", "--root", root, "-qa", "--qf", "%{NAME}.%{ARCH} %{EPOCHNUM} %{VERSION} %{RELEASE}\n"))
    if live:
        sp.run([*custom, "--refresh", "--best", "upgrade", "mesa-*"], check=True)
        drivers = ["mesa-vulkan-drivers." + arch for arch in ARCHES]
        sp.run([*custom, "--best", "install", *drivers], check=True)
        check_icds(root)
        print("Published RADV:", run("rpm", "--root", root, "-q", *drivers))
        sp.run([*custom, "--best", "install", *SUITE], check=True)
    sp.run([*custom, "--refresh", "upgrade"], check=True)
    installed(plan["custom"])
    # Even an optional leaf with no exact Mesa requirement must not mix builds.
    leaf = "mesa-libTeflon"
    stock = Path("/tmp/stock-leaf.rpm")
    fetch(signed_path(plan, "x86_64", leaf), stock, plan["binaries"]["x86_64"][leaf])
    verify_rpms([stock], fedora_key(), KEY)
    mixed = sp.run(["rpm", "--root", root, "--test", "--oldpackage", "-U", stock],
                   capture_output=True, text=True)
    require(mixed.returncode != 0 and "conflict" in mixed.stderr.lower() and leaf in mixed.stderr,
            f"Expected explicit RPM conflict on a partial downgrade: {mixed.stderr}")
    installed(plan["custom"])
    sp.run([*dnf, "--repo=fedora", "--repo=updates", "distro-sync"], check=True)
    installed(plan["custom"])
    sp.run([*dnf, "--repo=fedora", "--repo=updates", "--setopt=disable_excludes=fedora,updates",
            "distro-sync", *SUITE], check=True)
    installed(plan["release"])


def test(plan):
    digest = inventory(plan)
    run("gpg", "--batch", "--pinentry-mode", "loopback", "--passphrase", "",
        "--quick-generate-key", "Disposable RPM test <test@example.invalid>", "rsa3072", "sign", "1d")
    listing = run("gpg", "--batch", "--with-colons", "--list-secret-keys")
    fp = next(line.split(":")[9] for line in listing.splitlines() if line.startswith("fpr:"))
    assemble(plan, fp, None)
    check_packages(plan)
    transaction(plan)
    require(digest == inventory(plan), "Input RPMs mutated")
    (WORK / "validated").write_text(digest + "\n")


if __name__ == "__main__":
    plan = json.loads((WORK / "plan.json").read_text())
    if sys.argv[1:] == ["stock"]:
        check_packages(plan, stock_only=True)
    elif sys.argv[1:] == ["live"]:
        transaction(plan, live=True)
    else:
        test(plan)
