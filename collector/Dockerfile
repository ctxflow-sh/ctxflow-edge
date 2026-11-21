# Build context: repo root. docker build -f collector/Dockerfile -t ctxflow-collector .
FROM golang:1.26 AS build
WORKDIR /src
RUN GOBIN=/usr/local/bin go install go.opentelemetry.io/collector/cmd/builder@v0.165.0
COPY collector/builder-config.yaml .
RUN CGO_ENABLED=0 builder --config builder-config.yaml

FROM gcr.io/distroless/static-debian12:nonroot
COPY --from=build /src/build/ctxflow-collector /ctxflow-collector
COPY collector/config.gateway.yaml /etc/ctxflow/config.yaml
EXPOSE 4317 4318 13133
ENTRYPOINT ["/ctxflow-collector", "--config=/etc/ctxflow/config.yaml"]
