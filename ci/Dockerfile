# Fedora 45 official multi-arch manifest. This is the controller, not the buildroot.
FROM registry.fedoraproject.org/fedora@sha256:0005c3654f184a2d37d45c1e9d9ab9e036b810af02b02d689aef0949bcf73b4a
RUN dnf5 -y --repo=fedora --repo=updates --setopt=install_weak_deps=False \
    --setopt=fedora.gpgcheck=1 --setopt=updates.gpgcheck=1 install \
    python3 python3-rpm rpm-build rpm-sign gnupg2 createrepo_c patch cpio tar \
    fedora-gpg-keys libdnf5-plugin-actions && dnf5 clean all
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 LC_ALL=C.UTF-8
WORKDIR /src
