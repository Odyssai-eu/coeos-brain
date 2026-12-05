# Lecteur de CD audio de la box : module éteint par défaut (profil compose "cd").
# Rien n'est encodé : le son du disque part tel quel vers le navigateur (WAV, les
# secteurs sont lus par le noyau) ou vers la carte son de la box (cdparanoia,
# puis aplay et amixer du paquet alsa-utils). cdparanoia lit aussi le sommaire.
# Les titres et la pochette viennent de MusicBrainz, si la box a internet.
FROM python:3.11-slim-bookworm

RUN apt-get update \
 && apt-get install -y --no-install-recommends cdparanoia alsa-utils \
 && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir fastapi "uvicorn[standard]"

ENV PYTHONDONTWRITEBYTECODE=1
COPY app.py disc.py meta.py player.py /app/
COPY static /app/static
EXPOSE 8090
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8090", "--app-dir", "/app"]
