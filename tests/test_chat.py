#!/usr/bin/env python3
"""Regression tests for canonical message ids and session ids.

Message ids (`id`, `in_reply_to` of the MINIS-CHAT/1 envelope) must always be
lowercase canonical UUIDs, so they compare as plain strings. Session ids stay
uppercase, because `minis-sessions-cli` is case-sensitive for session ids.

These tests do not need a running Minis daemon: the CLI transport layer
(`cli`) and the session probe (`status`) are replaced in-process, so only the
pure id/metadata logic of `scripts/chat.py` is exercised.
"""
import argparse
import importlib.util
import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from uuid import UUID

CHAT_PATH = Path(__file__).resolve().parents[1] / 'scripts' / 'chat.py'
_spec = importlib.util.spec_from_file_location('minis_chat_chat', CHAT_PATH)
chat = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(chat)

SENDER = '11111111-2222-4333-8444-555555555555'
TARGET = 'aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee'
MESSAGE_ID = '01234567-89ab-4cde-8f01-23456789abcd'


def upper(uuid_str):
    return uuid_str.upper()


class SessionIdTest(unittest.TestCase):
    """Session ids keep the uppercase form minis-sessions-cli expects."""

    def test_sid_normalizes_to_uppercase(self):
        self.assertEqual(chat.sid(SENDER), upper(SENDER))
        self.assertEqual(chat.sid(upper(SENDER)), upper(SENDER))

    def test_sid_normalizes_braced_and_urn_forms(self):
        self.assertEqual(chat.sid('{' + SENDER + '}'), upper(SENDER))
        self.assertEqual(chat.sid('urn:uuid:' + SENDER), upper(SENDER))

    def test_sid_rejects_invalid_values(self):
        for value in ('not-a-uuid', '', None, 42):
            with self.subTest(value=value):
                with self.assertRaises(argparse.ArgumentTypeError):
                    chat.sid(value)


class MessageIdTest(unittest.TestCase):
    """Message ids are always lowercase canonical UUIDs."""

    def test_mid_lowercases_uppercase_input(self):
        self.assertEqual(chat.mid(upper(MESSAGE_ID)), MESSAGE_ID)

    def test_mid_keeps_lowercase_input_unchanged(self):
        self.assertEqual(chat.mid(MESSAGE_ID), MESSAGE_ID)

    def test_mid_normalizes_braced_and_urn_forms(self):
        self.assertEqual(chat.mid('{' + upper(MESSAGE_ID) + '}'), MESSAGE_ID)
        self.assertEqual(chat.mid('urn:uuid:' + upper(MESSAGE_ID)), MESSAGE_ID)

    def test_mid_output_is_always_lowercase(self):
        for value in (MESSAGE_ID, upper(MESSAGE_ID), '{' + upper(MESSAGE_ID) + '}'):
            self.assertEqual(chat.mid(value), chat.mid(value).lower())

    def test_mid_rejects_invalid_values(self):
        for value in ('not-a-uuid', '', None, 42):
            with self.subTest(value=value):
                with self.assertRaises(argparse.ArgumentTypeError):
                    chat.mid(value)

    def test_new_id_is_canonical_lowercase_uuid(self):
        msg_id = chat.new_id()
        self.assertEqual(msg_id, msg_id.lower())
        self.assertEqual(str(UUID(msg_id)), msg_id)
        self.assertNotEqual(msg_id, chat.new_id())


class BuildMetaTest(unittest.TestCase):
    def test_message_ids_are_lowercase_and_session_ids_uppercase(self):
        meta = chat.build_meta(upper(SENDER), upper(TARGET), upper(MESSAGE_ID))
        self.assertEqual(meta['id'], MESSAGE_ID)
        self.assertEqual(meta['from'], upper(SENDER))
        self.assertEqual(meta['to'], upper(TARGET))
        self.assertEqual(meta['kind'], 'message')

    def test_in_reply_to_is_canonical_lowercase(self):
        meta = chat.build_meta(SENDER, TARGET, MESSAGE_ID,
                               in_reply_to=upper(MESSAGE_ID))
        self.assertEqual(meta['in_reply_to'], MESSAGE_ID)
        self.assertEqual(meta['kind'], 'reply')

    def test_request_reply_flag(self):
        meta = chat.build_meta(SENDER, TARGET, MESSAGE_ID, request_reply=True)
        self.assertIs(meta['reply_requested'], True)
        self.assertNotIn('in_reply_to', meta)

    def test_no_in_reply_to_key_without_reply(self):
        meta = chat.build_meta(SENDER, TARGET, MESSAGE_ID)
        self.assertNotIn('in_reply_to', meta)
        self.assertNotIn('reply_requested', meta)


class FakeCli:
    """Stand-in for the minis-sessions-cli transport layer."""

    def __init__(self, receipt_session_id=None):
        self.calls = []
        self.receipt_session_id = receipt_session_id

    def __call__(self, action, *args):
        self.calls.append((action, args))
        if action == 'send':
            return {'ok': True, 'session_id': self.receipt_session_id,
                    'status': 'delivered', 'queued': False,
                    'queue_position': None}
        return {'session_id': upper(SENDER), 'parent_session_id': None}


class SendTest(unittest.TestCase):
    def setUp(self):
        self._cli = chat.cli
        self._status = chat.status

    def tearDown(self):
        chat.cli = self._cli
        chat.status = self._status

    def _install(self, receipt_session_id=None):
        fake = FakeCli(receipt_session_id)
        chat.cli = fake

        def fake_status(target=None):
            if target is None:
                return {'session_id': upper(SENDER), 'parent_session_id': None}
            return {'session_id': target, 'parent_session_id': None}

        chat.status = fake_status
        return fake

    def _args(self, **kwargs):
        base = {'target': upper(TARGET), 'text': 'hello', 'file': None,
                'in_reply_to': None, 'request_reply': False}
        base.update(kwargs)
        return argparse.Namespace(**base)

    def test_envelope_uses_canonical_ids(self):
        fake = self._install(receipt_session_id=upper(TARGET))
        out = chat.send(self._args(in_reply_to=upper(MESSAGE_ID)))
        self.assertEqual(out['id'], out['id'].lower())
        self.assertEqual(out['in_reply_to'], MESSAGE_ID)
        self.assertEqual(out['from'], upper(SENDER))
        self.assertEqual(out['to'], upper(TARGET))
        self.assertEqual(out['kind'], 'reply')

        send_call = [c for c in fake.calls if c[0] == 'send'][0]
        prompt = send_call[1][0]
        self.assertTrue(prompt.startswith('MINIS-CHAT/1 '))
        envelope = json.loads(prompt[len('MINIS-CHAT/1 '):].split('\n\n', 1)[0])
        self.assertEqual(envelope['id'], envelope['id'].lower())
        self.assertEqual(envelope['in_reply_to'], MESSAGE_ID)

    def test_session_id_given_to_the_cli_is_uppercase(self):
        """minis-sessions-cli only resolves uppercase session ids."""
        fake = self._install(receipt_session_id=upper(TARGET))
        chat.send(self._args())
        send_call = [c for c in fake.calls if c[0] == 'send'][0]
        self.assertIn(upper(TARGET), send_call[1])

    def test_receipt_with_uppercase_session_id_is_accepted(self):
        self._install(receipt_session_id=upper(TARGET))
        out = chat.send(self._args())
        self.assertEqual(out['dispatch_status'], 'delivered')

    def test_receipt_with_lowercase_session_id_is_accepted(self):
        self._install(receipt_session_id=TARGET)
        out = chat.send(self._args())
        self.assertEqual(out['dispatch_status'], 'delivered')

    def test_receipt_with_other_session_id_is_rejected(self):
        self._install(receipt_session_id=upper(SENDER))
        with self.assertRaises(RuntimeError):
            chat.send(self._args())


class CommandLineTest(unittest.TestCase):
    def setUp(self):
        self._cli = chat.cli
        self._status = chat.status
        self._argv = sys.argv
        fake = FakeCli(receipt_session_id=upper(TARGET))
        chat.cli = fake

        def fake_status(target=None):
            if target is None:
                return {'session_id': upper(SENDER), 'parent_session_id': None}
            return {'session_id': target, 'parent_session_id': None}

        chat.status = fake_status
        self.fake = fake

    def tearDown(self):
        chat.cli = self._cli
        chat.status = self._status
        sys.argv = self._argv

    def test_send_parses_ids_into_canonical_form(self):
        sys.argv = ['chat.py', 'send', upper(TARGET), '--in-reply-to',
                    upper(MESSAGE_ID), '--text', 'hi']
        buf = io.StringIO()
        with redirect_stdout(buf):
            chat.main()
        out = json.loads(buf.getvalue())
        self.assertEqual(out['to'], upper(TARGET))
        self.assertEqual(out['in_reply_to'], MESSAGE_ID)
        self.assertEqual(out['id'], out['id'].lower())

    def test_send_accepts_lowercase_session_id_argument(self):
        sys.argv = ['chat.py', 'send', TARGET, '--text', 'hi']
        buf = io.StringIO()
        with redirect_stdout(buf):
            chat.main()
        out = json.loads(buf.getvalue())
        self.assertEqual(out['to'], upper(TARGET))
        send_call = [c for c in self.fake.calls if c[0] == 'send'][0]
        self.assertIn(upper(TARGET), send_call[1])


if __name__ == '__main__':
    unittest.main()
