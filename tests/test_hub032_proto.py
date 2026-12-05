"""0.32: the pieces both sides compute the same way: origin, the bound key, the commit, the machine code, the notice."""
import hashlib
import random
import unittest

from sampan import hubproto as hp

H = "https://hub.example.com"


class OriginTest(unittest.TestCase):
    def test_normalises(self):
        for text in ("HTTPS://Hub.Example.com/", "https://hub.example.com:443/a/b?c=1#d", "https://hub.example.com."):
            self.assertEqual(hp.origin(text), H, text)
        self.assertEqual(hp.origin("http://127.0.0.1:8787/x"), "http://127.0.0.1:8787")
        self.assertEqual(hp.origin("http://[::1]:8787"), "http://[::1]:8787")

    def test_look_alikes_differ_and_idn_is_punycode(self):
        self.assertNotEqual(hp.origin("https://hub-example.com"), hp.origin(H))
        out = hp.origin("https://hуb.example.com")  # a Cyrillic letter
        self.assertTrue(out.startswith("https://xn--"), out)

    def test_refuses(self):
        for text in ("https://user@hub.example.com", "https://hub.example.com:0", "https://hub.example.com:65536", "https://",
                     "https://hub .example.com", "https://hub\x07.example.com", "ftp://hub.example.com", "hub.example.com",
                     "https://a..example.com"):
            with self.assertRaises(ValueError, msg=text):
                hp.origin(text)


class CodeTest(unittest.TestCase):
    def test_bound_key_depends_on_the_origin_only(self):
        secret = b"s" * 32
        self.assertEqual(hp.bound_key(secret, "https://HUB.example.com/x"), hp.bound_key(secret, H))
        self.assertNotEqual(hp.bound_key(secret, "https://evil.example.com"), hp.bound_key(secret, H))
        self.assertEqual(hp.commit_of("abc"), hashlib.sha256(b"sampan-machine\x00abc").hexdigest())

    def test_shape_and_every_input_counts(self):
        base = (H, "id-1", "c" * 64, "n" * 64)
        code = hp.mcode(*base)
        self.assertRegex(code, r"^([0-9A-HJKMNP-TV-Z]{4}-){3}[0-9A-HJKMNP-TV-Z]{4}$")
        for i in range(4):
            changed = list(base)
            changed[i] = changed[i][:-1] + ("x" if changed[i][-1] != "x" else "y")
            self.assertNotEqual(hp.mcode(*changed), code)

    def test_no_collisions_and_roughly_uniform(self):
        rng = random.Random(1)
        seen, counts = set(), {}
        for _ in range(100_000):
            code = hp.mcode(H, f"id-{rng.random()}", "c", "")
            seen.add(code)
            counts[code[0]] = counts.get(code[0], 0) + 1
        self.assertEqual(len(seen), 100_000)
        self.assertEqual(len(counts), 32)
        self.assertLess(max(counts.values()) / min(counts.values()), 1.25)

    def test_matching_ignores_how_it_was_typed_but_wants_all_of_it(self):
        code = hp.mcode(H, "id-1", "c", "")
        self.assertTrue(hp.code_matches(code.lower().replace("-", " "), code))
        self.assertTrue(hp.code_matches("oil0-1111-0000-1111", "0110-1111-0000-1111"))
        for short in (code[:6], code[:-1], code + "0", "", None, "é" * 16):
            self.assertFalse(hp.code_matches(short, code), short)

    def test_grinding_a_matching_code_fails_at_80_bits_and_works_at_12(self):
        """An attacker who relays picks its own key: it can only hit the client's code if the code is short."""
        def grind(bits, tries):
            target = hp.mcode("https://evil.example.com", "id-1", hp.commit_of("client"), "", bits=bits)
            return any(hp.mcode(H, "id-1", hp.commit_of(f"k{i}"), "", bits=bits) == target for i in range(tries))
        self.assertFalse(grind(80, 200_000))
        self.assertTrue(grind(10, 50_000))


class NoticeTextTest(unittest.TestCase):
    def test_utf8_is_hashed_as_is_and_crlf_equals_lf(self):
        text = "第一行：管理者讀得到明文。\n　".replace("　", "") + "\nSecond line (full-width Ａ).\n"
        lf = hp.load_notice(text.encode())
        self.assertEqual(lf, hp.load_notice(text.replace("\n", "\r\n").encode()))
        self.assertEqual(hp.notice_id(lf), hashlib.sha256(lf.encode()).hexdigest())
        self.assertEqual(lf, text)

    def test_refuses_what_a_terminal_would_change_and_names_the_line(self):
        for bad in ("a\tb", "a　b", "a\\b", "a\x1bb", "a️b"):
            with self.assertRaises(ValueError) as e:
                hp.load_notice(f"fine\n{bad}\n".encode())
            self.assertIn("2", str(e.exception))
        for bad in (b"x" * (8 * 1024 + 1), b"\xff", b"", b"  \n"):
            with self.assertRaises(ValueError):
                hp.load_notice(bad)

    def test_the_default_notice_passes_its_own_rules(self):
        text = hp.default_notice()
        self.assertEqual(hp.load_notice(text.encode()), text)
        for word in ("14", "7", "plain text", "明文"):
            self.assertIn(word, text)


if __name__ == "__main__":
    unittest.main()
