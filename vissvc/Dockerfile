FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PYTHONIOENCODING=utf-8 HF_HOME=/models HF_HUB_OFFLINE=0
RUN pip install --no-cache-dir torch==2.5.1 --index-url https://download.pytorch.org/whl/cpu \
 && pip install --no-cache-dir transformers==4.46.3 pillow==11.3.0 numpy==2.1.3 flask==3.1.0 gunicorn==23.0.0 google-cloud-storage==2.18.2 opencv-python-headless==4.10.0.84
# the model is baked into the image, so a cold start never downloads it
RUN python -c "from transformers import AutoModel; AutoModel.from_pretrained('facebook/dinov2-small')"
ENV HF_HUB_OFFLINE=1
WORKDIR /app
COPY vis.py match.py main.py embed_job.py ./
# the service; the indexing job runs the same image with: python embed_job.py
CMD exec gunicorn --bind :$PORT --workers 1 --threads 4 --timeout 120 main:app
