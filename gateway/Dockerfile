FROM python:3.11-slim

# poppler-utils : pdftotext, pdfinfo, pdftoppm (PDF et scans) ; pandoc : DOCX, PPTX ;
# git : le vault est un depot, pousse vers la forge de la box (vaultsync.py).
RUN apt-get update \
 && apt-get install -y --no-install-recommends poppler-utils pandoc git \
 && rm -rf /var/lib/apt/lists/*
# httpx : seulement pour les tests HTTP joues dans le conteneur (TestClient).
# youtube-transcript-api : sous-titres des videos (youtube.py). Version nommee :
# quand YouTube change, on monte ce numero et la box reconstruit cette couche.
# graphifyy : construit le graphe de code des depots de la forge (codegraph.py), AST
# seulement, sans modele. Version nommee : on la monte a la main, jamais au hasard.
RUN pip install --no-cache-dir fastapi "uvicorn[standard]" python-multipart \
    "psycopg[binary,pool]" trafilatura httpx youtube-transcript-api==1.2.5 graphifyy==0.8.31

# /graphs : graphes de code (codegraph.py). Le conteneur tourne sous l uid de l hote,
# et un volume nomme prend le proprietaire et le mode du dossier de l image au premier
# montage : sans ce chmod, le volume ne serait pas inscriptible par la gateway.
RUN mkdir -p /graphs && chmod 0777 /graphs

# Le conteneur tourne sous l uid de l hote (fichiers du vault a son nom) :
# cet uid n a pas de home dans l image, les outils ecrivent leurs caches dans /tmp.
ENV HOME=/tmp PYTHONDONTWRITEBYTECODE=1

COPY *.py /app/
COPY static /app/static
COPY tests /app/tests
EXPOSE 8000
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000", "--app-dir", "/app"]
