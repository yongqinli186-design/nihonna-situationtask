FROM python:3.12-slim
WORKDIR /app
COPY server.py scenarios.json ./
COPY web ./web
RUN useradd --create-home classroom && mkdir -p /app/data && chown classroom:classroom /app/data
USER classroom
ENV HOST=0.0.0.0 PORT=8768 PYTHONUNBUFFERED=1
EXPOSE 8768
VOLUME ["/app/data"]
CMD ["python", "-B", "server.py"]
