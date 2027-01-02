# KiCad CI job image for Forgejo Actions on the Pi 5 (arm64).
# KiCad 9 from Debian trixie-backports, headless kicad-cli, plus node (for actions/checkout) and git.
FROM debian:trixie-slim
ENV DEBIAN_FRONTEND=noninteractive LANG=C.UTF-8
RUN echo "deb http://deb.debian.org/debian trixie-backports main" > /etc/apt/sources.list.d/backports.list \
 && apt-get update \
 && apt-get install -y --no-install-recommends -t trixie-backports kicad kicad-symbols kicad-footprints \
 && apt-get install -y --no-install-recommends git nodejs ca-certificates zip rsync python3 python3-openpyxl librsvg2-bin libgl1-mesa-dri xvfb xauth \
 && rm -rf /var/lib/apt/lists/*
COPY models3d.py /usr/local/bin/kicad-3d
RUN chmod +x /usr/local/bin/kicad-3d
COPY kicad-build.sh /usr/local/bin/kicad-build
COPY kicad-publish.sh /usr/local/bin/kicad-publish
COPY bom2xlsx.py /usr/local/bin/bom2xlsx
COPY fabfiles.py /usr/local/bin/fabfiles
RUN chmod +x /usr/local/bin/kicad-build /usr/local/bin/kicad-publish /usr/local/bin/bom2xlsx /usr/local/bin/fabfiles && kicad-cli version
