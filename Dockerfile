FROM python:3.11-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY data ./data
COPY tests ./tests

ENV DATA_DIR=/app/data
ENV DB_PATH=/data/gift_ops.db
ENV LLM_BASE_URL=http://llama:8080
ENV MODEL_NAME=qwen2.5-3b-instruct
ENV PYTHONUNBUFFERED=1
ENV PYTHONPATH=/app

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
