FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends tmux procps \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY app/ /app/app/
COPY tests/ /app/tests/
COPY receipts/ /app/receipts/
COPY pytest.ini /app/pytest.ini
COPY service.Dockerfile /app/Dockerfile
ENV PYTHONPATH=/app
COPY AGENTS.md /app/AGENTS.md
COPY SKILL.md /app/SKILL.md
