FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY prachar prachar
COPY static static
ENV PRACHAR_DB=/data/prachar.db
RUN mkdir -p /data
EXPOSE 8000
CMD ["sh", "-c", "uvicorn prachar.app:app --host 0.0.0.0 --port ${PORT:-8000}"]
