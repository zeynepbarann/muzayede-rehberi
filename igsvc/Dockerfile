FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY fonts.py .
RUN python fonts.py   # the site's typefaces for the collection catalogue PDF
COPY main.py kept.py books.py booklist.py ai_image.py collection.py market.py tech_names.py names.py auction.py auction_rules.py mailer.py auth_mail.py ig_muzayede.py video_ig.py ./
COPY brand ./brand
CMD exec gunicorn --bind :$PORT --workers 1 --threads 8 --timeout 300 main:app
