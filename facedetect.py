import cv2
import math
import os
import tempfile
import uuid
import subprocess
import magic

from naja_atra import (
    request_map,
    error_message,
    MultipartFile,
    StaticFile,
    Response,
    PathValue,
    Redirect,
    HttpError,
    server
)

from datetime import datetime
from mtcnn_cv2 import MTCNN


# ============================================================
# CONFIGURATION
# ============================================================

MINIMUM_WIDTH_FOR_NUMEROTATION = 2400
ALPHA_OVAL = 0.30

# Couleur du numéro : OpenCV utilise BGR
# Jaune = B=0, G=255, R=255
NUMBER_COLOR = (0, 0, 255)

# Contour noir autour du numéro
NUMBER_OUTLINE_COLOR = (0, 0, 0)

# Épaisseur minimale du texte
MIN_NUMBER_THICKNESS = 2

# Épaisseur supplémentaire du contour noir
OUTLINE_EXTRA_THICKNESS = 2


detector = MTCNN()


# ============================================================
# MÉTADONNÉES
# ============================================================

def copy_all_metadata(source_path, target_path):
    subprocess.run([
        "exiftool",
        "-overwrite_original",
        "-TagsFromFile",
        source_path,
        "-all:all",
        "-unsafe",
        target_path
    ], check=True)


# ============================================================
# DÉTECTION / TRI DES VISAGES
# ============================================================

def face_la_plus_proche(faces, faceRef):
    plusProche = min(
        faces,
        key=lambda face:
            10000
            if face['top'] < faceRef['bottom']
            else math.hypot(
                face['top'] - faceRef['bottom'],
                face['left'] - faceRef['left']
            )
    )

    return None if plusProche['top'] < faceRef['bottom'] else plusProche


def face_la_plus_haute(faces):
    return min(faces, key=lambda face: face['top'])


# ============================================================
# STYLE DU NUMÉRO
# ============================================================

def get_number_style(face, text):
    """
    Calcule la taille, l'épaisseur et la position du numéro
    à partir de la taille du visage.
    """

    font = cv2.FONT_HERSHEY_SIMPLEX

    face_height = face['bottom'] - face['top']

    # --------------------------------------------------------
    # Hauteur cible du texte
    # --------------------------------------------------------

    targetFontHeight = face_height / 3

    # Calcul initial du fontScale
    (stdSize, _) = cv2.getTextSize(
        text,
        font,
        1,
        1
    )

    fontScale = targetFontHeight / stdSize[1]

    # --------------------------------------------------------
    # Épaisseur adaptative
    # --------------------------------------------------------

    # Le texte ne sera jamais inférieur à 2 px.
    # Pour les grands visages, l'épaisseur augmente
    # progressivement.
    thickness = max(
        MIN_NUMBER_THICKNESS,
        round(targetFontHeight / 15)
    )

    # --------------------------------------------------------
    # Dimensions finales du texte
    # --------------------------------------------------------

    (tw, th), baseline = cv2.getTextSize(
        text,
        font,
        fontScale,
        thickness
    )

    # --------------------------------------------------------
    # Position sous le visage
    # --------------------------------------------------------

    rectangleSpace = int(face_height / 3)

    cx = (
        face['left']
        + (face['right'] - face['left']) // 2
    )

    cy = (
        face['bottom']
        + rectangleSpace
        + th // 2
    )

    # --------------------------------------------------------
    # Dimensions de l'ovale
    # --------------------------------------------------------

    axes = (
        tw // 2 + int(tw * 0.35),
        th // 2 + int(th * 0.45)
    )

    return {
        'font': font,
        'fontScale': fontScale,
        'thickness': thickness,
        'tw': tw,
        'th': th,
        'cx': cx,
        'cy': cy,
        'axes': axes,
    }


# ============================================================
# NUMÉROTATION OPENCV
# ============================================================

def number_with_opencv(inputFile, outputFile, increment):

    # --------------------------------------------------------
    # Lecture de l'image
    # --------------------------------------------------------

    img = cv2.imread(
        inputFile,
        cv2.IMREAD_COLOR
    )

    if img is None:
        raise RuntimeError("Image illisible")

    # --------------------------------------------------------
    # Agrandissement éventuel
    # --------------------------------------------------------

    resized = False

    if img.shape[1] < MINIMUM_WIDTH_FOR_NUMEROTATION:

        scale = (
            MINIMUM_WIDTH_FOR_NUMEROTATION
            / img.shape[1]
        )

        img = cv2.resize(
            img,
            (
                MINIMUM_WIDTH_FOR_NUMEROTATION,
                int(img.shape[0] * scale)
            ),
            interpolation=cv2.INTER_LINEAR
        )

        resized = True

    # --------------------------------------------------------
    # Détection des visages
    # --------------------------------------------------------

    rects = detector.detect_faces(img)

    faces = [
        {
            'left': x,
            'top': y,
            'right': x + w,
            'bottom': y + h
        }
        for r in rects
        for x, y, w, h in [r['box']]
    ]

    # ========================================================
    # TRI DES VISAGES LIGNE PAR LIGNE
    # ========================================================

    faces_work = faces.copy()
    sorted_lines = []

    while faces_work:

        facesRestantes = []
        ligneCourante = []

        faceLaPlusHaute = face_la_plus_haute(
            faces_work
        )

        faceLaPlusProche = face_la_plus_proche(
            faces_work,
            faceLaPlusHaute
        )

        for face in faces_work:

            if (
                faceLaPlusProche is None
                or face['bottom'] <= faceLaPlusProche['top']
            ):
                ligneCourante.append(face)
            else:
                facesRestantes.append(face)

        # Gauche -> droite
        ligneCourante.sort(
            key=lambda f: f['left']
        )

        sorted_lines.append(
            ligneCourante
        )

        faces_work = facesRestantes

    # ========================================================
    # OVALES SUR CALQUE
    # ========================================================

    overlay = img.copy()

    faceNumber = increment

    for ligne in sorted_lines:

        for face in ligne:

            text = str(faceNumber)

            style = get_number_style(
                face,
                text
            )

            # Ovale blanc
            cv2.ellipse(
                overlay,
                (
                    style['cx'],
                    style['cy']
                ),
                style['axes'],
                0,
                0,
                360,
                (255, 255, 255),
                -1
            )

            faceNumber += increment

    # ========================================================
    # FUSION TRANSPARENTE DE L'OVALE
    # ========================================================

    cv2.addWeighted(
        overlay,
        ALPHA_OVAL,
        img,
        1 - ALPHA_OVAL,
        0,
        img
    )

    # ========================================================
    # TEXTE JAUNE + CONTOUR NOIR
    # ========================================================

    faceNumber = increment

    for ligne in sorted_lines:

        for face in ligne:

            text = str(faceNumber)

            style = get_number_style(
                face,
                text
            )

            # Position du texte
            x = (
                style['cx']
                - style['tw'] // 2
            )

            y = (
                style['cy']
                + style['th'] // 2
            )

            # ------------------------------------------------
            # 1. Contour noir
            # ------------------------------------------------

            cv2.putText(
                img,
                text,
                (x, y),
                style['font'],
                style['fontScale'],
                NUMBER_OUTLINE_COLOR,
                style['thickness']
                + OUTLINE_EXTRA_THICKNESS,
                cv2.LINE_AA
            )

            # ------------------------------------------------
            # 2. Texte jaune
            # ------------------------------------------------

            cv2.putText(
                img,
                text,
                (x, y),
                style['font'],
                style['fontScale'],
                NUMBER_COLOR,
                style['thickness'],
                cv2.LINE_AA
            )

            faceNumber += increment

    # ========================================================
    # ÉCRITURE DU FICHIER
    # ========================================================

    success = cv2.imwrite(
        outputFile,
        img
    )

    if not success:
        raise RuntimeError(
            "Impossible d'écrire l'image de sortie"
        )

    # ========================================================
    # COPIE DES MÉTADONNÉES
    # ========================================================

    copy_all_metadata(
        inputFile,
        outputFile
    )

    # ========================================================
    # MISE À JOUR EXIF SI REDIMENSIONNÉ
    # ========================================================

    if resized:

        h, w = img.shape[:2]

        subprocess.run([
            "exiftool",
            "-overwrite_original",
            f"-ImageWidth={w}",
            f"-ImageHeight={h}",
            outputFile
        ], check=True)


# ============================================================
# HTTP - UPLOAD
# ============================================================

@request_map("/upload", method="POST")
def upload(
    increment: str,
    img=MultipartFile("input")
):

    date = datetime.today().strftime(
        '%Y%m%d'
    )

    uuidGenerated = str(
        uuid.uuid4()
    )

    directoryPath = (
        f'/var/storage/'
        f'{date[0:4]}/'
        f'{date[4:6]}/'
        f'{date[6:8]}'
    )

    os.makedirs(
        directoryPath,
        exist_ok=True
    )

    inputFile = (
        f"{directoryPath}/"
        f"{uuidGenerated}"
    )

    img.save_to_file(
        inputFile
    )

    # --------------------------------------------------------
    # Vérification du MIME
    # --------------------------------------------------------

    mime = magic.from_file(
        inputFile,
        mime=True
    )

    if mime not in [
        'image/jpeg',
        'image/png'
    ]:

        os.unlink(inputFile)

        raise HttpError(
            400,
            "Type MIME non supporté"
        )

    # --------------------------------------------------------
    # Extension
    # --------------------------------------------------------

    extension = (
        '.jpg'
        if mime == 'image/jpeg'
        else '.png'
    )

    os.rename(
        inputFile,
        inputFile + extension
    )

    # --------------------------------------------------------
    # Redirection vers la photo numérotée
    # --------------------------------------------------------

    return Redirect(
        f"/photo/"
        f"{uuidGenerated}/"
        f"{date}/"
        f"numerotee/"
        f"{increment}"
    )


# ============================================================
# PHOTO ORIGINALE
# ============================================================

@request_map(
    "/photo/{uuid}/{date}/originale"
)
def downloadOriginale(
    uuidValue=PathValue("uuid"),
    date=PathValue("date")
):

    base = (
        f"/var/storage/"
        f"{date[0:4]}/"
        f"{date[4:6]}/"
        f"{date[6:8]}/"
        f"{uuidValue}"
    )

    if os.path.isfile(
        base + '.png'
    ):

        inputFile = base + '.png'
        contentType = 'image/png'

    elif os.path.isfile(
        base + '.jpg'
    ):

        inputFile = base + '.jpg'
        contentType = 'image/jpeg'

    else:

        raise HttpError(
            404,
            "Photo inexistante"
        )

    with open(
        inputFile,
        "rb"
    ) as f:

        data = f.read()

    return Response(
        200,
        {
            'Content-Type': [
                contentType
            ],
            'Content-Disposition': [
                f'inline; '
                f'filename="{uuidValue}'
                f'{os.path.splitext(inputFile)[1]}"'
            ]
        },
        data
    )


# ============================================================
# PHOTO NUMÉROTÉE
# ============================================================

@request_map(
    "/photo/{uuid}/{date}/numerotee/{increment}"
)
def downloadNumerotee(
    uuidValue=PathValue("uuid"),
    date=PathValue("date"),
    increment=PathValue("increment")
):

    base = (
        f"/var/storage/"
        f"{date[0:4]}/"
        f"{date[4:6]}/"
        f"{date[6:8]}/"
        f"{uuidValue}"
    )

    if os.path.isfile(
        base + '.png'
    ):

        inputFile = base + '.png'

    elif os.path.isfile(
        base + '.jpg'
    ):

        inputFile = base + '.jpg'

    else:

        raise HttpError(
            404,
            "Photo inexistante"
        )

    # --------------------------------------------------------
    # Fichier temporaire JPEG
    # --------------------------------------------------------

    with tempfile.NamedTemporaryFile(
        suffix=".jpg",
        delete=False
    ) as tmp:

        outputFile = tmp.name

    try:

        number_with_opencv(
            inputFile,
            outputFile,
            int(increment)
        )

        with open(
            outputFile,
            "rb"
        ) as f:

            data = f.read()

    finally:

        # Toujours supprimer le temporaire,
        # même en cas d'erreur
        if os.path.exists(outputFile):
            os.unlink(outputFile)

    return Response(
        200,
        {
            'Content-Type': [
                'image/jpeg'
            ],
            'Content-Disposition': [
                f'inline; '
                f'filename="{uuidValue}'
                f'_numerotee_'
                f'{increment}.jpg"'
            ]
        },
        data
    )


# ============================================================
# PAGE PRINCIPALE
# ============================================================

@request_map(
    "/",
    method="GET"
)
def index():

    root = os.path.dirname(
        os.path.abspath(__file__)
    )

    return StaticFile(
        f"{root}/index.html",
        "text/html; charset=utf-8"
    )


# ============================================================
# JAVASCRIPT
# ============================================================

@request_map(
    "/index.js",
    method="GET"
)
def indexJS():

    root = os.path.dirname(
        os.path.abspath(__file__)
    )

    return StaticFile(
        f"{root}/index.js",
        "text/javascript; charset=utf-8"
    )


# ============================================================
# FAVICON
# ============================================================

@request_map(
    "/favicon.ico",
    method="GET"
)
def favicon():

    root = os.path.dirname(
        os.path.abspath(__file__)
    )

    return StaticFile(
        f"{root}/favicon.ico",
        "image/x-icon"
    )


# ============================================================
# ERREURS 404 / 403
# ============================================================

@error_message(
    "404",
    "403"
)
def my_40x_page(
    code,
    message,
    explain=""
):

    root = os.path.dirname(
        os.path.abspath(__file__)
    )

    return StaticFile(
        f"{root}/error404.html",
        "text/html; charset=utf-8"
    )


# ============================================================
# AUTRES ERREURS
# ============================================================

@error_message
def error_message(
    code,
    message,
    explain=""
):

    root = os.path.dirname(
        os.path.abspath(__file__)
    )

    return StaticFile(
        f"{root}/error.html",
        "text/html; charset=utf-8"
    )


# ============================================================
# DÉMARRAGE DU SERVEUR
# ============================================================

server.start(
    port=8000
)


# ============================================================
# DOCKER
# ============================================================

# docker build -t facedetector .
#
# docker run -it --rm \
#   --name facedetector \
#   -p8000:8000 \
#   -v "$PWD":/usr/src/app \
#   facedetector