"""Workspace eligibility shared by host navigation and application links."""

from api.access import permitted_projects
from api.graph import latest_node
from api.models import WorkspaceDefault


def default(org, actor, *, write=False):
    binding = WorkspaceDefault.objects.filter(
        organization=org, project__organization=org,
        project__in=permitted_projects(actor, write=write),
    ).select_related('project').first()
    if binding and latest_node(actor, binding.project, binding.goal_id):
        return binding.project
