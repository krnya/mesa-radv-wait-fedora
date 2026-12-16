"""Reproduce the two Fedora Koji buildroots, adapting only Mesa's SPEC."""
import hashlib
import json
import re
import shutil
import subprocess as sp
import sys
import tarfile
import tempfile
import urllib.parse
from pathlib import Path

from fedora import (ARCHES, EXPECTED, KEY, KOJI, PATCH, RELEASE, distgit, fedora_key,
                    fetch, parallel, require, run, sha, signed_path, verify_rpms)

TARGETS = {"src/amd/vulkan/radv_" + x for x in
           ("cmd_buffer.h", "cmd_buffer.c", "cs.c", "cp_dma.c")}


def koji_paths(config, log, root_log, arch):
    require(f"# Koji tag: f{RELEASE}-build\n" in config
            and f"config_opts['target_arch'] = '{arch}'\n" in config, "Wrong Koji target")
    candidates = {urllib.parse.unquote(x) for x in
                  re.findall(r"Target: toplink/(packages/\S+\.rpm) ", log)}
    # Cross-check DNF download paths against Mock's final installed RPM inventory.
    inventories = re.findall(r"(?m)^(?:DEBUG util.py:[0-9]+:  [^ \n]+\.(?:i686|noarch|x86_64)\n)+",
                             root_log)
    require(inventories, "Missing Mock inventory")
    installed = {line.split()[-1] + ".rpm" for line in inventories[-1].splitlines()}
    paths = {}
    for entry in sorted(candidates):
        require(re.fullmatch(r"packages/(?:[\w+~^.-]+/){4}[\w+~^.-]+\.rpm", entry, re.ASCII)
                and ".." not in entry, f"Bad Koji package path {entry}")
        _, src, ver, rel, cpu, name = entry.split("/")
        require(cpu in (arch, "noarch") and name.endswith(f"-{ver}-{rel}.{cpu}.rpm")
                and name not in paths, f"Unexpected build dependency {name}")
        paths[name] = f"{KOJI}/{src}/{ver}/{rel}/data/signed/{KEY[-8:].lower()}/{cpu}/{name}"
    require(installed == paths.keys() and len(installed) > 100,
            f"Koji and Mock differ: {installed ^ paths.keys()}")
    for pkg in ("gcc", "gcc-c++", "llvm-devel", "rpm-build", "bash"):
        require(any(n.startswith(pkg + "-") and n.endswith(f".{arch}.rpm") for n in paths),
                f"{pkg} missing for {arch}")
    return paths


def dependencies(plan, arch, tmp):
    base = f"{KOJI}/mesa/{plan['version']}/{plan['release']}/data/logs/{arch}"
    logs = []
    for name in ("mock_config.log", "dnf5.log", "root.log"):
        fetch(f"{base}/{name}", tmp / name, limit=30_000_000)
        logs.append((tmp / name).read_text())
    paths = koji_paths(*logs, arch)
    print(f"{arch}: {len(paths)} Koji buildroot RPMs", flush=True)
    return paths


def check_distgit(spec, git, src):
    header = "## END: Set by rpmautospec\n\n"
    require(spec.startswith("## START: Set by rpmautospec\n") and header in spec
            and spec.split(header, 1)[1].split("%changelog\n", 1)[0] ==
            (git / "mesa.spec").read_text().split("%changelog\n", 1)[0],
            "Signed source SPEC differs from Koji's Dist-Git revision")
    hashes = (git / "sources").read_text().splitlines()
    require(hashes, "Missing Dist-Git sources")
    for line in hashes:
        match = re.fullmatch(r"SHA512 \(([\w.+~-]+)\) = ([a-f0-9]{128})", line)
        require(match, "Unknown Dist-Git source format")
        with (src / match[1]).open("rb") as f:
            require(hashlib.file_digest(f, "sha512").hexdigest() == match[2],
                    f"Lookaside digest mismatch: {match[1]}")


def postimages(src, plan):
    """Dry-apply strictly, then make %prep prove it produced exactly those bytes."""
    require(sha(PATCH) == plan["patch"], "Patch changed since selection")
    require(set(re.findall(r"^\+\+\+ b/(\S+)$", PATCH.read_text(), re.M)) == TARGETS,
            "Patch no longer covers the four reviewed RADV files")
    prefix = f"mesa-{plan['version']}"
    with tempfile.TemporaryDirectory() as work:
        root = Path(work) / prefix
        with tarfile.open(src / (prefix + ".tar.xz"), "r:xz") as tar:
            for path in sorted(TARGETS):
                member = tar.getmember(f"{prefix}/{path}")
                require(member.isfile(), f"Not a file: {path}")
                tar.extract(member, work, filter="data")
        dma = (root / "src/amd/vulkan/radv_cp_dma.c").read_text()
        body = dma.partition("\nradv_cs_cp_dma_prefetch(")[2].partition("\n}")[0]
        require(body and not re.search(r"CP_SYNC|dma_is_busy|wait_for_idle|gfx_prefetch_pending", body),
                "Upstream may already synchronize prefetch or has refactored it. Review before porting.")
        cmd = ["patch", "-p1", "-F", "0", "-f", "-i", str(PATCH)]
        if sp.run([*cmd, "-R", "--dry-run"], cwd=root, stdout=sp.DEVNULL).returncode == 0:
            raise RuntimeError("Patch already upstream (reverse applies)")
        require(sp.run(cmd, cwd=root).returncode == 0,
                "Patch no longer applies cleanly. Check upstream first.")
        new = (root / "src/amd/vulkan/radv_cp_dma.c").read_text()
        end = (root / "src/amd/vulkan/radv_cmd_buffer.c").read_text()
        require("CHIP_NAVI10 && cs->hw_ip == AMD_IP_GFX" in new and
                "cs->gfx_prefetch_pending = true;" in new and
                "ws->cs_set_last_cp_dma_header(cs->b, NULL);" in new and
                re.search(r"if \(cs->gfx_prefetch_pending\)\s+cmd_buffer->state.dma_is_busy = true;"
                          r"\s+cmd_buffer->state.flush_bits \|= AC_BARRIER_SYNC_CP_DMA;", end),
                "Missing Navi10 GFX wait, review patch")
        return {p: sha(root / p) for p in sorted(TARGETS)}


def render(spec, plan, hashes):
    release = plan["custom"]
    setup = "%autosetup -n %{name}-%{ver} -p1\n"
    packages = re.findall(r"^%package ([-\w]+)$", spec, re.M)
    require(spec.count(setup) == 1 and "Patch9999:" not in spec
            and re.findall(r"^Release:\s*(\S+)$", spec, re.M) == ["%autorelease"]
            and re.findall(r"^Version:\s*(\S+)$", spec, re.M) == [plan["version"]]
            and {"mesa-" + p for p in packages} == EXPECTED["x86_64"]
            and spec.count("\n%description\n") == 1, "Fedora SPEC changed, review before building")
    spec = re.sub(r"^Release:.*$", f"Release:        {release}", spec, flags=re.M)
    spec = spec.replace("\n%description\n", f"\nPatch9999:      {PATCH.name}\n\n%description\n")
    # Keep optional subpackages optional. Also protect cross-arch pairs and old stock installs.
    conflicts = "".join(f"Conflicts:      {name} {op} %{{version}}-%{{release}}\n"
                        for name in sorted(EXPECTED["x86_64"]) for op in ("<", ">"))
    spec = re.sub(r"^%package [-\w]+\n", lambda m: m[0] + conflicts, spec, flags=re.M)
    checks = "".join(f"{digest}  {name}\n" for name, digest in hashes.items())
    return spec.replace(setup, setup + "sha256sum -c <<'WAIT_HASHES'\n" + checks + "WAIT_HASHES\n")


def source(plan, tmp, target):
    rpm = tmp / "mesa.src.rpm"
    fetch(signed_path(plan, "src", "mesa"), rpm, plan["source_sha256"])
    verify_rpms([rpm], fedora_key(), KEY)
    commit = distgit(plan, tmp)
    require(commit == plan["commit"], "Koji revision changed")
    target.mkdir(parents=True)
    sp.run(["bash", "-o", "pipefail", "-c", 'rpm2cpio "$1" | cpio -idm --quiet', "_", rpm.resolve()],
           cwd=target, check=True)
    original = (target / "mesa.spec").read_text()
    check_distgit(original, tmp, target)
    hashes = postimages(target, plan)
    shutil.copyfile(PATCH, target / PATCH.name)
    (target / "mesa.spec").write_text(render(original, plan, hashes))
    print("Signed SRPM, Dist-Git, lookaside and RADV patch verified:", commit, hashes, flush=True)
    for arch in ARCHES:
        check_spec(target, plan, arch)


def check_spec(target, plan, arch):
    command = ["rpmspec", "--target", arch + "-linux", "--define", f"_sourcedir {target.resolve()}"]
    spec = target.resolve() / "mesa.spec"
    expanded = run(*command, "--parse", spec, cwd=target)
    prep = expanded.split("%prep\n", 1)[-1].split("%build\n", 1)[0]
    require(PATCH.name in prep and "Cannot read" not in prep and "sha256sum -c" in prep,
            f"Missing patch or postimage check in expanded {arch} %prep")
    packages = run(*command, "-q", "--builtrpms", "--qf",
                   "%{NAME} %{ARCH} %{VERSION}-%{RELEASE}\n", spec, cwd=target)
    expected = {f"{name} {arch} {plan['version']}-{plan['custom']}" for name in EXPECTED[arch]}
    require(set(packages.splitlines()) == expected, f"Unexpected {arch} SPEC output: {packages}")


def prepare(plan, arch):
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        if arch == "check":
            source(plan, tmp, tmp / "src")
            for cpu in ARCHES:
                dependencies(plan, cpu, tmp)
            return
        require(arch in ARCHES, "Unexpected architecture")
        src = Path("/work/top/SOURCES")
        source(plan, tmp, src)
        paths = dependencies(plan, arch, tmp)
        parallel(paths, lambda name: fetch(paths[name], tmp / name, limit=600_000_000))
        deps = [tmp / name for name in paths]
        verify_rpms(deps, fedora_key(), KEY)
        root = Path("/work/root")
        root.mkdir()
        run("rpmkeys", "--root", root, "--import", fedora_key())
        sp.run(["dnf5", "-y", "--installroot", root, "--use-host-config", "--disable-repo=*",
                f"--releasever={RELEASE}", f"--forcearch={arch}", "--setopt=localpkg_gpgcheck=1",
                "--setopt=install_weak_deps=False", "install", *deps], check=True)
        inventory = run("rpm", "--root", root, "-qa", "--qf", "%{NAME}-%{VERSION}-%{RELEASE}.%{ARCH}.rpm\n")
        require(set(n for n in inventory.splitlines() if not n.startswith("gpg-pubkey-")) == paths.keys(),
                "Installed buildroot differs from Koji")
        with (root / "usr/bin/bash").open("rb") as f:
            require(f.read(5) == b"\x7fELF" + (b"\x01" if arch == "i686" else b"\x02"),
                    "Not a native executable for target arch")
        with (root / "etc/passwd").open("a") as f:
            f.write("builder:x:10001:10001:Mesa:/builddir:/bin/bash\n")
        with (root / "etc/group").open("a") as f:
            f.write("builder:x:10001:\n")
        sp.run(["chown", "-R", "10001:10001", src.parent], check=True)


if __name__ == "__main__":
    prepare(json.loads(Path("/work/plan.json").read_text()), sys.argv[1])
