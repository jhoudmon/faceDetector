"""Suggestions des visiteurs : un visiteur d'un lien de consultation propose un nom pour un visage, un autre nom pour un
visage nommé, ou signale un visage qu'Immich n'a pas trouvé ; la personne qui partage les relit (groupe maphoto-partage)
et écrit dans Immich ce qu'elle accepte. Immich fait foi : le nom proposé ne remplace jamais celui d'une personne
d'Immich, il sert à chercher ou à créer une personne, sur choix explicite.

Adresses du visiteur (consultation.py, sans connexion, partage revérifié à chaque demande) :
    /consultation/suggestions/envoyer    une ou plusieurs propositions (tout ou rien) : photos du partage, visages de ces photos,
                                         longueurs ; vignette de chaque visage découpée dans l'aperçu d'Immich
    /consultation/suggestions/miennes    ses suggestions encore en attente, sur ce partage
    /consultation/suggestions/modifier   une des siennes, en attente
    /consultation/suggestions/retirer    une des siennes, en attente (effacée)

Adresses de la relecture (edition.py, groupe maphoto-partage, clé « édition ») :
    /edition/suggestions/compte      nombre en attente (compteur du menu)
    /edition/suggestions/liste       « à relire » (état de chaque visage relu dans Immich), « à éclaircir » (notes) ou
                                     historique (recherche)
    /edition/suggestions/accepter    visage isolé rattaché à une personne (face.update), ou visage signalé créé
                                     (face.create) ; jamais un visage qui appartient déjà à une personne
    /edition/suggestions/classer     traitée dans Immich ou refusée
    /edition/suggestions/effacer     une suggestion de l'historique
    /edition/suggestions/noter          « À éclaircir » : publie une note sur des visages sans nom, ou complète celle du
                                        visage de la suggestion (notes.py)
    /edition/suggestions/note-modifier  texte et visages d'une note ouverte
    /edition/suggestions/note-retirer   note effacée, ses suggestions de nouveau à relire
    /edition/suggestions/vignette    la vignette gardée d'une suggestion

Le visiteur est reconnu par un identifiant tiré au hasard par son navigateur ; la base n'en garde que l'empreinte, comme
du partage (jamais sa clé), et jamais l'adresse IP. Textes gardés tels quels, jamais interprétés comme du HTML.
"""

import hashlib
import re
import secrets
import unicodedata
import urllib.error

from flask import Response, current_app, jsonify

import consultation
import edition
import notes
import store
from consultation import ID_PATTERN, Refusal, no_store
from faces import crop, located, opened, photo_faces

MAX_PROPOSALS = 200
MAX_PENDING = 1000
MAX_COMMENT = 2000
MAX_NAME = consultation.MAX_NAME_LENGTH
VISITOR_PATTERN = re.compile(r'[A-Za-z0-9_-]{32}')
SUGGESTION_ID = re.compile(r'[A-Za-z0-9_-]{22}')
STATES = {'traitee', 'refusee'}


def data_dir():
    folder = current_app.config.get('DATA_DIR', '')
    if not folder:
        raise Refusal(503, 'indisponible', "Les suggestions ne sont pas disponibles pour le moment.")
    return folder


def fingerprint(text):
    return hashlib.sha256(text.encode()).hexdigest()


def share_fingerprint(share):
    return fingerprint(f'cle:{share.key}' if share.key else f'slug:{share.slug}')


def text(value, limit, required=False, field='Le nom'):
    if value is None:
        value = ''
    if not isinstance(value, str):
        raise Refusal(400, 'demande', "Demande incomplète.")
    value = ' '.join(value.split()) if limit == MAX_NAME else value.strip()
    if required and not value:
        raise Refusal(422, 'nom-manquant', f"{field} est à remplir.")
    if len(value) > limit:
        raise Refusal(422, 'trop-long', f"{field} dépasse {limit} caractères.")
    return value


def visitor(body):
    value = body.get('visiteur')
    if not isinstance(value, str) or not VISITOR_PATTERN.fullmatch(value):
        raise Refusal(400, 'demande', "Demande incomplète.")
    return fingerprint(value)


def suggestion_id(body):
    value = body.get('id')
    if not isinstance(value, str) or not SUGGESTION_ID.fullmatch(value):
        raise Refusal(400, 'demande', "Demande incomplète.")
    return value


def visitor_preview(share, photo):
    try:
        return opened(consultation.immich(f'/assets/{photo}/thumbnail', share, timeout=consultation.FILE_TIMEOUT,
                                          size='preview'))
    except urllib.error.HTTPError as error:
        error.close()
        return None
    except Refusal:
        return None


# --- Le visiteur ---

def visitor_context(body):
    share = consultation.requested_share(body)
    info = consultation.checked(share)
    return share, info, share_fingerprint(share), visitor(body)


@consultation.blueprint.post('/suggestions/envoyer')
def send():
    body = consultation.json_body()
    folder = data_dir()
    share, info, share_print, visitor_print = visitor_context(body)
    author = text(body.get('auteur'), MAX_NAME, required=True, field='Votre nom')
    proposals = body.get('propositions')
    if not isinstance(proposals, list) or not 0 < len(proposals) <= MAX_PROPOSALS \
            or not all(isinstance(p, dict) for p in proposals):
        raise Refusal(400, 'demande', "Demande incomplète.")
    if store.pending_count(folder) + len(proposals) > MAX_PENDING:
        raise Refusal(429, 'trop-de-suggestions',
                      "Trop de suggestions attendent d'être relues. Réessayez plus tard.")
    in_share = set(consultation.listed_photos(share, info))
    faces_of = {}
    wanted = []
    for index, item in enumerate(proposals):
        which = 'Cette proposition' if len(proposals) == 1 else f'La proposition {index + 1}'
        photo = item.get('photo')
        if not isinstance(photo, str) or photo not in in_share:
            raise Refusal(422, 'photo-absente', f"{which} vise une photo qui n'est plus dans ce partage.")
        if photo not in faces_of:
            faces_of[photo] = {f['id']: f for f in consultation.immich_faces(photo)}
        comment = text(item.get('commentaire'), MAX_COMMENT, field='Le commentaire')
        face_id = item.get('visage')
        if face_id is not None:
            face = faces_of[photo].get(face_id) if isinstance(face_id, str) else None
            if face is None:
                raise Refusal(422, 'visage-absent', f"{which} vise un visage qui n'est plus sur la photo.")
            name = text(item.get('nom'), MAX_NAME, required=True, field='Le nom proposé')
            frame = {k: face[k] for k in ('x', 'y', 'largeur', 'hauteur')}
            kind = 'autre-nom' if face['nom'] else 'nommer'
        else:
            frame = edition.box(item.get('cadre') if isinstance(item.get('cadre'), dict) else {})
            name = text(item.get('nom'), MAX_NAME, field='Le nom proposé')
            kind = 'signaler'
        wanted.append({'sorte': kind, 'photo': photo, 'visage': face_id, 'nom': name, 'commentaire': comment} | frame)
    previews = {photo: visitor_preview(share, photo) for photo in {w['photo'] for w in wanted}}
    created = store.now()
    items = []
    for item in wanted:
        items.append(item | {'id': secrets.token_urlsafe(16), 'cree': created, 'auteur': author, 'partage': share_print,
                             'visiteur': visitor_print, 'etat': store.PENDING,
                             'vignette': crop(previews[item['photo']], item)})
    store.add_suggestions(folder, items)
    return no_store(jsonify(suggestions=[visitor_view(i) for i in items]))


def visitor_view(item):
    return {'id': item['id'], 'photo': item['photo'], 'visage': item['visage'], 'sorte': item['sorte'],
            'cadre': {k: item[k] for k in ('x', 'y', 'largeur', 'hauteur')}, 'nom': item['nom'],
            'commentaire': item['commentaire'], 'cree': item['cree']}


def own_pending(body):
    share, _, share_print, visitor_print = visitor_context(body)
    return share_print, visitor_print


@consultation.blueprint.post('/suggestions/miennes')
def mine():
    body = consultation.json_body()
    folder = data_dir()
    share_print, visitor_print = own_pending(body)
    found = store.suggestions(folder, 'partage = ? AND visiteur = ? AND etat = ?',
                              (share_print, visitor_print, store.PENDING))
    return no_store(jsonify(suggestions=[visitor_view(s) for s in found]))


OWN = 'partage = ? AND visiteur = ? AND etat = ?'


def not_found():
    return Refusal(404, 'suggestion-traitee', "Cette proposition a déjà été relue : elle ne peut plus être changée.")


@consultation.blueprint.post('/suggestions/modifier')
def change():
    body = consultation.json_body()
    folder = data_dir()
    share_print, visitor_print = own_pending(body)
    sid = suggestion_id(body)
    current = store.suggestion(folder, sid)
    if current is None or current['partage'] != share_print or current['visiteur'] != visitor_print \
            or current['etat'] != store.PENDING:
        raise not_found()
    changes = {'nom': text(body.get('nom'), MAX_NAME, required=current['sorte'] != 'signaler', field='Le nom proposé'),
               'commentaire': text(body.get('commentaire'), MAX_COMMENT, field='Le commentaire')}
    if current['sorte'] == 'signaler' and isinstance(body.get('cadre'), dict):
        changes |= edition.box(body['cadre'])
    if not store.update_suggestion(folder, sid, changes, OWN, (share_print, visitor_print, store.PENDING)):
        raise not_found()
    return no_store(jsonify(suggestion=visitor_view(store.suggestion(folder, sid))))


@consultation.blueprint.post('/suggestions/retirer')
def withdraw():
    body = consultation.json_body()
    folder = data_dir()
    share_print, visitor_print = own_pending(body)
    if not store.delete_suggestion(folder, suggestion_id(body), OWN, (share_print, visitor_print, store.PENDING)):
        raise not_found()
    return no_store(jsonify(retiree=True))


# --- La relecture ---

def person_name(person):
    try:
        found = edition.api_json(f'/people/{person}')
    except Refusal:
        return ''
    name = (found or {}).get('name') if isinstance(found, dict) else ''
    return name.strip() if isinstance(name, str) else ''


def immich_state(suggestion, faces):
    """Où en est dans Immich le visage d'une suggestion en attente"""
    if faces is None:
        return {'etat': 'photo-absente'}
    face = located(suggestion, faces)
    if face is None:
        return {'etat': 'a-creer' if suggestion['sorte'] == 'signaler' and not suggestion['visage'] else 'visage-absent'}
    state = {'visage': face['id'], 'cadre': {k: face[k] for k in ('x', 'y', 'largeur', 'hauteur')}}
    if face['personne']:
        return state | {'etat': 'personne', 'personne': face['personne'], 'personneNom': face['nom']}
    return state | {'etat': 'isole'}


def review_view(s, state=None):
    view = {'id': s['id'], 'sorte': s['sorte'], 'photo': s['photo'], 'visage': s['visage'],
            'cadre': {k: s[k] for k in ('x', 'y', 'largeur', 'hauteur')}, 'nom': s['nom'],
            'commentaire': s['commentaire'], 'auteur': s['auteur'], 'cree': s['cree'], 'etat': s['etat'],
            'traite': s['traite'], 'personne': s['personne'], 'personneNom': s['personne_nom']}
    if state is not None:
        view['immich'] = state
    return view


@edition.blueprint.post('/suggestions/compte')
def count():
    folder = current_app.config.get('DATA_DIR', '')
    return no_store(jsonify(attente=store.pending_count(folder) if folder else 0))


def words(value):
    plain = unicodedata.normalize('NFKD', value or '').encode('ascii', 'ignore').decode().lower()
    return [w for w in re.split(r'[^a-z0-9]+', plain) if w]


@edition.blueprint.post('/suggestions/liste')
def listing():
    body = edition.body()
    folder = data_dir()
    notes.settle(folder)
    if body.get('vue') == 'a-eclaircir':
        return listed(folder, noted(folder))
    if body.get('vue') == 'historique':
        query = words(text(body.get('recherche'), MAX_NAME, field='La recherche'))
        found = store.suggestions(folder, 'etat NOT IN (?, ?)', (store.PENDING, store.NOTED))
        if query:
            found = [s for s in found
                     if all(any(w.startswith(q) for w in words(' '.join((s['nom'], s['auteur'], s['commentaire'],
                                                                          s['personne_nom'] or ''))))
                            for q in query)]
        found.sort(key=lambda s: s['traite'] or '', reverse=True)
        return listed(folder, grouped(found, None, store.notes(folder)))
    found = store.suggestions(folder, 'etat = ?', (store.PENDING,))
    return listed(folder, grouped(found, folder, store.notes(folder, 'close IS NULL')))


def listed(folder, photos):
    """Photos d'une vue, et le nombre de notes ouvertes (compteur de l'onglet)"""
    return no_store(jsonify(photos=photos, aEclaircir=len(store.notes(folder, 'close IS NULL'))))


def noted(folder):
    """Notes ouvertes par photo, avec leurs visages (vignette) et les suggestions dont elles viennent"""
    photos = {}
    for note in store.notes(folder, 'close IS NULL'):
        photos.setdefault(note['photo'], []).append(notes.view(note) | {
            'suggestions': [review_view(s) for s in store.suggestions(folder, 'note = ?', (note['id'],))]})
    return [{'id': photo, 'titre': describe(photo), 'suggestions': [], 'notes': items} for photo, items in photos.items()]


def grouped(found, folder, known_notes):
    """Suggestions regroupées par photo, dans l'ordre où elles arrivent ; pour celles à relire (folder), l'état de chaque
    visage relu dans Immich, l'identifiant d'un visage recréé par Immich mis à jour, et la note ouverte de ce visage ;
    pour l'historique, le texte de la note d'une suggestion éclaircie"""
    texts = {n['id']: n['texte'] for n in known_notes}
    noted_faces = {f['visage']: n for n in known_notes for f in n['visages'] if not f['eclairci']}
    photos = {}
    for s in found:
        photos.setdefault(s['photo'], []).append(s)
    result = []
    for photo, items in photos.items():
        entry = {'id': photo, 'suggestions': []}
        if folder:
            faces = photo_faces(photo)
            entry['absente'] = faces is None
            if faces is not None:
                entry['titre'] = describe(photo)
            for s in items:
                state = immich_state(s, faces)
                if state.get('visage') and state['visage'] != s['visage'] and s['sorte'] != 'signaler':
                    store.update_suggestion(folder, s['id'], {'visage': state['visage']})
                    s['visage'] = state['visage']
                note = noted_faces.get(state.get('visage'))
                if note and not state.get('personneNom'):
                    state['note'] = notes.view(note, thumbnails=False)
                entry['suggestions'].append(review_view(s, state))
        else:
            entry['suggestions'] = [review_view(s) | {'note': texts.get(s['note'])} for s in items]
        result.append(entry)
    return result


def describe(photo):
    try:
        asset = edition.api_json(f'/assets/{photo}')
    except Refusal:
        return ''
    info = (asset or {}).get('exifInfo') if isinstance(asset, dict) else None
    value = info.get('description') if isinstance(info, dict) else None
    return consultation.title_of(value) if isinstance(value, str) else ''


def pending(folder, sid):
    found = store.suggestion(folder, sid)
    if found is None:
        raise Refusal(404, 'suggestion-inconnue', "Cette suggestion n'existe plus.")
    if found['etat'] != store.PENDING:
        raise Refusal(409, 'deja-relue', "Cette suggestion a déjà été relue.")
    return found


def chosen_person(body):
    """Personne choisie : existante, nouvelle nommée ou nouvelle sans nom (créée seulement au moment d'écrire)"""
    person, new = body.get('personne'), body.get('nouvelle')
    if person is not None:
        if not isinstance(person, str) or not ID_PATTERN.fullmatch(person):
            raise Refusal(400, 'demande', "Personne inconnue.")
        return person, None
    if new is None or isinstance(new, str):
        return None, text(new, MAX_NAME, field='Le nom de la personne')
    raise Refusal(400, 'demande', "Demande incomplète.")


def person_for(person, new, folder, s):
    """La personne à rattacher : existante, ou créée. Une personne créée est notée aussitôt sur la suggestion : si
    l'écriture du visage échoue ensuite, le nouvel essai la reprend (même nom) au lieu d'en créer une seconde, vide"""
    if person:
        return person, person_name(person)
    if s['personne_creee'] and (s['personne_creee_nom'] or '') == (new or ''):
        return s['personne_creee'], new
    made = edition.api_json('/people', method='POST', data={'name': new} if new else {})
    made_id = (made or {}).get('id')
    if not isinstance(made_id, str) or not ID_PATTERN.fullmatch(made_id):
        raise consultation.unavailable()
    store.update_suggestion(folder, s['id'], {'personne_creee': made_id, 'personne_creee_nom': new or ''})
    return made_id, new


@edition.blueprint.post('/suggestions/accepter')
def accept():
    body = edition.body()
    folder = data_dir()
    sid = suggestion_id(body)
    s = pending(folder, sid)
    person, new = chosen_person(body)
    faces = photo_faces(s['photo'])
    if faces is None:
        raise Refusal(404, 'photo-absente', "Cette photo n'est plus dans Immich.")
    if s['sorte'] == 'signaler' and not s['visage']:
        frame = edition.box(body['cadre']) if isinstance(body.get('cadre'), dict) else \
            {k: s[k] for k in ('x', 'y', 'largeur', 'hauteur')}
        found = next((f for f in faces if store.same_face(frame, f)), None)
        if found is not None:
            store.update_suggestion(folder, sid, {'visage': found['id'], 'sorte': 'autre-nom' if found['nom'] else 'nommer'}
                                    | {k: found[k] for k in ('x', 'y', 'largeur', 'hauteur')})
            raise Refusal(409, 'visage-trouve', "Immich a trouvé ce visage entre-temps : la suggestion devient une "
                                                "proposition de nom sur ce visage.")
        asset = edition.api_json(f"/assets/{s['photo']}")
        width, height = (asset or {}).get('width'), (asset or {}).get('height')
        if not isinstance(width, int) or not isinstance(height, int) or width <= 0 or height <= 0:
            raise consultation.unavailable()
        if person is None and not new:
            raise Refusal(422, 'personne-manquante', "Choisissez la personne de ce visage.")
        person, name = person_for(person, new, folder, s)
        edition.api_json('/faces', method='POST', data={
            'assetId': s['photo'], 'personId': person, 'imageWidth': width, 'imageHeight': height,
            'x': round(frame['x'] * width), 'y': round(frame['y'] * height),
            'width': max(1, round(frame['largeur'] * width)), 'height': max(1, round(frame['hauteur'] * height))})
        after = photo_faces(s['photo']) or []
        known = {f['id'] for f in faces}
        made = next((f for f in after if f['id'] not in known and f['personne'] == person and store.same_face(frame, f)),
                    None)
        changes = frame | {'visage': made['id'] if made else None}
    else:
        face = located(s, faces)
        if face is None:
            raise Refusal(409, 'visage-absent', "Ce visage n'est plus sur la photo dans Immich.")
        if face['personne']:
            # Jamais un visage qui appartient déjà à une personne : ses groupes se traitent dans Immich
            raise Refusal(409, 'rattache', "Ce visage a été rattaché dans Immich entre-temps : vérifiez-le dans Immich.")
        person, name = person_for(person, new, folder, s)
        # Immich attend la personne dans l'adresse et le visage dans le corps (reassignFacesById)
        edition.api_json(f'/faces/{person}', method='PUT', data={'id': face['id']})
        changes = {'visage': face['id']}
    store.update_suggestion(folder, sid, changes | {'etat': 'acceptee', 'traite': store.now(), 'personne': person,
                                                   'personne_nom': name or ''}, 'etat = ?', (store.PENDING,))
    return no_store(jsonify(suggestion=review_view(store.suggestion(folder, sid))))


@edition.blueprint.post('/suggestions/classer')
def classify():
    body = edition.body()
    folder = data_dir()
    sid = suggestion_id(body)
    state = body.get('etat')
    if state not in STATES:
        raise Refusal(400, 'demande', "Demande incomplète.")
    s = pending(folder, sid)
    changes = {'etat': state, 'traite': store.now()}
    # La personne du visage dans Immich au moment du classement : l'historique dit ce qui a été retenu (traitée), ou ce
    # qu'Immich disait quand la proposition a été refusée
    if s['sorte'] != 'signaler' or s['visage']:
        faces = photo_faces(s['photo'])
        face = located(s, faces) if faces else None
        if face and face['personne']:
            changes |= {'visage': face['id'], 'personne': face['personne'], 'personne_nom': face['nom']}
    store.update_suggestion(folder, sid, changes, 'etat = ?', (store.PENDING,))
    return no_store(jsonify(suggestion=review_view(store.suggestion(folder, sid))))


@edition.blueprint.post('/suggestions/effacer')
def erase():
    body = edition.body()
    folder = data_dir()
    sid = suggestion_id(body)
    found = store.suggestion(folder, sid)
    if not store.delete_suggestion(folder, sid, 'etat NOT IN (?, ?)', (store.PENDING, store.NOTED)):
        raise Refusal(404, 'suggestion-inconnue', "Cette suggestion n'est pas dans l'historique.")
    if found['note'] and not store.suggestions(folder, 'note = ?', (found['note'],)):
        store.delete_note(folder, found['note'])
    return no_store(jsonify(effacee=True))


# --- « À éclaircir » (règles : notes.py) ---

def note_fields(body):
    ids = body.get('visages')
    if not isinstance(ids, list) or len(ids) > edition.MAX_FACES \
            or not all(isinstance(i, str) and ID_PATTERN.fullmatch(i) for i in ids):
        raise Refusal(400, 'demande', "Demande incomplète.")
    return text(body.get('texte'), MAX_COMMENT, required=True, field='La note'), list(dict.fromkeys(ids))


def note_id(body):
    value = body.get('note')
    if not isinstance(value, str) or not SUGGESTION_ID.fullmatch(value):
        raise Refusal(400, 'demande', "Demande incomplète.")
    return value


@edition.blueprint.post('/suggestions/noter')
def note():
    body = edition.body()
    folder = data_dir()
    content, ids = note_fields(body)
    s = pending(folder, suggestion_id(body))
    return no_store(jsonify(note=notes.publish(folder, s, content, ids)))


@edition.blueprint.post('/suggestions/note-modifier')
def change_note():
    body = edition.body()
    folder = data_dir()
    content, ids = note_fields(body)
    return no_store(jsonify(note=notes.change(folder, note_id(body), content, ids)))


@edition.blueprint.post('/suggestions/note-retirer')
def remove_note():
    body = edition.body()
    folder = data_dir()
    if not store.withdraw_note(folder, note_id(body)):
        raise notes.unknown()
    return no_store(jsonify(retiree=True))


@edition.blueprint.post('/suggestions/vignette')
def suggestion_thumbnail():
    body = edition.body()
    data = store.thumbnail_of(data_dir(), suggestion_id(body))
    if not data:
        raise Refusal(404, 'sans-vignette', "Pas de vignette pour cette suggestion.")
    return no_store(Response(data, mimetype='image/jpeg'))
