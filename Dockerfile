FROM python:3.11-slim

WORKDIR /app

# 禁用 Python 输出缓冲，便于容器日志实时输出
ENV PYTHONUNBUFFERED=1

COPY config.json app.py ./
COPY backend ./backend
COPY static ./static

RUN mkdir -p /app/data

EXPOSE 8765

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
  CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/api/health', timeout=3)" || exit 1

CMD ["python3", "app.py"]
