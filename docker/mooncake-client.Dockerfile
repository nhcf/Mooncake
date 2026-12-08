# syntax=docker/dockerfile:1
# Prepared toolchain image: development libraries, dependencies.sh dependencies,
# selected Python + headers, Go, CMake/Ninja, patchelf and build-requirements.txt.
ARG BUILDER_IMAGE
FROM ${BUILDER_IMAGE} AS client_builder
ARG BUILDER_IMAGE
ARG CLIENT_BACKEND
ARG PYTHON_BIN
ARG BUILD_JOBS=8
USER root
# A prepared image may originate from the service wheel_builder stage. Retain
# installed toolchain/dependencies, but do not reuse its source or CMake cache.
RUN rm -rf /src/mooncake
WORKDIR /src/mooncake
COPY . .
RUN test -d .git && test -z "$(git status --porcelain --untracked-files=normal)"
RUN bash scripts/nhinfer/compile_client_wheel.sh

FROM scratch AS wheel-export
COPY --from=client_builder /out/ /
