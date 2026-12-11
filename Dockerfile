FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# бот работает не от root: даже при уязвимости в коде у процесса нет прав на систему
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin bot && mkdir -p /app/data && chown bot /app/data
COPY *.py ./
ENV DATA_DIR=/app/data PYTHONDONTWRITEBYTECODE=1
USER bot
CMD ["python", "-u", "bot.py"]
