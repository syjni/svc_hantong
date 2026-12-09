FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
WORKDIR /hantong

COPY pyproject.toml .
COPY app app
COPY seed seed
COPY rules rules
RUN pip install --no-cache-dir ".[test,voice]"

COPY alembic.ini .
COPY alembic alembic
COPY tests tests

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
