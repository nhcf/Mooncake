# SPDX-License-Identifier: Apache-2.0
ARG BUILDER_IMAGE=ubuntu:22.04
FROM ${BUILDER_IMAGE} AS system_deps
ARG BUILD_PYTHON_BIN
USER root
ENV DEBIAN_FRONTEND=noninteractive
ENV PATH=/opt/mooncake-build/bin:/usr/local/go/bin:${PATH}
WORKDIR /src/mooncake
ARG APT_CACHE_ID=default
ARG APT_HTTPS_HOSTS
ARG PREPARED_TOOLS=0
RUN for host in ${APT_HTTPS_HOSTS}; do \
      escaped=$(printf '%s' "$host" | sed 's/\./\\./g'); \
      for source in /etc/apt/sources.list /etc/apt/sources.list.d/*.list /etc/apt/sources.list.d/*.sources; do \
        if [ -f "$source" ]; then sed -i "s|http://${escaped}/|https://${host}/|g" "$source"; fi; \
      done; \
    done && rm -f /etc/apt/apt.conf.d/docker-clean && \
    echo 'Binary::apt::APT::Keep-Downloaded-Packages "true";' > /etc/apt/apt.conf.d/keep-cache
RUN --mount=type=cache,id=apt-lists-${APT_CACHE_ID},target=/var/lib/apt/lists,sharing=locked \
    --mount=type=cache,id=apt-archives-${APT_CACHE_ID},target=/var/cache/apt,sharing=locked \
    if [ "${PREPARED_TOOLS}" != 1 ]; then \
      apt-get update && apt-get install -y --no-install-recommends ca-certificates curl git; \
    fi && \
    "${BUILD_PYTHON_BIN}" -c 'import sys; assert sys.version_info >= (3, 10)'
FROM system_deps AS go_builder
ARG BUILD_JOBS=4
ENV GOMAXPROCS=${BUILD_JOBS}
ENV GOFLAGS="-p=${BUILD_JOBS}"
COPY --from=source . .
RUN test -d .git && test -z "$(git status --porcelain --untracked-files=normal)" && \
    "${BUILD_PYTHON_BIN}" scripts/nhinfer/verify_source.py
ARG GO_DOWNLOAD_BASE=""
# Read the toolchain version from source; authenticate mirror bytes against Go's
# official release manifest. The source dependency script reuses this version.
RUN --mount=type=cache,target=/root/.cache/go-download,sharing=locked \
    set -eu; \
      version=$(sed -n 's/^GOVER=//p' dependencies.sh); \
      case "$(uname -m)" in x86_64) arch=amd64;; aarch64) arch=arm64;; *) exit 2;; esac; \
      file="go${version}.linux-${arch}.tar.gz"; archive="/root/.cache/go-download/${file}"; \
      curl -fsSL --retry 3 'https://go.dev/dl/?mode=json&include=all' -o /tmp/go-releases.json; \
      checksum=$("${BUILD_PYTHON_BIN}" -c 'import json,sys; print(next(f["sha256"] for v in json.load(open("/tmp/go-releases.json")) for f in v["files"] if f["filename"] == sys.argv[1]))' "$file"); \
      if ! printf '%s  %s\n' "$checksum" "$archive" | sha256sum -c --status; then \
        base="${GO_DOWNLOAD_BASE:-https://go.dev/dl}"; \
        curl -fsSL --retry 3 "${base%/}/${file}" -o "${archive}.tmp"; \
        printf '%s  %s\n' "$checksum" "${archive}.tmp" | sha256sum -c -; \
        mv "${archive}.tmp" "$archive"; \
      fi; \
      rm -rf /usr/local/go; tar -C /usr/local -xzf "$archive"; go version
FROM go_builder AS etcd_builder
ARG BUILDER_ID
RUN --mount=type=cache,id=apt-lists-${APT_CACHE_ID},target=/var/lib/apt/lists,sharing=locked \
    --mount=type=cache,id=apt-archives-${APT_CACHE_ID},target=/var/cache/apt,sharing=locked \
    if [ "${PREPARED_TOOLS}" != 1 ]; then \
      apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev binutils; \
    fi
COPY build-etcd.sh /opt/mooncake-recipe/
RUN --mount=type=cache,target=/root/go/pkg/mod \
    --mount=type=cache,target=/root/.cache/go-build \
    PYTHON_BIN="${BUILD_PYTHON_BIN}" bash /opt/mooncake-recipe/build-etcd.sh
FROM scratch AS artifact
COPY --from=etcd_builder /out/ /
