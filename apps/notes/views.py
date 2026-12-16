import re

from django.template.loader import render_to_string
from django.utils.html import format_html
from rest_framework.parsers import JSONParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.renderers import BaseRenderer, JSONRenderer
from rest_framework.response import Response
from rest_framework.viewsets import ViewSet

from api.access import AccessDenied
from api.identity import GraphAuthentication
from api.sessions import SessionError
from work_history.history import history
from work_history.operations import OperationError

from . import services


class DetailRenderer(BaseRenderer):
    media_type = 'text/html'
    format = 'html'

    def render(self, data, accepted_media_type=None, renderer_context=None):
        if isinstance(data, str):
            return data
        # Keep errors and OPTIONS free of both private data and template dependencies.
        return format_html('<h1>Page unavailable</h1><p>{}</p>', renderer_context['response'].status_text)


class NotesViewSet(ViewSet):
    authentication_classes = [GraphAuthentication]
    permission_classes = [IsAuthenticated]
    parser_classes = [JSONParser]
    renderer_classes = [JSONRenderer]
    resource = None
    commands = {}

    def handle_exception(self, exc):
        if isinstance(exc, AccessDenied):
            return Response({'error': 'access_denied'}, status=403)
        if isinstance(exc, (services.NoteError, SessionError, OperationError)):
            return Response({'error': exc.code}, status=exc.status)
        return super().handle_exception(exc)

    def finalize_response(self, *args, **kwargs):
        response = super().finalize_response(*args, **kwargs)
        response['Cache-Control'] = 'private, no-store'
        return response

    def inspect(self, request, project_id, note_id=None, label_id=None):
        return Response(services.read(request.auth, project_id, self.resource, note_id or label_id))

    def current_record(self, request, project_id, object_id):
        record = services.read(request.auth, project_id, self.resource, object_id)
        return Response(render_to_string('notes/detail.html', {
            'record': record, 'resource': self.resource, 'project_id': project_id,
        }))

    @staticmethod
    def _session(request):
        session = request.headers.get('X-Work-Session', '')
        if not re.fullmatch('[1-9][0-9]{0,18}', session):
            raise services.NoteError('invalid_project_or_session')
        return int(session)

    def mutate(self, request, project_id, **targets):
        receipt = services.apply(
            request.auth, project_id, self._session(request), self.commands[request.method.lower()],
            request.data, key=request.headers.get('Idempotency-Key'), **targets,
        )
        return Response(receipt['result'], status=receipt['status'],
                        headers={'Operation-Id': str(receipt['operation_id'])})

    def receipt(self, request, project_id, action):
        return Response(services.receipt(
            request.auth, project_id, self._session(request), action,
            key=request.headers.get('Idempotency-Key'),
        ))

    def history(self, request, project_id, **scope):
        params = request.query_params
        if set(params) - {'before_id', 'limit'}:
            raise OperationError('invalid_history_request', 400)
        for name in params:
            if len(params.getlist(name)) != 1 or not re.fullmatch('[1-9][0-9]{0,18}', params[name]):
                raise OperationError('invalid_history_request', 400)
            scope[name] = int(params[name])
        return Response(history(request.auth, project_id, **scope))
