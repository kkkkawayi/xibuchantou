FROM golang:1.25-alpine AS build
WORKDIR /src
# 依赖已放进 vendor/，构建不需要联网。
COPY . .
RUN CGO_ENABLED=0 go build -mod=vendor -trimpath -ldflags="-s -w" -o /gate .

FROM scratch
COPY --from=build /gate /gate
# 根证书：上游转接（upshim.go）要连 HTTPS
COPY --from=build /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt
USER 65534:65534
ENTRYPOINT ["/gate"]
