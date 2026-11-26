# Build context: repo root. docker build -f collector/Dockerfile -t ctxflow-collector .
# Keep OCB_VERSION in sync with collector/builder-config.yaml and the Makefile.
ARG OCB_VERSION=0.165.0

# The build stage always runs on the builder's platform and cross-compiles (no QEMU for Go).
FROM --platform=$BUILDPLATFORM golang:1.26 AS build
ARG OCB_VERSION
ARG TARGETOS=linux
ARG TARGETARCH
WORKDIR /src
RUN GOBIN=/usr/local/bin go install go.opentelemetry.io/collector/cmd/builder@v${OCB_VERSION}
COPY collector/builder-config.yaml .
COPY collector/processors/usageprocessor processors/usageprocessor
RUN CGO_ENABLED=0 GOOS=${TARGETOS} GOARCH=${TARGETARCH} builder --config builder-config.yaml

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
# Default: text passes through (ADR-014), no HMAC key. Custody (needs CTXFLOW_HMAC_KEY): run with
#   --config=/etc/ctxflow/config.yaml --config=/etc/ctxflow/custody.yaml
COPY collector/config.gateway.yaml /etc/ctxflow/config.yaml
COPY collector/generated/custody.yaml /etc/ctxflow/custody.yaml
# Optional worker route: add --config=/etc/ctxflow/worker.yaml to the command to enable it.
COPY collector/config.worker.yaml /etc/ctxflow/worker.yaml
EXPOSE 4317 4318 13133
ENTRYPOINT ["/ctxflow-collector"]
CMD ["--config=/etc/ctxflow/config.yaml"]
