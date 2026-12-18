FROM debian:13-slim AS build
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates gcc git liblzma-dev libc6-dev make perl
ARG IPXE_VERSION=v2.0.0
RUN git -c advice.detachedHead=false clone --depth 1 --branch "$IPXE_VERSION" https://github.com/ipxe/ipxe.git /ipxe
COPY chain.ipxe /chain.ipxe
# The menu address goes inside the files, so pfSense needs no iPXE rule.
ARG SERVER_IP
RUN test -n "$SERVER_IP" \
 && sed -i "s/@@SERVER_IP@@/$SERVER_IP/" /chain.ipxe \
 && make -C /ipxe/src -j"$(nproc)" EMBED=/chain.ipxe NO_WERROR=1 \
      bin/undionly.kpxe bin-x86_64-efi/snponly.efi

FROM debian:13-slim
RUN apt-get update && apt-get install -y --no-install-recommends dnsmasq-base
COPY --from=build /ipxe/src/bin/undionly.kpxe /ipxe/src/bin-x86_64-efi/snponly.efi /tftp/
COPY dnsmasq.conf /etc/dnsmasq.conf
CMD ["dnsmasq", "--keep-in-foreground", "--conf-file=/etc/dnsmasq.conf"]
