# Image of the collector `tes-usage` of `tes.metrics.usage`: one static Go
# binary (`collector/`, standard library only) in an otherwise empty image,
# for the plugin's setup and summary executors. Multi-arch (linux/amd64 and
# linux/arm64): the binary is cross-compiled on the build platform, so no
# emulation is needed. Build it with the plugin's directory as the build
# context (only the files of `.dockerignore`'s allowlist go into it), e.g.,
# from the repository root:
#
#   docker build -f plugins/tes/metrics/usage/image/Dockerfile \
#     -t tes-usage plugins/tes/metrics/usage
#
# The release workflow publishes it with each release of the plugin, as
# `elixircloud/foca-plugin-tes-metrics-usage-collector:<version>`; operators
# set it by digest (the plugin refuses images without one).

# Go toolchain by digest (patch updates by Dependabot; minor versions by
# hand)
# CI's job `collector` reads the Go image from this line: keep its form
# (`FROM --platform=$BUILDPLATFORM golang:<tag>@sha256:<digest> AS build`)
FROM --platform=$BUILDPLATFORM golang:1.27.5-trixie@sha256:9e90ede802d84ae4c908cea5ebd9751386bd5c925d94e51c45b38844341e4e50 AS build

ARG TARGETOS
ARG TARGETARCH

WORKDIR /src
COPY collector/ ./
# Static (no cgo), reproducible (no paths, no build ID), from the module
# alone (no network: the collector has no dependencies)
RUN CGO_ENABLED=0 GOOS="${TARGETOS}" GOARCH="${TARGETARCH}" GOFLAGS=-mod=readonly \
    GOTOOLCHAIN=local GOPROXY=off \
    go build -trimpath -ldflags="-s -w -buildid=" -o /out/tes-usage .

FROM scratch

LABEL org.opencontainers.image.title="TES usage collector"
LABEL org.opencontainers.image.description="Measures the executors of TES tasks from inside their containers (CPU time, peak memory), for the FOCA plugin tes.metrics.usage"
LABEL org.opencontainers.image.url="https://github.com/elixir-cloud-aai/foca-plugins/tree/dev/plugins/tes/metrics/usage"
LABEL org.opencontainers.image.source="https://github.com/elixir-cloud-aai/foca-plugins"
LABEL org.opencontainers.image.documentation="https://foca-plugins.readthedocs.io/"
LABEL org.opencontainers.image.licenses="Apache-2.0"
LABEL org.opencontainers.image.authors="ELIXIR On-Cloud <cloud-service@elixir-europe.org>"
LABEL org.opencontainers.image.vendor="ELIXIR On-Cloud"

COPY --from=build --chmod=0755 /out/tes-usage /usr/local/bin/tes-usage

# The setup and summary executors call `tes-usage` by name
ENV PATH=/usr/local/bin

# Runs as a user without name or home, not as root; any other user works
# too (e.g., OpenShift's random ones), as long as it may create
# `<volume>/bin` in the task's volume
USER 65532:65532

ENTRYPOINT []
CMD ["tes-usage", "version"]
