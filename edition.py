"""Compléter les visages d'une photo d'Immich, depuis l'outil en ligne : réservé au groupe Keycloak maphoto-partage.

L'outil ouvre une photo, un album ou un partage d'Immich ; les visages qu'Immich a déjà y sont verrouillés (son API ne
permet pas de redessiner un cadre, et ses visages gardent ainsi leur empreinte et leurs groupes) ; ceux que l'on ajoute
sont créés dans Immich à l'enregistrement, rattachés à une personne existante, à une personne créée avec le nom choisi,
ou à une nouvelle personne sans nom (Immich exige une personne pour un visage créé à la main). Les rangs corrigés vont
dans la base de faceDetector (store.py), Immich n'ayant pas de rang. Le fichier de la photo n'est jamais modifié.

Le navigateur ne parle qu'à ces adresses ; elles seules joignent Immich, avec la clé d'API « édition »
(IMMICH_EDIT_KEY, lue dans IMMICH_EDIT_KEY_FILE : lecture des photos, albums et visages, recherche et création de
personnes, création de visages, rattachement d'un visage isolé à une personne (face.update, suggestions.py : jamais un
visage qui a déjà une personne) ; ni renommer, ni fusionner, ni supprimer). Les adresses des visiteurs
(consultation.py) gardent la clé en lecture seule.

Accès : oauth2-proxy exige la connexion sur /edition/ et transmet les groupes de l'utilisateur (X-Forwarded-Groups,
qu'il retire d'une requête qui ne passe pas par la connexion) ; seuls les membres de maphoto-partage passent.

Adresses (toutes en POST, corps JSON) :
    /edition/ouvrir        un lien d'Immich (photo, album, partage ; jeton d'un partage protégé, rendu par la
                           vérification du lien de consultation) → titre et photos (identifiants)
    /edition/visages       photos (50 au plus) → blocs XMP, orientation, titre, visages d'Immich (personne, origine,
                           rang gardé)
    /edition/photo         original d'une photo
    /edition/vignette      vignette d'une photo (planche) ou d'une personne (recherche)
    /edition/personnes     recherche dans les personnes d'Immich (mots du nom, sans accents ni majuscules)
    /edition/enregistrer   visages à créer et rangs d'une photo → résultat de chaque visage
    /edition/suggestions/… relecture des suggestions des visiteurs (suggestions.py)
"""

import base64
import re
import unicodedata
import urllib.error
import urllib.parse

from flask import Blueprint, Response, current_app, jsonify, request, stream_with_context

import consultation
import store
from consultation import ID_PATTERN, Refusal, no_store

blueprint = Blueprint('edition', __name__, url_prefix='/edition')

GROUP = 'maphoto-partage'
GROUPS_HEADER = 'X-Forwarded-Groups'
MAX_FACES = 500
MAX_ROWS = 2000
MAX_ROW = 50
MAX_SEARCH_WORDS = 5
MAX_PEOPLE = 20


def enabled():
    return consultation.enabled() and bool(current_app.config.get('IMMICH_EDIT_KEY'))


def member():
    """L'utilisateur connecté fait partie du groupe (groupes transmis par oauth2-proxy, sans chemin)"""
    groups = request.headers.get(GROUPS_HEADER, '')
    return GROUP in {g.strip().strip('/') for g in groups.split(',')}


@blueprint.before_request
def only_for_the_group():
    if not enabled():
        return jsonify(message="Page introuvable."), 404
    if not member():
        return jsonify(code='refuse', message="Réservé à la personne qui partage les photos."), 403
    return None


@blueprint.errorhandler(Refusal)
def refusal(error):
    response = jsonify(code=error.code, message=error.message)
    response.status_code = error.status
    response.headers['Cache-Control'] = 'no-store'
    return response


def key():
    return current_app.config['IMMICH_EDIT_KEY']


def api_json(path, **options):
    """JSON d'Immich avec la clé « édition » ; un refus d'Immich devient un refus pour l'outil"""
    try:
        return consultation.json_with_key(path, key(), **options)
    except urllib.error.HTTPError as error:
        with error:
            raise refused(error)
    except ValueError:
        raise consultation.unavailable()


def refused(error):
    if error.code in (400, 403, 404):
        return Refusal(404, 'introuvable', "Cette photo ou cet album est introuvable dans Immich, ou ne vous appartient pas.")
    current_app.logger.warning("Immich a répondu %s", error.code)
    return consultation.unavailable()


def body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise Refusal(400, 'demande', "Demande incomplète.")
    return data


def photo_id(data):
    value = data.get('photo')
    if not isinstance(value, str) or not ID_PATTERN.fullmatch(value):
        raise Refusal(400, 'demande', "Demande incomplète.")
    return value


# --- Ouvrir un lien d'Immich ---

def parse(link):
    """('photo' | 'album' | 'partage', identifiant ou partage) d'un lien de l'Immich déclaré"""
    not_a_link = Refusal(400, 'pas-un-lien', "Ce n'est pas un lien d'une photo, d'un album ou d'un partage de vos photos.")
    public = urllib.parse.urlsplit(current_app.config.get('IMMICH_PUBLIC_URL', ''))
    try:
        url = urllib.parse.urlsplit(link.strip())
    except (ValueError, AttributeError):
        raise not_a_link
    if url.scheme != 'https' or not public.hostname or url.hostname != public.hostname or url.port != public.port:
        raise not_a_link
    if re.fullmatch(r'/(share|s)/[^/]+/?', url.path):
        return 'partage', consultation.parse_link(link)
    match = re.fullmatch(r'/(?:albums/[0-9a-f-]{36}/)?photos/([0-9a-f-]{36})/?', url.path)
    if match and ID_PATTERN.fullmatch(match.group(1)):
        return 'photo', match.group(1)
    match = re.fullmatch(r'/albums/([0-9a-f-]{36})/?', url.path)
    if match and ID_PATTERN.fullmatch(match.group(1)):
        return 'album', match.group(1)
    raise not_a_link


def album_photos(album):
    buckets = api_json('/timeline/buckets', albumId=album)
    if not isinstance(buckets, list):
        raise consultation.unavailable()
    if sum(int(b.get('count', 0)) for b in buckets) > consultation.MAX_PHOTOS:
        raise consultation.too_many()
    photos = []
    for bucket in buckets:
        columns = api_json('/timeline/bucket', albumId=album, timeBucket=bucket['timeBucket'])
        ids = columns.get('id', [])
        images = columns.get('isImage', [True] * len(ids))
        trashed = columns.get('isTrashed', [False] * len(ids))
        photos.extend(i for i, image, trash in zip(ids, images, trashed) if image and not trash)
    return photos


@blueprint.post('/ouvrir')
def open_link():
    data = body()
    link = data.get('lien')
    if not isinstance(link, str) or len(link) > 2000:
        raise Refusal(400, 'pas-un-lien', "Ce n'est pas un lien d'une photo, d'un album ou d'un partage de vos photos.")
    kind, target = parse(link)
    if kind == 'photo':
        asset = api_json(f'/assets/{target}')
        if not isinstance(asset, dict) or asset.get('type') != 'IMAGE':
            raise Refusal(415, 'format', "Ce lien ne mène pas à une photo.")
        return no_store(jsonify(type='photo', titre=None, photos=[target]))
    if kind == 'album':
        album = api_json(f'/albums/{target}', withoutAssets='true')
        return no_store(jsonify(type='album', titre=(album or {}).get('albumName') or None, photos=album_photos(target)))
    # Partage : ses photos, lues comme les lit le lien de consultation (un partage protégé demande le jeton de son mot de
    # passe : la clé « édition » n'a pas le droit de lire les partages)
    token = data.get('jeton')
    if isinstance(token, str) and consultation.TOKEN_PATTERN.fullmatch(token):
        target.token = token
    info = consultation.checked(target)
    return no_store(jsonify(type='album' if info.get('type') == 'ALBUM' else 'photos',
                            titre=(info.get('album') or {}).get('albumName') or None,
                            photos=consultation.listed_photos(target, info)))


# --- Visages et métadonnées des photos ---

@blueprint.post('/visages')
def faces():
    ids = consultation.requested_photo_ids(body(), consultation.MAX_XMP_BATCH)
    data_dir = current_app.config.get('DATA_DIR', '')
    photos = []
    for photo in ids:
        try:
            with consultation.with_key(f'/assets/{photo}/original', key(), timeout=consultation.FILE_TIMEOUT) as response:
                found = consultation.read_xmp(response)
            listed = api_json('/faces', id=photo)
            asset = api_json(f'/assets/{photo}')
        except urllib.error.HTTPError as error:
            with error:
                photos.append({'id': photo, 'lisible': False, 'visages': [], 'titre': ''})
            continue
        except Refusal as error:
            if error.code != 'introuvable':
                raise
            photos.append({'id': photo, 'lisible': False, 'visages': [], 'titre': ''})
            continue
        immich = [f for f in map(consultation.face_view, listed if isinstance(listed, list) else []) if f is not None]
        rows = store.tidy(data_dir, photo, immich)
        for face in immich:
            face['rang'] = rows.get(face['id'])
        info = (asset or {}).get('exifInfo') or {}
        text = info.get('description') if isinstance(info, dict) else None
        entry = {'id': photo, 'visages': immich, 'titre': consultation.title_of(text) if isinstance(text, str) else '',
                 'largeur': (asset or {}).get('width'), 'hauteur': (asset or {}).get('height')}
        if found is None:
            photos.append(entry | {'lisible': False})
        else:
            fmt, blocks, orientation = found
            photos.append(entry | {'lisible': True, 'format': fmt, 'orientation': orientation,
                                   'blocs': [base64.b64encode(b).decode('ascii') for b in blocks]})
    return no_store(jsonify(photos=photos))


@blueprint.post('/photo')
def original():
    return relayed(f'/assets/{photo_id(body())}/original', consultation.ORIGINAL_TYPES)


@blueprint.post('/vignette')
def thumbnail():
    data = body()
    photo, person = data.get('photo'), data.get('personne')
    if isinstance(photo, str) and ID_PATTERN.fullmatch(photo):
        return relayed(f'/assets/{photo}/thumbnail', consultation.IMAGE_TYPES, size='thumbnail')
    if isinstance(person, str) and ID_PATTERN.fullmatch(person):
        return relayed(f'/people/{person}/thumbnail', consultation.IMAGE_TYPES)
    raise Refusal(400, 'demande', "Demande incomplète.")


def relayed(path, types, **params):
    """Fichier d'Immich renvoyé au fil de l'eau, sans être écrit ni gardé"""
    try:
        upstream = consultation.with_key(path, key(), timeout=consultation.FILE_TIMEOUT, **params)
    except urllib.error.HTTPError as error:
        with error:
            raise refused(error)
    content_type = upstream.headers.get_content_type()
    length = upstream.headers.get('Content-Length')
    if content_type not in types or (length is not None and int(length) > consultation.MAX_ORIGINAL_BYTES):
        upstream.close()
        raise Refusal(415, 'format', "Cette photo ne peut pas être affichée.")

    def chunks():
        with upstream:
            sent = 0
            while chunk := upstream.read(consultation.CHUNK):
                sent += len(chunk)
                if sent > consultation.MAX_ORIGINAL_BYTES:
                    return
                yield chunk

    response = Response(stream_with_context(chunks()), mimetype=content_type)
    if length is not None:
        response.headers['Content-Length'] = length
    return no_store(response)


# --- Recherche dans les personnes ---

def words(text):
    """Mots d'un nom, sans accents ni majuscules"""
    plain = unicodedata.normalize('NFKD', text).encode('ascii', 'ignore').decode().lower()
    return [w for w in re.split(r'[^a-z0-9]+', plain) if w]


@blueprint.post('/personnes')
def people():
    name = body().get('nom')
    if not isinstance(name, str) or len(name) > consultation.MAX_NAME_LENGTH:
        raise Refusal(400, 'demande', "Demande incomplète.")
    wanted = list(dict.fromkeys(w for w in words(name) if len(w) >= 2))[:MAX_SEARCH_WORDS]
    found = {}
    for word in wanted:
        listed = api_json('/people', name=word, withHidden='true', size=200)
        for person in (listed or {}).get('people', []) if isinstance(listed, dict) else []:
            pid, pname = person.get('id'), person.get('name')
            if isinstance(pid, str) and ID_PATTERN.fullmatch(pid) and isinstance(pname, str) and pname.strip():
                found[pid] = pname.strip()
    ranked = []
    for pid, pname in found.items():
        own = words(pname)
        common = sum(1 for w in wanted if any(o.startswith(w) for o in own))
        if common:
            ranked.append((-common, pname.lower(), pid, pname, common))
    ranked.sort()
    return no_store(jsonify(personnes=[{'id': pid, 'nom': pname, 'motsCommuns': common}
                                       for _, _, pid, pname, common in ranked[:MAX_PEOPLE]]))


# --- Enregistrer ---

def box(item, required=True):
    """Cadre (0 à 1, coin haut gauche, image redressée), vérifié dans l'image"""
    try:
        x, y, w, h = (float(item[k]) for k in ('x', 'y', 'largeur', 'hauteur'))
    except (KeyError, TypeError, ValueError):
        if required:
            raise Refusal(400, 'demande', "Cadre de visage incomplet.")
        return None
    if not (0 <= x < 1 and 0 <= y < 1 and 0 < w <= 1 and 0 < h <= 1 and x + w <= 1.001 and y + h <= 1.001):
        raise Refusal(400, 'demande', "Un cadre de visage sort de la photo.")
    return {'x': x, 'y': y, 'largeur': min(w, 1 - x), 'hauteur': min(h, 1 - y)}


def row_of(item):
    value = item.get('rang')
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= MAX_ROW:
        raise Refusal(400, 'demande', "Rang inconnu.")
    return value


@blueprint.post('/enregistrer')
def save():
    data = body()
    photo = photo_id(data)
    new_faces = data.get('visages', [])
    rows = data.get('rangs', [])
    if not isinstance(new_faces, list) or not isinstance(rows, list) or len(new_faces) > MAX_FACES or len(rows) > MAX_ROWS \
            or not all(isinstance(i, dict) for i in new_faces + rows):
        raise Refusal(400, 'demande', "Demande incomplète.")
    wanted = []
    for item in new_faces:
        person, name = item.get('personne'), item.get('nouvelle')
        if person is not None and (not isinstance(person, str) or not ID_PATTERN.fullmatch(person)):
            raise Refusal(400, 'demande', "Personne inconnue.")
        if name is not None and (not isinstance(name, str) or len(name.strip()) > consultation.MAX_NAME_LENGTH):
            raise Refusal(400, 'demande', "Nom de personne trop long.")
        wanted.append({'cadre': box(item), 'personne': person, 'nouvelle': (name or '').strip() if person is None else None,
                       'rang': row_of(item)})
    asset = api_json(f'/assets/{photo}')
    width, height = (asset or {}).get('width'), (asset or {}).get('height')
    if not isinstance(width, int) or not isinstance(height, int) or width <= 0 or height <= 0:
        raise consultation.unavailable()
    existing = [f for f in map(consultation.face_view, api_json('/faces', id=photo) or []) if f is not None]
    known = {f['id']: f for f in existing}
    kept_rows = []
    for item in rows:
        face = item.get('visage')
        rank = row_of(item)
        if face not in known or rank is None:
            raise Refusal(400, 'demande', "Rang d'un visage inconnu de cette photo.")
        kept_rows.append({'visage': face, 'rang': rank} | {k: known[face][k] for k in ('x', 'y', 'largeur', 'hauteur')})

    results = []
    for item in wanted:
        results.append(create(photo, width, height, item))

    created = [r for r in results if r['ok']]
    if created and any(item['rang'] for item in wanted):
        # Les visages créés n'ont pas d'identifiant en retour (Immich 3.4.2) : retrouvés par leur place, parmi les
        # visages manuels apparus depuis la lecture
        after = [f for f in map(consultation.face_view, api_json('/faces', id=photo) or []) if f is not None]
        fresh = [f for f in after if f['id'] not in known and f['manuel']]
        for item, result in zip(wanted, results):
            if not result['ok'] or item['rang'] is None:
                continue
            for face in fresh:
                if store.same_face(item['cadre'], face) and face['personne'] == result['personne']:
                    kept_rows.append({'visage': face['id'], 'rang': item['rang']}
                                     | {k: face[k] for k in ('x', 'y', 'largeur', 'hauteur')})
                    fresh.remove(face)
                    break
    store.save_rows(current_app.config.get('DATA_DIR', ''), photo, kept_rows)
    return no_store(jsonify(visages=results, rangs=len(kept_rows)))


def create(photo, width, height, item):
    """Un visage créé dans Immich, rattaché à sa personne (créée d'abord s'il le faut) ; un échec n'arrête pas les autres"""
    person = item['personne']
    try:
        if person is None:
            made = api_json('/people', method='POST', data={'name': item['nouvelle']} if item['nouvelle'] else {})
            person = (made or {}).get('id')
            if not isinstance(person, str) or not ID_PATTERN.fullmatch(person):
                raise consultation.unavailable()
        frame = item['cadre']
        api_json('/faces', method='POST', data={
            'assetId': photo, 'personId': person, 'imageWidth': width, 'imageHeight': height,
            'x': round(frame['x'] * width), 'y': round(frame['y'] * height),
            'width': max(1, round(frame['largeur'] * width)), 'height': max(1, round(frame['hauteur'] * height)),
        })
    except Refusal as error:
        return {'ok': False, 'message': error.message, 'personne': person}
    return {'ok': True, 'personne': person}
