import unittest
from collector import inat_candidates, gbif_candidates, commons_candidates

class FakeClient:
    def json(self, url, **kwargs):
        if '/v1/observations' in url:
            return {'results': [
                {'taxon': {'name': 'Boletus edulis'}, 'photos': [
                    {'id': 12, 'url': 'https://example.org/photos/12/square.jpg', 'license_code': 'cc-by', 'attribution': '(c) Example'},
                    {'id': 13, 'url': 'https://example.org/photos/13/square.jpg', 'license_code': 'cc-by-nc', 'attribution': '(c) Example'}]},
                {'taxon': {'name': 'Boletus aereus'}, 'photos': [
                    {'id': 14, 'url': 'https://example.org/photos/14/square.jpg', 'license_code': 'cc0'}]}
            ]}
        if '/species/match' in url:
            return {'rank': 'SPECIES', 'matchType': 'EXACT', 'confidence': 100, 'usageKey': 1}
        if '/occurrence/search' in url:
            return {'results': [{'key': 99, 'species': 'Boletus edulis', 'media': [
                {'license': 'https://creativecommons.org/licenses/by/4.0/', 'identifier': 'https://example.org/99.jpg', 'format':'image/jpeg', 'creator': 'Author'},
                {'license': 'https://creativecommons.org/licenses/by-nc/4.0/', 'identifier': 'https://example.org/100.jpg', 'format':'image/jpeg', 'creator': 'Author'}]}]}
        if 'commons.wikimedia.org' in url:
            return {'query': {'pages': {'1': {'title': 'File:Boletus edulis.jpg', 'imageinfo': [{
                'thumburl': 'https://example.org/Boletus.jpg', 'extmetadata': {
                    'LicenseUrl': {'value': 'https://creativecommons.org/licenses/by-sa/4.0/'},
                    'Artist': {'value': '<b>Jane</b>'}
                }}]}}}}
        raise ValueError('Unexpected fake request')

class AdapterTests(unittest.TestCase):
    def test_inat_photos_independent_license(self):
        result = list(inat_candidates(FakeClient(), '1', 'Boletus edulis', 10))
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].provider_image_id, '12')
        self.assertIn('/large.', result[0].image_url)
        self.assertEqual(result[0].license_version, '')
    def test_gbif_uses_media_license(self):
        result = list(gbif_candidates(FakeClient(), '1', 'Boletus edulis', 10))
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].license, 'CC BY')
    def test_commons_extmetadata(self):
        result = list(commons_candidates(FakeClient(), '1', 'Boletus edulis', 10))
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].license, 'CC BY-SA')
        self.assertEqual(result[0].author, 'Jane')

if __name__ == '__main__':
    unittest.main()
