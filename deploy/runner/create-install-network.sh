#!/bin/sh
# Crée le réseau Docker utilisé UNIQUEMENT pendant l'installation de dépendances.
# --internal : aucun accès à Internet ni à l'hôte. Rattachez-y ensuite le conteneur de votre miroir de paquets
# (Nexus, Artifactory, devpi, Verdaccio…), qui, lui, a aussi un accès sortant vers les registres publics.
set -eu
NET="${1:-mce-install}"
docker network inspect "$NET" >/dev/null 2>&1 && { echo "réseau $NET déjà présent"; exit 0; }
docker network create --driver bridge --internal --opt com.docker.network.bridge.enable_icc=false "$NET"
echo "réseau $NET créé (interne). Connectez-y votre miroir : docker network connect $NET <conteneur-miroir>"
