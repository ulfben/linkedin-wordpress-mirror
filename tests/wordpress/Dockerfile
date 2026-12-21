FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        mariadb-client \
        mariadb-server \
        php8.3-cli \
        php8.3-curl \
        php8.3-gd \
        php8.3-mbstring \
        php8.3-mysql \
        php8.3-xml \
        php8.3-zip \
        python3 \
    && rm -rf /var/lib/apt/lists/*

RUN curl -fsSL -o /usr/local/bin/wp-real https://raw.githubusercontent.com/wp-cli/builds/gh-pages/phar/wp-cli.phar \
    && chmod 0755 /usr/local/bin/wp-real \
    && printf '#!/bin/sh\nexec /usr/local/bin/wp-real --allow-root "$@"\n' > /usr/local/bin/wp \
    && chmod 0755 /usr/local/bin/wp

COPY run-in-container.sh /usr/local/bin/run-wordpress-integration
RUN chmod 0755 /usr/local/bin/run-wordpress-integration

WORKDIR /work
ENTRYPOINT ["/usr/local/bin/run-wordpress-integration"]
