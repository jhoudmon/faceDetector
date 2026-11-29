"""Détection des visages (YuNet, intégré à OpenCV) et numérotation d'une photo de groupe.

La détection est déterministe : la même photo donne toujours les mêmes visages, donc les mêmes numéros (vérifié le
29/11/2026, 18 passages sur 10 photos, de 1 à 8 fils de calcul), à versions égales d'OpenCV et du modèle.
"""

import math
import os
import subprocess

import cv2

# ============================================================
# CONFIGURATION
# ============================================================

MODEL = os.environ.get('YUNET_MODEL', '/app/models/face_detection_yunet_2023mar.onnx')

# Seuil de confiance de YuNet (validé le 29/11/2026 sur des photos réelles), recouvrement maximal entre deux visages
SCORE_THRESHOLD = 0.6
NMS_THRESHOLD = 0.3
TOP_K = 5000

# La détection se fait sur une copie réduite à cette largeur au plus : assez pour des visages de photo de groupe,
# bien plus rapide qu'en pleine résolution sur un scan
DETECTION_MAX_WIDTH = 3000

# Image produite agrandie à cette largeur au moins, pour des numéros lisibles
MINIMUM_WIDTH_FOR_NUMEROTATION = 2400

ALPHA_OVAL = 0.30

# OpenCV écrit les couleurs dans l'ordre bleu, vert, rouge : (0, 0, 255) est du rouge
NUMBER_COLOR = (0, 0, 255)
NUMBER_OUTLINE_COLOR = (0, 0, 0)
MIN_NUMBER_THICKNESS = 2
OUTLINE_EXTRA_THICKNESS = 2

# Délai maximal d'exiftool, pour qu'un fichier piégé ne bloque pas l'application
EXIFTOOL_TIMEOUT = 10

_detector = None


def _yunet(width, height):
    global _detector
    if _detector is None:
        _detector = cv2.FaceDetectorYN.create(MODEL, '', (width, height), SCORE_THRESHOLD, NMS_THRESHOLD, TOP_K)
    else:
        _detector.setInputSize((width, height))
    return _detector


# ============================================================
# DÉTECTION
# ============================================================

def detect_faces(img):
    """Visages de l'image, en coordonnées de l'image : liste de {left, top, right, bottom}."""
    height, width = img.shape[:2]
    scale = min(1.0, DETECTION_MAX_WIDTH / width)
    work = img if scale == 1.0 else cv2.resize(
        img, (round(width * scale), round(height * scale)), interpolation=cv2.INTER_AREA)
    _, found = _yunet(work.shape[1], work.shape[0]).detect(work)
    faces = []
    for f in [] if found is None else found:
        x, y, w, h = (float(v) / scale for v in f[:4])
        faces.append({'left': int(x), 'top': int(y), 'right': int(x + w), 'bottom': int(y + h)})
    return faces


# ============================================================
# TRI DES VISAGES LIGNE PAR LIGNE
# ============================================================

def face_la_plus_proche(faces, faceRef):
    plusProche = min(
        faces,
        key=lambda face: 10000 if face['top'] < faceRef['bottom']
        else math.hypot(face['top'] - faceRef['bottom'], face['left'] - faceRef['left'])
    )
    return None if plusProche['top'] < faceRef['bottom'] else plusProche


def face_la_plus_haute(faces):
    return min(faces, key=lambda face: face['top'])


def sort_lines(faces):
    """Visages regroupés par ligne, de haut en bas, chaque ligne de gauche à droite."""
    faces_work = faces.copy()
    lines = []
    while faces_work:
        facesRestantes = []
        ligneCourante = []
        faceLaPlusHaute = face_la_plus_haute(faces_work)
        faceLaPlusProche = face_la_plus_proche(faces_work, faceLaPlusHaute)
        for face in faces_work:
            if faceLaPlusProche is None or face['bottom'] <= faceLaPlusProche['top']:
                ligneCourante.append(face)
            else:
                facesRestantes.append(face)
        ligneCourante.sort(key=lambda f: f['left'])
        lines.append(ligneCourante)
        faces_work = facesRestantes
    return lines


# ============================================================
# STYLE DU NUMÉRO
# ============================================================

def get_number_style(face, text):
    """Taille, épaisseur et position du numéro, d'après la taille du visage."""
    font = cv2.FONT_HERSHEY_SIMPLEX
    face_height = face['bottom'] - face['top']
    targetFontHeight = face_height / 3
    (stdSize, _) = cv2.getTextSize(text, font, 1, 1)
    fontScale = targetFontHeight / stdSize[1]
    # Jamais moins de 2 px ; plus épais pour les grands visages
    thickness = max(MIN_NUMBER_THICKNESS, round(targetFontHeight / 15))
    (tw, th), _ = cv2.getTextSize(text, font, fontScale, thickness)
    rectangleSpace = int(face_height / 3)
    cx = face['left'] + (face['right'] - face['left']) // 2
    cy = face['bottom'] + rectangleSpace + th // 2
    axes = (tw // 2 + int(tw * 0.35), th // 2 + int(th * 0.45))
    return {'font': font, 'fontScale': fontScale, 'thickness': thickness,
            'tw': tw, 'th': th, 'cx': cx, 'cy': cy, 'axes': axes}


# ============================================================
# NUMÉROTATION
# ============================================================

def number_photo(inputFile, outputFile):
    """Écrit dans outputFile (JPEG) la photo inputFile avec ses visages numérotés de 1 en 1."""
    img = cv2.imread(inputFile, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError("Image illisible")

    # Détection sur l'image d'origine (réduite au besoin), avant tout agrandissement
    faces = detect_faces(img)

    resized = False
    if img.shape[1] < MINIMUM_WIDTH_FOR_NUMEROTATION:
        scale = MINIMUM_WIDTH_FOR_NUMEROTATION / img.shape[1]
        img = cv2.resize(img, (MINIMUM_WIDTH_FOR_NUMEROTATION, int(img.shape[0] * scale)),
                         interpolation=cv2.INTER_LINEAR)
        faces = [{k: int(v * scale) for k, v in face.items()} for face in faces]
        resized = True

    numbered = [(str(n), face) for n, face in enumerate((f for line in sort_lines(faces) for f in line), 1)]
    styles = [(text, get_number_style(face, text)) for text, face in numbered]

    # Ovales blancs sur un calque, fondus en transparence
    overlay = img.copy()
    for _, style in styles:
        cv2.ellipse(overlay, (style['cx'], style['cy']), style['axes'], 0, 0, 360, (255, 255, 255), -1)
    cv2.addWeighted(overlay, ALPHA_OVAL, img, 1 - ALPHA_OVAL, 0, img)

    # Numéros : contour noir, puis texte rouge
    for text, style in styles:
        position = (style['cx'] - style['tw'] // 2, style['cy'] + style['th'] // 2)
        cv2.putText(img, text, position, style['font'], style['fontScale'], NUMBER_OUTLINE_COLOR,
                    style['thickness'] + OUTLINE_EXTRA_THICKNESS, cv2.LINE_AA)
        cv2.putText(img, text, position, style['font'], style['fontScale'], NUMBER_COLOR,
                    style['thickness'], cv2.LINE_AA)

    if not cv2.imwrite(outputFile, img, [cv2.IMWRITE_JPEG_QUALITY, 95]):
        raise RuntimeError("Impossible d'écrire l'image de sortie")

    # Métadonnées de l'original (description, date, auteur…), sans les balises propres au fichier (pas de -unsafe)
    exiftool = ['exiftool', '-q', '-q', '-overwrite_original']
    subprocess.run(exiftool + ['-TagsFromFile', inputFile, '-all:all', outputFile],
                   check=True, timeout=EXIFTOOL_TIMEOUT)
    if resized:
        h, w = img.shape[:2]
        subprocess.run(exiftool + [f'-ImageWidth={w}', f'-ImageHeight={h}', outputFile],
                       check=True, timeout=EXIFTOOL_TIMEOUT)
    return len(numbered)
