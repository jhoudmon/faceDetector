"""Consultation d'un album par un lien : relais vers Immich, sans connexion.

Le visiteur ouvre l'outil en consultation (GET /voir#<clé>) ; sa page ne parle qu'à ce relais, qui interroge Immich par
le réseau interne et ne garde rien. Le relais ne joint qu'une adresse, celle d'Immich (IMMICH_URL) ; il ne va jamais
chercher une adresse fournie par une requête.

Chaque requête porte le partage dans son corps JSON, jamais dans l'adresse (journaux) :
    {"partage": {"cle": "…"} | {"slug": "…"} | {"lien": "https://<nom public d'Immich>/share/…"}, "jeton": "…"}
et chaque requête revérifie le partage auprès d'Immich (expiré, supprimé : refusé aussitôt). Immich laisse la clé seule
ouvrir les photos d'un partage protégé par mot de passe : le relais, lui, exige d'abord le jeton que rend la vérification
du mot de passe (POST /consultation/connexion), une empreinte et non le mot de passe.

Adresses (toutes en POST, corps JSON) :
    /consultation/partage     le partage : type, titre, expiration, téléchargement permis, photos (identifiants)
    /consultation/connexion   vérification du mot de passe → jeton
    /consultation/xmp         blocs XMP bruts de photos (lus jusqu'au début de l'image), que l'outil interprète,
                              orientation EXIF (pour rapprocher ses visages de ceux d'Immich, mesurés sur l'image
                              redressée), visages reconnus par Immich (cadre, nom, rang corrigé dans l'outil, store.py),
                              que l'outil fusionne avec les siens, et titre tiré de la description d'Immich
    /consultation/vignette    vignette d'une photo
    /consultation/photo       original d'une photo

Refus : {"code": "…", "message": "…"} ; le code dit le cas, l'outil choisit le texte affiché selon l'écran.

Visages d'Immich : Immich les cache aux liens de partage (liste « people » toujours vide) ; le relais les lit avec une
clé d'API du propriétaire des photos, en lecture seule (IMMICH_API_KEY, lue dans IMMICH_API_KEY_FILE), seulement pour
une photo dont il vient d'obtenir l'original par le partage (partage valable, photo comprise). Sans clé, ou photo
refusée à la clé : aucun visage d'Immich, sans erreur.
"""

import base64
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from http.cookies import SimpleCookie

from flask import Blueprint, Response, current_app, jsonify, request, stream_with_context

import store

blueprint = Blueprint('consultation', __name__, url_prefix='/consultation')

# Plafonds et délais
MAX_PHOTOS = 2000
MAX_XMP_BATCH = 50
MAX_HEAD_BYTES = 16 * 1024 * 1024  # métadonnées avant l'image : au-delà, la photo est ignorée
MAX_ORIGINAL_BYTES = 200 * 1024 * 1024
API_TIMEOUT = 10
FILE_TIMEOUT = 30
MAX_NAME_LENGTH = 200
CHUNK = 64 * 1024

SHARE_TOKEN_COOKIE = 'immich_shared_link_token'
KEY_PATTERN = re.compile(r'[A-Za-z0-9_-]{1,200}')
SLUG_PATTERN = re.compile(r'[A-Za-z0-9._~-]{1,200}')
ID_PATTERN = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')
TOKEN_PATTERN = re.compile(r'[A-Za-z0-9+/=,%_-]{1,2000}')
IMAGE_TYPES = {'image/jpeg', 'image/png', 'image/webp'}
ORIGINAL_TYPES = {'image/jpeg', 'image/png'}

JPEG_SOI = b'\xff\xd8'
XMP_HEADER = b'http://ns.adobe.com/xap/1.0/\0'
EXTENDED_XMP_HEADER = b'http://ns.adobe.com/xmp/extension/\0'
EXIF_HEADER = b'Exif\0\0'
ORIENTATION_TAG = 0x0112
PNG_SIGNATURE = b'\x89PNG\r\n\x1a\n'
PNG_XMP_KEYWORD = b'XML:com.adobe.xmp\0'


class Refusal(Exception):
    """Refus rendu au navigateur : statut HTTP, code du cas, message par défaut"""

    def __init__(self, status, code, message):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def unavailable():
    return Refusal(503, 'indisponible', "Les photos ne sont pas disponibles pour le moment. Réessayez plus tard.")


def expired():
    return Refusal(410, 'lien-expire',
                   "Ce lien n'est plus valable. Demandez un nouveau lien à la personne qui vous l'a envoyé.")


def read_api_key(path):
    """Clé d'API d'Immich lue dans son fichier ; vide si le fichier n'est pas déclaré ou ne se lit pas"""
    if not path:
        return ''
    try:
        with open(path, encoding='utf-8') as file:
            key = file.read().strip()
    except OSError as error:
        print(f"Clé d'API d'Immich illisible ({path}) : {error.strerror}", flush=True)
        return ''
    return key if KEY_PATTERN.fullmatch(key) else ''


def enabled():
    return bool(current_app.config.get('IMMICH_URL'))


@blueprint.before_request
def only_when_configured():
    if not enabled():
        return jsonify(message="Page introuvable."), 404
    return None


@blueprint.errorhandler(Refusal)
def refusal(error):
    response = jsonify(code=error.code, message=error.message)
    response.status_code = error.status
    response.headers['Cache-Control'] = 'no-store'
    return response


# --- Le partage désigné par la requête ---

class Share:
    def __init__(self, key=None, slug=None, token=None):
        self.key = key
        self.slug = slug
        self.token = token

    def identity(self):
        return {'cle': self.key} if self.key else {'slug': self.slug}

    def query(self, **params):
        params['key' if self.key else 'slug'] = self.key or self.slug
        return urllib.parse.urlencode(params)


def parse_link(link):
    """Clé ou nom court d'un lien de partage collé ; seuls les liens de l'Immich déclaré sont reconnus"""
    not_a_link = Refusal(400, 'pas-un-lien', "Ce n'est pas un lien de partage de vos photos.")
    public = urllib.parse.urlsplit(current_app.config.get('IMMICH_PUBLIC_URL', ''))
    try:
        url = urllib.parse.urlsplit(link.strip())
    except ValueError:
        raise not_a_link
    if url.scheme != 'https' or not public.hostname or url.hostname != public.hostname or url.port != public.port:
        raise not_a_link
    match = re.fullmatch(r'/(share|s)/([^/]+)/?', url.path)
    if not match:
        raise not_a_link
    value = urllib.parse.unquote(match.group(2))
    if match.group(1) == 'share' and KEY_PATTERN.fullmatch(value):
        return Share(key=value)
    if match.group(1) == 's' and SLUG_PATTERN.fullmatch(value):
        return Share(slug=value)
    raise not_a_link


def requested_share(body):
    shared = body.get('partage')
    if not isinstance(shared, dict):
        raise Refusal(400, 'demande', "Demande incomplète.")
    if isinstance(shared.get('lien'), str):
        share = parse_link(shared['lien'])
    elif isinstance(shared.get('cle'), str) and KEY_PATTERN.fullmatch(shared['cle']):
        share = Share(key=shared['cle'])
    elif isinstance(shared.get('slug'), str) and SLUG_PATTERN.fullmatch(shared['slug']):
        share = Share(slug=shared['slug'])
    else:
        raise expired()
    token = body.get('jeton')
    if isinstance(token, str) and TOKEN_PATTERN.fullmatch(token):
        share.token = token
    return share


def json_body():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise Refusal(400, 'demande', "Demande incomplète.")
    return body


# --- Appels à Immich ---

class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Le relais ne suit aucune redirection : il ne joint que l'adresse d'Immich"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


OPENER = urllib.request.build_opener(NoRedirect)


def immich(path, share, *, method='GET', data=None, timeout=API_TIMEOUT, **params):
    """Réponse ouverte d'Immich (à fermer) ; urllib.error.HTTPError pour un refus, unavailable() si injoignable"""
    url = f"{current_app.config['IMMICH_URL'].rstrip('/')}/api{path}?{share.query(**params)}"
    headers = {'Accept': 'application/json'}
    if data is not None:
        headers['Content-Type'] = 'application/json'
        data = json.dumps(data).encode()
    if share.token:
        headers['Cookie'] = f'{SHARE_TOKEN_COOKIE}={share.token}'
    try:
        return OPENER.open(urllib.request.Request(url, data=data, headers=headers, method=method), timeout=timeout)
    except urllib.error.HTTPError:
        raise
    except (urllib.error.URLError, OSError) as error:
        current_app.logger.warning('Immich injoignable : %s', error)
        raise unavailable()


def immich_json(path, share, **options):
    try:
        with immich(path, share, **options) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as error:
        with error:
            raise immich_refusal(error)
    except ValueError:
        raise unavailable()


def immich_refusal(error):
    """Refus d'Immich traduit pour le visiteur"""
    if error.code == 401:
        try:
            message = json.loads(error.read()).get('message', '')
        except (ValueError, AttributeError, OSError):
            message = ''
        if 'password' in str(message).lower():
            return Refusal(401, 'mot-de-passe', "Ces photos sont protégées par un mot de passe.")
        return expired()
    if error.code in (400, 403, 404):
        return expired()
    current_app.logger.warning("Immich a répondu %s", error.code)
    return unavailable()


def checked(share):
    """Description du partage, revérifiée auprès d'Immich à chaque demande ; avec mot de passe, le jeton est exigé"""
    info = immich_json('/shared-links/me', share)
    if not isinstance(info, dict) or info.get('type') not in ('ALBUM', 'INDIVIDUAL'):
        raise unavailable()
    return info


def listed_photos(share, info):
    """Identifiants des photos du partage (images seulement, hors corbeille)"""
    if info['type'] == 'INDIVIDUAL':
        assets = info.get('assets') or []
        if len(assets) > MAX_PHOTOS:
            raise too_many()
        return [a['id'] for a in assets if a.get('type') == 'IMAGE' and not a.get('isTrashed')]
    album = (info.get('album') or {}).get('id')
    if not isinstance(album, str) or not ID_PATTERN.fullmatch(album):
        raise unavailable()
    buckets = immich_json('/timeline/buckets', share, albumId=album)
    if sum(int(b.get('count', 0)) for b in buckets) > MAX_PHOTOS:
        raise too_many()
    photos = []
    for bucket in buckets:
        columns = immich_json('/timeline/bucket', share, albumId=album, timeBucket=bucket['timeBucket'])
        ids = columns.get('id', [])
        images = columns.get('isImage', [True] * len(ids))
        trashed = columns.get('isTrashed', [False] * len(ids))
        photos.extend(i for i, image, trash in zip(ids, images, trashed) if image and not trash)
    return photos


def with_key(path, key, *, method='GET', data=None, timeout=API_TIMEOUT, **params):
    """Réponse ouverte d'Immich pour une clé d'API (à fermer) ; urllib.error.HTTPError pour un refus, unavailable() si
    Immich est injoignable"""
    url = f"{current_app.config['IMMICH_URL'].rstrip('/')}/api{path}"
    if params:
        url += '?' + urllib.parse.urlencode(params)
    headers = {'Accept': 'application/json', 'x-api-key': key}
    if data is not None:
        headers['Content-Type'] = 'application/json'
        data = json.dumps(data).encode()
    try:
        return OPENER.open(urllib.request.Request(url, data=data, headers=headers, method=method), timeout=timeout)
    except urllib.error.HTTPError:
        raise
    except (urllib.error.URLError, OSError) as error:
        current_app.logger.warning('Immich injoignable : %s', error)
        raise unavailable()


def json_with_key(path, key, **options):
    """JSON rendu par Immich pour une clé d'API ; urllib.error.HTTPError pour un refus, ValueError si illisible"""
    with with_key(path, key, **options) as response:
        body = response.read()
    return json.loads(body) if body else None


def read_only(path, default, **params):
    """Lecture avec la clé d'API en lecture seule ; default sans clé, si Immich refuse ou ne répond pas"""
    key = current_app.config.get('IMMICH_API_KEY')
    if not key:
        return default
    try:
        return json_with_key(path, key, **params)
    except urllib.error.HTTPError as error:
        with error:
            current_app.logger.warning("Lecture refusée par Immich (%s)", error.code)
        return default
    except (Refusal, ValueError) as error:
        current_app.logger.warning("Lecture d'Immich impossible : %s", type(error).__name__)
        return default


def immich_faces(photo_id):
    """Visages d'une photo selon Immich, lus avec la clé d'API ; liste vide sans clé ou si Immich refuse"""
    faces = read_only('/faces', [], id=photo_id)
    if not isinstance(faces, list):
        return []
    return [face for face in map(face_view, faces) if face is not None]


def description(photo_id):
    """Titre d'une photo tiré de sa description dans Immich (clé d'API en lecture seule) ; vide sans description"""
    asset = read_only(f'/assets/{photo_id}', {})
    info = asset.get('exifInfo') if isinstance(asset, dict) else None
    text = info.get('description') if isinstance(info, dict) else None
    return title_of(text) if isinstance(text, str) else ''


URL_IN_TEXT = re.compile(r'(?:https?://|www\.)\S+', re.IGNORECASE)
MAX_TITLE_LENGTH = 300


def title_of(text):
    """Description sans ses adresses web, espaces et retours à la ligne ramenés à une espace"""
    text = ' '.join(URL_IN_TEXT.sub(' ', text).split())
    return text.strip(' -–—:;,|')[:MAX_TITLE_LENGTH].strip()


def face_view(face):
    """Visage d'Immich : identifiant, cadre rapporté à l'image redressée (0 à 1, coin haut gauche), nom ou vide ;
    personne (identifiant) et origine, que seul l'outil d'édition montre"""
    if not isinstance(face, dict) or not isinstance(face.get('id'), str) or not ID_PATTERN.fullmatch(face['id']):
        return None
    try:
        width, height = float(face['imageWidth']), float(face['imageHeight'])
        x1, y1, x2, y2 = (float(face[k]) for k in ('boundingBoxX1', 'boundingBoxY1', 'boundingBoxX2', 'boundingBoxY2'))
    except (KeyError, TypeError, ValueError):
        return None
    if not (width > 0 and height > 0 and 0 <= x1 < x2 <= width * 1.01 and 0 <= y1 < y2 <= height * 1.01):
        return None
    person = face.get('person')
    name = person.get('name') if isinstance(person, dict) else None
    name = name.strip()[:MAX_NAME_LENGTH] if isinstance(name, str) else ''
    person_id = person.get('id') if isinstance(person, dict) else None
    return {'id': face['id'], 'x': x1 / width, 'y': y1 / height,
            'largeur': min(x2, width) / width - x1 / width, 'hauteur': min(y2, height) / height - y1 / height,
            'nom': name, 'personne': person_id if isinstance(person_id, str) and ID_PATTERN.fullmatch(person_id) else None,
            'manuel': face.get('sourceType') == 'manual'}


def too_many():
    return Refusal(422, 'trop-de-photos', f"Ce partage compte plus de {MAX_PHOTOS} photos.")


def requested_photo_ids(body, limit):
    ids = body.get('photos')
    if not isinstance(ids, list) or not 0 < len(ids) <= limit \
            or not all(isinstance(i, str) and ID_PATTERN.fullmatch(i) for i in ids):
        raise Refusal(400, 'demande', "Demande incomplète.")
    return ids


def download_allowed(info):
    if not info.get('allowDownload'):
        raise Refusal(403, 'telechargement',
                      "Le téléchargement n'est pas autorisé pour ce partage : les noms ne peuvent pas être lus.")


# --- Adresses ---

@blueprint.post('/partage')
def share_details():
    share = requested_share(json_body())
    info = checked(share)
    photos = listed_photos(share, info)
    return no_store(jsonify(
        partage=share.identity(),
        type='album' if info['type'] == 'ALBUM' else 'photos',
        titre=(info.get('album') or {}).get('albumName') or None,
        expiration=info.get('expiresAt'),
        protege=bool(info.get('password')) or share.token is not None,
        telechargement=bool(info.get('allowDownload')),
        photos=photos,
    ))


@blueprint.post('/connexion')
def sign_in():
    body = json_body()
    share = requested_share(body)
    share.token = None
    password = body.get('motDePasse')
    if not isinstance(password, str) or not password or len(password) > 500:
        raise Refusal(401, 'mot-de-passe-faux', "Mot de passe incorrect.")
    try:
        with immich('/shared-links/login', share, method='POST', data={'password': password}) as response:
            cookies = SimpleCookie()
            for header in response.headers.get_all('Set-Cookie') or []:
                cookies.load(header)
    except urllib.error.HTTPError as error:
        with error:
            if error.code == 401:
                try:
                    message = str(json.loads(error.read()).get('message', ''))
                except (ValueError, AttributeError, OSError):
                    message = ''
                if 'key' in message.lower():
                    raise expired()
                raise Refusal(401, 'mot-de-passe-faux', "Mot de passe incorrect.")
            raise immich_refusal(error)
    morsel = cookies.get(SHARE_TOKEN_COOKIE)
    if morsel is None or not TOKEN_PATTERN.fullmatch(morsel.value):
        raise unavailable()
    return no_store(jsonify(jeton=morsel.value))


@blueprint.post('/xmp')
def xmp_blocks():
    body = json_body()
    share = requested_share(body)
    ids = requested_photo_ids(body, MAX_XMP_BATCH)
    download_allowed(checked(share))
    photos = []
    for photo_id in ids:
        try:
            with immich(f'/assets/{photo_id}/original', share, timeout=FILE_TIMEOUT) as response:
                found = read_xmp(response)
            # Original obtenu par le partage : la photo en fait partie, ses visages et sa description peuvent être demandés
            faces = visitor_faces(photo_id)
            title = description(photo_id)
        except urllib.error.HTTPError as error:
            with error:
                found, faces, title = None, [], ''
        if found is None:
            photos.append({'id': photo_id, 'lisible': False, 'visages': faces, 'titre': title})
        else:
            fmt, blocks, orientation = found
            photos.append({'id': photo_id, 'lisible': True, 'format': fmt, 'orientation': orientation,
                           'blocs': [base64.b64encode(b).decode('ascii') for b in blocks], 'visages': faces,
                           'titre': title})
    return no_store(jsonify(photos=photos))


def visitor_faces(photo_id):
    """Visages d'Immich montrés au visiteur : cadre, nom, rang corrigé dans l'outil et note « à éclaircir » s'il y en a (personne et origine
    ne regardent que l'outil d'édition)"""
    faces = immich_faces(photo_id)
    folder = current_app.config.get('DATA_DIR', '')
    rows = store.rows_of(folder, photo_id, faces) if faces else {}
    noted = store.visible_notes(folder, photo_id, faces)
    return [{k: face[k] for k in ('id', 'x', 'y', 'largeur', 'hauteur', 'nom')} | {'rang': rows.get(face['id'])}
            | ({'note': noted[face['id']]} if face['id'] in noted else {})
            for face in faces]


@blueprint.post('/vignette')
def thumbnail():
    body = json_body()
    share = requested_share(body)
    photo_id = requested_photo_ids(body, 1)[0]
    checked(share)
    return relayed(share, f'/assets/{photo_id}/thumbnail', IMAGE_TYPES, size='thumbnail')


@blueprint.post('/photo')
def original():
    body = json_body()
    share = requested_share(body)
    photo_id = requested_photo_ids(body, 1)[0]
    download_allowed(checked(share))
    return relayed(share, f'/assets/{photo_id}/original', ORIGINAL_TYPES)


def relayed(share, path, types, **params):
    """Fichier d'Immich renvoyé au fil de l'eau, sans être écrit ni gardé"""
    try:
        upstream = immich(path, share, timeout=FILE_TIMEOUT, **params)
    except urllib.error.HTTPError as error:
        with error:
            if error.code == 404:
                raise Refusal(404, 'photo-introuvable', "Cette photo n'est plus disponible.")
            raise immich_refusal(error)
    content_type = upstream.headers.get_content_type()
    length = upstream.headers.get('Content-Length')
    if content_type not in types or (length is not None and int(length) > MAX_ORIGINAL_BYTES):
        upstream.close()
        raise Refusal(415, 'format', "Cette photo ne peut pas être affichée.")

    def chunks():
        with upstream:
            sent = 0
            while chunk := upstream.read(CHUNK):
                sent += len(chunk)
                if sent > MAX_ORIGINAL_BYTES:
                    return
                yield chunk

    response = Response(stream_with_context(chunks()), mimetype=content_type)
    if length is not None:
        response.headers['Content-Length'] = length
    return no_store(response)


def no_store(response):
    response.headers['Cache-Control'] = 'no-store'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response


# --- Lecture des métadonnées jusqu'au début de l'image ---

def read_exactly(stream, size, budget):
    if size > budget[0]:
        raise ValueError('métadonnées trop grandes')
    parts = []
    missing = size
    while missing:
        part = stream.read(missing)
        if not part:
            raise ValueError('fichier tronqué')
        parts.append(part)
        missing -= len(part)
    budget[0] -= size
    return b''.join(parts)


def read_xmp(stream):
    """(« jpeg » | « png », blocs XMP bruts, orientation EXIF ou None) ; None si le fichier n'est ni JPEG ni PNG lisible.
    Lit seulement les métadonnées qui précèdent l'image : JPEG jusqu'au début du balayage (SOS), PNG jusqu'au premier
    bloc d'image (IDAT). Blocs JPEG : contenu des segments APP1 XMP et XMP étendu ; PNG : contenu du bloc iTXt XMP."""
    budget = [MAX_HEAD_BYTES]
    try:
        start = read_exactly(stream, 2, budget)
        if start == JPEG_SOI:
            return ('jpeg', *jpeg_xmp(stream, budget))
        if start + read_exactly(stream, 6, budget) == PNG_SIGNATURE:
            return 'png', png_xmp(stream, budget), None  # PNG : orientation dans le XMP, lue par l'outil
    except ValueError:
        return None
    return None


def jpeg_xmp(stream, budget):
    blocks = []
    orientation = None
    while True:
        marker = read_exactly(stream, 1, budget)
        if marker != b'\xff':
            raise ValueError('segment attendu')
        code = read_exactly(stream, 1, budget)[0]
        while code == 0xFF:  # octets de remplissage
            code = read_exactly(stream, 1, budget)[0]
        if code in (0xDA, 0xD9):  # début de l'image ou fin du fichier
            return blocks, orientation
        if 0xD0 <= code <= 0xD7 or code == 0x01:  # marqueurs sans longueur
            continue
        length = int.from_bytes(read_exactly(stream, 2, budget), 'big')
        if length < 2:
            raise ValueError('segment mal formé')
        data = read_exactly(stream, length - 2, budget)
        if code == 0xE1 and (data.startswith(XMP_HEADER) or data.startswith(EXTENDED_XMP_HEADER)):
            blocks.append(data)
        elif code == 0xE1 and data.startswith(EXIF_HEADER) and orientation is None:
            orientation = exif_orientation(data[len(EXIF_HEADER):])


def exif_orientation(tiff):
    """Orientation (1 à 8) du premier répertoire EXIF ; None si absente ou illisible"""
    try:
        order = {b'II': 'little', b'MM': 'big'}[tiff[:2]]
        offset = int.from_bytes(tiff[4:8], order)
        count = int.from_bytes(tiff[offset:offset + 2], order)
        for i in range(count):
            entry = tiff[offset + 2 + 12 * i:offset + 14 + 12 * i]
            if len(entry) < 12:
                return None
            if int.from_bytes(entry[:2], order) == ORIENTATION_TAG:
                value = int.from_bytes(entry[8:10], order)
                return value if 1 <= value <= 8 else None
    except (KeyError, ValueError):
        return None
    return None


def png_xmp(stream, budget):
    blocks = []
    while True:
        length = int.from_bytes(read_exactly(stream, 4, budget), 'big')
        kind = read_exactly(stream, 4, budget)
        if kind in (b'IDAT', b'IEND'):
            return blocks
        data = read_exactly(stream, length, budget)
        read_exactly(stream, 4, budget)  # contrôle (CRC)
        if kind == b'iTXt' and data.startswith(PNG_XMP_KEYWORD):
            blocks.append(data)
