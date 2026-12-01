"""faceDetector : détection des visages pour l'outil « Photos de groupe » (Flask, servi par gunicorn, gunicorn.conf.py).

L'outil envoie la photo à POST /detection?orientation=N (orientation EXIF telle qu'il l'a lue, 1 par défaut) et reçoit
les cadres des visages dans l'image affichée ; la photo est traitée en mémoire et n'est
jamais écrite sur disque. L'accès est contrôlé en amont par oauth2-proxy (Keycloak).
"""

import io

from flask import Flask, jsonify, request
from PIL import Image
from werkzeug.exceptions import HTTPException, RequestEntityTooLarge

import detection

MAX_UPLOAD_MB = 50
MAX_PIXELS = 100_000_000
# Formats reconnus à leurs premiers octets, et types déclarés acceptés : un type image/* oblige le navigateur à demander
# l'accord du serveur avant un envoi depuis un autre site (accord jamais donné), en plus du cookie de connexion
SIGNATURES = {'image/jpeg': b'\xff\xd8\xff', 'image/png': b'\x89PNG\r\n\x1a\n'}

app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = MAX_UPLOAD_MB * 1024 * 1024
# Garde-fou supplémentaire de Pillow contre les bombes de décompression
Image.MAX_IMAGE_PIXELS = MAX_PIXELS


class PhotoError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


@app.post('/detection')
def detect():
    if request.mimetype not in SIGNATURES:
        raise PhotoError(415, "Seules les photos JPEG et PNG sont acceptées.")
    orientation = request.args.get('orientation', '1')
    if orientation not in {str(o) for o in detection.ORIENTATIONS}:
        raise PhotoError(400, "Orientation inconnue.")
    orientation = int(orientation)
    data = request.get_data(cache=False)
    if not any(data.startswith(signature) for signature in SIGNATURES.values()):
        raise PhotoError(400, "Seules les photos JPEG et PNG sont acceptées.")
    # Dimensions lues dans l'en-tête, avant tout décodage
    try:
        with Image.open(io.BytesIO(data)) as header:
            width, height = header.size
    except (Image.DecompressionBombError, OSError):
        raise PhotoError(400, "Cette photo est illisible ou trop grande.")
    if width * height > MAX_PIXELS:
        raise PhotoError(413, f"Cette photo fait {width} × {height} pixels : "
                              f"{MAX_PIXELS // 1_000_000} millions de pixels au plus.")
    img = detection.decode(data, orientation)
    if img is None:
        raise PhotoError(400, "Cette photo est illisible.")
    height, width = img.shape[:2]
    return jsonify(width=width, height=height, faces=detection.detect_faces(img))


@app.errorhandler(PhotoError)
def photo_error(error):
    return jsonify(message=error.message), error.status


@app.errorhandler(RequestEntityTooLarge)
def too_large(error):
    return jsonify(message=f"Cette photo dépasse {MAX_UPLOAD_MB} Mo."), 413


@app.errorhandler(HTTPException)
def http_error(error):
    return jsonify(message="La demande n'a pas abouti."), error.code


@app.errorhandler(Exception)
def unexpected_error(error):
    app.logger.exception('Erreur inattendue')
    return jsonify(message="Une erreur est survenue. Réessayez plus tard."), 500
