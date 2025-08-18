FROM python:3.11-slim

WORKDIR /app
COPY proxy/requirements.txt /app/proxy/requirements.txt
RUN pip install --no-cache-dir -r /app/proxy/requirements.txt

COPY proxy /app/proxy
COPY docs /app/docs
COPY repro /app/repro

ENV PYTHONUNBUFFERED=1
ENV OPENAI_API_BASE=https://api.openai.com/v1
ENV AUDIT_LOG_PATH=/app/audit/audit.log.jsonl
RUN mkdir -p /app/audit /app/keys

EXPOSE 8080
CMD ["uvicorn", "proxy.app:app", "--host", "0.0.0.0", "--port", "8080"]
