# Build context: repo root. docker build -f collector/Dockerfile -t ctxflow-collector .
# Keep OCB_VERSION in sync with collector/builder-config.yaml and the Makefile.
ARG OCB_VERSION=0.165.0

FROM golang:1.26 AS build
ARG OCB_VERSION
WORKDIR /src
RUN GOBIN=/usr/local/bin go install go.opentelemetry.io/collector/cmd/builder@v${OCB_VERSION}
COPY collector/builder-config.yaml .
RUN CGO_ENABLED=0 builder --config builder-config.yaml

FROM gcr.io/distroless/static-debian12:nonroot
COPY --from=build /src/build/ctxflow-collector /ctxflow-collector
COPY collector/config.gateway.yaml /etc/ctxflow/config.yaml
COPY collector/generated/custody.yaml /etc/ctxflow/custody.yaml
# Optional worker route: add --config=/etc/ctxflow/worker.yaml to the command to enable it.
COPY collector/config.worker.yaml /etc/ctxflow/worker.yaml
EXPOSE 4317 4318 13133
ENTRYPOINT ["/ctxflow-collector"]
CMD ["--config=/etc/ctxflow/config.yaml", "--config=/etc/ctxflow/custody.yaml"]
