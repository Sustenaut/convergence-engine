# The image a release's cut Job runs in (src/convergence/cuts.py; release/cut.sh is its
# entrypoint): what `pubrel prepare` runs on a Rust package -- the toolchain its
# rust-toolchain.toml pins, pub (PUB_SIGNER signs through the engine), pubrel, cargo-deny and
# cargo-vet for the security checks release.json declares, and python3 and make for the
# repository's own pinned pubrules (`make venv`). It holds no key and no credential.
# Each tool is pinned: downloads by sha256, crates by version or git tag with --locked.
# Build from the repository's root:
#   podman build -f release/Dockerfile -t convergence-release .
# Its downloads are linux_amd64 only, as the cluster's nodes are.
FROM python:3.14-slim
LABEL org.opencontainers.image.source="https://github.com/Sustenaut/convergence-engine" \
      org.opencontainers.image.description="The image a convergence engine release cut runs in." \
      org.opencontainers.image.licenses="Apache-2.0"
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    RUSTUP_HOME=/usr/local/rustup PATH=/usr/local/cargo/bin:$PATH
ARG GH=2.103.3 GH_SHA256=4c806978ffce1cec70853302a56d70ac6da4f19bae7adca4e1a8ab00633dd91d
ARG RUSTUP=1.29.3 RUSTUP_SHA256=b1c8cb14e30889e7e2999e6b69e62d9e9b9ffc0f4df8180564d306d9680e6c55
# The toolchain pubrel's rust-toolchain.toml pins. The toolchain is read-only to the Job:
# a package that pins another needs a new image (cut.sh says so).
ARG RUST=1.98.1
ARG CARGO_DENY=0.22.3 CARGO_VET=0.10.5
# pub and pubrel at their release tags: pubrel 0.10.0 reads release.json's `keys`
# (`pubrel signer`), binds a release's signer to the login that approved it, and never
# counts a retired key for the release being cut; it reads trust settings from the base
# branch and checks each release's own security record.
ARG PUB_TAG=v0.6.1
ARG PUBREL_TAG=v0.10.0
# pub is built from a clone of its tag, not `cargo install --git`: pub --version names a
# release only where `git describe` finds its tag, or in a cargo checkout under a `.cargo`
# home, and this image's CARGO_HOME is /usr/local/cargo. pubrel refuses an unreleased pub.
# build-essential and cmake build aws-lc-sys, which pub's ML-DSA-87 signing links.
RUN apt-get update && apt-get install -y --no-install-recommends git curl ca-certificates make \
      build-essential cmake pkg-config \
    && rm -rf /var/lib/apt/lists/* \
    && cd /tmp \
    && curl --proto =https --tlsv1.2 -fsSLo gh.tgz "https://github.com/cli/cli/releases/download/v${GH}/gh_${GH}_linux_amd64.tar.gz" \
    && echo "${GH_SHA256}  gh.tgz" | sha256sum -c - && tar -xzf gh.tgz && install -m 755 "gh_${GH}_linux_amd64/bin/gh" /usr/local/bin/ \
    && curl --proto =https --tlsv1.2 -fsSLo rustup-init "https://static.rust-lang.org/rustup/archive/${RUSTUP}/x86_64-unknown-linux-gnu/rustup-init" \
    && echo "${RUSTUP_SHA256}  rustup-init" | sha256sum -c - && chmod +x rustup-init \
    && CARGO_HOME=/usr/local/cargo ./rustup-init -y --no-modify-path --profile minimal \
         --default-toolchain "${RUST}" --component clippy,rustfmt \
    && export CARGO_HOME=/usr/local/cargo \
    && cargo install --locked cargo-deny --version "${CARGO_DENY}" \
    && cargo install --locked cargo-vet --version "${CARGO_VET}" \
    && git -c advice.detachedHead=false clone --quiet --depth 1 --branch "${PUB_TAG}" https://github.com/Sustenaut/publet /tmp/publet \
    && cargo install --locked --path /tmp/publet/porcelain \
    && cargo install --locked --git https://github.com/Sustenaut/pubrel --tag "${PUBREL_TAG}" pubrel \
    && rm -rf /usr/local/cargo/registry /usr/local/cargo/git /tmp/* \
    && chmod -R a+rX /usr/local/rustup /usr/local/cargo
COPY release/cut.sh /usr/local/bin/release-cut
RUN useradd --create-home --uid 1000 app
USER app
WORKDIR /work
ENTRYPOINT ["release-cut"]
