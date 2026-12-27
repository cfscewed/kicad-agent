#!/usr/bin/env bash
# Run on cnat (the Pi that builds the PCBs). Puts Freerouting 2.6.0 in ~/freerouting and pulls the Java image.
set -euo pipefail
V=2.6.0; SHA1=b3623cb0b28620d9a34768c91dce046345739fee
IMG="${FREEROUTING_IMAGE:-eclipse-temurin:25-jre}"
mkdir -p ~/freerouting && cd ~/freerouting
if [ ! -f "freerouting-$V.jar" ]; then
  curl -fL -o "freerouting-$V.jar.part" "https://repo1.maven.org/maven2/app/freerouting/freerouting/$V/freerouting-$V-executable.jar"
  echo "$SHA1  freerouting-$V.jar.part" | sha1sum -c -
  mv "freerouting-$V.jar.part" "freerouting-$V.jar"
fi
ln -sfn "freerouting-$V.jar" freerouting.jar
docker pull "$IMG"
docker run --rm "$IMG" java -version 2>&1 | head -1    # Freerouting 2.6.0 has no --version flag
echo "Freerouting ready: $HOME/freerouting/freerouting.jar"
