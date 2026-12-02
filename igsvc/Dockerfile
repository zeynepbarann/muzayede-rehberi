FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY main.py books.py ai_image.py ./
CMD exec gunicorn --bind :$PORT --workers 1 --threads 8 --timeout 300 main:app
