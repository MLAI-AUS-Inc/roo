FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd --uid 10001 --create-home context && mkdir /data && chown context /data
COPY context_service ./context_service
USER context
EXPOSE 8010
CMD ["uvicorn", "context_service.api.app:app", "--host", "0.0.0.0", "--port", "8010", "--workers", "1", "--no-access-log"]
