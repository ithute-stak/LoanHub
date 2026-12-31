"""Pure source transformation and fixed-socket regression checks."""
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from loanhub.routed_tls_review import (
    HOST, PORT, LoopbackHTTPS, adapted_borrower, adapted_router,
)

ROOT = Path(__file__).resolve().parents[1]


class RoutedTLSReviewTest(unittest.TestCase):
    def test_router_uses_exact_local_alternatives_and_no_public_upstream(self):
        original = (ROOT / "loanhub/Caddyfile.example").read_text()
        config = adapted_router(original)
        self.assertIn("https://batlokoa.co.ls:8443 {", config)
        self.assertIn("auto_https off", config)
        self.assertIn("bind 127.0.0.1", config)
        self.assertIn("tls /review/server.crt /review/server.key", config)
        self.assertIn("reverse_proxy 127.0.0.1:8000", config)
        self.assertIn("reverse_proxy 127.0.0.1:8080", config)
        self.assertIn("reverse_proxy 127.0.0.1:8081", config)
        self.assertIn("handle_path /borrower/*", config)
        self.assertIn("redir /borrower /borrower/ 308", config)
        self.assertNotIn("reverse_proxy gateway:", config)
        self.assertNotIn("reverse_proxy borrower:", config)
        self.assertNotIn("reverse_proxy company:", config)

    def test_unknown_or_duplicated_route_is_not_silently_adapted(self):
        original = (ROOT / "loanhub/Caddyfile.example").read_text()
        for old in ("batlokoa.co.ls {", "reverse_proxy gateway:8000",
                    "reverse_proxy company:8080", "reverse_proxy borrower:8080"):
            with self.subTest(old=old):
                with self.assertRaises(ValueError):
                    adapted_router(original.replace(old, "unknown"))
                with self.assertRaises(ValueError):
                    adapted_router(original + "\n" + old)

    def test_borrower_only_changes_listener(self):
        original = (ROOT / "deploy/nginx.conf").read_text()
        edited = adapted_borrower(original)
        self.assertEqual(edited.replace("listen 127.0.0.1:8081;", "listen 8080;"), original)
        for text in ("", original + original):
            with self.assertRaises(ValueError):
                adapted_borrower(text)

    def test_logical_sni_never_influences_socket_destination(self):
        raw, secured = Mock(), Mock()
        context = Mock()
        context.wrap_socket.return_value = secured
        with patch("loanhub.routed_tls_review.socket.create_connection", return_value=raw) as connect:
            for hostname in (HOST, "foreign.invalid"):
                connection = LoopbackHTTPS(context, hostname=hostname)
                connection.connect()
                connect.assert_called_with(("127.0.0.1", PORT), timeout=4)
                context.wrap_socket.assert_called_with(raw, server_hostname=hostname)
                self.assertIs(connection.sock, secured)

    def test_failed_tls_wrap_closes_socket(self):
        raw = Mock()
        context = Mock()
        context.wrap_socket.side_effect = OSError("synthetic TLS denial")
        with patch("loanhub.routed_tls_review.socket.create_connection", return_value=raw):
            with self.assertRaises(OSError):
                LoopbackHTTPS(context).connect()
        raw.close.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
