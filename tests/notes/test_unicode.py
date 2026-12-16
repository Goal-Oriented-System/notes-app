"""Untrusted strings must be persistable before a command enters tracked_write."""

import json
from unittest.mock import patch

from django.db import transaction
from rest_framework.test import APITestCase

from apps.notes import services
from apps.notes.models import Label, Note, NoteLabel, NoteSection, Revision
from work_history.models import Change, Operation

from .fixtures import HistoryFixture


class CommandTextTests(HistoryFixture, APITestCase):
    def snapshot(self):
        return [list(model.objects.order_by('pk').values()) for model in
                (Note, NoteSection, Label, NoteLabel, Revision, Operation, Change)]

    def send(self, via, case, data):
        method, path, action, targets, _ = case
        if via == 'django':
            try:
                result = self.submit(action, data, 'retry', **targets)
            except services.NoteError as exc:
                return exc.status, exc.code
            return result['status'], None
        # Send actual JSON escapes, including a legal surrogate pair for the emoji.
        response = self.client.generic(method.upper(), path, json.dumps(data).encode('ascii'),
                                       content_type='application/json', **self.headers('retry'))
        return response.status_code, response.data.get('error') if response.status_code >= 400 else None

    def test_reject_before_reservation_then_retry(self):
        limits = {'title': 200, 'name': 120, 'body': None, 'reason': 500}
        invalid = ['\ud800', '\udbff', '\udc00', '\udfff', 'α\ud800β', 'a\udfffz',
                   '\ud800\ud800', '\udc00\ud800', '\udfff\udfff', '\x00', 42, None]
        for case in self.cases():
            method, path, action, _, payload = case
            _, required, optional = services.COMMANDS[action]
            for field in sorted((set(required + optional) & limits.keys()) | {'reason'}):
                bad = invalid.copy()
                limit = limits[field]
                if limit:
                    bad.append('😀' * (limit + 1))
                if field in ('title', 'name'):
                    bad.extend(['', '  '])
                valid = '😀' * (limit or 1)
                for via in ('django', 'rest'):
                    with self.subTest(via=via, method=method, path=path, field=field), transaction.atomic():
                        before = self.snapshot()
                        with patch.object(services, 'tracked_write', wraps=services.tracked_write) as writer:
                            for value in bad:
                                with self.subTest(value=ascii(value)):
                                    self.assertEqual(self.send(via, case, payload | {field: value}),
                                                     (400, 'invalid_' + field))
                            writer.assert_not_called()
                        self.assertEqual(self.snapshot(), before)
                        self.assert_clock(2, [(2, 'open')])
                        status, error = self.send(via, case, payload | {field: valid})
                        self.assertIn(status, (200, 201, 204), error)
                        receipt = self.lookup(action, 'retry').json()
                        if field == 'reason':
                            self.assertEqual(Operation.objects.get(pk=receipt['operation_id']).reason, valid)
                        elif action in ('add_section', 'edit_section'):
                            self.assertIn(valid, [item['body'] for item in receipt['result']['sections']])
                        else:
                            self.assertEqual(receipt['result'][field], valid)
                        self.assert_clock(2, [(2, 'open')])
                        transaction.set_rollback(True)
