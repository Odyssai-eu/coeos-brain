FROM python:3.11-slim

RUN pip install --no-cache-dir fastembed

COPY server.py /app/server.py
EXPOSE 8600
CMD ["python", "/app/server.py"]
