"""Local stdio MCP tool for one pinned workshop clip."""

from base64 import b64encode
import json
from pathlib import Path
import sys

from opendirector.domain.projects import ProjectError
from opendirector.media.character_workshop import facts, timestamped_frame_sheet


TOOL = {
    'name': 'inspect_clip',
    'description': 'View a timestamped sequence from the current clip. Omit both times for the whole clip. '
                   'Then inspect shorter ranges around changes in motion, framing or visibility. Audio is unavailable.',
    'annotations': {'readOnlyHint': True, 'openWorldHint': False},
    'inputSchema': {
        'type': 'object',
        'properties': {'start_seconds': {'type': 'number'}, 'end_seconds': {'type': 'number'}},
        'additionalProperties': False,
    },
}


def inspect_clip(clip, info, start_seconds=None, end_seconds=None):
    duration = info['duration']
    start = 0 if start_seconds is None else start_seconds
    end = duration if end_seconds is None else end_seconds
    sheet, _ = timestamped_frame_sheet(clip, info, start, end)
    if start == 0 and end >= duration - 0.001:
        (clip.parent / 'clip-inspected').touch()
    return {'content': [
        {'type': 'text', 'text': f'Clip duration {duration:.3f}s. Frames in chronological order, rows left to right.'},
        {'type': 'image', 'mimeType': 'image/jpeg', 'data': b64encode(sheet).decode('ascii')},
    ]}


def main():
    clip = Path(sys.argv[1])
    info = facts(clip)
    for line in sys.stdin:
        request = json.loads(line)
        if 'id' not in request:
            continue
        method, params = request['method'], request.get('params', {})
        response = {'jsonrpc': '2.0', 'id': request['id']}
        if method == 'initialize':
            response['result'] = dict(protocolVersion=params['protocolVersion'], capabilities={'tools': {}},
                                      serverInfo={'name': 'workshop_video', 'version': '1.0'})
        elif method == 'tools/list':
            response['result'] = {'tools': [TOOL]}
        elif method == 'tools/call' and params.get('name') == TOOL['name']:
            try:
                response['result'] = inspect_clip(clip, info, **params.get('arguments', {}))
            except (ValueError, TypeError, KeyError, OSError, ProjectError):
                response['result'] = {'isError': True, 'content': [
                    {'type': 'text', 'text': f'Could not read this range. Use times from 0 to {info["duration"]:.3f}s.'},
                ]}
        elif method == 'ping':
            response['result'] = {}
        else:
            response['error'] = {'code': -32601, 'message': 'Method not found'}
        print(json.dumps(response), flush=True)


if __name__ == '__main__':
    main()
