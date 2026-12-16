"""One-time Fedora 45 setup. Routine transactions use only DNF5 and RPM."""
import configparser
import re
import subprocess
import sys
from pathlib import Path

REPOS = ("fedora", "updates", "updates-testing")
OVERRIDE = Path("/etc/dnf/repos.override.d/98-radv-wait.repo")
QUERY = ["repoquery", "--available", "--latest-limit=1",
         "--queryformat", r"%{name}.%{arch} %{epoch} %{version} %{release}\n"]


def names(repo):
    config = configparser.ConfigParser(interpolation=None)
    config.read_string(repo.read_text())
    packages = config["radv-wait"]["includepkgs"].split(",")
    if len(set(packages)) != 13 or not all(re.fullmatch("mesa-[a-zA-Z0-9-]+", n) for n in packages):
        raise ValueError("Unexpected Mesa package list")
    return packages


def render(packages):
    return "".join(f"[{repo}]\nexcludepkgs={','.join(packages)}\n" for repo in REPOS)


def check(packages, available, installed):
    import rpm
    expected = {f"{p}.{arch}" for p in packages for arch in ("x86_64", "i686")} - {"mesa-libTeflon.i686"}
    versions = set()
    seen = set()
    for row in available.splitlines():
        package, epoch, version, release = row.split()
        seen.add(package)
        versions.add((epoch, version, release))
    if seen != expected or len(versions) != 1:
        raise ValueError("Expected one complete x86_64 and i686 wait build")
    candidate = versions.pop()
    if candidate[0] != "0" or not re.fullmatch(r"\d+(?:\.\d+)*\.fc45(?:\.\d+)*\^rdnawait\.[1-9]\d*", candidate[2]):
        raise ValueError(f"Unexpected wait release {candidate}")
    for row in installed.splitlines():
        package, epoch, version, release = row.split()
        if package.rsplit(".", 1)[0] in packages and (
                package not in expected or rpm.labelCompare((epoch, version, release), candidate) > 0):
            raise ValueError(f"Installed {package} is newer or unsupported. Wait for a compatible build.")


def main(directory):
    packages = names(directory / "radv-wait.repo")
    available = subprocess.check_output([
        "dnf5", "-qy", "--refresh", f"--setopt=reposdir={directory}", "--repo=radv-wait",
        f"--setopt=radv-wait.gpgkey={(directory.parent / 'RPM-GPG-KEY-radv-wait').as_uri()}",
        *QUERY], text=True)
    installed = subprocess.check_output([
        "rpm", "-qa", "--qf", r"%{NAME}.%{ARCH} %{EPOCHNUM} %{VERSION} %{RELEASE}\n"], text=True)
    check(packages, available, installed)
    sys.stdout.write(render(packages))


if __name__ == "__main__":
    try:
        main(Path(sys.argv[1]).resolve())
    except ValueError as error:
        sys.exit(str(error))
