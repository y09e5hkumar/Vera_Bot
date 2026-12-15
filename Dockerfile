FROM python:3.12-slim
WORKDIR /app
COPY server.py bot.py ./
COPY vera ./vera
ENV PORT=8080 PYTHONUNBUFFERED=1
EXPOSE 8080
CMD ["python", "server.py"]
