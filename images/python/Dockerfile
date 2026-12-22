# Image d'exécution Python pour le runner Docker. Construire sur la machine du runner :
#   docker build -t mindus-ce-python:1 images/python
FROM python:3.12-slim

ARG UID=10001
RUN groupadd -g ${UID} sandbox && useradd -u ${UID} -g ${UID} -M -d /work -s /usr/sbin/nologin sandbox \
 && mkdir -p /work /deps \
 && chown ${UID}:${UID} /work /deps          # /deps doit appartenir à l'utilisateur : le volume Docker hérite de ce propriétaire

# Framework de tests installé à l'avance (versions épinglées) : les projets n'ont pas à le télécharger.
RUN pip install --no-cache-dir --disable-pip-version-check pytest==8.3.4

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1
USER ${UID}:${UID}
WORKDIR /work
