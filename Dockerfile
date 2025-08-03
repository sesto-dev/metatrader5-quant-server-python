# Stage 1: Base image with apt packages
FROM ghcr.io/linuxserver/baseimage-kasmvnc:ubuntunoble-20240601 AS base

ENV TITLE=MetaTrader
ENV WINEARCH=win64
ENV WINEPREFIX="/config/.wine"
ENV DISPLAY=:0

# Update package lists and upgrade packages
RUN apt-get update -y && apt-get dist-upgrade -y

# Add i386 architecture
RUN dpkg --add-architecture i386 && \
    apt-get update -y

# Install required packages
RUN apt-get install -y \
    wget \
    curl \
    software-properties-common \
    apt-transport-https \
    ca-certificates \
    gnupg \
    lsb-release \
    unzip \
    cabextract \
    p7zip-full \
    winbind \
    dos2unix \
    xvfb \
    && apt-get clean -y \
    && rm -rf /var/lib/apt/lists/*

# Add WineHQ repository key and APT source
RUN mkdir -pm755 /etc/apt/keyrings && \
    wget -O /etc/apt/keyrings/winehq-archive.key https://dl.winehq.org/wine-builds/winehq.key && \
    echo "deb [arch=amd64,i386 signed-by=/etc/apt/keyrings/winehq-archive.key] https://dl.winehq.org/wine-builds/ubuntu/ noble main" \
    > /etc/apt/sources.list.d/wine.list

# Update and install Wine
RUN apt-get update -y && \
    apt-get install -y winehq-stable && \
    apt-get clean -y

# Ensure the wine directory exists with correct permissions
RUN mkdir -p /config/.wine && \
    chown -R abc:abc /config/.wine && \
    chmod -R 755 /config/.wine

# Switch to abc user for Wine operations
USER abc

# Install Winetricks
RUN wget -O /tmp/winetricks https://raw.githubusercontent.com/Winetricks/winetricks/master/src/winetricks && \
    chmod +x /tmp/winetricks && \
    mv /tmp/winetricks /usr/local/bin/

# Verify Wine and initialize prefix
RUN wine --version && \
    winecfg && \
    winetricks win10 || exit 1

# Install Windows components via Winetricks
RUN winetricks -q \
    ucrtbase2019 \
    vcrun2019 \
    corefonts \
    arial \
    times \
    courier \
    verdana

# Switch back to root for final setup
USER root

# Stage 2: Final image
FROM base

# Copy application files
COPY --chown=abc:abc app /app
COPY --chown=abc:abc scripts /scripts
RUN dos2unix /scripts/*.sh && \
    chmod +x /scripts/*.sh

COPY --chown=abc:abc /root /
RUN touch /var/log/mt5_setup.log && \
    chown abc:abc /var/log/mt5_setup.log && \
    chmod 644 /var/log/mt5_setup.log

EXPOSE 3000 5000 5001 8001 18812
VOLUME /config

USER abc
