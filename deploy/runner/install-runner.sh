#!/bin/sh
# Installation du service runner sur une machine Debian/Ubuntu DÉDIÉE (aucun autre service, aucun secret sur la machine).
# À lancer en root depuis la racine du plugin :  sh deploy/runner/install-runner.sh
# ⚠ L'appartenance au groupe « docker » équivaut à root sur cette machine : c'est pourquoi la machine doit être dédiée,
#   le service n'écouter que sur 127.0.0.1 derrière un proxy TLS (Caddyfile.example), et idéalement Docker être « rootless » ou gVisor activé.
set -eu
[ "$(id -u)" = 0 ] || { echo "exécuter en root"; exit 1; }
command -v docker >/dev/null || { echo "Docker est requis (https://docs.docker.com/engine/install/)"; exit 1; }
id mce-runner >/dev/null 2>&1 || useradd --system --home /opt/mindus-ce --shell /usr/sbin/nologin mce-runner
mkdir -p /opt/mindus-ce /etc/mindus-ce
cp -r mindus_code_execution runner_service requirements.txt /opt/mindus-ce/
python3 -m venv /opt/mindus-ce/venv
/opt/mindus-ce/venv/bin/pip install --no-cache-dir -r /opt/mindus-ce/requirements.txt
docker build -t mindus-ce-python:1 images/python
docker build -t mindus-ce-node:1 images/node
sh deploy/runner/create-install-network.sh mce-install
[ -f /etc/mindus-ce/runner.env ] || { cp deploy/runner/runner.env.example /etc/mindus-ce/runner.env; echo "→ renseignez RUNNER_API_TOKEN dans /etc/mindus-ce/runner.env"; }
chown root:root /etc/mindus-ce/runner.env && chmod 600 /etc/mindus-ce/runner.env
chown -R mce-runner:mce-runner /opt/mindus-ce
cp deploy/runner/mce-runner.service /etc/systemd/system/
systemctl daemon-reload && systemctl enable --now mce-runner
echo "Service démarré sur 127.0.0.1:8080. Vérifiez : curl -H \"Authorization: Bearer \$RUNNER_API_TOKEN\" http://127.0.0.1:8080/runner/v1/health"
