import unittest

from scripts.discover_rtsp_cameras import make_digest_header, parse_digest_challenge


class RtspDigestTests(unittest.TestCase):
    def test_parse_digest_challenge_with_qop(self):
        challenge = parse_digest_challenge(
            'Digest realm="Camera", nonce="abc123", qop="auth,auth-int", opaque="opaque-value"'
        )
        self.assertEqual(challenge["realm"], "Camera")
        self.assertEqual(challenge["nonce"], "abc123")
        self.assertEqual(challenge["qop"], "auth,auth-int")
        self.assertEqual(challenge["opaque"], "opaque-value")

    def test_create_digest_authorization_header(self):
        challenge = {
            "realm": "Camera",
            "nonce": "abc123",
            "qop": "auth",
            "opaque": "opaque-value",
        }
        header = make_digest_header("operator", "secret", "rtsp://192.168.1.10:554/stream1", challenge)
        self.assertTrue(header.startswith("Digest "))
        self.assertIn('username="operator"', header)
        self.assertIn('uri="rtsp://192.168.1.10:554/stream1"', header)
        self.assertIn("qop=auth", header)
        self.assertNotIn("secret", header)

    def test_unsupported_digest_algorithm_returns_none(self):
        challenge = {"realm": "Camera", "nonce": "abc123", "algorithm": "SHA-256"}
        self.assertIsNone(
            make_digest_header("operator", "secret", "rtsp://192.168.1.10:554/live", challenge)
        )


if __name__ == "__main__":
    unittest.main()
