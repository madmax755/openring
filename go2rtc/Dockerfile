# Keep the runtime and source at the same release. Only the Ring offer changes.
FROM golang:1.26.0-alpine AS build
WORKDIR /src
ADD --checksum=sha256:b4b3dad1c46df3e470e12a73d02a0bfab1b7e90a6000081c17960faa4fdf8fb0 https://codeload.github.com/AlexxIT/go2rtc/tar.gz/refs/tags/v1.10.0 /tmp/source.tar.gz
RUN tar xzf /tmp/source.tar.gz --strip-components=1 && go mod download
RUN apk add --no-cache patch
COPY ring-h264.patch .
COPY ring_offer_test.go pkg/webrtc/
ENV CGO_ENABLED=0
RUN patch -p1 < ring-h264.patch && \
    go test ./pkg/webrtc -run '^TestRingOffer$' && \
    go build -trimpath -ldflags="-s -w" -o /go2rtc .

FROM alexxit/go2rtc:1.10.0
COPY --from=build /go2rtc /usr/local/bin/go2rtc
