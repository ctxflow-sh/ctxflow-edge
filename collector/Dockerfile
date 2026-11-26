# Build context: repo root. docker build -f collector/Dockerfile -t ctxflow-collector .
# Keep OCB_VERSION in sync with collector/builder-config.yaml and the Makefile.
ARG OCB_VERSION=0.165.0
ARG GO_LICENSES_VERSION=2.0.1

# The build stage always runs on the builder's platform and cross-compiles (no QEMU for Go).
FROM --platform=$BUILDPLATFORM golang:1.26 AS build
ARG OCB_VERSION
ARG GO_LICENSES_VERSION
ARG TARGETOS=linux
ARG TARGETARCH
WORKDIR /src
RUN GOBIN=/usr/local/bin go install go.opentelemetry.io/collector/cmd/builder@v${OCB_VERSION}
COPY collector/builder-config.yaml .
COPY collector/processors/usageprocessor processors/usageprocessor
RUN CGO_ENABLED=0 GOOS=${TARGETOS} GOARCH=${TARGETARCH} builder --config builder-config.yaml
# Third-party licences of every Go module linked into the binary (texts, NOTICE files, and the source of
# reciprocal MPL-2.0 modules). The build fails on forbidden or restricted types. The generated main module
# (go.opentelemetry.io/collector/cmd/builder) and our own processor are ignored: ours is covered by /LICENSE.
RUN GOBIN=/usr/local/bin go install github.com/google/go-licenses/v2@v${GO_LICENSES_VERSION}
RUN cd build \
    && export GOOS=${TARGETOS} GOARCH=${TARGETARCH} \
    && go-licenses check ./... --disallowed_types=forbidden,restricted,unknown \
         --ignore go.opentelemetry.io/collector/cmd/builder --ignore github.com/OscarRoLlo/ctxflow-edge \
    && go-licenses save ./... --save_path=/licenses \
         --ignore go.opentelemetry.io/collector/cmd/builder --ignore github.com/OscarRoLlo/ctxflow-edge

FROM gcr.io/distroless/static-debian12:nonroot
# OCI labels. VERSION and REVISION come from the release workflow (docker/metadata-action overrides them too).
ARG OCB_VERSION
ARG VERSION=0.2.0
ARG REVISION=unknown
LABEL org.opencontainers.image.title="ctxflow-collector" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}" \
      org.opencontainers.image.source="https://github.com/OscarRoLlo/ctxflow-edge" \
      org.opencontainers.image.licenses="Apache-2.0" \
      dev.ctxflow.ocb.version="${OCB_VERSION}"
COPY --from=build /src/build/ctxflow-collector /ctxflow-collector
COPY LICENSE /LICENSE
COPY collector/NOTICE /NOTICE
COPY --from=build /licenses /licenses
# Text passes through (ADR-016), no key.
COPY collector/config.gateway.yaml /etc/ctxflow/config.yaml
EXPOSE 4317 4318 13133
ENTRYPOINT ["/ctxflow-collector"]
CMD ["--config=/etc/ctxflow/config.yaml"]
