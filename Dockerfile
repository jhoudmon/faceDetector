# Numérotation des visages de photos de groupe, construite sur le poste de développement puis envoyée au NAS
# (ninapsy-app, deploy/README.md, « Numérotation des photos »). Images de base en version exacte, suivies par Dependabot.
FROM python:3.13.18-slim-trixie

# exiftool (copie des métadonnées), libmagic (type réel des fichiers reçus) : versions à jour de Debian
RUN apt-get update && apt-get install -y --no-install-recommends libimage-exiftool-perl libmagic1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Modèle YuNet d'OpenCV (opencv_zoo, licence MIT), vérifié par son empreinte
ADD --chmod=644 --checksum=sha256:8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4 \
    https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx \
    /app/models/face_detection_yunet_2023mar.onnx
RUN chmod 755 /app/models

COPY app.py numbering.py gunicorn.conf.py ./
COPY templates templates
COPY static static

RUN useradd -u 1001 -M -s /usr/sbin/nologin facedetector && mkdir -p /var/storage && chown facedetector /var/storage
USER facedetector

# OpenCV : fils de calcul en attente passive (pas d'attente active qui consomme du processeur au repos), au plus deux
ENV OMP_WAIT_POLICY=PASSIVE OMP_NUM_THREADS=2 OPENCV_IO_MAX_IMAGE_PIXELS=100000000 PYTHONUNBUFFERED=1

EXPOSE 8000
CMD ["gunicorn", "--config", "/app/gunicorn.conf.py", "app:app"]
