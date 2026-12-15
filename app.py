"""faceDetector : version en ligne de l'outil « Photos de groupe » (Flask, servi par gunicorn, gunicorn.conf.py).

GET / sert l'outil (le fichier unique de group-photo-labeler, mis dans l'image), avec la balise qui le déclare en ligne :
adresses de détection, de déconnexion et, si Immich est déclaré (IMMICH_URL) et pour le groupe maphoto-partage, du relais
de consultation (consultation.py), qui fait paraître la fabrication des liens de consultation, et de l'édition des photos
d'Immich (edition.py, avec la clé « édition »). Sans cette balise, l'outil est la version
locale, qui n'appelle aucun service.
GET /voir sert le même outil déclaré en consultation (balise du relais seulement) : la page qu'ouvre un lien de
consultation, sans connexion (oauth2-proxy la laisse passer, avec /consultation/) ; le partage suit le « # » du lien.
L'outil envoie la photo à POST /detection?orientation=N (orientation EXIF telle qu'il l'a lue, 1 par défaut) et reçoit
les cadres des visages dans l'image affichée ; la photo est traitée en mémoire et n'est
jamais écrite sur disque. L'accès est contrôlé en amont par oauth2-proxy (Keycloak).
"""

import io
import json
import os

from flask import Flask, Response, jsonify, request
from PIL import Image
from werkzeug.exceptions import HTTPException, RequestEntityTooLarge

import consultation
import detection
import edition
import suggestions  # noqa: F401 (adresses des suggestions, ajoutées aux blueprints de la consultation et de l'édition)

MAX_UPLOAD_MB = 50
MAX_PIXELS = 100_000_000
# Formats reconnus à leurs premiers octets, et types déclarés acceptés : un type image/* oblige le navigateur à demander
# l'accord du serveur avant un envoi depuis un autre site (accord jamais donné), en plus du cookie de connexion
SIGNATURES = {'image/jpeg': b'\xff\xd8\xff', 'image/png': b'\x89PNG\r\n\x1a\n'}

TOOL_FILE = os.environ.get('TOOL_FILE', '/app/outil/photos-de-groupe.html')
ONLINE_TAG_ID = 'photos-de-groupe-en-ligne'
CONSULTATION_TAG_ID = 'photos-de-groupe-consultation'


def read_tool(path):
    with open(path, encoding='utf-8') as file:
        page = file.read()
    if page.count('</head>') != 1:
        raise RuntimeError(f"{path} : fin d'en-tête introuvable, l'outil ne peut pas être déclaré en ligne")
    return page


def declared(page, tag_id, declaration):
    """Page de l'outil avec une balise de déclaration, juste avant </head>"""
    tag = f'<script type="application/json" id="{tag_id}">{json.dumps(declaration)}</script>'
    return page.replace('</head>', tag + '</head>')


TOOL = read_tool(TOOL_FILE)

app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = MAX_UPLOAD_MB * 1024 * 1024
# Immich, pour la consultation : adresse sur le réseau interne, et adresse publique (reconnaître un lien collé) ;
# sans IMMICH_URL, pas de consultation
app.config['IMMICH_URL'] = os.environ.get('IMMICH_URL', '')
app.config['IMMICH_PUBLIC_URL'] = os.environ.get('IMMICH_PUBLIC_URL', '')
# Clé d'API d'Immich en lecture seule (visages reconnus, qu'Immich cache aux liens de partage), dans un fichier monté ;
# sans elle, la consultation ne montre que les visages enregistrés dans les photos par l'outil
app.config['IMMICH_API_KEY'] = consultation.read_api_key(os.environ.get('IMMICH_API_KEY_FILE', ''))
# Clé d'API d'Immich « édition » (compléter les visages d'une photo d'Immich, groupe maphoto-partage : edition.py) ;
# sans elle, pas d'édition
app.config['IMMICH_EDIT_KEY'] = consultation.read_api_key(os.environ.get('IMMICH_EDIT_KEY_FILE', ''))
# Dossier de la base (rangs des visages d'Immich, store.py), en écriture ; sans lui, rien n'est gardé
app.config['DATA_DIR'] = os.environ.get('DATA_DIR', '')
app.register_blueprint(consultation.blueprint)
app.register_blueprint(edition.blueprint)
# Garde-fou supplémentaire de Pillow contre les bombes de décompression
Image.MAX_IMAGE_PIXELS = MAX_PIXELS


class PhotoError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


@app.get('/')
def tool():
    declaration = {'detection': '/detection', 'signOut': '/oauth2/sign_out'}
    # Fabrication des liens de consultation et édition des photos d'Immich : groupe maphoto-partage seulement (le
    # serveur revérifie le groupe à chaque demande d'édition)
    if consultation.enabled() and edition.member():
        declaration['consultation'] = '/consultation'
        if edition.enabled():
            # Adresse publique d'Immich : liens « Nommer ou corriger dans Immich » (nouvel onglet)
            declaration['edition'] = '/edition'
            declaration['immich'] = app.config['IMMICH_PUBLIC_URL'].rstrip('/')
    return tool_page(declared(TOOL, ONLINE_TAG_ID, declaration))


@app.get('/voir')
def consultation_page():
    if not consultation.enabled():
        return jsonify(message="Page introuvable."), 404
    response = tool_page(declared(TOOL, CONSULTATION_TAG_ID, {'relais': '/consultation'}))
    # Page ouverte sans connexion : ni indexée par les moteurs de recherche, ni gardée par un intermédiaire
    response.headers['X-Robots-Tag'] = 'noindex, nofollow'
    response.headers['Cache-Control'] = 'no-cache, private'
    return response


def tool_page(page):
    response = Response(page, mimetype='text/html')
    # Toujours la version de l'image en service, jamais une copie gardée par le navigateur
    response.headers['Cache-Control'] = 'no-cache'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    # Aucune adresse transmise aux autres sites (la clé d'un lien de consultation suit le « # », jamais transmis)
    response.headers['Referrer-Policy'] = 'no-referrer'
    return response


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
