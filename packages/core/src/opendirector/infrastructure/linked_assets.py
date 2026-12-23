"""Machine-independent storage declarations for published v2 asset imports."""
from typing import Literal
from uuid import UUID

from pydantic import Field

from opendirector.domain.creation.base import Contract, Fingerprint
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.creation_records import durable_json
from opendirector.infrastructure.directories import sync_directory
from opendirector.infrastructure.local_projects import child, read_json


def _unique_pairs(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('Duplicate JSON key')
    return result


class LinkedAsset(Contract):
    fingerprint: Fingerprint = Field(description='Verified content fingerprint.')
    commandId: UUID = Field(description='Import command that created this asset.')


class LinkedAssets(Contract):
    schemaVersion: Literal[1] = Field(description='External media declaration format.')
    projectId: UUID = Field(description='Owning project ID.')
    assets: dict[UUID, LinkedAsset] = Field(description='External media declarations by asset ID.')

    @classmethod
    def load(cls, path, project_id):
        try:
            data = read_json(child(path, 'linked-assets.json'), object_pairs_hook=_unique_pairs)
            links = cls.model_validate(data)
            if (links.projectId != project_id or type(data['schemaVersion']) is not int
                    or len(links.assets) != len(data['assets'])):
                raise ValueError
            return links
        except FileNotFoundError:
            return cls(schemaVersion=1, projectId=project_id, assets={})
        except (ValueError, RecursionError, OSError, ProjectError) as error:
            raise ProjectError('工程素材引用记录不可用，原文件已保留。', 409, code='storage_unavailable') from error

    def published(self, records):
        from .creation_uploads import upload_asset_id

        current = {a.id: a.fingerprint for a in records[0].snapshot.assets}
        pending = {aid for aid, link in self.assets.items() if current.get(aid) == link.fingerprint}
        valid = {}
        for record in records:
            if not pending:
                break
            if record.event is None:
                continue
            for change in record.event.changed:
                version = change.version
                if version.objectType != 'asset' or version.id not in pending or change.change == 'updated':
                    continue
                aid = version.id
                pending.remove(aid)
                link = self.assets[aid]
                cmd = record.command
                if (change.change == 'created' and cmd.commandId == link.commandId
                        and cmd.type == 'asset.import' and record.receipt.status == 'applied'
                        and upload_asset_id(self.projectId, cmd.payload.uploadHandle) == aid
                        and any(a.id == aid and a.fingerprint == link.fingerprint for a in record.snapshot.assets)):
                    valid[aid] = link
        return self.model_copy(update={'assets': valid})

    def save(self, path):
        target = child(path, 'linked-assets.json')
        if self.assets:
            durable_json(target, self.model_dump(mode='json'))
        else:
            target.unlink(missing_ok=True)
            sync_directory(path)
