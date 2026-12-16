"""Offline DNF5 integration test. Empty fixture RPMs never leave this disposable container."""
import os
import subprocess as sp
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "ci"))
import dnf_policy as policy
from fedora import require, run
from repo import PUBLIC, detached

PACKAGES = policy.names(ROOT / "radv-wait.repo")
OLD, NEW = "26.3.2", "26.3.3"
STOCK, WAIT = "1.fc45", "1.fc45^rdnawait.1"
APP, OTHER = "fixture-consumer", "mesa-libGLU"


def fixtures(directory, version, release, arch):
    # No executables or payloads. Simulate only the dependency graph and EVR.
    packages = {n: "" for n in PACKAGES if arch != "i686" or n != "mesa-libTeflon"}
    if release == STOCK and arch == "x86_64":
        packages[APP] = f"Requires: mesa-vulkan-drivers >= {version}"
        packages[OTHER] = ""
    spec = directory / "fixture.spec"
    spec.write_text(f"""Name: fixture
Version: {version}
Release: {release}
Summary: DNF policy test
License: MIT
%description
DNF policy test
""" + "".join(f"""
%package -n {name}
Summary: Test package
{req}
%description -n {name}
DNF policy test
%files -n {name}
""" for name, req in packages.items()))
    run("rpmbuild", "-bb", "--quiet", "--target", arch, "--define", f"_topdir {directory}", spec)
    spec.unlink()


def exercise(tmp):
    os.environ["GNUPGHOME"] = str(tmp / "gnupg")
    (tmp / "gnupg").mkdir(mode=0o700)
    run("gpg", "--batch", "--pinentry-mode", "loopback", "--passphrase", "",
        "--quick-generate-key", "Disposable policy test <test@example.invalid>", "rsa3072", "sign", "1d")
    fp = next(row.split(":")[9] for row in run("gpg", "--batch", "--with-colons",
                                               "--list-secret-keys").splitlines() if row.startswith("fpr:"))
    key = tmp / PUBLIC
    key.write_text(run("gpg", "--batch", "--armor", "--export", fp) + "\n")
    for folder, version, release in (("fedora", OLD, STOCK), ("updates", NEW, STOCK),
                                     ("wait", OLD, WAIT), ("next", NEW, WAIT)):
        directory = tmp / folder
        directory.mkdir()
        for arch in ("x86_64", "i686"):
            fixtures(directory, version, release, arch)
        run("rpmsign", "--define", "_openpgp_sign gpg", "--define", f"_openpgp_sign_id {fp}",
            "--resign", *sorted(directory.rglob("*.rpm")))
        run("createrepo_c", "--quiet", directory)
        detached(directory / "repodata/repomd.xml", fp)

    configs = tmp / "repos"
    configs.mkdir()
    (configs / "stock.repo").write_text("".join(
        f"[{name}]\nname={name}\nbaseurl={(tmp / name).as_uri()}/\ngpgkey={key.as_uri()}\n"
        "gpgcheck=1\nrepo_gpgcheck=1\nskip_if_unavailable=False\nexcludepkgs=fixture-existing\n"
        for name in ("fedora", "updates")))
    client = (ROOT / "radv-wait.repo").read_text().splitlines()
    repo = configs / "radv-wait.repo"
    repo.write_text("\n".join(f"baseurl={(tmp / 'wait').as_uri()}/" if line.startswith("baseurl=")
                              else f"gpgkey={key.as_uri()}" if line.startswith("gpgkey=")
                              else line for line in client) + "\n")
    root = tmp / "client"
    root.mkdir()
    dnf = ["dnf5", "-y", "--releasever=45", "--use-host-config", f"--installroot={root}",
           f"--setopt=reposdir={configs}"]
    print([x for x in run(*dnf, "--dump-main-config").splitlines() if x.startswith("best")])

    def command(*args, fail=False):
        result = sp.run([*dnf, *args], stdout=sp.PIPE, stderr=sp.STDOUT, text=True)
        print("dnf5", *args, "exit", result.returncode, result.stdout[-1600:])
        require((result.returncode != 0) == fail, "Unexpected DNF result")
        return result.stdout

    def verify(version, release, app, other):
        expected = {APP: (app, STOCK), OTHER: (other, STOCK),
                    **{f"mesa-vulkan-drivers.{arch}": (version, release) for arch in ("x86_64", "i686")}}
        for name, (v, r) in expected.items():
            value = run("rpm", "--root", root, "-q", "--qf", "%{VERSION}-%{RELEASE}", name)
            require(value == f"{v}-{r}", f"{name}: got {value}, expected {v}-{r}")
        command("check")
        print(f"Verified both RADV arches {version}-{release}, consumer {app}, independent {other}")

    command("--repo=fedora", "install", APP, OTHER, "mesa-vulkan-drivers.x86_64", "mesa-vulkan-drivers.i686")
    verify(OLD, STOCK, OLD, OLD)
    args = [sys.executable, "-I", ROOT / "dnf_policy.py", configs]
    policy.OVERRIDE.parent.mkdir(parents=True, exist_ok=True)
    policy.OVERRIDE.write_text(run(*args) + "\n")
    config = run(*dnf, "--dump-repo-config=fedora")
    print([line for line in config.splitlines() if "excludepkgs" in line])
    require("fixture-existing" in config, "Existing Fedora excludes lost")
    command("--repo=radv-wait", "upgrade")
    verify(OLD, WAIT, OLD, OLD)
    require(not run(*dnf, "-q", "--disable-repo=radv-wait", "repoquery", "--available", *PACKAGES),
            "Stock packages leaked through filters")
    require("mesa-vulkan-drivers" in command("--best", "upgrade", fail=True), "Unexpected solver error")
    verify(OLD, WAIT, OLD, OLD)
    command("upgrade")
    verify(OLD, WAIT, OLD, NEW)
    command("--disable-repo=radv-wait", "distro-sync", "mesa-*")
    verify(OLD, WAIT, OLD, NEW)
    require("radv-wait" in command(f"--setopt=radv-wait.baseurl={(tmp / 'missing').as_uri()}/",
                                   "--refresh", "upgrade", fail=True), "Unavailable repo silently ignored")
    verify(OLD, WAIT, OLD, NEW)
    command(f"--setopt=radv-wait.baseurl={(tmp / 'next').as_uri()}/", "--refresh", "upgrade")
    verify(NEW, WAIT, NEW, NEW)
    command("--repo=fedora", "--repo=updates", "--setopt=disable_excludes=fedora,updates",
            "distro-sync", "mesa-vulkan-drivers")
    verify(NEW, STOCK, NEW, NEW)


if __name__ == "__main__":
    require(Path("/.dockerenv").exists() and not policy.OVERRIDE.exists(),
            "Run only in a fresh Docker container")
    with tempfile.TemporaryDirectory() as work:
        exercise(Path(work))
