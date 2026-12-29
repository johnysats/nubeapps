FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    ANONPDF_CONTAINER=1

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt \
    && python -m spacy download es_core_news_md-3.8.0 --direct \
    && python -m spacy download en_core_web_md-3.8.0 --direct

COPY main.py i18n.py pii.py ner.py redactor.py statement.py jobs.py job_warmup.py healthcheck.py ./
COPY templates ./templates
COPY LICENSE ./

RUN useradd --system --uid 10001 anonpdf
USER anonpdf

EXPOSE 8002
# Restarts a hung server (see healthcheck.py; compose needs init: true).
HEALTHCHECK --interval=60s --timeout=90s --start-period=60s CMD ["python", "healthcheck.py"]
# Single process on purpose: the document store lives in memory.
CMD ["python", "main.py"]
