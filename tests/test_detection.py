"""Tests de POST /detection, lancés dans l'image (aucune dépendance en plus) :

    docker build -t facedetector-essai .
    docker run --rm -v ./tests:/app/tests:ro facedetector-essai python -m unittest discover -s tests -v

Photo d'essai : cinquième congrès Solvay, 1927 (Benjamin Couprie, domaine public), 29 personnes sur 3 rangs, réduite à
1000 pixels de large.
"""

import io
import os
import unittest

import cv2
import numpy as np
from PIL import Image, ImageOps

import detection
from app import app

SOLVAY = os.path.join(os.path.dirname(__file__), 'fixtures', 'solvay-1927.jpg')


def jpeg(image, **options):
    buffer = io.BytesIO()
    image.save(buffer, format='JPEG', quality=85, **options)
    return buffer.getvalue()


class ToolTest(unittest.TestCase):
    def test_tool_is_served_declared_online(self):
        response = app.test_client().get('/')
        self.assertEqual(200, response.status_code)
        self.assertEqual('no-cache', response.headers['Cache-Control'])
        page = response.get_data(as_text=True)
        self.assertIn('<title>Photos de groupe</title>', page)
        self.assertIn('<script type="application/json" id="photos-de-groupe-en-ligne">'
                      '{"detection": "/detection", "signOut": "/oauth2/sign_out"}</script></head>', page)


class DetectionTest(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        with open(SOLVAY, 'rb') as file:
            self.solvay = file.read()

    def post(self, data, content_type='image/jpeg'):
        return self.client.post('/detection', data=data, content_type=content_type)

    def test_finds_every_face(self):
        response = self.post(self.solvay)
        self.assertEqual(200, response.status_code)
        body = response.get_json()
        self.assertEqual((1000, 724), (body['width'], body['height']))
        self.assertEqual(29, len(body['faces']))
        for face in body['faces']:
            self.assertEqual({'x', 'y', 'w', 'h', 'score'}, set(face))
            self.assertGreaterEqual(face['score'], 0.6)
            self.assertTrue(0 <= face['x'] < 1000 and 0 <= face['y'] < 724 and face['w'] > 0 and face['h'] > 0)

    def test_png_is_accepted(self):
        buffer = io.BytesIO()
        Image.open(SOLVAY).save(buffer, format='PNG')
        response = self.post(buffer.getvalue(), 'image/png')
        self.assertEqual(200, response.status_code)
        self.assertEqual(29, len(response.get_json()['faces']))

    def post_oriented(self, data, orientation):
        return self.client.post(f'/detection?orientation={orientation}', data=data, content_type='image/jpeg')

    def test_photo_is_straightened_by_the_given_orientation(self):
        """Pixels enregistrés de côté (photo de téléphone tenu en hauteur) : YuNet ne voit rien sans redressement ;
        avec l'orientation 6 donnée par l'outil, les 29 visages, dans le repère de l'image affichée."""
        stored = jpeg(Image.open(SOLVAY).transpose(Image.Transpose.ROTATE_90))
        self.assertEqual(0, len(self.post_oriented(stored, 1).get_json()['faces']))
        body = self.post_oriented(stored, 6).get_json()
        self.assertEqual((1000, 724), (body['width'], body['height']))
        self.assertEqual(29, len(body['faces']))

    def test_orientation_written_in_the_file_is_ignored(self):
        exif = Image.Exif()
        exif[0x0112] = 6
        body = self.post(jpeg(Image.open(SOLVAY), exif=exif)).get_json()
        self.assertEqual((1000, 724), (body['width'], body['height']))
        self.assertEqual(29, len(body['faces']))

    def test_every_orientation_is_straightened_like_pillow(self):
        source = Image.effect_noise((7, 5), 100).convert('RGB')
        for orientation in detection.ORIENTATIONS:
            exif = Image.Exif()
            exif[0x0112] = orientation
            buffer = io.BytesIO()
            source.save(buffer, format='PNG', exif=exif)
            expected = np.array(ImageOps.exif_transpose(Image.open(io.BytesIO(buffer.getvalue()))))
            buffer = io.BytesIO()
            source.save(buffer, format='PNG')
            straightened = detection.decode(buffer.getvalue(), orientation)
            np.testing.assert_array_equal(expected, cv2.cvtColor(straightened, cv2.COLOR_BGR2RGB), str(orientation))

    def test_unknown_orientation_is_refused(self):
        for orientation in ('0', '9', 'droite'):
            self.assertEqual(400, self.post_oriented(self.solvay, orientation).status_code, orientation)

    def test_other_declared_type_is_refused(self):
        for content_type in ('application/octet-stream', 'multipart/form-data', 'text/plain', 'image/gif'):
            response = self.post(self.solvay, content_type)
            self.assertEqual(415, response.status_code, content_type)
            self.assertIn('message', response.get_json())

    def test_content_must_be_jpeg_or_png(self):
        buffer = io.BytesIO()
        Image.open(SOLVAY).save(buffer, format='GIF')
        self.assertEqual(400, self.post(buffer.getvalue()).status_code)
        self.assertEqual(400, self.post(b'').status_code)

    def test_truncated_photo_is_refused(self):
        self.assertEqual(400, self.post(self.solvay[:200]).status_code)

    def test_too_many_pixels_is_refused_before_decoding(self):
        """Bombe : PNG de 12 000 × 9 000 pixels unis, quelques centaines de Ko, refusé sur son en-tête."""
        buffer = io.BytesIO()
        Image.new('1', (12000, 9000)).save(buffer, format='PNG')
        response = self.post(buffer.getvalue(), 'image/png')
        self.assertEqual(413, response.status_code)
        self.assertIn('12000 × 9000', response.get_json()['message'])

    def test_too_large_upload_is_refused(self):
        response = self.post(self.solvay + b'\0' * (50 * 1024 * 1024))
        self.assertEqual(413, response.status_code)
        self.assertIn('50 Mo', response.get_json()['message'])

    def test_only_post_on_detection(self):
        self.assertEqual(405, self.client.get('/detection').status_code)
        self.assertEqual(404, self.client.get('/upload').status_code)


if __name__ == '__main__':
    unittest.main()
