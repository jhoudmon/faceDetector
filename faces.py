"""Visages d'une photo d'Immich vus par la relecture (suggestions.py, notes.py) : lus avec la clé « édition », retrouvés par
leur identifiant ou leur place, découpés en vignette dans l'aperçu de la photo."""

import io

from PIL import Image, UnidentifiedImageError

import consultation
import edition
import store
from consultation import Refusal

THUMBNAIL_SIZE = 160
THUMBNAIL_MARGIN = 0.35


def crop(image, frame):
    """Vignette d'un visage (JPEG), un peu plus large que son cadre ; None si l'aperçu est illisible"""
    if image is None:
        return None
    width, height = image.size
    margin_x, margin_y = frame['largeur'] * THUMBNAIL_MARGIN, frame['hauteur'] * THUMBNAIL_MARGIN
    left = max(0, (frame['x'] - margin_x) * width)
    top = max(0, (frame['y'] - margin_y) * height)
    right = min(width, (frame['x'] + frame['largeur'] + margin_x) * width)
    bottom = min(height, (frame['y'] + frame['hauteur'] + margin_y) * height)
    if right - left < 2 or bottom - top < 2:
        return None
    part = image.crop((round(left), round(top), round(right), round(bottom))).convert('RGB')
    part.thumbnail((THUMBNAIL_SIZE, THUMBNAIL_SIZE))
    out = io.BytesIO()
    part.save(out, format='JPEG', quality=80)
    return out.getvalue()


def opened(response):
    """Aperçu d'Immich décodé (image redressée, comme les cadres) ; None s'il ne se lit pas"""
    try:
        with response:
            data = response.read(consultation.MAX_ORIGINAL_BYTES + 1)
        if len(data) > consultation.MAX_ORIGINAL_BYTES:
            return None
        image = Image.open(io.BytesIO(data))
        image.load()
        return image
    except (OSError, UnidentifiedImageError, Image.DecompressionBombError):
        return None


def located(suggestion, faces):
    """Visage d'Immich d'une suggestion : par son identifiant, sinon par sa place (Immich a pu le recréer)"""
    by_id = {f['id']: f for f in faces}
    if suggestion['visage'] in by_id:
        return by_id[suggestion['visage']]
    for face in faces:
        if store.same_face(suggestion, face):
            return face
    return None


def photo_faces(photo):
    """Visages d'une photo selon Immich (clé « édition ») ; None si la photo n'y est plus"""
    try:
        listed = edition.api_json('/faces', id=photo)
    except Refusal as error:
        if error.code == 'introuvable':
            return None
        raise
    return [f for f in map(consultation.face_view, listed if isinstance(listed, list) else []) if f is not None]
