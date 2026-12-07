import unittest
from collector import license_from_url, license_from_code, clean_html

class LicenseTests(unittest.TestCase):
    def test_commons_url(self):
        self.assertEqual(license_from_url("https://creativecommons.org/licenses/by-sa/4.0/deed.en"),
                         ("CC BY-SA", "4.0", "https://creativecommons.org/licenses/by-sa/4.0/"))
        self.assertIsNone(license_from_url("https://creativecommons.org/licenses/by-nc/4.0/"))
        self.assertIsNone(license_from_url("https://creativecommons.org/publicdomain/mark/1.0/"))
    def test_inat_code(self):
        self.assertEqual(license_from_code("cc-by"), ("CC BY", "", ""))
        self.assertIsNone(license_from_code("cc-by-nc"))
    def test_html(self):
        self.assertEqual(clean_html("<b>Jane</b> &amp; Sam"), "Jane & Sam")

if __name__ == "__main__":
    unittest.main()
