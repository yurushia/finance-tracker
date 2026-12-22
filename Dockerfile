FROM python:3.14-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY *.py templates.json ./
COPY web web
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DB_PATH=/data/finance.db
USER 10001:10001
EXPOSE 28418
# One worker only: the Gmail timer and the sync locks live in its memory.
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "28418"]
