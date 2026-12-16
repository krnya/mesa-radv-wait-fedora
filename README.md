# Fedora 45 Mesa with a Navi 10 RADV prefetch wait

This unofficial RPM repository rebuilds Fedora 45 stable Mesa for x86_64 and i686. The [patch](radv-navi10-prefetch-wait.patch) makes RADV wait for outstanding shader prefetches at the end of graphics command buffers on Navi 10 GPUs, including the Radeon RX 5700 XT. The workaround is experimental. Its effect on GPU hangs and performance requires hardware testing.

**Update policy** — A [DNF5 override](https://dnf5.readthedocs.io/en/latest/dnf5.conf.5.html#drop-in-repo-directories) excludes the 13 rebuilt package names from `fedora`, `updates` and `updates-testing`. RPM conflicts keep installed Mesa components on one build across both architectures. Other repositories with replacement graphics packages, direct RPM installs and explicit filter overrides are outside this policy.

While a rebuild is pending, the installed wait build stays in place. DNF can upgrade unrelated packages and defer updates requiring newer Mesa. Strict dependency resolution (`--best`) or an unavailable wait repository can stop the transaction. This can delay security fixes. Check [build status](https://github.com/krnya/mesa-radv-wait-fedora/actions/workflows/mesa.yml) or restore Fedora packages if an update cannot wait.

## Install

Start with stock Fedora 45 on x86_64. This replaces system RPMs used by native applications. Flatpak runtimes manage their own graphics drivers.

Verify the [OpenPGP key](https://krnya.github.io/mesa-radv-wait-fedora/RPM-GPG-KEY-radv-wait) fingerprint independently before trusting the repository.

```text
D0E7 85F4 B859 D3B2 D49F B4A5 C1EB 2AC3 C486 3986
```

```bash
sudo dnf install git gnupg2 python3-rpm /usr/bin/curl vulkan-tools file
git clone https://github.com/krnya/mesa-radv-wait-fedora.git
cd mesa-radv-wait-fedora
./install-fedora.sh D0E785F4B859D3B2D49FB4A5C1EB2AC3C4863986 &&
  sudo dnf upgrade --refresh --best 'mesa-*' &&
  sudo dnf install --best mesa-vulkan-drivers.x86_64 mesa-vulkan-drivers.i686
```

The [installer](install-fedora.sh) checks signatures, matches client files against the checkout and [verifies](dnf_policy.py) all 25 candidates before installing the key, [repository](radv-wait.repo), override and `mesa-status`. If installed Mesa is newer, wait for the next build. Restart the graphical session after switching drivers. Routine updates use `sudo dnf upgrade`.

## Verify

```bash
mesa-status
rpm -q mesa-vulkan-drivers.x86_64 mesa-vulkan-drivers.i686
rpm -V mesa-vulkan-drivers.x86_64 mesa-vulkan-drivers.i686
file /usr/lib{,64}/libvulkan_radeon.so
cat /usr/share/vulkan/icd.d/radeon_icd.{x86_64,i686}.json
vulkaninfo --summary
```

`PATCHED` identifies a consistent set of installed RPMs with the `^rdnawait.N` release suffix. `STOCK` identifies Fedora-style releases. `MIXED` and `UNKNOWN` require inspection. The tool reports missing architectures separately.

## Restore Fedora packages

Review the DNF transaction before confirming. Restore stock Mesa before a Fedora release upgrade.

```bash
sudo dnf --refresh --repo=fedora --repo=updates --setopt=disable_excludes=fedora,updates distro-sync 'mesa-*' &&
  sudo rm -f /etc/dnf/repos.override.d/98-radv-wait.repo /etc/yum.repos.d/radv-wait.repo
mesa-status
```

After confirming the rollback, remove the repository's dedicated trust key with `sudo rpmkeys --delete D0E785F4B859D3B2D49FB4A5C1EB2AC3C4863986` and remove `/etc/pki/rpm-gpg/RPM-GPG-KEY-radv-wait`.

## Builds

[GitHub Actions](.github/workflows/mesa.yml) checks stable updates every six hours, verifies the signed SRPM against [Fedora Dist-Git](https://src.fedoraproject.org/rpms/mesa), and runs RPM builds in isolated environments reconstructed from Fedora Koji. CI checks the patch, EVR ordering, package layout, dependencies, both Vulkan ICDs, upgrade and rollback. A separate [DNF5 test](tests/dnf_upgrade.py) uses signed fixtures to simulate a delayed build. A signing job prepares a single Pages deployment with the current and previous generations. CI does not exercise a physical GPU.
