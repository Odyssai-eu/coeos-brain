# Relais Vertex : API compatible OpenAI vers Google Vertex AI, pour les services de la box.
# Module éteint par défaut (profil compose "vertex"). Aucun port publié : les autres
# conteneurs le joignent sur le réseau interne. Le compte de service est déposé à part.
FROM python:3.11-slim-bookworm

# cryptography 50.0.2 : version éprouvée sur le processeur du Mac mini 2010 (Core 2 Duo, sous x86-64-v2). Ne pas la changer sans la réessayer sur cette machine.
RUN pip install --no-cache-dir fastapi "uvicorn[standard]" httpx "cryptography==50.0.2"

ENV PYTHONDONTWRITEBYTECODE=1
COPY app.py auth.py /app/
EXPOSE 8092
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8092", "--app-dir", "/app"]
