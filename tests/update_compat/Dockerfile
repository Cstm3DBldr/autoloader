# Test environment for the printer-software update (see README.md here).
#
# Debian 11 + Python 3.9 on purpose: that is exactly what the Voron runs
# (`/etc/os-release` bullseye, klippy-env / moonraker-env / KlipperScreen-env
# all Python 3.9.2, read 2026-12-02). A newer base would pass things the
# printer would fail.
FROM debian:bullseye

ENV DEBIAN_FRONTEND=noninteractive LANG=C.UTF-8 LC_ALL=C.UTF-8

# Debian 11's LTS ended in 2026: deb.debian.org still lists bullseye-security
# packages but 404s every one of them (seen 2026-12-02). archive.debian.org
# serves the same suites in full.
RUN rm -f /etc/apt/sources.list.d/* && printf '%s\n' \
      'deb http://archive.debian.org/debian bullseye main' \
      'deb http://archive.debian.org/debian bullseye-updates main' \
      'deb http://archive.debian.org/debian-security bullseye-security main' \
      > /etc/apt/sources.list

RUN apt-get update && apt-get install -y --no-install-recommends \
      git ca-certificates curl jq procps psmisc rsync xz-utils \
      build-essential pkg-config libffi-dev \
      python3 python3-dev python3-venv python3-pip \
      gcc-arm-none-eabi binutils-arm-none-eabi libnewlib-arm-none-eabi \
      libjpeg-dev zlib1g-dev libsodium-dev libcurl4-openssl-dev liblmdb-dev \
      python3-gi python3-gi-cairo gir1.2-gtk-3.0 gir1.2-rsvg-2.0 librsvg2-common \
      libopenjp2-7 libcairo2-dev libgirepository1.0-dev \
      xvfb xauth x11-utils x11-xserver-utils imagemagick fonts-freefont-ttf fonts-dejavu-core \
      dbus dbus-x11 libsystemd-dev \
    && rm -rf /var/lib/apt/lists/*

COPY entry.sh /usr/local/bin/sa-harness
RUN sed -i 's/\r$//' /usr/local/bin/sa-harness && chmod +x /usr/local/bin/sa-harness

WORKDIR /work
