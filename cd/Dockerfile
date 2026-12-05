# Lecteur de CD audio de la box : module éteint par défaut (profil compose "cd").
# cdparanoia lit le disque secteur par secteur ; rien n'est encodé, le son du
# disque part tel quel vers le navigateur (WAV) ou vers la carte son de la box
# (aplay et amixer, du paquet alsa-utils).
FROM python:3.11-slim-bookworm

RUN apt-get update \
 && apt-get install -y --no-install-recommends cdparanoia alsa-utils \
 && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir fastapi "uvicorn[standard]"

ENV PYTHONDONTWRITEBYTECODE=1
COPY app.py disc.py player.py /app/
COPY static /app/static
EXPOSE 8090
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8090", "--app-dir", "/app"]
