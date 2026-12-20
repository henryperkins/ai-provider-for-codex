# Only the pinned tools and Composer manifests are sent as build context.
# The site, provider, and database are created in network-disabled containers.
ARG PHP_IMAGE=wordpress@sha256:8d801e7fb2d029f6c8c98c64e342bd20aff3e35eb0f7a6bb9b7cb303d126bfa4
FROM node:24-bookworm@sha256:94e2ee3f505eff24c7ce2b866a6df9285f9652c42c9beefd1070ec3effc13e1f AS node
FROM composer:2@sha256:d301f89c4b4af25be5c735b80cac42e3caaa06c638006b10fa81ab39c4d92646 AS composer
FROM ${PHP_IMAGE} AS tests
COPY --from=node /usr/local/bin/node /usr/local/bin/
COPY --from=composer /usr/bin/composer /usr/local/bin/
COPY wp-cli-2.12.0.phar /usr/local/bin/wp
ADD python.tar.gz /opt/
ADD sdk-1.5.0.tar.gz /opt/
ENV PATH="/opt/python/bin:${PATH}" HOME=/tmp PYTHONDONTWRITEBYTECODE=1
WORKDIR /dependencies
COPY composer.json composer.lock ./
RUN chmod +x /usr/local/bin/wp && node --version && python3 --version \
    && composer validate --strict \
    && composer install --prefer-dist --no-plugins --no-scripts --no-progress --no-interaction
WORKDIR /tmp
ADD sdk-1.5.1.tar.gz /opt/
ENTRYPOINT ["bash"]

# Only the packaging job needs rsync and zip. The old PHP 7.4 image has
# retired Debian mirrors, so the test stage needs no distro packages.
FROM tests AS package
RUN apt-get update && apt-get install --no-install-recommends -y rsync zip \
    && rm -rf /var/lib/apt/lists/*
