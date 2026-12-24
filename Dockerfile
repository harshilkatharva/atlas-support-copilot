FROM python:3.12-slim

WORKDIR /srv/atlas

RUN apt-get update && apt-get install -y --no-install-recommends \
    libgl1 \
    libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml README.md questions.csv tickets.json orders.json ./
COPY core ./core
COPY gateway ./gateway
COPY prompts ./prompts
COPY memory ./memory
COPY rag ./rag
COPY ingest ./ingest
COPY retrieval ./retrieval
COPY app ./app
COPY agent ./agent
COPY mcp_server ./mcp_server
COPY guardrails ./guardrails
COPY eval ./eval
COPY mock_api ./mock_api
COPY kb ./kb

RUN pip install --no-cache-dir --extra-index-url https://download.pytorch.org/whl/cpu -e ".[rag]"

ENV PYTHONUNBUFFERED=1 \
    HF_HOME=/root/.cache/huggingface \
    TORCH_HOME=/root/.cache/torch
EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
