# Asterisk 20 with the call-centre config (AI line 100, engineers queue 200, softphone/WebRTC accounts, recording).
FROM ubuntu:24.04
RUN apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
      asterisk asterisk-core-sounds-en openssl ca-certificates iproute2 && rm -rf /var/lib/apt/lists/*
COPY etc /opt/callcentre/etc
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod +x /usr/local/bin/docker-entrypoint.sh
VOLUME ["/var/spool/asterisk/monitor"]
EXPOSE 5060/udp 8088/tcp 8089/tcp 10000-10100/udp
ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]
