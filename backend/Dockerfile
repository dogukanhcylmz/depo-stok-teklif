FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /srv

COPY requirements.txt requirements-dev.txt ./
RUN pip install -r requirements-dev.txt

COPY alembic.ini ./
COPY migrations ./migrations
COPY app ./app
COPY tests ./tests

RUN useradd --create-home --uid 1000 app
USER app

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8081"]
