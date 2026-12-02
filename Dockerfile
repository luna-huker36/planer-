FROM python:3.13-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY planner.py storage.py telegram_bot.py quick_tunnel.py ./
COPY web/ ./web/
EXPOSE 8080
CMD ["python", "planner.py"]
