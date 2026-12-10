FROM python:3.12-slim

WORKDIR /srv/mock_api

RUN pip install --no-cache-dir \
    fastapi>=0.115.0 \
    pydantic>=2.9.0 \
    pydantic-settings>=2.6.0 \
    uvicorn[standard]>=0.32.0

COPY mock_api /srv/mock_api/mock_api

ENV MOCK_DATA_DIR=/data
ENV PYTHONPATH=/srv/mock_api

EXPOSE 8001

CMD ["uvicorn", "mock_api.main:app", "--host", "0.0.0.0", "--port", "8001"]
