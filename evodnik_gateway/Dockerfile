FROM ghcr.io/home-assistant/base:latest

RUN apk add --no-cache python3

WORKDIR /app
COPY gateway.py /app/gateway.py
COPY LICENSE /usr/share/licenses/evodnik_gateway/LICENSE
COPY run.sh /run.sh
RUN chmod a+x /run.sh

CMD ["/run.sh"]

