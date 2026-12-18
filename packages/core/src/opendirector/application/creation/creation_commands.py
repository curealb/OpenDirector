"""Route a creation command to the service that owns that intent.

Project storage commits the result. Choosing the service stays here so
infrastructure does not import application modules.
"""
from opendirector.application.library.creation_assets import CreationAssets
from opendirector.application.creation.creation_canvas import CreationCanvas
from opendirector.application.creation.creation_history import CreationHistory
from opendirector.application.creation.creation_segment_run_publication import publish_segment_plan, save_segment_plan
from opendirector.domain.projects import ProjectError
from opendirector.ports.dispatch import register_command_dispatcher

_ASSET_COMMANDS = {'asset.import', 'asset.writeText', 'asset.updateMetadata'}
_HISTORY_COMMANDS = {
    'history.undo', 'history.redo', 'generationSpec.restore', 'canvas.applyVersion', 'canvas.exportVersion', 'asset.delete',
}


class CreationCommands:
    def execute(self, projects, command, *, session=None, source='ui', imported_from=None):
        if command.type == 'project.trash':
            return projects._trash(command, source)
        if command.type == 'project.restore':
            raise ProjectError('回收目录中的工程暂不支持在应用内恢复。', 501, code='capability_unsupported')
        if command.type in _ASSET_COMMANDS:
            return CreationAssets(projects).execute(
                command, session=session, source=source, imported_from=imported_from)
        if imported_from is not None:
            raise ProjectError('只有素材导入可以声明归档来源。', 400, code='invalid_input')
        if command.type == 'group.saveRunPlan':
            return save_segment_plan(projects, command, session=session, source=source)
        if command.type == 'group.publishRun':
            return publish_segment_plan(projects, command, session=session, source=source)
        if command.type == 'group.assemble':
            from opendirector.application.creation.creation_workflow_assembly import CreationWorkflowAssembly
            return CreationWorkflowAssembly(projects).execute(command, session=session, source=source)
        if command.type == 'video.trim':
            from opendirector.application.media_tools.creation_video_trim import CreationVideoTrim
            return CreationVideoTrim(projects).execute(command, session=session, source=source)
        if command.type == 'project.create':
            return projects._create(command, source)
        if command.type in _HISTORY_COMMANDS:
            return CreationHistory(projects).execute(command, session=session, source=source)
        if command.type != 'project.rename':
            return CreationCanvas(projects).execute(command, session=session, source=source)

        return projects.commit(command, lambda snapshot: snapshot.renamed(command.payload.name),
                               session=session, source=source)


def register_creation_commands() -> None:
    register_command_dispatcher(CreationCommands())
