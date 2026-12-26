FROM node:22-alpine AS frontend
WORKDIR /frontend
COPY frontend/package*.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && pip install --no-cache-dir --no-deps hindsight-all==1.3.1 && useradd --uid 10001 --create-home context && mkdir /data && chown context /data
COPY context_service ./context_service
COPY --from=frontend /frontend/out ./frontend/out
USER context
EXPOSE 8010
CMD ["uvicorn", "context_service.api.app:app", "--host", "0.0.0.0", "--port", "8010", "--workers", "1", "--no-access-log"]
