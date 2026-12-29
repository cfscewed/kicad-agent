#!/bin/bash
# Runs as root inside the KiCadWorker Linux system on the Windows PC (install.ps1 starts it). Safe to run again.
# /root/llm-machine.pub = public key of LLM-Machine
set -euo pipefail
KEY="$(tr -d '\r' < /root/llm-machine.pub)"; V=2.6.0; SHA1=b3623cb0b28620d9a34768c91dce046345739fee
[[ "$KEY" =~ ^(ssh-ed25519|ssh-rsa|ecdsa-sha2-[a-z0-9-]+)\ [A-Za-z0-9+/=]+(\ [A-Za-z0-9@._-]+)?$ ]] || { echo "That is not a public key: $KEY"; exit 1; }
export DEBIAN_FRONTEND=noninteractive
echo "Installing Docker and the SSH server ..."
apt-get update -q >/dev/null
apt-get install -y -q docker.io openssh-server curl python3 >/dev/null
id kicad >/dev/null 2>&1 || useradd -m -s /bin/bash kicad
usermod -aG docker kicad
install -d -m 700 -o kicad -g kicad /home/kicad/.ssh
printf 'no-agent-forwarding,no-port-forwarding,no-X11-forwarding,no-pty %s\n' "$KEY" > /home/kicad/.ssh/authorized_keys
chown kicad:kicad /home/kicad/.ssh/authorized_keys; chmod 600 /home/kicad/.ssh/authorized_keys
cat > /etc/ssh/sshd_config.d/10-kicad.conf <<'C'
Port 2222
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
AllowUsers kicad
C
ssh-keygen -A >/dev/null
systemctl disable --now ssh.socket >/dev/null 2>&1 || true
systemctl enable docker ssh >/dev/null 2>&1
systemctl restart docker ssh
echo "Getting the KiCad and Java containers, about 6 GB on disk ..."
docker pull -q linuxserver/kicad:9.0.6
docker pull -q eclipse-temurin:25-jre
D=/home/kicad/freerouting; mkdir -p $D
if [ ! -f "$D/freerouting-$V.jar" ]; then
  curl -fsSL --retry 4 --retry-delay 5 -o "$D/fr.part" "https://repo1.maven.org/maven2/app/freerouting/freerouting/$V/freerouting-$V-executable.jar"
  echo "$SHA1  $D/fr.part" | sha1sum -c --quiet -
  mv "$D/fr.part" "$D/freerouting-$V.jar"
fi
ln -sfn "freerouting-$V.jar" $D/freerouting.jar
chown -Rh kicad:kicad $D
runuser -u kicad -- docker run --rm --entrypoint python3 linuxserver/kicad:9.0.6 -c 'import pcbnew; print("KiCad", pcbnew.Version(), "is ready")' 2>/dev/null | grep ready
