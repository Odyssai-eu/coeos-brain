FROM python:3.11-slim

# nmcli parle au NetworkManager de l'hôte via le bus D-Bus système monté ;
# docker-cli pilote le socket monté (restart des services, status).
RUN apt-get update \
 && apt-get install -y --no-install-recommends network-manager docker-cli curl \
 && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir fastapi "uvicorn[standard]"

COPY app.py /app/app.py
COPY static /app/static
EXPOSE 8080
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8080", "--app-dir", "/app"]
