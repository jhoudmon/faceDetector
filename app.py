"""Numérotation des visages de photos de groupe : site Flask, servi par gunicorn (gunicorn.conf.py).

Une photo envoyée est gardée 30 jours ; sa version numérotée est calculée au premier affichage puis gardée telle quelle
(numérotation figée, même après une mise à jour du script). L'accès est contrôlé en amont par oauth2-proxy (Keycloak).
"""

import os
import re
import tempfile
import uuid
from datetime import date, datetime, timedelta

import magic
from flask import Flask, abort, redirect, render_template, request, send_file
from PIL import Image
from werkzeug.exceptions import HTTPException, RequestEntityTooLarge

import numbering

STORAGE = os.environ.get('STORAGE_DIR', '/var/storage')
RETENTION_DAYS = 30
MAX_UPLOAD_MB = 50
MAX_PIXELS = 100_000_000
MIME_EXTENSIONS = {'image/jpeg': '.jpg', 'image/png': '.png'}

UUID_PATTERN = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
DATE_PATTERN = re.compile(r'^\d{8}$')

app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = MAX_UPLOAD_MB * 1024 * 1024
# Garde-fou supplémentaire de Pillow contre les bombes de décompression
Image.MAX_IMAGE_PIXELS = MAX_PIXELS


class PhotoError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def day_directory(day):
    return os.path.join(STORAGE, day[0:4], day[4:6], day[6:8])


def original_of(photo_id, day):
    """Chemin de l'original, après contrôle strict de l'identifiant et de la date (aucun chemin construit à partir
    d'une valeur non vérifiée) ; erreur 404 si la photo n'existe pas ou a dépassé sa durée de conservation."""
    if not UUID_PATTERN.match(photo_id) or not DATE_PATTERN.match(day):
        abort(404)
    try:
        sent = datetime.strptime(day, '%Y%m%d').date()
    except ValueError:
        abort(404)
    if sent < date.today() - timedelta(days=RETENTION_DAYS):
        abort(404)
    for extension in MIME_EXTENSIONS.values():
        path = os.path.join(day_directory(day), photo_id + extension)
        if os.path.isfile(path):
            return path
    abort(404)


@app.get('/')
def index():
    return render_template('index.html', retention=RETENTION_DAYS, max_mb=MAX_UPLOAD_MB,
                           max_megapixels=MAX_PIXELS // 1_000_000)


@app.post('/upload')
def upload():
    sent = request.files.get('input')
    if sent is None or not sent.filename:
        raise PhotoError(400, "Aucune photo n'a été envoyée.")
    day = date.today().strftime('%Y%m%d')
    directory = day_directory(day)
    os.makedirs(directory, exist_ok=True)
    photo_id = str(uuid.uuid4())
    received = os.path.join(directory, photo_id + '.part')
    sent.save(received)
    try:
        mime = magic.from_file(received, mime=True)
        if mime not in MIME_EXTENSIONS:
            raise PhotoError(400, "Seules les photos JPEG et PNG sont acceptées.")
        # Dimensions lues dans l'en-tête, sans décoder l'image
        try:
            with Image.open(received) as image:
                width, height = image.size
        except (Image.DecompressionBombError, OSError):
            raise PhotoError(400, "Cette photo est illisible ou trop grande.")
        if width * height > MAX_PIXELS:
            raise PhotoError(413, f"Cette photo fait {width} × {height} pixels : "
                                  f"{MAX_PIXELS // 1_000_000} millions de pixels au plus.")
        os.rename(received, os.path.join(directory, photo_id + MIME_EXTENSIONS[mime]))
    finally:
        if os.path.exists(received):
            os.unlink(received)
    return redirect(f'/photo/{photo_id}/{day}/numerotee', code=303)


@app.get('/photo/<photo_id>/<day>/originale')
def original(photo_id, day):
    path = original_of(photo_id, day)
    return send_file(path, download_name=os.path.basename(path))


@app.get('/photo/<photo_id>/<day>/numerotee')
def numbered(photo_id, day):
    path = original_of(photo_id, day)
    result = os.path.join(os.path.dirname(path), photo_id + '-numerotee.jpg')
    # Numérotation figée : calculée une fois, puis servie telle quelle jusqu'à la fin de la conservation
    if not os.path.isfile(result):
        handle, work = tempfile.mkstemp(suffix='.jpg', dir=os.path.dirname(path))
        os.close(handle)
        try:
            numbering.number_photo(path, work)
            os.replace(work, result)
        except ValueError:
            raise PhotoError(400, "Cette photo est illisible.")
        finally:
            if os.path.exists(work):
                os.unlink(work)
    return send_file(result, mimetype='image/jpeg', download_name=f'{photo_id}_numerotee.jpg')


@app.get('/photo/<photo_id>/<day>/numerotee/<int:increment>')
def numbered_with_increment(photo_id, day, increment):
    """Anciens liens, du temps où l'on choisissait un incrément : la numérotation va désormais de 1 en 1."""
    return redirect(f'/photo/{photo_id}/{day}/numerotee', code=301)


@app.errorhandler(PhotoError)
def photo_error(error):
    return render_template('erreur.html', message=error.message), error.status


@app.errorhandler(RequestEntityTooLarge)
def too_large(error):
    return render_template('erreur.html', message=f"Cette photo dépasse {MAX_UPLOAD_MB} Mo."), 413


@app.errorhandler(HTTPException)
def http_error(error):
    message = "Cette photo n'existe pas ou n'est plus conservée." if error.code == 404 else "La demande n'a pas abouti."
    return render_template('erreur.html', message=message), error.code


@app.errorhandler(Exception)
def unexpected_error(error):
    app.logger.exception('Erreur inattendue')
    return render_template('erreur.html', message="Une erreur est survenue. Réessayez plus tard."), 500
