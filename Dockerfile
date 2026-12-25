# Détection des visages pour l'outil « Photos de groupe », construite sur le poste de développement puis envoyée au NAS
# (ninapsy-app, deploy/README.md, « Photos de groupe »). Images de base en version exacte, suivies par Dependabot.
FROM python:3.13.18-slim-trixie

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Modèle YuNet d'OpenCV (opencv_zoo, licence MIT), vérifié par son empreinte
ADD --chmod=644 --checksum=sha256:8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4 \
    https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx \
    /app/models/face_detection_yunet_2023mar.onnx
RUN chmod 755 /app/models

# L'outil « Photos de groupe » (dépôt group-photo-labeler, fichier unique de dist/), à un commit précis, vérifié par son
# empreinte : pour une nouvelle version, changer les deux et reconstruire (ninapsy-app, deploy/README.md)
ADD --chmod=644 --checksum=sha256:1bc5f7002accbc29384f47827a26cc593df49256f8843b7e0e53694c933bce57 \
    https://raw.githubusercontent.com/jhoudmon/group-photo-labeler/79d2f46526ffc28d51394b51991ab4c716767964/dist/photos-de-groupe.html \
    /app/outil/photos-de-groupe.html
RUN chmod 755 /app/outil

COPY app.py consultation.py detection.py edition.py faces.py notes.py store.py suggestions.py gunicorn.conf.py ./

RUN useradd -u 1001 -M -s /usr/sbin/nologin facedetector
USER facedetector

# OpenCV : fils de calcul en attente passive (pas d'attente active qui consomme du processeur au repos), au plus deux
ENV OMP_WAIT_POLICY=PASSIVE OMP_NUM_THREADS=2 OPENCV_IO_MAX_IMAGE_PIXELS=100000000 PYTHONUNBUFFERED=1

EXPOSE 8000
CMD ["gunicorn", "--config", "/app/gunicorn.conf.py", "app:app"]
