FROM python:3.11-slim

RUN pip install --no-cache-dir "lightrag-hku[api]==1.4.16"

EXPOSE 8767
CMD ["python", "-m", "lightrag.api.lightrag_server", "--host", "0.0.0.0", \
     "--port", "8767", "--working-dir", "/data", \
     "--llm-binding", "openai", "--embedding-binding", "openai"]
