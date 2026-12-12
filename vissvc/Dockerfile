# the model as one ONNX file, made once here; the service itself then starts without PyTorch (seconds instead of half a minute)
FROM python:3.12-slim AS model
RUN pip install --no-cache-dir torch==2.5.1 --index-url https://download.pytorch.org/whl/cpu \
 && pip install --no-cache-dir transformers==4.46.3 numpy==2.1.3 onnx==1.17.0 onnxruntime==1.20.1
COPY export_model.py /
RUN mkdir /models && python /export_model.py /models/dinov2-small.onnx

FROM python:3.12-slim
# one thread for each numpy sum: the service already runs several picture checks side by side
ENV PYTHONUNBUFFERED=1 PYTHONIOENCODING=utf-8 OPENBLAS_NUM_THREADS=1
RUN pip install --no-cache-dir onnxruntime==1.20.1 pillow==11.3.0 numpy==2.1.3 flask==3.1.0 gunicorn==23.0.0 google-cloud-storage==2.18.2 opencv-python-headless==4.10.0.84
COPY --from=model /models /models
WORKDIR /app
COPY vis.py match.py main.py embed_job.py ./
RUN python -m compileall -q /app
# the service; the indexing job runs the same image with: python embed_job.py
CMD exec gunicorn --bind :$PORT --workers 1 --threads 8 --timeout 120 main:app
