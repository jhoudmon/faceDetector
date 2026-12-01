"""Détection des visages d'une photo de groupe (YuNet, intégré à OpenCV).

La détection est déterministe : la même photo donne toujours les mêmes visages (vérifié le 29/11/2026, 18 passages sur
10 photos, de 1 à 8 fils de calcul), à versions égales d'OpenCV et du modèle.
"""

import os

import cv2
import numpy as np

MODEL = os.environ.get('YUNET_MODEL', '/app/models/face_detection_yunet_2023mar.onnx')

# Seuil de confiance de YuNet (validé le 29/11/2026 sur des photos réelles), recouvrement maximal entre deux visages
SCORE_THRESHOLD = 0.6
NMS_THRESHOLD = 0.3
TOP_K = 5000

# La détection se fait sur une copie réduite à cette largeur au plus : assez pour des visages de photo de groupe,
# bien plus rapide qu'en pleine résolution sur un scan
DETECTION_MAX_WIDTH = 3000

_detector = None


def _yunet(width, height):
    global _detector
    if _detector is None:
        _detector = cv2.FaceDetectorYN.create(MODEL, '', (width, height), SCORE_THRESHOLD, NMS_THRESHOLD, TOP_K)
    else:
        _detector.setInputSize((width, height))
    return _detector


# Passage de l'image enregistrée à l'image affichée, pour chaque orientation EXIF (comme ImageOps.exif_transpose)
_TO_DISPLAY = {
    1: lambda img: img,
    2: lambda img: cv2.flip(img, 1),
    3: lambda img: cv2.rotate(img, cv2.ROTATE_180),
    4: lambda img: cv2.flip(img, 0),
    5: lambda img: cv2.transpose(img),
    6: lambda img: cv2.rotate(img, cv2.ROTATE_90_CLOCKWISE),
    7: lambda img: cv2.flip(cv2.transpose(img), -1),
    8: lambda img: cv2.rotate(img, cv2.ROTATE_90_COUNTERCLOCKWISE),
}
ORIENTATIONS = tuple(_TO_DISPLAY)


def decode(data, orientation):
    """Image décodée en mémoire puis redressée selon l'orientation donnée par l'outil, qui est seul à en décider :
    l'orientation inscrite dans le fichier est ignorée. YuNet ne reconnaît que les visages droits, d'où la détection
    sur l'image affichée. None si illisible."""
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION)
    return None if img is None else _TO_DISPLAY[orientation](img)


def detect_faces(img):
    """Visages de l'image, en pixels de l'image : liste de {x, y, w, h, score}."""
    height, width = img.shape[:2]
    scale = min(1.0, DETECTION_MAX_WIDTH / width)
    work = img if scale == 1.0 else cv2.resize(
        img, (round(width * scale), round(height * scale)), interpolation=cv2.INTER_AREA)
    _, found = _yunet(work.shape[1], work.shape[0]).detect(work)
    faces = []
    for f in [] if found is None else found:
        x, y, w, h = (float(v) / scale for v in f[:4])
        faces.append({'x': round(x, 1), 'y': round(y, 1), 'w': round(w, 1), 'h': round(h, 1),
                      'score': round(float(f[14]), 3)})
    return faces
