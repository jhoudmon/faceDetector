"""« À éclaircir » : une information certaine sur des visages que l'on ne sait pas encore nommer (deux jumeaux que l'on ne
distingue pas). La personne qui partage la rédige à partir d'une suggestion, sur un ou plusieurs visages sans nom d'une
photo ; rien n'est écrit dans Immich, et les visiteurs la lisent en touchant ces visages (consultation.py), sans le nom de
l'auteur de la suggestion.

Un visage n'a qu'une note ouverte. Dès qu'il a un nom dans Immich, elle ne se montre plus sur lui ; c'est noté dans la
base à l'ouverture de l'écran des suggestions (settle). Tous ses visages nommés, la note se clôt et ses suggestions vont
dans l'historique (« éclaircie »). Adresses : suggestions.py ; tables : store.py.
"""

import base64
import secrets
import urllib.error

import consultation
import edition
import store
from consultation import Refusal
from faces import crop, located, opened, photo_faces


def unknown():
    return Refusal(404, 'note-inconnue', "Cette note n'existe plus, ou ses visages ont tous un nom.")


def open_faces(note):
    return [f for f in note['visages'] if not f['eclairci']]


def view(note, thumbnails=True):
    faces = [{'visage': f['visage'], 'eclairci': f['eclairci'], 'nom': f['nom']}
             | ({'vignette': base64.b64encode(f['vignette']).decode('ascii') if f['vignette'] else None}
                if thumbnails else {}) for f in note['visages']]
    return {'id': note['id'], 'photo': note['photo'], 'texte': note['texte'], 'cree': note['cree'],
            'modifie': note['modifie'], 'visages': faces}


def publish(folder, s, content, ids):
    """Note d'une suggestion à relire : nouvelle, ou celle, déjà ouverte, du visage de la suggestion, ainsi complétée"""
    settle(folder, s['photo'])
    faces = current_faces(s['photo'])
    own = located(s, faces)
    if own is None:
        raise Refusal(409, 'visage-absent', "Ce visage n'est plus sur la photo dans Immich.")
    if own['id'] not in ids:
        raise Refusal(422, 'visages-manquants', "La note doit porter sur le visage de cette suggestion.")
    existing = next((n for n in store.notes(folder, 'photo = ? AND close IS NULL', (s['photo'],))
                     if any(f['visage'] == own['id'] for f in open_faces(n))), None)
    note_id = existing['id'] if existing else secrets.token_urlsafe(16)
    chosen = checked(folder, note_id, s['photo'], faces, ids)
    if not store.save_note(folder, note_id, s['photo'], content, chosen, suggestion=s['id']):
        raise Refusal(409, 'deja-relue', "Cette suggestion a déjà été relue.")
    return view(found(folder, note_id))


def change(folder, note_id, content, ids):
    settle(folder, found(folder, note_id)['photo'])
    note = found(folder, note_id)
    if note['close']:
        raise unknown()
    if not ids:
        raise Refusal(422, 'visages-manquants', "Choisissez au moins un visage.")
    chosen = checked(folder, note_id, note['photo'], current_faces(note['photo']), ids)
    store.save_note(folder, note_id, note['photo'], content, chosen)
    return view(found(folder, note_id))


def found(folder, note_id):
    note = next(iter(store.notes(folder, 'id = ?', (note_id,))), None)
    if note is None:
        raise unknown()
    return note


def current_faces(photo):
    faces = photo_faces(photo)
    if faces is None:
        raise Refusal(404, 'photo-absente', "Cette photo n'est plus dans Immich.")
    return faces


def checked(folder, note_id, photo, faces, ids):
    """Visages choisis, avec leur vignette : présents dans Immich, sans nom, sans autre note ouverte"""
    by_id = {f['id']: f for f in faces}
    elsewhere = {f['visage'] for n in store.notes(folder, 'photo = ? AND close IS NULL AND id != ?', (photo, note_id))
                 for f in open_faces(n)}
    for face_id in ids:
        if face_id not in by_id:
            raise Refusal(409, 'visage-absent', "Un des visages choisis n'est plus sur la photo dans Immich.")
        if by_id[face_id]['nom']:
            raise Refusal(409, 'visage-nomme', f"Un des visages choisis a un nom dans Immich : {by_id[face_id]['nom']}.")
        if face_id in elsewhere:
            raise Refusal(409, 'note-existante', "Un des visages choisis a déjà une autre note.")
    image = preview(photo)
    return [by_id[i] | {'vignette': crop(image, by_id[i])} for i in ids]


def preview(photo):
    """Aperçu de la photo pour découper les vignettes ; None s'il ne se lit pas (la note se publie sans vignette)"""
    try:
        return opened(consultation.with_key(f'/assets/{photo}/thumbnail', edition.key(),
                                            timeout=consultation.FILE_TIMEOUT, size='preview'))
    except urllib.error.HTTPError as error:
        error.close()
    except Refusal:
        pass
    return None


def settle(folder, only=None):
    """Relit dans Immich les visages des notes ouvertes : ceux qui ont reçu un nom sont éclaircis ; un visage recréé par
    Immich est suivi. Immich injoignable : rien ne change, la prochaine lecture le fera"""
    photos = {}
    for note in store.notes(folder, 'close IS NULL'):
        if only is None or note['photo'] == only:
            photos.setdefault(note['photo'], []).append(note)
    for photo, items in photos.items():
        try:
            faces = photo_faces(photo)
        except Refusal:
            continue
        for note in items:
            seen = [(f['visage'], located(f, faces or [])) for f in open_faces(note)]
            moved = {old: face for old, face in seen if face and (face['id'] != old or face['nom'])}
            if moved:
                store.settle_note(folder, note['id'], moved)
                if all(face and face['nom'] for _, face in seen):
                    close(folder, note, faces)


def close(folder, note, faces):
    """Tous les visages ont un nom : chaque suggestion garde celui de son visage"""
    outcomes = {}
    for s in store.suggestions(folder, 'note = ?', (note['id'],)):
        face = located(s, faces)
        outcomes[s['id']] = (face['id'], face['personne'], face['nom']) if face else (s['visage'], None, None)
    store.close_note(folder, note['id'], outcomes)
