FROM python:3.11-slim

# numpy 2.x exige x86-64-v2 (SSE4.2) — le Mac mini 2010 (Core 2 Duo) ne l'a
# pas. numpy 1.26.x reste en baseline x86-64 et lightrag-hku 1.4.16 l'accepte
# (testé sur la cible, import OK). Ne pas retirer ce pin sans re-tester.
RUN pip install --no-cache-dir "numpy<2" "lightrag-hku[api]==1.4.16"

# Charge les reglages de l admin avant de lancer le serveur (voir entrypoint.sh).
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh
ENTRYPOINT ["/entrypoint.sh"]

EXPOSE 8767
CMD ["python", "-m", "lightrag.api.lightrag_server", "--host", "0.0.0.0", \
     "--port", "8767", "--working-dir", "/data", \
     "--llm-binding", "openai", "--embedding-binding", "openai"]
