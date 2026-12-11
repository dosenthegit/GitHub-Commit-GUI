"""Pure regression tests for bounded exact-blob safety checks."""
import dataclasses
import unittest

from safety import MAX_GIT_BLOB_BYTES, MAX_SCAN_BYTES, SafetyFinding, redact_credentials, scan_blob, sensitive_path


def github_fixture():
    # Construct synthetic fixtures so this test file contains no token literal.
    return 'gh' + 'p_' + 'Ab12Cd34Ef56Gh78Ij90Kl12Mn34Op56Qr78St90'


class SafetyTests(unittest.TestCase):
    def codes(self, findings):
        return {finding.code for finding in findings}

    def test_findings_are_immutable_and_secret_values_are_never_returned(self):
        secret = github_fixture()
        findings = scan_blob('settings.txt', ('# Header\nTOKEN="' + secret + '"\n').encode())
        finding = next(f for f in findings if f.code == 'github-token')
        self.assertEqual(finding.severity, 'block')
        self.assertEqual(finding.line, 2)
        self.assertNotIn(secret, repr(findings))
        self.assertNotIn('Ab12Cd34', repr(findings))
        with self.assertRaises(dataclasses.FrozenInstanceError):
            finding.line = 100

    def test_private_key_body_blocks_but_documented_header_does_not(self):
        for kind in ('', 'RSA ', 'EC ', 'OPENSSH ', 'ENCRYPTED '):
            header = '-----BEGIN ' + kind + 'PRIVATE KEY-----'
            with self.subTest(kind=kind):
                key = (header + '\n' + 'QUJD' * 24 + '\n').encode()
                self.assertIn('private-key', self.codes(scan_blob('settings.txt', key)))
                documented = ('The header is `' + header + '`.\n').encode()
                self.assertNotIn('private-key', self.codes(scan_blob('README.md', documented)))

    def test_json_escaped_private_key_and_old_encrypted_key(self):
        header = '-----BEGIN ' + 'PRIVATE KEY-----'
        blob = ('{"private_key":"' + header + '\\n' + 'QUJD' * 24 + '\\n"}').encode()
        self.assertIn('private-key', self.codes(scan_blob('account.json', blob)))
        header = '-----BEGIN ' + 'RSA PRIVATE KEY-----'
        blob = (header + '\nProc-Type: 4,ENCRYPTED\nDEK-Info: AES-256-CBC,012345\n\n' + 'QUJD' * 24).encode()
        self.assertIn('private-key', self.codes(scan_blob('account.pem', blob)))

    def test_current_github_token_families(self):
        fixtures = [
            github_fixture(),
            'github_' + 'pat_' + 'Abc12D' * 4 + '_' + 'Jkl34M' * 10,
            'gh' + 's_' + '123456_' + 'eyJhbGciOi' * 3 + '.' + 'eyJpc3MiOi' * 5 + '.' + 'S1gn4turE0' * 5,
        ]
        for token in fixtures:
            with self.subTest(prefix=token[:5]):
                findings = scan_blob('config.txt', token.encode())
                self.assertIn('github-token', self.codes(findings))
                self.assertNotIn(token, repr(findings))

    def test_other_prefixed_tokens_and_first_match_only(self):
        fixtures = {
            'gitlab-token': 'gl' + 'pat-' + 'Abc12D' * 4,
            'stripe-token': 'sk_' + 'live_' + 'Abc12D' * 5,
            'slack-token': 'xo' + 'xb-' + '1234567890-2345678901-' + 'Abc12D' * 5,
        }
        for code, token in fixtures.items():
            with self.subTest(code=code):
                findings = scan_blob('credentials.txt', ('first\n' + token + '\n' + token).encode())
                matching = [f for f in findings if f.code == code]
                self.assertEqual(len(matching), 1)
                self.assertEqual(matching[0].line, 2)
                self.assertEqual(matching[0].severity, 'block')

    def test_sensitive_filenames_and_example_content(self):
        for name in ('.env', 'a/.env.production', 'x/id_ecdsa', 'x/.aws/credentials',
                     '.git-credentials', 'backup.key', 'x/.kube/config'):
            self.assertTrue(sensitive_path(name), name)
            self.assertIn('sensitive-filename', self.codes(scan_blob(name, b'')))
        for name in ('.env.example', '.env.template', 'id_rsa.pub', 'docs/readme.md'):
            self.assertFalse(sensitive_path(name), name)
        findings = scan_blob('.env.example', github_fixture().encode())
        self.assertIn('github-token', self.codes(findings))

    def test_generic_assignments_are_warnings_and_placeholders_are_ignored(self):
        examples = (
            'export DB_PASSWORD="K8-long-value-52"',
            '"apiKey": "K8-long-value-52",',
            'client_secret=K8-long-value-52',
            'password = "K8-long$value-52"',
        )
        for value in examples:
            findings = scan_blob('config.txt', value.encode())
            self.assertIn('credential-assignment', self.codes(findings), value)
            self.assertTrue(all(f.severity == 'warning' for f in findings))
        placeholders = (
            'PASSWORD=change-me', 'API_KEY=${API_KEY}', 'TOKEN=your_api_key_here',
            'password = os.environ.get("PASSWORD")', 'token=process.env.TOKEN',
            'secret="xxxxxxxxxxxxxxxx"', 'API_KEY="<your-key>"',
            '# password="K8-long-value-52"',
        )
        for value in placeholders:
            self.assertNotIn('credential-assignment', self.codes(scan_blob('config.txt', value.encode())), value)

    def test_binary_warns_and_still_detects_ascii_token(self):
        findings = scan_blob('image.bin', b'\x00\xff\x01' + github_fixture().encode())
        self.assertIn('binary-content', self.codes(findings))
        self.assertIn('github-token', self.codes(findings))
        self.assertNotIn('binary-content', self.codes(scan_blob('empty.txt', b'')))

    def test_bom_marked_utf16_is_not_a_token_bypass(self):
        blob = ('TOKEN=' + github_fixture()).encode('utf-16')
        findings = scan_blob('settings.txt', blob)
        self.assertIn('binary-content', self.codes(findings))
        self.assertIn('github-token', self.codes(findings))

    def test_scan_is_bounded_and_incomplete_read_is_visible(self):
        blob = b'a' * MAX_SCAN_BYTES + b'\n' + github_fixture().encode()
        findings = scan_blob('large.txt', blob)
        self.assertIn('incomplete-scan', self.codes(findings))
        self.assertNotIn('github-token', self.codes(findings))
        self.assertIn('incomplete-scan', self.codes(scan_blob('short-prefix.txt', b'ab', size=100)))
        self.assertNotIn('incomplete-scan', self.codes(scan_blob('complete.txt', b'a' * MAX_SCAN_BYTES)))

    def test_blob_size_limit_uses_full_size_without_loading_blob(self):
        findings = scan_blob('large.bin', b'', size=MAX_GIT_BLOB_BYTES + 1)
        self.assertEqual(next(f for f in findings if f.code == 'file-too-large').severity, 'block')
        self.assertNotIn('file-too-large', self.codes(scan_blob('boundary.bin', b'', size=MAX_GIT_BLOB_BYTES)))
        self.assertIn('large-file', self.codes(scan_blob('boundary.bin', b'', size=MAX_GIT_BLOB_BYTES)))

    def test_symlink_is_not_followed_and_reports_its_limitation(self):
        findings = scan_blob('link', b'/etc/passwd', mode='120000')
        self.assertEqual(self.codes(findings), {'symlink'})
        self.assertNotIn('/etc/passwd', repr(findings))
        self.assertEqual(self.codes(scan_blob('module', b'abc', mode='160000')), {'unsupported-mode'})

    def test_secret_in_published_symlink_target_is_still_blocked(self):
        token = github_fixture()
        findings = scan_blob('credential-link', ('../targets/' + token).encode(), mode='120000')
        self.assertIn('symlink', self.codes(findings))
        self.assertEqual(next(f for f in findings if f.code == 'github-token').severity, 'block')
        self.assertNotIn(token, repr(findings))

    def test_data_contract_and_deterministic_order(self):
        with self.assertRaises(TypeError):
            scan_blob('text', 'must be bytes')
        for size in (-1, 1, True):
            with self.assertRaises(ValueError):
                scan_blob('text', b'longer', size=size)
        data = b'TOKEN=' + github_fixture().encode()
        self.assertEqual(scan_blob('.env', data), scan_blob('.env', data))
        self.assertEqual(len(self.codes(scan_blob('.env', data))), len(scan_blob('.env', data)))

    def test_log_redaction_removes_all_known_token_values_and_jwt_segments(self):
        jwt_parts = ('eyJhbGciOi' * 3, 'eyJpc3MiOi' * 5, 'S1gn4turE0' * 5)
        jwt = 'gh' + 's_' + '123456_' + '.'.join(jwt_parts)
        tokens = [github_fixture(), jwt, 'github_' + 'pat_' + 'Abc12D' * 4 + '_' + 'Jkl34M' * 10,
                  'gl' + 'pat-' + 'Abc12D' * 4, 'sk_' + 'live_' + 'Abc12D' * 5,
                  'xo' + 'xb-' + '1234567890-2345678901-' + 'Abc12D' * 5]
        text = 'Start\n' + '\n'.join('value=' + token for token in tokens) + '\nEnd'
        result = redact_credentials(text)
        self.assertTrue(result.startswith('Start\n'))
        self.assertTrue(result.endswith('\nEnd'))
        for secret in tokens + list(jwt_parts):
            self.assertNotIn(secret, result)
        self.assertEqual(result.count('[redacted]'), len(tokens))
        self.assertEqual(redact_credentials(result), result)

    def test_log_redaction_covers_key_bodies_and_unterminated_blocks(self):
        header = '-----BEGIN ' + 'OPENSSH PRIVATE KEY-----'
        footer = '-----END ' + 'OPENSSH PRIVATE KEY-----'
        body = 'QUJD' * 24 + '\n' + 'REVGR0g=' * 16
        result = redact_credentials('Start\n' + header + '\n' + body + '\n' + footer + '\nEnd')
        self.assertEqual(result, 'Start\n[private-key material redacted]\nEnd')
        self.assertNotIn('QUJD', result)
        self.assertNotIn('REVGR0g', result)
        self.assertEqual(redact_credentials('Start\n' + header + '\n' + body),
                         'Start\n[private-key material redacted]')
        with self.assertRaises(TypeError):
            redact_credentials(b'not decoded')


if __name__ == '__main__':
    unittest.main(verbosity=2)
