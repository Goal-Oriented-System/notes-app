"""Explicit PostgreSQL plan probe. Run with the test runner, outside normal discovery."""

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from api.sessions import open_session
from work_history.history import history
from work_history.models import Change, Operation

from .fixtures import NotesFixture


class HistoryPlans(NotesFixture, TestCase):
    def test_selective_pages(self):
        if connection.vendor != 'postgresql':
            self.skipTest('PostgreSQL EXPLAIN ANALYZE')
        original = self.sid
        for i in range(100):
            session, _ = open_session(self.actor, self.pid, str(i), **(self.payload | {'based_on_rev': 2 + i}))
            self.sid = session.pk
            label = self.write('create_label', {'name': 'Topic'})
            for j in range(10):
                self.write('create_note', {'title': str(j), 'label_ids': [label['id']]})

        print('Operations:', Operation.objects.count(), 'Changes:', Change.objects.count())
        with connection.cursor() as cursor:
            for table in ('work_history_operation', 'work_history_change', 'api_worksession', 'api_sessiontransition'):
                cursor.execute('ANALYZE ' + table)

            for scope in (dict(session_id=original), dict(resource='notes', object_id=self.nid),
                          dict(resource='sections', object_id=self.section)):
                with CaptureQueriesContext(connection) as queries:
                    page = history(self.actor, self.pid, **scope)
                self.assertTrue(page['results'])
                # Select the page projection, excluding later authorization reads.
                sql, = [q['sql'] for q in queries if 'AS "actor_kind"' in q['sql']]
                cursor.execute('EXPLAIN (ANALYZE, BUFFERS) ' + sql)
                print(scope, *[row[0] for row in cursor], sep='\n')
