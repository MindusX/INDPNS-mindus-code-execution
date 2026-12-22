# Image d'exécution Node.js / TypeScript pour le runner Docker. Construire sur la machine du runner :
#   docker build -t mindus-ce-node:1 images/node
FROM node:22-slim

ARG UID=10001
RUN groupadd -g ${UID} sandbox && useradd -u ${UID} -g ${UID} -M -d /work -s /usr/sbin/nologin sandbox \
 && mkdir -p /work /deps \
 && chown ${UID}:${UID} /work /deps

# Outils TypeScript épinglés, hors de /work : /opt/tools est en lecture seule pour le programme.
RUN mkdir -p /opt/tools && cd /opt/tools && npm init -y >/dev/null \
 && npm install --ignore-scripts --no-audit --no-fund typescript@6.0.3 @types/node@26.6.3 \
 && chmod -R a-w /opt/tools

ENV PATH=/opt/tools/node_modules/.bin:$PATH NO_UPDATE_NOTIFIER=1
USER ${UID}:${UID}
WORKDIR /work
