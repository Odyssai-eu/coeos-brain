# Client docker, compose et buildx officiels : la mise a jour reconstruit les
# services depuis un conteneur lance avec cette meme image (update.py apply).
FROM docker:29-cli AS dockercli

# Debian 12 fixe, expres : nmcli parle au NetworkManager de l'hôte via le bus
# D-Bus système monté, et un nmcli plus récent que ce NetworkManager se voit
# refuser toute création de profil wifi (« unknown property »). Le client ne
# doit jamais être plus récent que le service de l'hôte : Debian 12 donne
# nmcli 1.42, sous le 1.46 d'Ubuntu 24.04 et le 1.52 de Debian 13.
FROM python:3.11-slim-bookworm

# git et ssh lisent les versions du dépôt (mises à jour).
RUN apt-get update \
 && apt-get install -y --no-install-recommends network-manager curl git openssh-client \
 && rm -rf /var/lib/apt/lists/*
COPY --from=dockercli /usr/local/bin/docker /usr/local/bin/docker
COPY --from=dockercli /usr/local/libexec/docker/cli-plugins /usr/local/libexec/docker/cli-plugins
RUN pip install --no-cache-dir fastapi "uvicorn[standard]"

ENV PYTHONDONTWRITEBYTECODE=1
COPY app.py update.py providers.py hotspot.py actu.py codegraph.py vertex.py /app/
COPY tests /app/tests
COPY static /app/static
EXPOSE 8080
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8080", "--app-dir", "/app"]
